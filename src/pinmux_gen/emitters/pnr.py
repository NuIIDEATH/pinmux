"""PnR emitter: Innovus chip.io / bump tcl, ICC2 io place tcl, preserve constraints."""

from __future__ import annotations

import math
from pathlib import Path

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import Pad, PinmuxIR
from ..utils import make_header, write_text_file

_SIDE_INNOVUS = {"N": "top", "S": "bottom", "E": "right", "W": "left"}
_SIDE_ICC2 = {"N": "top", "S": "bottom", "E": "right", "W": "left"}
_CORNER_INNOVUS = {"NE": "topright", "NW": "topleft", "SE": "bottomright", "SW": "bottomleft"}
_CORNER_ICC2 = {"NE": "top_right", "NW": "top_left", "SE": "bottom_right", "SW": "bottom_left"}


def _format_coord(val: float) -> str:
    s = f"{val:.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def emit_pnr(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> list[Path]:
    """Emit Innovus, ICC2, and phased preserve scripts under out/pnr/."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    written: list[Path] = []

    inv_path = out_root / design.symbols.artifact_paths["pnr:innovus"]
    if ir.global_cfg.pkg_style == "flip_chip":
        write_text_file(inv_path, _emit_innovus_bump(ir))
    else:
        write_text_file(inv_path, _emit_innovus_io(design, ir))
    written.append(inv_path)
    if ir.tech.target == "asic":
        check_path = out_root / design.symbols.artifact_paths["pnr:innovus_check"]
        write_text_file(check_path, _emit_innovus_check(design, ir))
        written.append(check_path)

    icc_path = out_root / design.symbols.artifact_paths["pnr:icc2"]
    write_text_file(icc_path, _emit_icc2_io(design, ir))
    written.append(icc_path)

    snps_path = out_root / design.symbols.artifact_paths["pnr:preserve_snps"]
    write_text_file(snps_path, _emit_preserve(design, tool="snps", ir=ir))
    written.append(snps_path)

    cdns_path = out_root / design.symbols.artifact_paths["pnr:preserve_cdns"]
    write_text_file(cdns_path, _emit_preserve(design, tool="cdns", ir=ir))
    written.append(cdns_path)

    return written


def _emit_innovus_io(design: ElaboratedDesign, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    hdr = make_header(
        ir.spec_sha256,
        style="hash",
        extra_lines=[f"Innovus IO file (pkg_style={ir.global_cfg.pkg_style})"],
    )
    lines = [hdr.rstrip()]
    if ir.tech.target == "asic":
        lines.append("# REQUIRED: finish top-level IO integration and source innovus_check.tcl after placement")
    if not ir.global_cfg.pg_in_rtl:
        poc_notes = [
            f"{bnet.net_name} (u_{ir.get_pad(bnet.driver_cell).reg_lower}/{bnet.driver_pin} -> {ir.global_cfg.padring_inst}/{bnet.net_name})"
            for bank in sorted(ir.bank_poc_nets_all.keys())
            for bnet in ir.bank_poc_nets_all[bank]
            if bnet.sink_count > 0
            and ir.get_pad(bnet.driver_cell) is not None
            and design.pad_by_name[bnet.driver_cell].effective_module
            and bnet.driver_pin
        ]
        if poc_notes:
            lines.append(f"# NOTE (pg_in_rtl=false): connect bank POC nets in Innovus Tcl: {'; '.join(poc_notes)}")
    lines.extend(["(globals", "  version = 3", "  io_order = default", ")", "(iopad"])
    stagger = ir.global_cfg.pkg_style == "wire_bond_staggered"
    pr_prefix = f"{ir.global_cfg.padring_inst}/" if ir.global_cfg.padring_inst else ""

    for corner in ("NW", "NE", "SE", "SW"):
        c_pads = [
            p
            for p in ir.pads
            if p.side == corner and p.pad_kind == "CORNER" and design.pad_by_name[p.pad_name].effective_module
        ]
        if c_pads:
            lines.append(f"  ({_CORNER_INNOVUS[corner]}")
            for p in c_pads:
                rp = design.pad_by_name[p.pad_name]
                mod = rp.effective_module
                if not mod:
                    continue
                cell_attr = f' cell="{mod}"' if not ir.global_cfg.pg_in_rtl else ""
                inst_nm = f"{pr_prefix}{rp.padring_inst_rel}" if ir.global_cfg.pg_in_rtl else f"u_{p.reg_lower}"
                orient = ir.tech.side_orient.get(corner, ir.tech.side_orient.get(corner[0], "R0"))
                lines.append(f'    (inst name="{inst_nm}"{cell_attr} orientation={orient})')
            lines.append("  )")

    for side in ("N", "S", "E", "W"):
        s_pads = [
            p
            for p in ir.pads
            if p.side == side
            and p.pad_kind != "ANA_DIRECT"
            and not design.pad_by_name[p.pad_name].is_dual_pad_secondary
            and design.pad_by_name[p.pad_name].effective_module
        ]
        if not s_pads:
            continue
        orient = ir.tech.side_orient.get(side, "R0")
        lines.append(f"  ({_SIDE_INNOVUS[side]}")
        if stagger:
            for row in ("OUTER", "INNER"):
                row_pads = [p for p in s_pads if p.ring_row == row]
                if not row_pads:
                    continue
                lines.append(f"    # row={row} (configure offset per package staggered pitch)")
                for p in row_pads:
                    rp = design.pad_by_name[p.pad_name]
                    mod = rp.effective_module
                    cell_attr = f' cell="{mod}"' if (p.is_phys_pad and not ir.global_cfg.pg_in_rtl and mod) else ""
                    inst_nm = (
                        f"u_{p.reg_lower}"
                        if (p.is_phys_pad and not ir.global_cfg.pg_in_rtl)
                        else f"{pr_prefix}{rp.padring_inst_rel}"
                    )
                    lines.append(f'    (inst name="{inst_nm}"{cell_attr} orientation={orient})')
        else:
            for p in s_pads:
                rp = design.pad_by_name[p.pad_name]
                mod = rp.effective_module
                if not mod:
                    continue
                cell_attr = f' cell="{mod}"' if (p.is_phys_pad and not ir.global_cfg.pg_in_rtl) else ""
                inst_nm = (
                    f"u_{p.reg_lower}"
                    if (p.is_phys_pad and not ir.global_cfg.pg_in_rtl)
                    else f"{pr_prefix}{rp.padring_inst_rel}"
                )
                lines.append(f'    (inst name="{inst_nm}"{cell_attr} orientation={orient})')
        lines.append("  )")
    lines.append(")")
    return "\n".join(lines) + "\n"


def _resolve_pg_supply_net(ir: PinmuxIR, p: Pad) -> str:
    """Resolve PG pad's actual Bank supply net (matches upf.py mapping)."""
    bank = ir.io_banks.get(p.io_bank)
    if not bank:
        return p.pad_name
    pc = ir.tech.phys_cells.get(p.cell_type)
    if not pc or len(set(pc.supply_roles.values())) != 1:
        raise ValueError(f"Ambiguous PG supply for {p.pad_name}")
    return bank.supply_net(next(iter(pc.supply_roles.values())))


def _emit_innovus_bump(ir: PinmuxIR) -> str:
    hdr = make_header(ir.spec_sha256, style="hash", extra_lines=["Innovus flip-chip bump placement"])
    lines = [hdr.rstrip()]
    if ir.tech.target == "asic":
        lines.append("# Bumps only. Complete cell creation and wiring, then source innovus_check.tcl")
    phy_bump_lines: list[str] = []
    for p in ir.pads:
        if not p.bump_coord or p.pad_kind in ("CORNER", "BREAKER", "POC") or p.ball_no.upper() == "NC":
            continue
        parts = [c.strip() for c in p.bump_coord.split(",")]
        if len(parts) != 2:
            continue
        x, y = parts[0], parts[1]
        net_name = _resolve_pg_supply_net(ir, p) if p.pad_kind == "PG" else p.pad_name
        cmd_create = f"create_bump -cell {ir.tech.bump_cell} -name bump_{p.reg_lower} -location {{{x} {y}}}"
        cmd_assign = f"assign_signal_to_bump -bumps bump_{p.reg_lower} -net {net_name}"
        if p.pad_kind == "ANA_DIRECT":
            phy_bump_lines.extend([cmd_create, cmd_assign])
        else:
            lines.extend([cmd_create, cmd_assign])
    if phy_bump_lines:
        lines.append("# PHY-owned chip-top bumps (set PINMUX_SKIP_PHY_PORTS 1 for standalone pinmux subsystem)")
        lines.append("if {![info exists PINMUX_SKIP_PHY_PORTS] || !$PINMUX_SKIP_PHY_PORTS} {")
        for stmt in phy_bump_lines:
            lines.append(f"  {stmt}")
        lines.append("}")
    return "\n".join(lines) + "\n"


def _emit_icc2_io(design: ElaboratedDesign, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    hdr = make_header(
        ir.spec_sha256,
        style="hash",
        extra_lines=[f"ICC2 IO placement (pkg_style={ir.global_cfg.pkg_style})"],
    )
    lines = [
        hdr.rstrip(),
        'if {![info exists PINMUX_HIER_PREFIX]} { set PINMUX_HIER_PREFIX "" }',
        'if {$PINMUX_HIER_PREFIX ne "" && ![string match "*/" $PINMUX_HIER_PREFIX]} { append PINMUX_HIER_PREFIX "/" }',
        f'if {{![info exists PINMUX_PADRING_INST]}} {{ set PINMUX_PADRING_INST "{ir.global_cfg.padring_inst}" }}',
        "",
    ]
    pr_prefix = "${PINMUX_HIER_PREFIX}${PINMUX_PADRING_INST}/"

    def _icc2_cell_path(p: Pad) -> str:
        if p.is_phys_pad and not ir.global_cfg.pg_in_rtl:
            return f"${{PINMUX_HIER_PREFIX}}u_{p.reg_lower}"
        return f"{pr_prefix}{design.pad_by_name[p.pad_name].padring_inst_rel}"

    # Create PG/Corner/Breaker/POC cells when pg_in_rtl == false + connect ALL POC nets
    if not ir.global_cfg.pg_in_rtl:
        lines.append("# Physical helper cells (pg_in_rtl = false)")
        for p in ir.pads:
            if not p.is_phys_pad:
                continue
            mod = design.pad_by_name[p.pad_name].effective_module
            if mod:
                lines.append(f'create_cell -lib_cells {mod} "${{PINMUX_HIER_PREFIX}}u_{p.reg_lower}"')
        for bank in sorted(ir.bank_poc_nets_all.keys()):
            for bnet in ir.bank_poc_nets_all[bank]:
                drv_pad = ir.get_pad(bnet.driver_cell)
                if (
                    bnet.sink_count > 0
                    and drv_pad
                    and design.pad_by_name[drv_pad.pad_name].effective_module
                    and bnet.driver_pin
                ):
                    lines.append(f'create_net "${{PINMUX_HIER_PREFIX}}{bnet.net_name}"')
                    lines.append(
                        f'connect_net [get_nets "${{PINMUX_HIER_PREFIX}}{bnet.net_name}"] [list '
                        f'[get_pins "${{PINMUX_HIER_PREFIX}}u_{drv_pad.reg_lower}/{bnet.driver_pin}"] '
                        f'[get_pins "${{PINMUX_HIER_PREFIX}}${{PINMUX_PADRING_INST}}/{bnet.net_name}"]]'
                    )
        lines.append("")

    if ir.global_cfg.pkg_style == "flip_chip":
        dx, dy = ir.tech.bump_origin_offset
        has_offset = dx != 0.0 or dy != 0.0
        lines.append("# Flip-chip bump creation (includes ANA_DIRECT; excludes CORNER/BREAKER/POC)")
        if has_offset:
            lines.append(
                f"# Applying tech bump_origin_offset=({_format_coord(dx)}, {_format_coord(dy)}) to center Bump_Coord"
            )
        phy_icc2_bumps: list[str] = []
        for p in ir.pads:
            if not p.bump_coord or p.pad_kind in ("CORNER", "BREAKER", "POC") or p.ball_no.upper() == "NC":
                continue
            parts = [c.strip() for c in p.bump_coord.split(",")]
            if len(parts) == 2:
                if has_offset:
                    try:
                        cx, cy = float(parts[0]), float(parts[1])
                    except ValueError:
                        continue
                    if not (math.isfinite(cx) and math.isfinite(cy)):
                        continue
                    ox = _format_coord(cx + dx)
                    oy = _format_coord(cy + dy)
                else:
                    ox, oy = parts[0], parts[1]
                net_name = _resolve_pg_supply_net(ir, p) if p.pad_kind == "PG" else p.pad_name
                c1 = f"create_bump -cell {ir.tech.bump_cell} -name bump_{p.reg_lower} -origin {{{ox} {oy}}}"
                c2 = f"connect_net [get_nets -quiet {net_name}] [get_pins -quiet bump_{p.reg_lower}/*]"
                if p.pad_kind == "ANA_DIRECT":
                    phy_icc2_bumps.extend([c1, c2])
                else:
                    lines.extend([c1, c2])
        if phy_icc2_bumps:
            lines.append("# PHY-owned chip-top bumps (set PINMUX_SKIP_PHY_PORTS 1 for standalone pinmux subsystem)")
            lines.append("if {![info exists PINMUX_SKIP_PHY_PORTS] || !$PINMUX_SKIP_PHY_PORTS} {")
            for stmt in phy_icc2_bumps:
                lines.append(f"  {stmt}")
            lines.append("}")
    elif ir.global_cfg.pkg_style == "wire_bond_staggered":
        lines.append("# Staggered dual-ring IO placement")
        lines.append("create_io_ring -name chip_io_ring_outer")
        lines.append("create_io_ring -name chip_io_ring_inner")
        for row, ring_name in (("OUTER", "chip_io_ring_outer"), ("INNER", "chip_io_ring_inner")):
            for side in ("N", "S", "E", "W"):
                cells = [
                    _icc2_cell_path(p)
                    for p in ir.pads
                    if p.side == side
                    and p.ring_row == row
                    and p.pad_kind != "ANA_DIRECT"
                    and not design.pad_by_name[p.pad_name].is_dual_pad_secondary
                    and design.pad_by_name[p.pad_name].effective_module
                ]
                if cells:
                    cell_list = " ".join(f'"{c}"' for c in cells)
                    lines.append(f"add_to_io_guide {ring_name}.{_SIDE_ICC2[side]} [get_cells [list {cell_list}]]")
        _append_icc2_corners(design, ir, lines, _icc2_cell_path, ring_name="chip_io_ring_outer")
        lines.append("place_io")
        _append_icc2_fillers(ir, lines)
    else:
        lines.append("# Single-ring IO placement")
        lines.append("create_io_ring -name chip_io_ring")
        for side in ("N", "S", "E", "W"):
            cells = [
                _icc2_cell_path(p)
                for p in ir.pads
                if p.side == side
                and p.pad_kind != "ANA_DIRECT"
                and not design.pad_by_name[p.pad_name].is_dual_pad_secondary
                and design.pad_by_name[p.pad_name].effective_module
            ]
            if cells:
                cell_list = " ".join(f'"{c}"' for c in cells)
                lines.append(f"add_to_io_guide chip_io_ring.{_SIDE_ICC2[side]} [get_cells [list {cell_list}]]")
        _append_icc2_corners(design, ir, lines, _icc2_cell_path, ring_name="chip_io_ring")
        lines.append("place_io")
        _append_icc2_fillers(ir, lines)
    return "\n".join(lines) + "\n"


def _append_icc2_corners(
    design: ElaboratedDesign, ir: PinmuxIR, lines: list[str], cell_path_fn: object, *, ring_name: str = "chip_io_ring"
) -> None:
    corners = [p for p in ir.pads if p.pad_kind == "CORNER" and design.pad_by_name[p.pad_name].effective_module]
    if corners:
        lines.append("# Corner placement onto IO ring corner guides")
        for c in corners:
            side_kw = _CORNER_ICC2.get(c.side, "top_left")
            inst = cell_path_fn(c)  # type: ignore[operator]
            lines.append(f'add_to_io_guide {ring_name}.{side_kw} [get_cells [list "{inst}"]]')


def _append_icc2_fillers(ir: PinmuxIR, lines: list[str]) -> None:
    if ir.tech.fillers:
        lines.append(
            f"create_io_filler_cells -io_guides [get_io_guides *] -reference_cells {{{' '.join(ir.tech.fillers)}}}"
        )


def _emit_preserve(design: ElaboratedDesign, tool: str, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    label = "Synopsys (DC / ICC2)" if tool == "snps" else "Cadence (Genus / Innovus Common UI)"
    hdr = make_header(ir.spec_sha256, style="hash", extra_lines=[f"Preserve constraints for {label}"])
    lines = [
        hdr.rstrip(),
        'if {![info exists PINMUX_STAGE]} { set PINMUX_STAGE "synth" }',
        'if {![info exists PINMUX_HIER_PREFIX]} { set PINMUX_HIER_PREFIX "" }',
        'if {$PINMUX_HIER_PREFIX ne "" && ![string match "*/" $PINMUX_HIER_PREFIX]} { append PINMUX_HIER_PREFIX "/" }',
        f'if {{![info exists PINMUX_PADRING_INST]}} {{ set PINMUX_PADRING_INST "{ir.global_cfg.padring_inst}" }}',
    ]
    if tool == "cdns":
        lines.extend(
            [
                "proc _pm_set_db {objs attr val} {",
                "  if {[llength $objs] > 0} {",
                "    set_db $objs $attr $val",
                "  }",
                "}",
            ]
        )
    lines.extend(
        [
            "",
            "# 1. Protect physical IO cell instances (and phys cells when pg_in_rtl=true)",
        ]
    )
    for p in ir.pads:
        if p.pad_kind == "ANA_DIRECT":
            continue
        if p.is_phys_pad and not ir.global_cfg.pg_in_rtl:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary:
            continue
        if rp.effective_module:
            inst_rel = rp.padring_inst_rel
            full_path = f"${{PINMUX_HIER_PREFIX}}${{PINMUX_PADRING_INST}}/{inst_rel}"
            if tool == "snps":
                lines.append(f"set_dont_touch [get_cells -quiet {full_path}]")
            else:
                lines.append(f'_pm_set_db [get_db insts "{full_path}"] .dont_touch true')

    lines.append("")
    lines.append("# 2. Protect top-level PAD nets and analog nets")
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        if tool == "snps":
            lines.append(f"set_dont_touch [get_nets -quiet {p.pad_name}]")
            if p.analog_sig:
                lines.append(f"set_dont_touch [get_nets -quiet {p.analog_sig}]")
        else:
            lines.append(f'_pm_set_db [get_db nets "{p.pad_name}"] .dont_touch true')
            if p.analog_sig:
                lines.append(f'_pm_set_db [get_db nets "{p.analog_sig}"] .dont_touch true')

    lines.append("")
    lines.append(
        "# 3. Protect ALL CKMUX tree cells (root + intermediate stages; dont_touch in synth, size_only/size_ok in PnR)"
    )
    ck_entries: list[tuple[str, str]] = []
    seen_ck: set[tuple[str, str]] = set()
    for cp in ir.clock_pins:
        for pm in cp.pads:
            owner_mod = pm.get("owner_module") or ""
            inst_list = pm.get("ckmux_insts") or ([pm["ckmux_inst"]] if pm.get("ckmux_inst") else [])
            for inst in inst_list:
                key = (owner_mod, inst)
                if key not in seen_ck:
                    seen_ck.add(key)
                    ck_entries.append(key)
    ck_cfg = ir.tech.ckmux2
    do_dt_synth = True if ck_cfg is None else ck_cfg.dont_touch_synth
    do_so_pnr = True if ck_cfg is None else ck_cfg.size_only_pnr
    for owner_mod, inst in sorted(ck_entries):
        ck_path = f"${{PINMUX_HIER_PREFIX}}u_{owner_mod}/{inst}" if owner_mod else f"${{PINMUX_HIER_PREFIX}}*/{inst}"
        if do_dt_synth and do_so_pnr:
            lines.append('if {$PINMUX_STAGE eq "synth"} {')
            if tool == "snps":
                lines.append(f"  set_dont_touch [get_cells -quiet {ck_path}]")
            else:
                lines.append(f'  _pm_set_db [get_db insts "{ck_path}"] .dont_touch true')
            lines.append("} else {")
            if tool == "snps":
                lines.append(f"  set_size_only [get_cells -quiet {ck_path}] true")
            else:
                lines.append(f'  _pm_set_db [get_db insts "{ck_path}"] .dont_touch size_ok')
            lines.append("}")
        elif do_dt_synth:
            lines.append('if {$PINMUX_STAGE eq "synth"} {')
            if tool == "snps":
                lines.append(f"  set_dont_touch [get_cells -quiet {ck_path}]")
            else:
                lines.append(f'  _pm_set_db [get_db insts "{ck_path}"] .dont_touch true')
            lines.append("}")
        elif do_so_pnr:
            lines.append('if {$PINMUX_STAGE ne "synth"} {')
            if tool == "snps":
                lines.append(f"  set_size_only [get_cells -quiet {ck_path}] true")
            else:
                lines.append(f'  _pm_set_db [get_db insts "{ck_path}"] .dont_touch size_ok')
            lines.append("}")

    lines.append("")
    lines.append("# 4. Keep pinmux hierarchical & power-domain boundaries un-ungrouped (synth stage only)")
    lines.append('if {$PINMUX_STAGE eq "synth"} {')
    ungroup_mods: list[str] = []
    for dom in ir.domains:
        ungroup_mods.append(dom.core_module)
        ungroup_mods.append(dom.dft_bypass_module)
    if "rtl:ret_aon" in design.symbols.artifact_paths:
        ungroup_mods.append("pinmux_ret_aon")
    if ir.global_cfg.split_by_side:
        for side in design.active_padring_sides:
            ungroup_mods.append(f"padring_{ir.tech.target}_{side.lower()}")
    ungroup_mods.append(f"padring_{ir.tech.target}")
    for mod in ungroup_mods:
        if tool == "snps":
            lines.append(f"  set_ungroup [get_designs -quiet {mod}] false")
        else:
            lines.append(f'  _pm_set_db [get_db modules "{mod}"] .ungroup_ok false')
    lines.append("}")

    if ir.global_cfg.dft_bypass_gen == "port_hook":
        lines.append("")
        lines.append("# 5. Preserve dft_pad_bypass port_hook shell during synthesis")
        lines.append('if {$PINMUX_STAGE eq "synth"} {')
        for dom in ir.domains:
            if tool == "snps":
                lines.append(f"  set_dont_touch [get_cells -quiet ${{PINMUX_HIER_PREFIX}}u_{dom.dft_bypass_module}]")
            else:
                lines.append(
                    f'  _pm_set_db [get_db insts "${{PINMUX_HIER_PREFIX}}u_{dom.dft_bypass_module}"] .dont_touch true'
                )
        lines.append("}")

    if tool == "cdns":
        lines.append("")
        lines.append('rename _pm_set_db ""')

    return "\n".join(lines) + "\n"


def _emit_innovus_check(design: ElaboratedDesign, ir: PinmuxIR | None = None) -> str:
    """Require site-specific database checks after top-level IO integration."""
    ir = ir if ir is not None else design.ir
    lines = [
        make_header(ir.spec_sha256, style="hash", extra_lines=["Mandatory post-placement Innovus checks"]).rstrip(),
        "# Complete physical helper creation, supply/POC routing and row placement first.",
        "# Runs built-in Cadence Common UI (get_db) checks by default (row verifies placed status; pre-define pinmux_verify to override).",
        "# Starter hints for physical helpers (when pg_in_rtl=false):",
        "#   create_inst -cell <CELL> -inst <INST> -location {x y} -orient <R0|R90|R180|R270>",
        "#   connect_global_net <SUPPLY_NET> -type pg_pin -pin_base_name <PIN> -inst_base_name <INST>",
        'if {![info exists PINMUX_HIER_PREFIX]} { set PINMUX_HIER_PREFIX "" }',
        'if {$PINMUX_HIER_PREFIX ne "" && ![string match "*/" $PINMUX_HIER_PREFIX]} { append PINMUX_HIER_PREFIX "/" }',
        f'if {{![info exists PINMUX_PADRING_INST]}} {{ set PINMUX_PADRING_INST "{ir.global_cfg.padring_inst}" }}',
        "if {![llength [info commands pinmux_verify]]} {",
        "  if {![llength [info commands get_db]]} {",
        '    error "Missing Innovus Common UI get_db (run in Innovus Stylus or define custom pinmux_verify)"',
        "  }",
        "  proc pinmux_verify {kind args} {",
        "    switch -- $kind {",
        "      cell {",
        "        lassign $args inst cell_name",
        "        set objs [get_db insts $inst]",
        "        if {![llength $objs]} { return 0 }",
        "        return [expr {[get_db [lindex $objs 0] .base_cell.name] eq $cell_name}]",
        "      }",
        "      net {",
        "        lassign $args pin_path net_name",
        "        set objs [get_db pins $pin_path]",
        "        if {![llength $objs]} { set objs [get_db pg_pins $pin_path] }",
        "        if {![llength $objs]} { return 0 }",
        "        return [expr {[get_db [lindex $objs 0] .net.name] eq $net_name}]",
        "      }",
        "      row {",
        "        lassign $args inst side ring_row ring_order",
        "        set objs [get_db insts $inst]",
        "        if {![llength $objs]} { return 0 }",
        '        return [expr {[get_db [lindex $objs 0] .place_status] ne "unplaced"}]',
        "      }",
        "      bump {",
        "        lassign $args bump_name net_name x y",
        "        set objs [get_db bumps $bump_name]",
        "        if {![llength $objs]} { return 0 }",
        "        set obj [lindex $objs 0]",
        "        if {[get_db $obj .net.name] ne $net_name} { return 0 }",
        "        set loc {}",
        "        catch {",
        "          set cand [get_db $obj .center]",
        "          if {[llength $cand] == 1 && [llength [lindex $cand 0]] == 2} { set cand [lindex $cand 0] }",
        "          if {[llength $cand] == 2 && [string is double -strict [lindex $cand 0]] && [string is double -strict [lindex $cand 1]]} {",
        "            set loc $cand",
        "          }",
        "        }",
        "        if {[llength $loc] != 2} {",
        "          catch {",
        "            set bb [get_db $obj .bbox]",
        "            if {[llength $bb] == 1} { set bb [lindex $bb 0] }",
        "            if {[llength $bb] == 2 && [llength [lindex $bb 0]] == 2 && [llength [lindex $bb 1]] == 2} {",
        "              lassign [lindex $bb 0] x0 y0",
        "              lassign [lindex $bb 1] x1 y1",
        "              set bb [list $x0 $y0 $x1 $y1]",
        "            }",
        "            if {[llength $bb] == 4} {",
        "              lassign $bb x0 y0 x1 y1",
        "              if {[string is double -strict $x0] && [string is double -strict $y0] && [string is double -strict $x1] && [string is double -strict $y1]} {",
        "                set loc [list [expr {($x0 + $x1) / 2.0}] [expr {($y0 + $y1) / 2.0}]]",
        "              }",
        "            }",
        "          }",
        "        }",
        "        if {[llength $loc] != 2} {",
        "          catch {",
        "            set cand [get_db $obj .location]",
        "            if {[llength $cand] == 1 && [llength [lindex $cand 0]] == 2} { set cand [lindex $cand 0] }",
        "            if {[llength $cand] == 2 && [string is double -strict [lindex $cand 0]] && [string is double -strict [lindex $cand 1]]} {",
        "              set loc $cand",
        "            }",
        "          }",
        "        }",
        "        if {[llength $loc] != 2} { return 0 }",
        "        lassign $loc bx by",
        "        if {[expr {abs($bx - $x) >= 1e-3 || abs($by - $y) >= 1e-3}]} { return 0 }",
        "        return 1",
        "      }",
        "      default { return 0 }",
        "    }",
        "  }",
        "}",
        "proc _pinmux_require {kind args} {",
        '  if {[pinmux_verify $kind {*}$args] ne "1"} {error "Pinmux check failed: $kind $args"}',
        "}",
    ]

    def _quote(arg: str) -> str:
        if "$" in arg:
            if any(c in arg for c in '"[]\\\n\r'):
                raise ValueError(f"Invalid Tcl variable argument: {arg!r}")
            return f'"{arg}"'
        if any(c in arg for c in "{}\\\n\r"):
            raise ValueError(f"Invalid Tcl check argument: {arg!r}")
        return "{" + arg + "}"

    def check(kind: str, *args: str) -> None:
        lines.append(f"_pinmux_require {kind} " + " ".join(_quote(arg) for arg in args))

    for p in ir.pads:
        rp = design.pad_by_name[p.pad_name]
        mod = rp.effective_module
        if not mod or p.pad_kind == "ANA_DIRECT" or rp.is_dual_pad_secondary:
            continue
        rel_inst = rp.padring_inst_rel
        if p.is_phys_pad and not ir.global_cfg.pg_in_rtl:
            inst = f"${{PINMUX_HIER_PREFIX}}u_{p.reg_lower}"
        elif ir.global_cfg.padring_inst:
            inst = f"${{PINMUX_HIER_PREFIX}}${{PINMUX_PADRING_INST}}/{rel_inst}"
        else:
            inst = f"${{PINMUX_HIER_PREFIX}}{rel_inst}"
        check("cell", inst, mod)
        if ir.global_cfg.pkg_style == "wire_bond_staggered" and p.side in _SIDE_INNOVUS:
            check("row", inst, p.side, p.ring_row, str(p.ring_order))
        bank = ir.io_banks.get(p.io_bank)
        if p.is_phys_pad:
            pc = ir.tech.phys_cells[p.cell_type]
            if bank:
                for pin, role in sorted(pc.supply_roles.items()):
                    check("net", f"{inst}/{pin}", bank.supply_net(role))
            pins = pc.bank_net_drivers
        else:
            cd = ir.tech.io_cells[p.cell_type]
            if bank:
                for role, pin in sorted(cd.supply_pins.items()):
                    check("net", f"{inst}/{pin}", bank.supply_net(role))
            pins = cd.bank_net_sinks
        for pin, suffix in sorted(pins.items()):
            for net in ir.bank_poc_nets_all.get(p.io_bank, []):
                if net.net_suffix == suffix and net.sink_count:
                    check("net", f"{inst}/{pin}", net.net_name)

    if ir.global_cfg.pkg_style == "flip_chip":
        phy_bump_checks: list[tuple[str, str, str, str]] = []
        for p in ir.pads:
            if p.pad_kind in ("CORNER", "BREAKER", "POC") or p.ball_no.upper() == "NC" or not p.bump_coord:
                continue
            coords = [c.strip() for c in p.bump_coord.split(",")]
            if len(coords) != 2:
                continue
            x, y = coords
            net_name = _resolve_pg_supply_net(ir, p) if p.pad_kind == "PG" else p.pad_name
            if p.pad_kind == "ANA_DIRECT":
                phy_bump_checks.append((f"bump_{p.reg_lower}", net_name, x, y))
            else:
                check("bump", f"bump_{p.reg_lower}", net_name, x, y)
        if phy_bump_checks:
            lines.append("if {![info exists PINMUX_SKIP_PHY_PORTS] || !$PINMUX_SKIP_PHY_PORTS} {")
            for bname, net_name, x, y in phy_bump_checks:
                lines.append("  _pinmux_require bump " + " ".join(_quote(a) for a in (bname, net_name, x, y)))
            lines.append("}")

    lines.append("rename _pinmux_require {}")
    return "\n".join(lines) + "\n"
