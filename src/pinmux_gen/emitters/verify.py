"""Verification emitter: formal connectivity CSVs and smoke testbench."""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import extract_expr_identifiers, make_header, to_sv_ident, write_text_file
from .manifest import _ip_ports_for_signal
from .rtl import render_rtl
from .wrappers import _emit_ref_top, _parse_module_ports

_O_PORT_RE = re.compile(r"_o(?:\[\d+\])?$")
_I_PORT_RE = re.compile(r"_i(?:\[\d+\])?$")
_OE_PORT_RE = re.compile(r"_oe(?:\[\d+\])?$")


def _format_ip_port(ir: PinmuxIR, sig_name: str) -> str:
    attr = ir.signal_attrs.get(sig_name)
    if not attr:
        return sig_name
    return ";".join(_ip_ports_for_signal(sig_name, attr.dir, attr.port_style))


def emit_verify(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> dict[str, object]:
    """Emit formal connectivity CSVs, safety assertions, and tb_pinmux_smoke.sv under out/verify/."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)

    func_rel = design.symbols.artifact_paths["verify:formal_func"]
    write_text_file(out_root / func_rel, _emit_formal_func_csv(ir))

    dft_csvs: dict[str, str] = {}
    for m in ir.get_dft_modes_sorted():
        rel = design.symbols.artifact_paths[f"verify:formal_dft:{m.mode_name}"]
        write_text_file(out_root / rel, _emit_formal_dft_csv(ir, m.mode_name))
        dft_csvs[m.mode_name] = rel

    assert_rel = design.symbols.artifact_paths["verify:safety_assertions"]
    write_text_file(out_root / assert_rel, _emit_safety_assertions(design, ir))

    tb_rel = design.symbols.artifact_paths["verify:smoke_tb"]
    write_text_file(out_root / tb_rel, _emit_smoke_tb(design, ir))

    jg_conn_rel = design.symbols.artifact_paths["verify:jg_conn"]
    write_text_file(out_root / jg_conn_rel, _emit_jg_conn(design, ir))

    jg_conn_map_rel = design.symbols.artifact_paths["verify:jg_conn_map"]
    write_text_file(out_root / jg_conn_map_rel, _emit_jg_conn_map_csv(design, ir))

    jg_fpv_rel = design.symbols.artifact_paths["verify:jg_fpv"]
    write_text_file(out_root / jg_fpv_rel, _emit_jg_fpv(design, ir))

    jg_superlint_rel = design.symbols.artifact_paths["verify:jg_superlint"]
    write_text_file(out_root / jg_superlint_rel, _emit_jg_superlint(design, ir))

    return {
        "formal_func": func_rel,
        "formal_dft": dft_csvs,
        "safety_assertions": assert_rel,
        "smoke_tb": tb_rel,
        "jg_conn": jg_conn_rel,
        "jg_conn_map": jg_conn_map_rel,
        "jg_fpv": jg_fpv_rel,
        "jg_superlint": jg_superlint_rel,
    }


def _emit_formal_func_csv(ir: PinmuxIR) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "Pad_Name",
            "Pad_Kind",
            "Domain",
            "Func_Idx",
            "Signal_Name",
            "Dir",
            "IP_Port",
            "Idle_Val",
            "Has_Mux",
            "In_Mux_Mode",
            "In_Mux_Reg",
            "In_Mux_Sel_Idx",
            "Is_OD",
            "Native_OD",
            "Is_Clock",
        ]
    )
    for p in ir.pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        cd = ir.tech.io_cells.get(p.cell_type)
        native_od = bool(cd and cd.native_od)
        for f_idx, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            attr = ir.signal_attrs.get(sig_name)
            if not attr:
                continue
            im = ir.in_muxes.get(sig_name)
            sel_idx = ""
            if im and im.multi_src_mode == "REG_SEL":
                src = next((s for s in im.sources if s.pad_name == p.pad_name and s.func_idx == f_idx), None)
                if src is not None:
                    sel_idx = str(src.sel_idx)
            w.writerow(
                [
                    p.pad_name,
                    p.pad_kind,
                    p.power_domain,
                    f_idx,
                    sig_name,
                    attr.dir,
                    _format_ip_port(ir, sig_name),
                    "" if attr.idle_val is None else attr.idle_val,
                    str(p.has_mux).lower(),
                    im.multi_src_mode if im else "",
                    im.reg_name if (im and im.multi_src_mode == "REG_SEL") else "",
                    sel_idx,
                    str(attr.is_od).lower(),
                    str(native_od).lower(),
                    str(attr.is_clock).lower(),
                ]
            )
    return buf.getvalue()


def _emit_formal_dft_csv(ir: PinmuxIR, mode_name: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "Mode_Name",
            "Enable_Expr",
            "Force_Ana_Off",
            "Pad_Name",
            "Pad_Kind",
            "Domain",
            "Dft_Role",
            "Dft_Sig",
            "Attr_Override",
            "Unused_Policy",
        ]
    )
    mode = next((m for m in ir.dft_modes if m.mode_name == mode_name), None)
    policy = mode.unused_pad_policy if mode else ""
    enable_expr = mode.enable_expr if mode else ""
    force_ana_off = "Y" if (mode and mode.force_ana_off) else "N"
    for p in ir.pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        dm = next((d for d in p.dft_mappings if d.mode_name == mode_name), None)
        if dm:
            ov_str = ";".join(f"{k}={v}" for k, v in sorted(dm.attr_override.items()))
            w.writerow(
                [
                    mode_name,
                    enable_expr,
                    force_ana_off,
                    p.pad_name,
                    p.pad_kind,
                    p.power_domain,
                    dm.dft_role,
                    dm.dft_sig,
                    ov_str,
                    "",
                ]
            )
        else:
            mode_entry_dm = next((d for d in p.dft_mappings if d.dft_role == "MODE_ENTRY"), None)
            if mode_entry_dm is not None:
                w.writerow(
                    [
                        mode_name,
                        enable_expr,
                        force_ana_off,
                        p.pad_name,
                        p.pad_kind,
                        p.power_domain,
                        "MODE_ENTRY",
                        mode_entry_dm.dft_sig,
                        "",
                        "",
                    ]
                )
            else:
                w.writerow(
                    [
                        mode_name,
                        enable_expr,
                        force_ana_off,
                        p.pad_name,
                        p.pad_kind,
                        p.power_domain,
                        "UNUSED",
                        "",
                        "",
                        policy,
                    ]
                )
    return buf.getvalue()


def _emit_safety_assertions(design: ElaboratedDesign, ir: PinmuxIR | None = None) -> str:
    """Emit FORMAL/simulation-compatible S1-S4 hardware safety invariant checker."""
    ir = ir if ir is not None else design.ir
    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=[
            "Hardware safety invariants checker (S1-S4; FORMAL & iverilog compatible)",
            "S1-S3 always apply. S4 requires rtl_mux arbitration.",
        ],
    )
    modes = ir.get_dft_modes_sorted()
    en_idents = list(design.symbols.dft_enable_idents)

    sig_pads = [p for p in ir.pads if p.is_signal_pad and not p.is_dual_pad_secondary]
    ports: list[str] = []
    used_ports: set[str] = set()
    for ident in en_idents:
        ports.append(f"  input  logic       {ident},")
    for p in sig_pads:
        pl = p.reg_lower
        rp = design.pad_by_name[p.pad_name]
        ports.append(f"  input  logic       {pl}_core_ie,")
        ports.append(f"  input  logic       {pl}_pad_ie,")
        ports.append(f"  input  logic       {pl}_pad_oe,")
        ports.append(f"  input  logic       {pl}_pad_od_en,")
        ports.append(f"  input  logic       {pl}_pad_virt_od_en,")
        ports.append(f"  input  logic       {pl}_pad_ana_en,")
        ports.append(f"  input  logic [1:0] {pl}_pad_pull,")
        ports.append(f"  input  logic       {pl}_core_in_iso,")
        if rp.has_hw_hold:
            ports.append(f"  input  logic       {pl}_pad_hold_en,")
        if rp.needs_soft_ret:
            ports.append(f"  input  logic       {pl}_soft_hold_en,")

    if ports:
        ports[-1] = ports[-1].rstrip(",")

    # Higher-priority OE0_IE0_* modes that must unconditionally penetrate hold/retention
    # Only assert S4 for an OE0_IE0_* mode when not masked by a higher-priority FUNC_HOLD mode.
    s4_modes_exprs: list[str] = []
    for idx, m in enumerate(modes):
        if m.unused_pad_policy in ("OE0_IE0_PULL_NONE", "OE0_IE0_KEEP_PULL"):
            higher_blockers = [
                f"!({hm.enable_expr})"
                for hm in modes[:idx]
                if hm.unused_pad_policy not in ("OE0_IE0_PULL_NONE", "OE0_IE0_KEEP_PULL")
            ]
            if higher_blockers:
                s4_modes_exprs.append(f"(({m.enable_expr}) && {' && '.join(higher_blockers)})")
            else:
                s4_modes_exprs.append(f"({m.enable_expr})")
    s4_expr = " || ".join(s4_modes_exprs)

    body: list[str] = [
        "`ifdef FORMAL",
        "  `define PM_ASSERT(cond, msg) assert (cond)",
        "`else",
        '  `define PM_ASSERT(cond, msg) if (!(cond)) $fatal(1, "[PINMUX_INV_FAIL] %s", msg)',
        "`endif",
        "",
    ]

    check_task_names: list[str] = []
    for p in sig_pads:
        pl = p.reg_lower
        rp = design.pad_by_name[p.pad_name]
        has_hw_hold = rp.has_hw_hold
        has_soft_ret = rp.needs_soft_ret
        is_mode_entry = any(dm.dft_role == "MODE_ENTRY" for dm in p.dft_mappings)
        check_task_names.append(f"check_{pl}")
        body.append("`ifdef FORMAL")
        body.append(f"  always_comb begin : chk_{pl}")
        body.append("`else")
        body.append(f"  task automatic check_{pl}();")
        body.append("`endif")
        # S1: core wants IE=1, bypass turned physical IE=0 -> core_in_iso must be 1
        body.append(f"    if ({pl}_core_ie && !{pl}_pad_ie) begin")
        body.append(
            f'      `PM_ASSERT({pl}_core_in_iso === 1\'b1, "S1 violation on {p.pad_name}: pad_ie=0 without core_in_iso=1");'
        )
        body.append("    end")
        used_ports.update({f"{pl}_core_ie", f"{pl}_pad_ie", f"{pl}_core_in_iso"})
        # S2: analog anti-shoot-through interlock
        body.append(f"    if ({pl}_pad_ana_en) begin")
        body.append(
            f"      `PM_ASSERT(!{pl}_pad_ie && !{pl}_pad_oe && ({pl}_pad_pull == 2'd0) && "
            f"!{pl}_pad_od_en && !{pl}_pad_virt_od_en && {pl}_core_in_iso, "
            f'"S2 violation on {p.pad_name}: analog interlock breached");'
        )
        body.append("    end")
        used_ports.update(
            {f"{pl}_pad_ana_en", f"{pl}_pad_oe", f"{pl}_pad_pull", f"{pl}_pad_od_en", f"{pl}_pad_virt_od_en"}
        )
        # S3: MODE_ENTRY never self-locks in any DFT mode
        if is_mode_entry:
            body.append(
                f"      `PM_ASSERT({pl}_pad_ie === 1'b1 && {pl}_pad_oe === 1'b0 && {pl}_pad_ana_en === 1'b0, "
                f'"S3 violation on {p.pad_name}: MODE_ENTRY self-locked");'
            )
        # S4: OE0_IE0_* DFT modes penetrate hw/soft hold
        if ir.global_cfg.dft_bypass_gen != "port_hook" and s4_expr and (has_hw_hold or has_soft_ret):
            body.append(f"    if ({s4_expr}) begin")
            used_ports.update(extract_expr_identifiers(s4_expr))
            if has_hw_hold:
                body.append(
                    f'      `PM_ASSERT({pl}_pad_hold_en === 1\'b0, "S4 violation on {p.pad_name}: pad_hold_en active in OE0_IE0 DFT");'
                )
                used_ports.add(f"{pl}_pad_hold_en")
            if has_soft_ret:
                body.append(
                    f'      `PM_ASSERT({pl}_soft_hold_en === 1\'b0, "S4 violation on {p.pad_name}: soft_hold_en active in OE0_IE0 DFT");'
                )
                used_ports.add(f"{pl}_soft_hold_en")
            body.append("    end")
        body.append("`ifdef FORMAL")
        body.append("  end")
        body.append("`else")
        body.append("  endtask")
        body.append("`endif")
        body.append("")

    if check_task_names:
        body.append("`ifndef FORMAL")
        body.append("  task automatic check_all();")
        for tname in check_task_names:
            body.append(f"    {tname}();")
        body.append("  endtask")
        body.append("`endif")
        body.append("")

    # Fold any unreferenced input ports into _unused_ok for zero Verilator UNUSEDSIGNAL
    unused: list[str] = []
    for ident in en_idents:
        if ident not in used_ports:
            unused.append(ident)
    for p in sig_pads:
        pl = p.reg_lower
        rp = design.pad_by_name[p.pad_name]
        if rp.has_hw_hold and f"{pl}_pad_hold_en" not in used_ports:
            unused.append(f"{pl}_pad_hold_en")
        if rp.needs_soft_ret and f"{pl}_soft_hold_en" not in used_ports:
            unused.append(f"{pl}_soft_hold_en")
    if unused:
        body.append("  logic _unused_ok;")
        body.append(f"  assign _unused_ok = &{{1'b0, {', '.join(unused)}}};")
        body.append("")

    body.append("`undef PM_ASSERT")

    port_block = "\n".join(ports)
    return f"""{hdr}
`timescale 1ns/1ps

module pinmux_safety_assertions (
{port_block}
);

{chr(10).join(body)}

endmodule : pinmux_safety_assertions
"""


def _emit_smoke_tb(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    """Emit self-checking smoke testbench around wrappers/pinmux_ref_top.sv."""
    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=["Self-checking smoke testbench for pinmux_ref_top", "Requires: wrappers/pinmux_ref_top.sv"],
    )
    rtl_files = render_rtl(design, ir)
    paths = design.symbols.artifact_paths
    core_mods = [_parse_module_ports(rtl_files[paths[f"rtl:core:{d.name}"]]) for d in ir.domains]
    dft_mods = [_parse_module_ports(rtl_files[paths[f"rtl:dft:{d.name}"]]) for d in ir.domains]
    ret_aon_ports = _parse_module_ports(rtl_files[paths["rtl:ret_aon"]])[1] if "rtl:ret_aon" in paths else None
    pr_mod, pr_ports = _parse_module_ports(rtl_files[paths["rtl:padring"]])
    ref_top_sv = _emit_ref_top(ir, core_mods, dft_mods, ret_aon_ports, pr_mod, pr_ports)
    _, top_ports = _parse_module_ports(ref_top_sv)

    func_base = next((c for c in design.sdc_cases if c.key == "func_base"), None)
    dft_inactive: dict[str, int] = (
        {pin_pat.split("/")[-1]: val for pin_pat, val in func_base.assignments} if func_base is not None else {}
    )

    decls: list[str] = []
    conns: list[str] = []
    output_names: list[str] = []
    has_rst_n = False
    for idx, p in enumerate(top_ports):
        w = f" {p.width}" if p.width else ""
        if p.direction == "input":
            init_val = f"1'b{dft_inactive[p.name]}" if (p.name in dft_inactive and not p.width) else "'0"
            decls.append(f"  logic{w} {p.name} = {init_val};")
            if p.name == "rst_n":
                has_rst_n = True
        elif p.direction == "output":
            decls.append(f"  logic{w} {p.name};")
            output_names.append(p.name)
        else:
            decls.append(f"  wire{w} {p.name};")
        comma = "," if idx < len(top_ports) - 1 else ""
        conns.append(f"    .{p.name}({p.name}){comma}")
    if output_names:
        decls.append("  logic _unused_ok;")
        decls.append(f"  assign _unused_ok = &{{1'b0, {', '.join(output_names)}}};")

    # Pick a representative digital output pad (non-MODE_ENTRY, Func0 output) for live toggle check
    toggle_sig_o = ""
    toggle_pad = ""
    toggle_fs_cfg = ""
    toggle_fs_idx = 0
    pat = ir.reg_layout.external_csr_tool.core_cfg_port_pattern
    top_port_names = {p.name for p in top_ports}
    for pad in ir.pads:
        if not pad.is_signal_pad or pad.is_dual_pad_secondary:
            continue
        if any(dm.dft_role == "MODE_ENTRY" for dm in pad.dft_mappings):
            continue
        if pad.pad_kind == "ANA_MIXED" and pad.rst_ana_en == 1:
            continue
        if pad.rst_oe == "0":
            continue
        for f_idx, sname in pad.active_func_entries:
            attr = ir.signal_attrs.get(sname)
            if attr and attr.dir == "O" and attr.port_style == "expand" and not attr.is_od:
                ip_ports = _ip_ports_for_signal(sname, attr.dir, attr.port_style)
                cand_o = ip_ports[0]
                if cand_o in top_port_names and pad.pad_name in top_port_names:
                    toggle_sig_o = cand_o
                    toggle_pad = pad.pad_name
                    fs_nm = pat.format(reg_lower=pad.reg_lower, field_lower="func_sel")
                    if fs_nm in top_port_names:
                        toggle_fs_cfg = fs_nm
                        toggle_fs_idx = f_idx
                    break
        if toggle_sig_o:
            break

    checks: list[str] = [
        f'    $display("[pinmux_smoke] Chip={ir.global_cfg.chip_name} target={ir.tech.target} pads={len([p for p in ir.pads if not p.is_dual_pad_secondary])}");',
        "    #5;",
    ]
    if has_rst_n:
        checks.append("    rst_n = 1'b1;")
        checks.append("    #5;")
    if toggle_sig_o and toggle_pad:
        if toggle_fs_cfg:
            fs_port_obj = next((tp for tp in top_ports if tp.name == toggle_fs_cfg), None)
            fs_w = 1
            if fs_port_obj and fs_port_obj.width:
                wm = re.match(r"\[(\d+):(\d+)\]", fs_port_obj.width)
                if wm:
                    fs_w = abs(int(wm.group(1)) - int(wm.group(2))) + 1
            checks.append(f"    {toggle_fs_cfg} = {fs_w}'d{toggle_fs_idx};")
        checks.extend(
            [
                f"    {toggle_sig_o} = 1'b0;",
                "    #5;",
                f'    if ({toggle_pad} !== 1\'b0) $fatal(1, "[pinmux_smoke] Expected {toggle_pad}==0, got %b", {toggle_pad});',
                f"    {toggle_sig_o} = 1'b1;",
                "    #5;",
                f'    if ({toggle_pad} !== 1\'b1) $fatal(1, "[pinmux_smoke] Expected {toggle_pad}==1, got %b", {toggle_pad});',
            ]
        )
    checks.extend(
        [
            '    $display("[pinmux_smoke] PINMUX_SMOKE_PASS");',
            "    $finish;",
        ]
    )

    return f"""{hdr}
`timescale 1ns/1ps

module tb_pinmux_smoke;

{chr(10).join(decls)}

  pinmux_ref_top u_dut (
{chr(10).join(conns)}
  );

  initial begin
{chr(10).join(checks)}
  end

endmodule : tb_pinmux_smoke
"""


def _emit_jg_conn_map_csv(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    """Emit JasperGold Connectivity App native CSV (verify/jg_conn_map.csv)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    pat = ir.reg_layout.external_csr_tool.core_cfg_port_pattern
    in_mux_fld = ir.reg_layout.in_mux_reg.field_name.lower()
    padring_inst = ir.global_cfg.padring_inst

    func_base = next((c for c in design.sdc_cases if c.key == "func_base"), None)
    func_base_assigns: list[tuple[str, int]] = (
        [(pin_pat.split("/")[-1], val) for pin_pat, val in func_base.assignments] if func_base is not None else []
    )
    dft_cases_by_mode = {c.key.split(":", 1)[1]: c for c in design.sdc_cases if c.key.startswith("dft:")}

    def _write_conn(name: str, src_blk: str, src_sig: str, dst_blk: str, dst_sig: str, cond: str) -> None:
        w.writerow(["CONNECTION", name, src_blk, src_sig, dst_blk, dst_sig])
        if cond and cond != "1":
            w.writerow(["", "COND_EXPR", cond])

    def _aon_pass_conds(rp_obj: Any, pad_reg_lower: str) -> list[str]:
        if not rp_obj.needs_aon_stage:
            return []
        conds = ["u_pinmux_ret_aon.rst_n == 1"]
        if rp_obj.save_port:
            conds.append(f"u_pinmux_ret_aon.{rp_obj.save_port} == 0")
        if rp_obj.needs_soft_ret:
            conds.append(f"u_pinmux_ret_aon.{pad_reg_lower}_soft_hold_en == 0")
        if rp_obj.emulate_rte:
            conds.append(f"u_pinmux_ret_aon.{pad_reg_lower}_in_hold_en == 0")
        return conds

    # Functional pad connectivity checks
    for p in ir.pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        rp = design.pad_by_name[p.pad_name]
        core_inst = f"u_{rp.core_module}"
        dft_inst = f"u_{rp.dft_bypass_module}"
        warl_map = dict(rp.warl_fields)
        fs_port = pat.format(reg_lower=p.reg_lower, field_lower="func_sel")
        ana_port = pat.format(reg_lower=p.reg_lower, field_lower="ana_en")
        ie_ovr_en_port = pat.format(reg_lower=p.reg_lower, field_lower="ie_ovr_en")
        oe_ovr_en_port = pat.format(reg_lower=p.reg_lower, field_lower="oe_ovr_en")
        is_mode_entry = any(dm.dft_role == "MODE_ENTRY" for dm in p.dft_mappings)
        aon_conds = _aon_pass_conds(rp, p.reg_lower)

        for f_idx, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            attr = ir.signal_attrs.get(sig_name)
            if not attr:
                continue
            base_conds: list[str] = list(aon_conds)
            if p.has_mux and "func_sel" in warl_map:
                base_conds.append(f"{core_inst}.{fs_port} == {f_idx}")
            if p.pad_kind == "ANA_MIXED" and "ana_en" in warl_map:
                base_conds.append(f"{core_inst}.{ana_port} == 0")
            if p.hold_ctrl:
                base_conds.append(f"{dft_inst}.{to_sv_ident(p.hold_ctrl)} == 0")
            for ident, val in func_base_assigns:
                base_conds.append(f"{dft_inst}.{ident} == {val}")

            in_mux_conds: list[str] = []
            in_mux_unreachable = False
            im = ir.in_muxes.get(sig_name)
            if im and im.multi_src_mode == "REG_SEL":
                src = next((s for s in im.sources if s.pad_name == p.pad_name and s.func_idx == f_idx), None)
                if src is not None:
                    im_port = pat.format(reg_lower=im.reg_name.lower(), field_lower=in_mux_fld)
                    in_mux_conds.append(f"{core_inst}.{im_port} == {src.sel_idx}")
            elif im and im.multi_src_mode == "PRI_ORDER":
                src_pos = next(
                    (idx for idx, s in enumerate(im.sources) if s.pad_name == p.pad_name and s.func_idx == f_idx),
                    0,
                )
                for hi in im.sources[:src_pos]:
                    hi_pad = ir.get_pad(hi.pad_name)
                    if hi_pad is None:
                        continue
                    hi_rp = design.pad_by_name[hi.pad_name]
                    hi_warl = dict(hi_rp.warl_fields)
                    hi_core = f"u_{hi_rp.core_module}"
                    if hi_pad.has_mux and "func_sel" in hi_warl:
                        hi_fs = pat.format(reg_lower=hi_pad.reg_lower, field_lower="func_sel")
                        in_mux_conds.append(f"{hi_core}.{hi_fs} != {hi.func_idx}")
                    elif "ie_ovr_en" in hi_warl and "ie_ovr_val" in hi_warl:
                        hi_ie_en = pat.format(reg_lower=hi_pad.reg_lower, field_lower="ie_ovr_en")
                        hi_ie_val = pat.format(reg_lower=hi_pad.reg_lower, field_lower="ie_ovr_val")
                        in_mux_conds.append(f"{hi_core}.{hi_ie_en} == 1 && {hi_core}.{hi_ie_val} == 0")
                    elif hi_pad.rst_ie != "0":
                        in_mux_unreachable = True
                        break

            ip_ports = _ip_ports_for_signal(sig_name, attr.dir, attr.port_style)
            oe_port = next((x for x in ip_ports if _OE_PORT_RE.search(x)), None)
            oe_pol = (attr.oe_pol or ir.global_cfg.default_oe_pol).lower()
            for ip_p in ip_ports:
                if _O_PORT_RE.search(ip_p):
                    if is_mode_entry or ("oe_ovr_en" not in warl_map and p.rst_oe == "0"):
                        continue
                    out_conds = list(base_conds)
                    if "oe_ovr_en" in warl_map:
                        out_conds.append(f"{core_inst}.{oe_ovr_en_port} == 0")
                    if attr.dir == "IO" and oe_port is not None:
                        out_conds.append(f"{core_inst}.{oe_port} == {0 if oe_pol == 'low' else 1}")
                    if attr.is_od:
                        out_conds.append(f"{core_inst}.{ip_p} == 0")
                    cond_expr = " && ".join(out_conds) if out_conds else "1"
                    _write_conn(
                        f"conn_{p.reg_lower}_f{f_idx}_{to_sv_ident(ip_p)}",
                        core_inst,
                        ip_p,
                        padring_inst,
                        p.pad_name,
                        cond_expr,
                    )
                elif _I_PORT_RE.search(ip_p):
                    if in_mux_unreachable or ("ie_ovr_en" not in warl_map and p.rst_ie == "0"):
                        continue
                    in_conds = [*base_conds, *in_mux_conds]
                    if "ie_ovr_en" in warl_map:
                        in_conds.append(f"{core_inst}.{ie_ovr_en_port} == 0")
                    cond_expr = " && ".join(in_conds) if in_conds else "1"
                    _write_conn(
                        f"conn_{p.reg_lower}_f{f_idx}_{to_sv_ident(ip_p)}",
                        padring_inst,
                        p.pad_name,
                        core_inst,
                        ip_p,
                        cond_expr,
                    )

    # DFT bypass connectivity checks (skip in port_hook mode where DFT muxes are inserted at netlist stage)
    if ir.global_cfg.dft_bypass_gen != "port_hook":
        mode_map = {m.mode_name: m for m in ir.dft_modes}
        for dm in ir.dft_pin_maps:
            if dm.dft_role not in ("SCAN_CLK", "SCAN_RST", "SCAN_IN", "SCAN_OUT", "SCAN_BI", "MODE_ENTRY"):
                continue
            p = ir.get_pad(dm.pad_name)
            if not p or p.is_dual_pad_secondary:
                continue
            rp = design.pad_by_name[p.pad_name]
            dft_inst = f"u_{rp.dft_bypass_module}"
            aon_conds = _aon_pass_conds(rp, p.reg_lower)
            dft_case = dft_cases_by_mode.get(dm.mode_name)
            if dft_case is not None and dft_case.assignments:
                dft_conds = [f"{dft_inst}.{pin_pat.split('/')[-1]} == {val}" for pin_pat, val in dft_case.assignments]
            else:
                m_obj = mode_map.get(dm.mode_name)
                dft_conds = [m_obj.enable_expr] if m_obj and m_obj.enable_expr else []
            cond_list = [*aon_conds, *dft_conds]
            cond_expr = " && ".join(cond_list) if cond_list else "1"
            sig_id = to_sv_ident(dm.dft_sig) if dm.dft_sig else p.reg_lower
            if dm.dft_role == "SCAN_BI":
                _write_conn(
                    f"dft_{dm.mode_name.lower()}_{p.reg_lower}_scan_bi_in",
                    padring_inst,
                    p.pad_name,
                    dft_inst,
                    f"{sig_id}_i",
                    cond_expr,
                )
                _write_conn(
                    f"dft_{dm.mode_name.lower()}_{p.reg_lower}_scan_bi_out",
                    dft_inst,
                    f"{sig_id}_o",
                    padring_inst,
                    p.pad_name,
                    f"{cond_expr} && {dft_inst}.{sig_id}_oe == 1",
                )
            elif dm.dft_role == "SCAN_OUT":
                _write_conn(
                    f"dft_{dm.mode_name.lower()}_{p.reg_lower}_{dm.dft_role.lower()}",
                    dft_inst,
                    sig_id,
                    padring_inst,
                    p.pad_name,
                    cond_expr,
                )
            else:
                _write_conn(
                    f"dft_{dm.mode_name.lower()}_{p.reg_lower}_{dm.dft_role.lower()}",
                    padring_inst,
                    p.pad_name,
                    dft_inst,
                    sig_id,
                    cond_expr,
                )
    return buf.getvalue()


def _emit_jg_conn(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    """Emit JasperGold Connectivity App script (verify/jg_conn.tcl) loading jg_conn_map.csv."""
    extra = ["JasperGold Connectivity App script (loads verify/jg_conn_map.csv)"]
    if ir.global_cfg.dft_bypass_gen == "port_hook":
        extra.append(
            "NOTE: dft_bypass_gen=port_hook omits RTL DFT rules; add netlist DFT connectivity rules after scan insertion"
        )
    hdr = make_header(ir.spec_sha256, style="hash", extra_lines=extra)
    lines = [
        hdr.rstrip(),
        'set _pmx_verify_dir [expr {[info exists PINMUX_VERIFY_DIR] && $PINMUX_VERIFY_DIR ne "" ? [string trimright $PINMUX_VERIFY_DIR /] : "verify"}]',
        "",
        "check_conn -init",
        'check_conn -load "${_pmx_verify_dir}/jg_conn_map.csv"',
        "check_conn -prove",
        "report -summary",
        "unset -nocomplain _pmx_verify_dir",
    ]
    return "\n".join(lines) + "\n"


def _emit_jg_fpv(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    """Emit JasperGold FPV App script (verify/jg_fpv.tcl) for S1-S4 safety invariants."""
    hdr = make_header(ir.spec_sha256, style="hash", extra_lines=["JasperGold FPV App script for S1-S4 safety proofs"])
    rtl_files = ["pinmux_pkg.sv"]
    for dom in ir.domains:
        rtl_files.append(f"{dom.core_module}.sv")
        rtl_files.append(f"{dom.dft_bypass_module}.sv")
    has_ret_aon = "rtl:ret_aon" in design.symbols.artifact_paths
    if has_ret_aon:
        rtl_files.append("pinmux_ret_aon.sv")

    file_items = " ".join(f'"${{_pmx_rtl_dir}}/{f}"' for f in rtl_files)
    file_items += ' "${_pmx_verify_dir}/pinmux_safety_assertions.sv"'

    lines = [
        hdr.rstrip(),
        'set _pmx_rtl_dir [expr {[info exists PINMUX_RTL_DIR] && $PINMUX_RTL_DIR ne "" ? [string trimright $PINMUX_RTL_DIR /] : "rtl"}]',
        'set _pmx_verify_dir [expr {[info exists PINMUX_VERIFY_DIR] && $PINMUX_VERIFY_DIR ne "" ? [string trimright $PINMUX_VERIFY_DIR /] : "verify"}]',
        'set _pmx_wrappers_dir [expr {[info exists PINMUX_WRAPPERS_DIR] && $PINMUX_WRAPPERS_DIR ne "" ? [string trimright $PINMUX_WRAPPERS_DIR /] : "wrappers"}]',
        'set _pmx_fpv_top [expr {[info exists PINMUX_FPV_TOP] && $PINMUX_FPV_TOP ne "" ? $PINMUX_FPV_TOP : "pinmux_ref_top"}]',
        "",
        "# Instantiate or bind pinmux_safety_assertions inside ${PINMUX_FPV_TOP} (e.g. via SV bind file).",
        "# When targeting pinmux_ref_top, also supply padring + behavioral IO cell stubs.",
        'if {$_pmx_fpv_top eq "pinmux_ref_top"} {',
        f'  analyze -sv12 +define+FORMAL {file_items} "${{_pmx_wrappers_dir}}/pinmux_ref_top.sv"',
        "} else {",
        f"  analyze -sv12 +define+FORMAL {file_items}",
        "}",
        'elaborate -top "${_pmx_fpv_top}"',
        "clock -none",
        "reset -none",
    ]
    if has_ret_aon:
        lines.append("# Optional reset for pinmux_ret_aon sequential proof:")
        lines.append("# reset -expression {!rst_n}")
    lines.extend(
        [
            "prove -all",
            "report -summary",
            "unset -nocomplain _pmx_rtl_dir _pmx_verify_dir _pmx_wrappers_dir _pmx_fpv_top",
        ]
    )
    return "\n".join(lines) + "\n"


def _emit_jg_superlint(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    """Emit JasperGold Superlint App script (verify/jg_superlint.tcl) with targeted waivers."""
    hdr = make_header(ir.spec_sha256, style="hash", extra_lines=["JasperGold Superlint App script with RTL waivers"])
    rtl_files: list[str] = ["pinmux_pkg.sv"]
    for dom in ir.domains:
        rtl_files.extend([f"{dom.core_module}.sv", f"{dom.dft_bypass_module}.sv"])
    if "rtl:ret_aon" in design.symbols.artifact_paths:
        rtl_files.append("pinmux_ret_aon.sv")
    if ir.global_cfg.split_by_side:
        for side in design.active_padring_sides:
            rtl_files.append(f"padring_{ir.tech.target}_{side.lower()}.sv")
    rtl_files.append(f"padring_{ir.tech.target}.sv")

    file_items = " ".join(f'"${{_pmx_rtl_dir}}/{f}"' for f in rtl_files)
    lines = [
        hdr.rstrip(),
        'set _pmx_rtl_dir [expr {[info exists PINMUX_RTL_DIR] && $PINMUX_RTL_DIR ne "" ? [string trimright $PINMUX_RTL_DIR /] : "rtl"}]',
        'set _pmx_wrappers_dir [expr {[info exists PINMUX_WRAPPERS_DIR] && $PINMUX_WRAPPERS_DIR ne "" ? [string trimright $PINMUX_WRAPPERS_DIR /] : "wrappers"}]',
        'set _pmx_sl_top [expr {[info exists PINMUX_SUPERLINT_TOP] && $PINMUX_SUPERLINT_TOP ne "" ? $PINMUX_SUPERLINT_TOP : "pinmux_ref_top"}]',
        "",
        "check_superlint -init",
        "config_rtlds -rule -enable -domain {LINT}",
        'if {$_pmx_sl_top eq "pinmux_ref_top"} {',
        f'  analyze -sv12 {file_items} "${{_pmx_wrappers_dir}}/pinmux_ref_top.sv"',
        "} else {",
        f"  analyze -sv12 {file_items}",
        "}",
        'elaborate -top "${_pmx_sl_top}"',
        "clock -none",
        "reset -none",
        "check_superlint -extract",
        "# Optional targeted waiver example (valid JasperGold SuperLint syntax):",
        '# check_superlint -waiver -add -tag LAT_NR_BLAS -module pinmux_ret_aon -comment "Intentional clockless AON retention latch"',
        "check_superlint -report -summary",
        "unset -nocomplain _pmx_rtl_dir _pmx_wrappers_dir _pmx_sl_top",
    ]
    return "\n".join(lines) + "\n"
