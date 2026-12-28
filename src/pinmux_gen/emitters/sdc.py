"""Portable SDC emitter parameterized by ${PINMUX_HIER_PREFIX} and ${PINMUX_PADRING_INST}."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import ceil_log2, make_header, to_sv_ident, write_text_file

SDC_DIALECTS: tuple[str, ...] = ("synopsys", "cadence", "vivado")
SDC_SUBST_VARS: Mapping[str, str] = MappingProxyType(
    {
        "hier_prefix": "_pmx_hp",
        "padring_inst": "_pmx_padring",
    }
)
SDC_STRIP_MARKERS: Mapping[str, str] = MappingProxyType(
    {
        "preamble_begin": "# @pinmux_preamble_begin",
        "preamble_end": "# @pinmux_preamble_end",
        "epilogue_begin": "# @pinmux_epilogue_begin",
        "epilogue_end": "# @pinmux_epilogue_end",
    }
)


_PREAMBLE_PADRING_RE = re.compile(r'^set\s+_pmx_padring\s+"([^"]+)"$')
_TCL_UNSAFE_RE = re.compile(r'["$\[\]{};\\\s]')


def expand_sdc_static(
    sdc_text: str,
    *,
    hier_prefix: str = "",
    padring_inst: str | None = None,
) -> str:
    """Strip runtime preamble/epilogue blocks and substitute ${_pmx_hp}/${_pmx_padring}."""
    pre_b = SDC_STRIP_MARKERS["preamble_begin"]
    pre_e = SDC_STRIP_MARKERS["preamble_end"]
    epi_b = SDC_STRIP_MARKERS["epilogue_begin"]
    epi_e = SDC_STRIP_MARKERS["epilogue_end"]

    out_lines: list[str] = []
    in_block: str | None = None
    seen_blocks: set[str] = set()
    preamble_padring: str | None = None

    for line in sdc_text.splitlines():
        stripped = line.strip()
        if stripped == pre_b:
            if in_block is not None:
                raise ValueError(f"Nested marker '{pre_b}' inside '{in_block}' block")
            if "preamble" in seen_blocks:
                raise ValueError(f"Duplicate preamble strip block '{pre_b}'")
            in_block = "preamble"
            continue
        if stripped == pre_e:
            if in_block != "preamble":
                raise ValueError(f"Unexpected '{pre_e}' without matching '{pre_b}'")
            in_block = None
            seen_blocks.add("preamble")
            continue
        if stripped == epi_b:
            if in_block is not None:
                raise ValueError(f"Nested marker '{epi_b}' inside '{in_block}' block")
            if "epilogue" in seen_blocks:
                raise ValueError(f"Duplicate epilogue strip block '{epi_b}'")
            if "preamble" not in seen_blocks:
                raise ValueError(f"Unexpected '{epi_b}' before preamble block")
            in_block = "epilogue"
            continue
        if stripped == epi_e:
            if in_block != "epilogue":
                raise ValueError(f"Unexpected '{epi_e}' without matching '{epi_b}'")
            in_block = None
            seen_blocks.add("epilogue")
            continue
        if in_block == "preamble":
            m_pr = _PREAMBLE_PADRING_RE.match(stripped)
            if m_pr:
                preamble_padring = m_pr.group(1)
            continue
        if in_block is None:
            out_lines.append(line)

    if in_block is not None:
        raise ValueError(f"Unclosed '{in_block}' strip block in SDC text")
    missing = {"preamble", "epilogue"} - seen_blocks
    if missing:
        raise ValueError(f"Missing required SDC strip block(s): {', '.join(sorted(missing))}")

    hp_clean = hier_prefix.strip().rstrip("/")
    if hp_clean and _TCL_UNSAFE_RE.search(hp_clean):
        raise ValueError(f"Unsafe Tcl character in hier_prefix: {hier_prefix!r}")
    hp_val = f"{hp_clean}/" if hp_clean else ""

    raw_padring = preamble_padring if padring_inst is None else padring_inst
    padring_val = (raw_padring or "").strip().strip("/") or "u_padring"
    if _TCL_UNSAFE_RE.search(padring_val):
        raise ValueError(f"Unsafe Tcl character in padring_inst: {raw_padring!r}")

    expanded = "\n".join(out_lines) + "\n"
    expanded = expanded.replace(f"${{{SDC_SUBST_VARS['hier_prefix']}}}", hp_val)
    expanded = expanded.replace(f"${{{SDC_SUBST_VARS['padring_inst']}}}", padring_val)

    if "${_pmx_" in expanded or "$_pmx_" in expanded:
        raise ValueError("Residual _pmx_ placeholder remained after static SDC expansion")
    for line in expanded.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if not (s.startswith("set_case_analysis ") or s.startswith("set_false_path ")):
            raise ValueError(f"Non-static Tcl statement in expanded SDC body: {s}")
    return expanded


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
            lines.append(f'set_case_analysis {val} [get_pins -quiet "${{_pmx_hp}}{pin_pat}"]')
        lines.append(_sdc_epilogue())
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
    hdr = make_header(
        ir.spec_sha256,
        style="hash",
        extra_lines=[title, "Compatible with Synopsys / Cadence / Vivado"],
    )
    return f"""{hdr.rstrip()}
{SDC_STRIP_MARKERS["preamble_begin"]}
# Standalone runtime mode: pre-set PINMUX_HIER_PREFIX / PINMUX_PADRING_INST
# (In Vivado standalone mode with Tcl variables, load via `read_xdc -unmanaged`)
set _pmx_hp ""
if {{[info exists PINMUX_HIER_PREFIX]}} {{
  set _pmx_tmp [string trimright [string trim $PINMUX_HIER_PREFIX] /]
  if {{$_pmx_tmp ne ""}} {{
    set _pmx_hp "${{_pmx_tmp}}/"
  }}
  unset -nocomplain _pmx_tmp
}}
set _pmx_padring "{ir.global_cfg.padring_inst}"
if {{[info exists PINMUX_PADRING_INST]}} {{
  set _pmx_tmp [string trim [string trim $PINMUX_PADRING_INST] /]
  if {{$_pmx_tmp ne ""}} {{
    set _pmx_padring $_pmx_tmp
  }}
  unset -nocomplain _pmx_tmp
}}
{SDC_STRIP_MARKERS["preamble_end"]}
"""


def _sdc_epilogue() -> str:
    return (
        f"{SDC_STRIP_MARKERS['epilogue_begin']}\n"
        "unset -nocomplain _pmx_hp _pmx_padring\n"
        f"{SDC_STRIP_MARKERS['epilogue_end']}"
    )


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
            lines.append(f'set_false_path -through [get_pins -quiet "${{_pmx_hp}}*/{port}{suf}"]')

    for im in sorted(ir.in_muxes.values(), key=lambda x: x.signal_name):
        if im.multi_src_mode == "REG_SEL":
            fld = ir.reg_layout.in_mux_reg.field_name.lower()
            port = pat.format(reg_lower=im.reg_name.lower(), field_lower=fld)
            w = ceil_log2(len(im.sources))
            suf = "" if w == 1 else "\\[*\\]"
            lines.append(f'set_false_path -through [get_pins -quiet "${{_pmx_hp}}*/{port}{suf}"]')

    lines.append("")
    lines.append("# Strap bypass static paths")
    for p in ir.pads:
        if p.strap_sig:
            lines.append(f'set_false_path -through [get_pins -quiet "${{_pmx_hp}}*/strap_{to_sv_ident(p.strap_sig)}"]')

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
                f'# set_false_path -through [get_pins -quiet "${{_pmx_hp}}${{_pmx_padring}}/{rp.padring_inst_rel}/{cd.port_name("i")}"] '
                f'-through [get_pins -quiet "${{_pmx_hp}}${{_pmx_padring}}/{rp.padring_inst_rel}/{cd.port_name("c")}"]'
            )
    lines.append(_sdc_epilogue())
    return "\n".join(lines) + "\n"
