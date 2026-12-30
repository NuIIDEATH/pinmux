"""UPF low-power fragment emitter (IEEE 1801 compliant with hierarchy prefix & domain-exit ISO)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import make_header, write_text_file

UPF_SUBST_VARS: Mapping[str, str] = MappingProxyType(
    {
        "hier_prefix": "PINMUX_HIER_PREFIX",
        "padring_inst": "PINMUX_PADRING_INST",
        "skip_phy_ports": "PINMUX_SKIP_PHY_PORTS",
    }
)

UPF_STRIP_MARKERS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "preamble": ("# @pinmux_upf_preamble_begin", "# @pinmux_upf_preamble_end"),
        "phy_ports": ("# @pinmux_upf_phy_ports_begin", "# @pinmux_upf_phy_ports_end"),
    }
)


def _strip_hier_prefix_token(elem: str) -> tuple[str, bool]:
    """Normalize element path by stripping literal ${PINMUX_HIER_PREFIX} if present."""
    for tok in ("${PINMUX_HIER_PREFIX}", "$PINMUX_HIER_PREFIX/"):
        if elem.startswith(tok):
            return elem[len(tok) :].lstrip("/"), True
    return elem, ("/" in elem)


def collect_upf_contract(
    target: ElaboratedDesign | PinmuxIR,
    *,
    _ir: PinmuxIR | None = None,
) -> dict[str, Any]:
    """Single source of truth for both pinmux_upf_fragment.upf and manifest v1.4 upf_contract."""
    design = ensure_elaborated(target)
    ir = _ir if _ir is not None else design.ir
    aon_vdd, aon_vss = design.aon_supply_nets
    aon_set = {d.upper() for d in ir.global_cfg.aon_domains}
    has_aon_stage = "rtl:ret_aon" in design.symbols.artifact_paths

    # 1. io_banks skeleton (role_nets populated while collecting pg_connections)
    bank_roles: dict[str, dict[str, str]] = {b: {} for b in sorted(ir.io_banks.keys())}

    # 2. port_supplies
    port_supplies: list[dict[str, Any]] = []
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        bank = ir.io_banks.get(p.io_bank)
        if not bank:
            continue
        owner_ips = (
            sorted(
                {
                    ir.signal_attrs[f_sig].owner_ip
                    for _, f_sig in p.active_func_entries
                    if f_sig in ir.signal_attrs and ir.signal_attrs[f_sig].owner_ip
                }
            )
            if p.is_signal_pad
            else []
        )
        port_supplies.append(
            {
                "pad_name": p.pad_name,
                "io_bank": p.io_bank,
                "supply_set": f"SS_{p.io_bank}",
                "power_net": bank.io_supply_net,
                "ground_net": bank.io_ground_net,
                "pad_kind": p.pad_kind,
                "is_phy_owned": p.pad_kind == "ANA_DIRECT",
                "analog_sig": p.analog_sig or None,
                "power_domain": p.power_domain or None,
                "owner_ips": owner_ips,
            }
        )

    # 3. pg_connections
    pg_connections: list[dict[str, Any]] = []
    for p in ir.pads:
        if p.pad_kind == "ANA_DIRECT":
            continue
        bank = ir.io_banks.get(p.io_bank)
        if not bank:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary or not rp.effective_module:
            continue
        pins_out: list[dict[str, str]] = []
        if p.is_phys_pad:
            if not ir.global_cfg.pg_in_rtl:
                continue
            pc = ir.tech.phys_cells.get(p.cell_type)
            if not pc or not pc.supply_pins:
                continue
            for sp_pin in pc.supply_pins:
                role = pc.supply_roles[sp_pin]
                net = bank.supply_net(role)
                bank_roles[p.io_bank][role] = net
                pins_out.append({"pin": sp_pin, "role": role, "net": net})
        else:
            cd = ir.tech.io_cells.get(p.cell_type)
            if not cd or not cd.supply_pins:
                continue
            for role, pin in sorted(cd.supply_pins.items()):
                net = bank.supply_net(role)
                bank_roles[p.io_bank][role] = net
                pins_out.append({"pin": pin, "role": role, "net": net})
        if pins_out:
            pg_connections.append(
                {
                    "pad_name": p.pad_name,
                    "cell_type": p.cell_type,
                    "io_bank": p.io_bank,
                    "is_phys_pad": bool(p.is_phys_pad),
                    "inst_rel": rp.padring_inst_rel,
                    "pins": pins_out,
                }
            )

    io_banks_out: dict[str, Any] = {}
    for bname in sorted(ir.io_banks.keys()):
        bank = ir.io_banks[bname]
        io_banks_out[bname] = {
            "supply_set": f"SS_{bname}",
            "io_supply_net": bank.io_supply_net,
            "io_ground_net": bank.io_ground_net,
            "role_nets": dict(sorted(bank_roles[bname].items())),
        }

    # 4. sleep_isolations
    sig_domains = {p.power_domain for p in ir.pads if p.is_signal_pad and p.power_domain}
    merged_warn = (not ir.global_cfg.split_by_domain) and len(sig_domains) >= 2
    unisolated_pads: list[dict[str, str]] = []
    iso_policies: list[dict[str, Any]] = []

    for p in ir.pads:
        if not p.is_signal_pad or p.power_domain.upper() in aon_set:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary:
            continue
        if not p.hold_ctrl:
            unisolated_pads.append(
                {
                    "pad_name": p.pad_name,
                    "power_domain": p.power_domain,
                    "upf_domain": rp.upf_domain,
                }
            )
            continue
        cd = ir.tech.io_cells.get(p.cell_type)
        oe_active = cd.port_active("oe") if cd else "high"
        oe_port = cd.port_name("oe") if cd else "OE"
        meta = {
            "save_port": rp.save_port,
            "sleep_mode": p.sleep_mode,
            "has_hw_hold": rp.has_hw_hold,
            "needs_soft_ret": rp.needs_soft_ret,
            "oe_port": oe_port,
            "oe_active": oe_active,
            "phys_clamp_oe": rp.phys_clamp_oe,
        }
        for suffix, elems, cval in (("c0", rp.upf_clamp0_pins, 0), ("c1", rp.upf_clamp1_pins, 1)):
            if not elems:
                continue
            norm_elems: list[str] = []
            need_pfx = False
            for e in elems:
                ne, flag = _strip_hier_prefix_token(e)
                norm_elems.append(ne)
                need_pfx = need_pfx or flag
            iso_policies.append(
                {
                    "iso_name": f"iso_{rp.reg_lower}_{suffix}",
                    "pad_name": p.pad_name,
                    "domain": rp.upf_domain,
                    "power_domain_raw": p.power_domain,
                    "clamp_value": cval,
                    "iso_signal": rp.iso_signal,
                    "iso_sense": "high",
                    "location": "parent",
                    "iso_supply_set": "SS_AON",
                    "elements": norm_elems,
                    "elements_need_hier_prefix": need_pfx,
                    "meta": dict(meta),
                }
            )

    # 5. ana_mixed_checks
    ana_mixed_checks: list[dict[str, Any]] = []
    for p in ir.pads:
        if p.pad_kind == "ANA_MIXED":
            rp = design.pad_by_name[p.pad_name]
            if rp.is_dual_pad_secondary:
                continue
            ana_mixed_checks.append(
                {
                    "pad_name": p.pad_name,
                    "analog_sig": p.analog_sig,
                    "ana_en_domain": p.power_domain,
                    "upf_domain": rp.upf_domain,
                    "rst_ana_en": p.rst_ana_en,
                }
            )

    return {
        "upf_version": ir.global_cfg.upf_version,
        "padring_inst": ir.global_cfg.padring_inst,
        "pg_in_rtl": bool(ir.global_cfg.pg_in_rtl),
        "split_by_domain": bool(ir.global_cfg.split_by_domain),
        "aon": {
            "supply_set": "SS_AON",
            "power_net": aon_vdd,
            "ground_net": aon_vss,
            "domains": sorted(ir.global_cfg.aon_domains),
            "ret_aon_module": "pinmux_ret_aon" if has_aon_stage else None,
        },
        "io_banks": io_banks_out,
        "port_supplies": port_supplies,
        "pg_connections": pg_connections,
        "sleep_isolations": {
            "merged_domain_bypass_warning": merged_warn,
            "unisolated_pads": unisolated_pads,
            "policies": iso_policies,
        },
        "ana_mixed_checks": ana_mixed_checks,
    }


def emit_upf(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> Path:
    """Emit out/upf/pinmux_upf_fragment.upf (dumb serializer consuming collect_upf_contract)."""
    design = ensure_elaborated(target)
    ir = design.ir
    contract = collect_upf_contract(design, _ir=ir)
    path = Path(out_dir) / design.symbols.artifact_paths["upf:fragment"]
    path.parent.mkdir(parents=True, exist_ok=True)

    upf_ver = contract["upf_version"]
    pre_begin, pre_end = UPF_STRIP_MARKERS["preamble"]
    phy_begin, phy_end = UPF_STRIP_MARKERS["phy_ports"]

    hdr = make_header(
        ir.spec_sha256,
        style="hash",
        extra_lines=[f"UPF fragment for pinmux boundary (IEEE 1801 UPF {upf_ver})"],
    )
    lines = [
        hdr.rstrip(),
        pre_begin,
        'if {![info exists PINMUX_HIER_PREFIX]} { set PINMUX_HIER_PREFIX "" }',
        'if {$PINMUX_HIER_PREFIX ne "" && ![string match "*/" $PINMUX_HIER_PREFIX]} { append PINMUX_HIER_PREFIX "/" }',
        f'if {{![info exists PINMUX_PADRING_INST]}} {{ set PINMUX_PADRING_INST "{contract["padring_inst"]}" }}',
        pre_end,
    ]
    if upf_ver == "2.1":
        bank_sets = ", ".join(b["supply_set"] for b in contract["io_banks"].values())
        lines.append(f"# Top-level UPF supply_set contract required: {contract['aon']['supply_set']}, {bank_sets}")
    lines.append("")
    lines.append(f"# 1. Port supply attributes (IEEE 1801 UPF {upf_ver})")

    phy_port_lines: list[str] = []
    for ps in contract["port_supplies"]:
        if upf_ver == "1.0":
            stmt = (
                f"set_related_supply_net -object_list {{{ps['pad_name']}}} "
                f"-power {ps['power_net']} -ground {ps['ground_net']}"
            )
        else:
            stmt = (
                f"set_port_attributes -ports {{{ps['pad_name']}}} "
                f"-driver_supply {ps['supply_set']} -receiver_supply {ps['supply_set']}"
            )
        if ps["is_phy_owned"]:
            phy_port_lines.append(stmt)
        else:
            lines.append(stmt)
    if phy_port_lines:
        lines.append(phy_begin)
        lines.append("# PHY-owned chip-top ports (set PINMUX_SKIP_PHY_PORTS 1 for standalone pinmux subsystem UPF)")
        lines.append("if {![info exists PINMUX_SKIP_PHY_PORTS] || !$PINMUX_SKIP_PHY_PORTS} {")
        for stmt in phy_port_lines:
            lines.append(f"  {stmt}")
        lines.append("}")
        lines.append(phy_end)

    lines.append("")
    lines.append("# 2. IO cell and physical helper supply net connections")
    for pg in contract["pg_connections"]:
        inst = f"${{PINMUX_HIER_PREFIX}}${{PINMUX_PADRING_INST}}/{pg['inst_rel']}"
        for pinfo in pg["pins"]:
            lines.append(f'connect_supply_net {pinfo["net"]} -ports [list "{inst}/{pinfo["pin"]}"]')

    lines.append("")
    lines.append("# 3. Domain-exit ISO clamp policies for sleep hold (full control-plane coverage)")
    lines.append(
        "# PMU power-down sequence: hold_ctrl -> settle -> pmu_save -> settle -> iso_signal -> power off. Reverse after restore."
    )
    sleep_iso = contract["sleep_isolations"]
    if sleep_iso["merged_domain_bypass_warning"]:
        lines.append(
            "# WARNING: split_by_domain=false merges multiple domains into u_dft_pad_bypass; verify domain-exit isolation boundaries"
        )
    for u in sleep_iso["unisolated_pads"]:
        lines.append(f"# WARNING: unisolated non-AON pad {u['pad_name']} (domain={u['power_domain']}) has no Hold_Ctrl")

    aon_vdd = contract["aon"]["power_net"]
    aon_vss = contract["aon"]["ground_net"]
    last_pad: str | None = None
    for pol in sleep_iso["policies"]:
        if pol["pad_name"] != last_pad:
            last_pad = pol["pad_name"]
            m = pol["meta"]
            lines.append(
                f"# {pol['pad_name']} (domain={pol['power_domain_raw']}, save={m['save_port']}, sleep={m['sleep_mode']}, "
                f"hw_hold={m['has_hw_hold']}, soft_ret={m['needs_soft_ret']}, "
                f"cell_oe={m['oe_port']}[active:{m['oe_active']}] -> upstream only, inactive phys_clamp={m['phys_clamp_oe']})"
            )
        pfx = "${PINMUX_HIER_PREFIX}" if pol["elements_need_hier_prefix"] else ""
        elems_tcl = " ".join(f'"{pfx}{e}"' for e in pol["elements"])
        if upf_ver == "1.0":
            lines.append(
                f"set_isolation {pol['iso_name']} -domain {pol['domain']} "
                f"-isolation_power_net {aon_vdd} -isolation_ground_net {aon_vss} "
                f"-elements [list {elems_tcl}] -clamp_value {pol['clamp_value']}"
            )
            lines.append(
                f"set_isolation_control {pol['iso_name']} -domain {pol['domain']} "
                f"-isolation_signal {pol['iso_signal']} -isolation_sense {pol['iso_sense']} -location {pol['location']}"
            )
        else:
            lines.append(
                f"set_isolation {pol['iso_name']} -domain {pol['domain']} "
                f"-elements [list {elems_tcl}] -clamp_value {pol['clamp_value']} "
                f"-isolation_signal {pol['iso_signal']} -isolation_sense {pol['iso_sense']} "
                f"-location {pol['location']} -isolation_supply_set {pol['iso_supply_set']}"
            )

    ana_mixed = contract["ana_mixed_checks"]
    if ana_mixed:
        lines.append("")
        lines.append("# 4. Cross-domain ANA_MIXED ana_en LS/clamp checklist")
        for am in ana_mixed:
            lines.append(
                f"# ANA_MIXED {am['pad_name']} (ana_sig={am['analog_sig']}, "
                f"ana_en_domain={am['ana_en_domain']}, rst_ana_en={am['rst_ana_en']}): "
                f"retain final ana_en in AON before isolation"
            )

    write_text_file(path, "\n".join(lines) + "\n")
    return path
