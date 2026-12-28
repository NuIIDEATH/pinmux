"""UPF low-power fragment emitter (IEEE 1801 compliant with hierarchy prefix & domain-exit ISO)."""

from __future__ import annotations

from pathlib import Path

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import make_header, write_text_file


def emit_upf(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> Path:
    """Emit out/upf/pinmux_upf_fragment.upf (dumb serializer consuming ElaboratedDesign)."""
    design = ensure_elaborated(target)
    ir = design.ir
    path = Path(out_dir) / design.symbols.artifact_paths["upf:fragment"]
    path.parent.mkdir(parents=True, exist_ok=True)

    hdr = make_header(
        ir.spec_sha256,
        style="hash",
        extra_lines=[f"UPF fragment for pinmux boundary (IEEE 1801 UPF {ir.global_cfg.upf_version})"],
    )
    lines = [
        hdr.rstrip(),
        'if {![info exists PINMUX_HIER_PREFIX]} { set PINMUX_HIER_PREFIX "" }',
        'if {$PINMUX_HIER_PREFIX ne "" && ![string match "*/" $PINMUX_HIER_PREFIX]} { append PINMUX_HIER_PREFIX "/" }',
        f'if {{![info exists PINMUX_PADRING_INST]}} {{ set PINMUX_PADRING_INST "{ir.global_cfg.padring_inst}" }}',
    ]
    if ir.global_cfg.upf_version == "2.1":
        bank_sets = ", ".join(f"SS_{b}" for b in sorted(ir.io_banks.keys()))
        lines.append(f"# Top-level UPF supply_set contract required: SS_AON, {bank_sets}")
    lines.append("")
    lines.append(f"# 1. Port supply attributes (IEEE 1801 UPF {ir.global_cfg.upf_version})")

    phy_port_lines: list[str] = []
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        bank = ir.io_banks.get(p.io_bank)
        if not bank:
            continue
        if ir.global_cfg.upf_version == "1.0":
            stmt = (
                f"set_related_supply_net -object_list {{{p.pad_name}}} "
                f"-power {bank.io_supply_net} -ground {bank.io_ground_net}"
            )
        else:
            ss_name = f"SS_{p.io_bank}"
            stmt = f"set_port_attributes -ports {{{p.pad_name}}} -driver_supply {ss_name} -receiver_supply {ss_name}"
        if p.pad_kind == "ANA_DIRECT":
            phy_port_lines.append(stmt)
        else:
            lines.append(stmt)
    if phy_port_lines:
        lines.append("# PHY-owned chip-top ports (set PINMUX_SKIP_PHY_PORTS 1 for standalone pinmux subsystem UPF)")
        lines.append("if {![info exists PINMUX_SKIP_PHY_PORTS] || !$PINMUX_SKIP_PHY_PORTS} {")
        for stmt in phy_port_lines:
            lines.append(f"  {stmt}")
        lines.append("}")

    lines.append("")
    lines.append("# 2. IO cell and physical helper supply net connections")
    for p in ir.pads:
        if p.pad_kind == "ANA_DIRECT":
            continue
        bank = ir.io_banks.get(p.io_bank)
        if not bank:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary or not rp.effective_module:
            continue
        inst = f"${{PINMUX_HIER_PREFIX}}${{PINMUX_PADRING_INST}}/{rp.padring_inst_rel}"
        if p.is_phys_pad:
            if not ir.global_cfg.pg_in_rtl:
                continue
            pc = ir.tech.phys_cells.get(p.cell_type)
            if not pc or not pc.supply_pins:
                continue
            for sp_pin in pc.supply_pins:
                net = bank.supply_net(pc.supply_roles[sp_pin])
                lines.append(f'connect_supply_net {net} -ports [list "{inst}/{sp_pin}"]')
            continue

        cd = ir.tech.io_cells.get(p.cell_type)
        if not cd:
            continue
        for role, pin in sorted(cd.supply_pins.items()):
            lines.append(f'connect_supply_net {bank.supply_net(role)} -ports [list "{inst}/{pin}"]')

    lines.append("")
    lines.append("# 3. Domain-exit ISO clamp policies for sleep hold (full control-plane coverage)")
    lines.append(
        "# PMU power-down sequence: hold_ctrl -> settle -> pmu_save -> settle -> iso_signal -> power off. Reverse after restore."
    )
    sig_domains = {p.power_domain for p in ir.pads if p.is_signal_pad and p.power_domain}
    if not ir.global_cfg.split_by_domain and len(sig_domains) >= 2:
        lines.append(
            "# WARNING: split_by_domain=false merges multiple domains into u_dft_pad_bypass; verify domain-exit isolation boundaries"
        )
    aon_vdd, aon_vss = design.aon_supply_nets
    aon_set = {d.upper() for d in ir.global_cfg.aon_domains}
    for p in ir.pads:
        if not p.is_signal_pad or p.power_domain.upper() in aon_set:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary:
            continue
        if not p.hold_ctrl:
            lines.append(f"# WARNING: unisolated non-AON pad {p.pad_name} (domain={p.power_domain}) has no Hold_Ctrl")
            continue
        cd = ir.tech.io_cells.get(p.cell_type)
        oe_active = cd.port_active("oe") if cd else "high"
        oe_port = cd.port_name("oe") if cd else "OE"
        lines.append(
            f"# {p.pad_name} (domain={p.power_domain}, save={rp.save_port}, sleep={p.sleep_mode}, hw_hold={rp.has_hw_hold}, "
            f"soft_ret={rp.needs_soft_ret}, cell_oe={oe_port}[active:{oe_active}] -> upstream only, inactive phys_clamp={rp.phys_clamp_oe})"
        )
        for suffix, elems, cval in (("c0", rp.upf_clamp0_pins, 0), ("c1", rp.upf_clamp1_pins, 1)):
            if not elems:
                continue
            iso_name = f"iso_{rp.reg_lower}_{suffix}"
            elems_tcl = " ".join(f'"{e}"' for e in elems)
            if ir.global_cfg.upf_version == "1.0":
                lines.append(
                    f"set_isolation {iso_name} -domain {rp.upf_domain} "
                    f"-isolation_power_net {aon_vdd} -isolation_ground_net {aon_vss} "
                    f"-elements [list {elems_tcl}] -clamp_value {cval}"
                )
                lines.append(
                    f"set_isolation_control {iso_name} -domain {rp.upf_domain} "
                    f"-isolation_signal {rp.iso_signal} -isolation_sense high -location parent"
                )
            else:
                lines.append(
                    f"set_isolation {iso_name} -domain {rp.upf_domain} "
                    f"-elements [list {elems_tcl}] -clamp_value {cval} "
                    f"-isolation_signal {rp.iso_signal} -isolation_sense high -location parent -isolation_supply_set SS_AON"
                )

    ana_mixed = [p for p in ir.pads if p.pad_kind == "ANA_MIXED" and not p.is_dual_pad_secondary]
    if ana_mixed:
        lines.append("")
        lines.append("# 4. Cross-domain ANA_MIXED ana_en LS/clamp checklist")
        for p in ana_mixed:
            lines.append(
                f"# ANA_MIXED {p.pad_name} (ana_sig={p.analog_sig}, ana_en_domain={p.power_domain}, rst_ana_en={p.rst_ana_en}): "
                f"retain final ana_en in AON before isolation"
            )

    write_text_file(path, "\n".join(lines) + "\n")
    return path
