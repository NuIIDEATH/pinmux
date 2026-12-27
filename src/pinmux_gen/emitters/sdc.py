"""Portable SDC emitter parameterized by ${PINMUX_HIER_PREFIX} and ${PINMUX_PADRING_INST}."""

from __future__ import annotations

from pathlib import Path

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import ceil_log2, make_header, to_sv_ident, write_text_file


def emit_sdc(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> dict[str, object]:
    """Serialize pre-solved SDC cases and static exceptions under out/sdc/."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    artifacts: dict[str, object] = {}
    dft_map: dict[str, str] = {}
    scen_map: dict[str, str] = {}

    for case in design.sdc_cases:
        lines = [_sdc_preamble(ir, case.title).rstrip()]
        lines.extend(case.warnings)
        for pin_pat, val in case.assignments:
            lines.append(f"set_case_analysis {val} [get_pins -quiet ${{_pmx_hp}}{pin_pat}]")
        lines.append("unset -nocomplain _pmx_hp _pmx_padring")
        write_text_file(out_root / case.filename, "\n".join(lines) + "\n")
        if case.key == "func_base":
            artifacts["func_base"] = case.filename
        elif case.key.startswith("dft:"):
            dft_map[case.key.split(":", 1)[1]] = case.filename
        elif case.key.startswith("scenario:"):
            scen_map[case.key.split(":", 1)[1]] = case.filename

    exc_rel = design.symbols.artifact_paths["sdc:exceptions"]
    write_text_file(out_root / exc_rel, _emit_exceptions(design, ir))
    artifacts["exceptions"] = exc_rel
    artifacts["dft_modes"] = dft_map
    artifacts["scenarios"] = scen_map
    return artifacts


def _sdc_preamble(ir: PinmuxIR, title: str) -> str:
    hdr = make_header(ir.spec_sha256, style="hash", extra_lines=[title])
    return f"""{hdr.rstrip()}
set _pmx_hp ""
if {{[info exists PINMUX_HIER_PREFIX] && $PINMUX_HIER_PREFIX ne ""}} {{
  set _pmx_hp "[string trimright $PINMUX_HIER_PREFIX /]/"
}}
set _pmx_padring [expr {{[info exists PINMUX_PADRING_INST] && $PINMUX_PADRING_INST ne "" ? $PINMUX_PADRING_INST : "{ir.global_cfg.padring_inst}"}}]
"""


def _emit_exceptions(design: ElaboratedDesign, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    lines = [
        _sdc_preamble(ir, "Static config false paths & optional IO loopback break").rstrip(),
        "# Static configuration CSR boundary ports (-through avoids invalid non-startpoint -from)",
        "# NEVER false-path dynamic IP_O/IP_I/IP_OE data paths",
    ]
    pat = ir.reg_layout.external_csr_tool.core_cfg_port_pattern
    for p in ir.pads:
        if not p.has_csr:
            continue
        rp = design.pad_by_name[p.pad_name]
        for fl, width in rp.warl_fields:
            port = pat.format(reg_lower=p.reg_lower, field_lower=fl)
            suf = "" if width == 1 else "\\[*\\]"
            lines.append(f"set_false_path -through [get_pins -quiet ${{_pmx_hp}}*/{port}{suf}]")

    for im in sorted(ir.in_muxes.values(), key=lambda x: x.signal_name):
        if im.multi_src_mode == "REG_SEL":
            fld = ir.reg_layout.in_mux_reg.field_name.lower()
            port = pat.format(reg_lower=im.reg_name.lower(), field_lower=fld)
            w = ceil_log2(len(im.sources))
            suf = "" if w == 1 else "\\[*\\]"
            lines.append(f"set_false_path -through [get_pins -quiet ${{_pmx_hp}}*/{port}{suf}]")

    lines.append("")
    lines.append("# Strap bypass static paths")
    for p in ir.pads:
        if p.strap_sig:
            lines.append(f"set_false_path -through [get_pins -quiet ${{_pmx_hp}}*/strap_{to_sv_ident(p.strap_sig)}]")

    lines.append("")
    lines.append("# Time hold_ctrl and pmu_save_* as latch enables. Define PMU setup/hold windows at top level.")
    lines.append("")
    lines.append("# Optional loopback break on bidirectional IO cells (uncomment if needed)")
    for p in ir.pads:
        rp = design.pad_by_name[p.pad_name]
        if not p.is_signal_pad or rp.is_dual_pad_secondary:
            continue
        cd = ir.tech.io_cells.get(p.cell_type)
        if cd and cd.port_name("i") and cd.port_name("c"):
            lines.append(
                f"# set_false_path -through [get_pins -quiet ${{_pmx_hp}}${{_pmx_padring}}/{rp.padring_inst_rel}/{cd.port_name('i')}] "
                f"-through [get_pins -quiet ${{_pmx_hp}}${{_pmx_padring}}/{rp.padring_inst_rel}/{cd.port_name('c')}]"
            )
    lines.append("unset -nocomplain _pmx_hp _pmx_padring")
    return "\n".join(lines) + "\n"
