"""SystemRDL 2.0 exporter with static WARL pruning and csr_gen runner."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from .elaborator import ElaboratedDesign, ResolvedPadControl, ensure_elaborated
from .ir import (
    PULL_ENCODE,
    SLEEP_ENCODE,
    SLEW_ENCODE,
    InMux,
    Pad,
    PinmuxIR,
    RegFieldDef,
    RegLayoutConfig,
)
from .utils import (
    ceil_log2,
    escape_rdl_ident,
    make_header,
    parse_bit_range,
    parse_int_auto,
    to_upper_ident,
    write_text_file,
)


def _resolve_field_reset(field: RegFieldDef, pad: Pad, rp: ResolvedPadControl, width: int) -> int:
    src = field.rst_from
    max_val = (1 << width) - 1
    val = 0

    if src == "Rst_Func":
        val = pad.rst_func_idx
    elif src == "Rst_Pull":
        val = PULL_ENCODE.get(pad.rst_pull.upper(), 0)
    elif src == "Rst_DS":
        lit = rp.ds_encode.get(pad.rst_ds, "0")
        val = parse_int_auto(lit, 0)
    elif src == "Rst_SMT":
        val = pad.rst_smt
    elif src == "Rst_SR":
        val = SLEW_ENCODE.get(pad.rst_sr.upper(), 0)
    elif src == "Rst_IE_OvrEn":
        val = 1 if pad.rst_ie in ("0", "1") else 0
    elif src == "Rst_IE_OvrVal":
        val = 1 if pad.rst_ie == "1" else 0
    elif src == "Rst_OE_OvrEn":
        val = 1 if pad.rst_oe in ("0", "1") else 0
    elif src == "Rst_OE_OvrVal":
        val = 1 if pad.rst_oe == "1" else 0
    elif src == "Rst_Ana_En":
        val = pad.rst_ana_en
    elif src == "Sleep_Mode":
        val = SLEEP_ENCODE.get(pad.sleep_mode, 0)

    return val & max_val


def _unique_enum_name(raw_name: str, used: set[str]) -> str:
    base = escape_rdl_ident(to_upper_ident(raw_name))
    cand = base
    idx = 1
    while cand in used:
        cand = f"{base}_{idx}"
        idx += 1
    used.add(cand)
    return cand


def _emit_group_rdl(design: ElaboratedDesign, csr_group: str, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    grp_lower = csr_group.lower()
    pads = ir.get_group_pads(csr_group)
    in_muxes = ir.get_group_in_muxes(csr_group)
    policy = ir.reg_layout.external_csr_tool.omitted_field_policy
    reg_w = ir.reg_layout.reg_width

    lines: list[str] = [
        make_header(ir.spec_sha256, style="slash", extra_lines=[f"CSR Group: {csr_group}"]).rstrip(),
        "",
        f"addrmap pinmux_csr_{grp_lower} {{",
        f'    name = "pinmux_csr_{grp_lower}";',
        f'    desc = "Pinmux CSR block for group {csr_group}";',
        f"    default regwidth = {reg_w};",
        f"    default accesswidth = {reg_w};",
        "",
        "    signal {",
        "        async;",
        "        activelow;",
        "        cpuif_reset;",
        "        field_reset;",
        "    } arst_n;",
        "",
    ]

    pad_warl_maps = {p.pad_name: dict(design.pad_by_name[p.pad_name].warl_fields) for p in pads}

    # Shared tech-independent enums for PULL, SR, and SLEEP_MODE
    has_pull_field = any(
        f.name.lower() in pad_warl_maps[p.pad_name] and f.rst_from == "Rst_Pull"
        for p in pads
        for f in ir.reg_layout.pad_reg_fields
    )
    has_sr_field = any(
        f.name.lower() in pad_warl_maps[p.pad_name] and f.rst_from == "Rst_SR"
        for p in pads
        for f in ir.reg_layout.pad_reg_fields
    )
    has_sleep_field = any(
        f.name.lower() in pad_warl_maps[p.pad_name] and f.rst_from == "Sleep_Mode"
        for p in pads
        for f in ir.reg_layout.pad_reg_fields
    )
    if has_pull_field:
        lines.append("    enum pull_e {")
        lines.append("        NONE = 0;")
        lines.append("        PU = 1;")
        lines.append("        PD = 2;")
        lines.append("        KEEPER = 3;")
        lines.append("    };")
    if has_sr_field:
        lines.append("    enum slew_e {")
        lines.append("        SLOW = 0;")
        lines.append("        FAST = 1;")
        lines.append("    };")
    if has_sleep_field:
        lines.append("    enum sleep_mode_e {")
        lines.append("        NONE = 0;")
        lines.append("        TIE0 = 1;")
        lines.append("        TIE1 = 2;")
        lines.append("        HIGHZ = 3;")
        lines.append("        KEEP = 4;")
        lines.append("    };")

    # Emit enums for muxed pads
    pad_enum_map: dict[str, str] = {}
    for p in pads:
        if not p.has_mux:
            continue
        enum_name = f"{p.reg_lower}_func_e"
        pad_enum_map[p.pad_name] = enum_name
        used_names: set[str] = set()
        entries = list(p.active_func_entries)
        entry_indices = {idx for idx, _ in entries}
        if p.rst_func_idx not in entry_indices:
            entries.append((p.rst_func_idx, f"RSVD_{p.rst_func_idx}"))
            entries.sort(key=lambda x: x[0])
        lines.append(f"    enum {enum_name} {{")
        for f_idx, f_name in entries:
            member = _unique_enum_name(f_name, used_names)
            lines.append(f'        {member} = {f_idx} {{ desc = "{f_name}"; }};')
        lines.append("    };")

    # Emit enums for IN_MUX registers
    inmux_enum_map: dict[str, str] = {}
    for im in in_muxes:
        enum_name = f"{im.reg_name.lower()}_e"
        inmux_enum_map[im.signal_name] = enum_name
        used_names = set()
        lines.append(f"    enum {enum_name} {{")
        for src in im.sources:
            member = _unique_enum_name(src.pad_name, used_names)
            lines.append(f'        {member} = {src.sel_idx} {{ desc = "{src.pad_name}"; }};')
        lines.append("    };")

    if has_pull_field or has_sr_field or has_sleep_field or pad_enum_map or inmux_enum_map:
        lines.append("")

    # Emit per-pad registers (lowercase instance names matching hwif_out.{reg_lower})
    for p in pads:
        off = p.reg_offset if p.reg_offset is not None else 0
        rp = design.pad_by_name[p.pad_name]
        wmap = pad_warl_maps[p.pad_name]
        lines.append("    reg {")
        lines.append(f'        desc = "Pinmux control for {p.pad_name} ({p.cell_type})";')
        for f in ir.reg_layout.pad_reg_fields:
            msb, lsb = parse_bit_range(f.bits)
            fname = f.name.lower()
            if fname not in wmap:
                if policy == "ro_zero":
                    lines.append(f"        field {{ sw = r; hw = na; reset = 0x0; }} {fname}[{msb}:{lsb}];")
                continue
            eff_w = wmap[fname]
            eff_msb = lsb + eff_w - 1
            rst_val = _resolve_field_reset(f, p, rp, eff_w)
            if f.bind_enum and p.pad_name in pad_enum_map:
                enum_name = pad_enum_map[p.pad_name]
                lines.append(
                    f"        field {{ sw = {f.sw}; hw = {f.hw}; encode = {enum_name}; reset = 0x{rst_val:X}; }} {fname}[{eff_msb}:{lsb}];"
                )
            elif f.rst_from == "Rst_Pull" and has_pull_field:
                lines.append(
                    f"        field {{ sw = {f.sw}; hw = {f.hw}; encode = pull_e; reset = 0x{rst_val:X}; }} {fname}[{eff_msb}:{lsb}];"
                )
            elif f.rst_from == "Rst_SR" and has_sr_field:
                lines.append(
                    f"        field {{ sw = {f.sw}; hw = {f.hw}; encode = slew_e; reset = 0x{rst_val:X}; }} {fname}[{eff_msb}:{lsb}];"
                )
            elif f.rst_from == "Sleep_Mode" and has_sleep_field:
                desc_part = ""
                if not rp.has_hw_hold and not rp.needs_soft_ret:
                    desc_part = ' desc = "Note: KEEP(4) requires hardware RTE or pinmux_ret_aon";'
                lines.append(
                    f"        field {{ sw = {f.sw}; hw = {f.hw}; encode = sleep_mode_e; reset = 0x{rst_val:X};{desc_part} }} {fname}[{eff_msb}:{lsb}];"
                )
            else:
                lines.append(
                    f"        field {{ sw = {f.sw}; hw = {f.hw}; reset = 0x{rst_val:X}; }} {fname}[{eff_msb}:{lsb}];"
                )
        lines.append(f"    }} {p.reg_lower} @ 0x{off:X};")

    # Emit IN_MUX registers
    for im in in_muxes:
        _append_in_mux_reg(lines, im, ir.reg_layout, inmux_enum_map[im.signal_name])

    lines.append("};")
    lines.append("")
    return "\n".join(lines)


def _append_in_mux_reg(lines: list[str], im: InMux, reg_layout: RegLayoutConfig, enum_name: str) -> None:
    off = im.reg_offset if im.reg_offset is not None else 0
    fld = reg_layout.in_mux_reg.field_name.lower()
    width = ceil_log2(len(im.sources))
    msb = width - 1
    lines.append("    reg {")
    lines.append(f'        desc = "Multi-source input mux for {im.signal_name}";')
    lines.append(
        f"        field {{ sw = rw; hw = r; encode = {enum_name}; reset = 0x{im.rst_sel_idx:X}; }} {fld}[{msb}:0];"
    )
    lines.append(f"    }} {im.reg_name.lower()} @ 0x{off:X};")


def emit_csr_rdl(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> dict[str, Path]:
    """Emit one SystemRDL 2.0 file per CSR_Group. Returns {csr_group: rdl_path}."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    result: dict[str, Path] = {}
    for grp in ir.get_csr_groups():
        rel = design.symbols.artifact_paths[f"csr:{grp}"]
        rdl_path = out_root / rel
        write_text_file(rdl_path, _emit_group_rdl(design, grp, ir))
        result[grp] = rdl_path
    return result


def _resolve_csr_gen_cmd(reg_layout: RegLayoutConfig) -> tuple[list[str], dict[str, str]]:
    """Locate csr_gen executable: config csr_gen_path -> env CSR_GEN_PATH -> PATH -> sys.executable -m csr_gen."""
    env = os.environ.copy()
    ext = reg_layout.external_csr_tool

    candidate_dirs: list[Path] = []
    if ext.csr_gen_path.strip():
        candidate_dirs.append(Path(ext.csr_gen_path.strip()))
    env_path = os.environ.get("CSR_GEN_PATH", "").strip()
    if env_path:
        candidate_dirs.append(Path(env_path))

    for csr_path in candidate_dirs:
        venv_bin = csr_path / ".venv" / "bin" / "csr_gen"
        if venv_bin.is_file():
            return [str(venv_bin)], env

    which_bin = shutil.which("csr_gen")
    if which_bin:
        return [which_bin], env

    for csr_path in candidate_dirs:
        src_dir = csr_path / "src"
        if src_dir.is_dir():
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else str(src_dir)
            break

    return [sys.executable, "-m", "csr_gen"], env


def run_external_csr(
    rdl_files: dict[str, Path],
    out_dir: str | Path,
    reg_layout: RegLayoutConfig,
) -> dict[str, dict[str, str]]:
    """Invoke external csr_gen tool on each generated SystemRDL file."""
    ext = reg_layout.external_csr_tool
    csr_out_root = Path(out_dir) / "csr"
    csr_out_root.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict[str, str]] = {}

    if ext.command.strip():
        resolved_tool_path = ext.csr_gen_path.strip() or os.environ.get("CSR_GEN_PATH", "").strip()
        if "{tool_path}" in ext.command and not resolved_tool_path:
            raise RuntimeError(
                "external_csr_tool.command references {tool_path}, but neither csr_gen_path nor CSR_GEN_PATH is set"
            )
        for grp, rdl_path in sorted(rdl_files.items()):
            grp_lower = grp.lower()
            prefix = f"pinmux_csr_{grp_lower}"
            grp_out = csr_out_root / prefix
            grp_out.mkdir(parents=True, exist_ok=True)
            cmd_str = ext.command.format(
                tool_path=shlex.quote(resolved_tool_path),
                rdl_file=shlex.quote(str(rdl_path)),
                out_dir=shlex.quote(str(grp_out)),
                csr_group=shlex.quote(grp_lower),
            )
            proc = subprocess.run(shlex.split(cmd_str), capture_output=True, text=True, check=False)
            results[grp] = {
                "returncode": str(proc.returncode),
                "out_dir": str(grp_out),
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }
            if proc.returncode != 0:
                raise RuntimeError(f"External CSR tool failed for {grp}: {proc.stderr or proc.stdout}")
        return results

    base_cmd, env = _resolve_csr_gen_cmd(reg_layout)
    for grp, rdl_path in sorted(rdl_files.items()):
        grp_lower = grp.lower()
        prefix = f"pinmux_csr_{grp_lower}"
        xlsx_path = csr_out_root / f"{prefix}.xlsx"
        grp_out = csr_out_root / prefix

        step1 = [
            *base_cmd,
            "from-rdl",
            str(rdl_path),
            "-o",
            str(xlsx_path),
            "--type",
            "block",
            "--module",
            prefix,
            "--cpuif",
            ext.cpuif,
            "--force",
        ]
        p1 = subprocess.run(step1, capture_output=True, text=True, env=env, check=False)
        if p1.returncode != 0:
            raise RuntimeError(f"csr_gen from-rdl failed for {grp}: {p1.stderr or p1.stdout}")

        step2 = [
            *base_cmd,
            "gen",
            str(xlsx_path),
            "-o",
            str(grp_out),
            "--targets",
            ext.targets,
        ]
        p2 = subprocess.run(step2, capture_output=True, text=True, env=env, check=False)
        results[grp] = {
            "returncode": str(p2.returncode),
            "xlsx": str(xlsx_path),
            "out_dir": str(grp_out),
            "stdout": p2.stdout,
            "stderr": p2.stderr,
        }
        if p2.returncode != 0:
            raise RuntimeError(f"csr_gen gen failed for {grp}: {p2.stderr or p2.stdout}")

    return results
