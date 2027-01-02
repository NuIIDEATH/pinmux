"""Software and firmware deliverable emitter: C header and Device Tree pinctrl fragment."""

from __future__ import annotations

from pathlib import Path

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PULL_ENCODE, SLEEP_ENCODE, SLEW_ENCODE, PinmuxIR
from ..utils import ceil_log2, make_header, parse_bit_range, to_sv_ident, to_upper_ident, write_text_file

_MAX_U32_OFFSET = 0xFFFFFFFF


def _fmt_u32_offset(offset: int, name: str) -> str:
    if offset < 0 or offset > _MAX_U32_OFFSET:
        raise ValueError(f"Register offset 0x{offset:X} for '{name}' exceeds 32-bit unsigned range")
    return f"0x{offset:04X}U"


def _emit_c_header(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    chip_u = to_upper_ident(ir.global_cfg.chip_name)
    chip_l = to_sv_ident(ir.global_cfg.chip_name)
    guard = f"{chip_u}_PINMUX_H"
    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=[f"C99/C11 bare-metal pinmux register & function header for {ir.global_cfg.chip_name}"],
    )

    lines = [
        hdr.rstrip(),
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdint.h>",
        "",
        "#ifdef __cplusplus",
        'extern "C" {',
        "#endif",
        "",
        "/* Electrical configuration enums */",
    ]
    for k, v in sorted(PULL_ENCODE.items(), key=lambda kv: kv[1]):
        lines.append(f"#define {chip_u}_PINMUX_PULL_{to_upper_ident(k)} ({v}U)")
    for k, v in sorted(SLEW_ENCODE.items(), key=lambda kv: kv[1]):
        lines.append(f"#define {chip_u}_PINMUX_SLEW_{to_upper_ident(k)} ({v}U)")
    for k, v in sorted(SLEEP_ENCODE.items(), key=lambda kv: kv[1]):
        lines.append(f"#define {chip_u}_PINMUX_SLEEP_{to_upper_ident(k)} ({v}U)")

    reg_w = ir.reg_layout.reg_width
    reg_t = "uint64_t" if reg_w > 32 else "uint32_t"
    mask_fmt = "016X" if reg_w > 32 else "08X"
    mask_sfx = "ULL" if reg_w > 32 else "U"

    lines.extend(["", "/* CSR group identifiers */"])
    csr_groups = ir.get_csr_groups()
    grp_id_map: dict[str, str] = {}
    for g_idx, grp in enumerate(csr_groups):
        grp_u = to_upper_ident(grp)
        macro = f"{chip_u}_CSR_GROUP_{grp_u}"
        grp_id_map[grp] = macro
        lines.append(f"#define {macro} ({g_idx}U)")

    lines.extend(["", "/* Standard CSR register field shifts and masks */"])
    field_lsb: dict[str, int] = {}
    for rf in ir.reg_layout.pad_reg_fields:
        msb, lsb = parse_bit_range(rf.bits)
        width = msb - lsb + 1
        mask = ((1 << width) - 1) << lsb
        fname = to_upper_ident(rf.name)
        field_lsb[rf.name.lower()] = lsb
        lines.append(f"#define {chip_u}_PINMUX_FLD_{fname}_SHIFT ({lsb}U)")
        lines.append(f"#define {chip_u}_PINMUX_FLD_{fname}_MASK  (0x{mask:{mask_fmt}}{mask_sfx})")

    lines.extend(["", "/* Signal pad IDs, CSR offsets, WARL masks, and function-select constants */"])
    pad_id = 0
    for p in ir.pads:
        if not p.is_signal_pad:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary:
            continue
        pu = to_upper_ident(p.pad_name)
        lines.append(f"#define {chip_u}_PAD_ID_{pu} ({pad_id}U)")
        if p.has_csr and p.reg_offset is not None:
            grp_u = to_upper_ident(p.csr_group)
            off_lit = _fmt_u32_offset(p.reg_offset, p.pad_name)
            lines.append(f"#define {chip_u}_CSR_{grp_u}_{pu}_OFFSET ({off_lit})")
            warl_mask = 0
            for fname_l, eff_w in rp.warl_fields:
                lsb = field_lsb.get(fname_l, 0)
                warl_mask |= ((1 << eff_w) - 1) << lsb
            lines.append(f"#define {chip_u}_CSR_{pu}_WARL_MASK (0x{warl_mask:{mask_fmt}}{mask_sfx})")
        for f_idx, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            lines.append(f"#define {chip_u}_{pu}_FUNC_{to_upper_ident(sig_name)} ({f_idx}U)")
        pad_id += 1

    # IN_MUX registers
    in_mux_emitted = False
    for im in sorted(
        (m for m in ir.in_muxes.values() if m.multi_src_mode == "REG_SEL" and m.reg_offset is not None),
        key=lambda x: (x.csr_group, x.reg_offset or 0),
    ):
        if not in_mux_emitted:
            lines.extend(["", "/* Multi-source IN_MUX CSR offsets and source selection indices */"])
            in_mux_emitted = True
        grp_u = to_upper_ident(im.csr_group)
        reg_u = to_upper_ident(im.reg_name)
        off_lit = _fmt_u32_offset(im.reg_offset, im.reg_name)
        lines.append(f"#define {chip_u}_CSR_{grp_u}_{reg_u}_OFFSET ({off_lit})")
        for src in im.sources:
            lines.append(f"#define {chip_u}_{reg_u}_SRC_{to_upper_ident(src.pad_name)} ({src.sel_idx}U)")

    lines.extend(
        [
            "",
            f"#define {chip_u}_SIGNAL_PAD_COUNT ({pad_id}U)",
            "",
            "typedef struct {",
            "    uint8_t  csr_group;",
            "    uint32_t reg_offset;",
            f"    {reg_t} mask;       /* bits to update (read-modify-write: reg = (reg & ~mask) | value) */",
            f"    {reg_t} value;      /* pre-shifted field value ((value & ~mask) == 0) */",
            "    uint8_t  is_in_mux;  /* 0=pad CSR, 1=IN_MUX CSR */",
            f"}} {chip_l}_pinmux_scen_entry_t;",
        ]
    )

    # Per-scenario initialization tables from ElaboratedDesign.scenario_selections
    for sc_name, sc_sel in sorted(design.scenario_selections.items()):
        sc_u = to_upper_ident(sc_name)
        sc_l = to_sv_ident(sc_name)
        sc_entries: list[tuple[str, str, int, int, int, str]] = []
        for pname, psel in sorted(sc_sel.pads.items()):
            p_obj = ir.get_pad(pname)
            rp_obj = design.pad_by_name.get(pname)
            if (
                p_obj
                and p_obj.has_csr
                and p_obj.reg_offset is not None
                and p_obj.csr_group in grp_id_map
                and rp_obj is not None
            ):
                warl_map = dict(rp_obj.warl_fields)
                entry_mask = 0
                entry_val = 0
                actions: list[str] = []
                if "func_sel" in warl_map and "func_sel" in field_lsb:
                    fs_lsb = field_lsb["func_sel"]
                    fs_w = warl_map["func_sel"]
                    fs_bits = (1 << fs_w) - 1
                    entry_mask |= fs_bits << fs_lsb
                    entry_val |= (psel.func_idx & fs_bits) << fs_lsb
                    actions.append(f"FUNC_SEL={psel.func_idx}")
                if psel.clear_ana_en and "ana_en" in warl_map and "ana_en" in field_lsb:
                    ana_lsb = field_lsb["ana_en"]
                    ana_w = warl_map["ana_en"]
                    entry_mask |= ((1 << ana_w) - 1) << ana_lsb
                    actions.append("ANA_EN=0")
                if entry_mask:
                    off_lit = _fmt_u32_offset(p_obj.reg_offset, pname)
                    sc_entries.append(
                        (
                            grp_id_map[p_obj.csr_group],
                            off_lit,
                            entry_mask,
                            entry_val,
                            0,
                            f"{pname}: {', '.join(actions)}",
                        )
                    )
        for sig_name, sel_pad in sorted(sc_sel.in_muxes.items()):
            im_obj = ir.in_muxes.get(sig_name)
            if (
                im_obj
                and im_obj.multi_src_mode == "REG_SEL"
                and im_obj.reg_offset is not None
                and im_obj.csr_group in grp_id_map
            ):
                src = next((s for s in im_obj.sources if s.pad_name == sel_pad), None)
                if src is not None:
                    im_w = ceil_log2(len(im_obj.sources))
                    im_mask = (1 << im_w) - 1
                    im_val = src.sel_idx & im_mask
                    off_lit = _fmt_u32_offset(im_obj.reg_offset, im_obj.reg_name)
                    sc_entries.append(
                        (
                            grp_id_map[im_obj.csr_group],
                            off_lit,
                            im_mask,
                            im_val,
                            1,
                            f"{im_obj.reg_name}->{sel_pad}",
                        )
                    )
        lines.extend(["", f"#define {chip_u}_SCEN_{sc_u}_COUNT ({len(sc_entries)}U)"])
        if sc_entries:
            lines.append(
                f"static const {chip_l}_pinmux_scen_entry_t {chip_l}_scen_{sc_l}_table[{len(sc_entries)}] = {{"
            )
            for grp_macro, off_lit, msk, val, is_im, comment in sc_entries:
                lines.append(
                    f"    {{ {grp_macro}, {off_lit}, 0x{msk:{mask_fmt}}{mask_sfx}, "
                    f"0x{val:{mask_fmt}}{mask_sfx}, {is_im}U }}, /* {comment} */"
                )
            lines.append("};")

    lines.extend(
        [
            "",
            "#ifdef __cplusplus",
            "}",
            "#endif",
            "",
            f"#endif /* {guard} */",
        ]
    )
    return "\n".join(lines) + "\n"


def _emit_dtsi(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    chip_l = to_sv_ident(ir.global_cfg.chip_name)
    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=[f"Device Tree pinctrl fragment for {ir.global_cfg.chip_name}"],
    )
    # Group signal pads by owner_ip; ensure every pinctrl state assigns at most one function per pad.
    # Non-default IN_MUX sources and secondary mutually-exclusive functions of the same IP on the
    # same pad are emitted as standalone optional states.
    ip_groups: dict[str, list[tuple[str, str, list[str]]]] = {}
    ip_alt_groups: dict[str, list[tuple[str, str, list[str], str]]] = {}
    for p in ir.pads:
        if not p.is_signal_pad:
            continue
        rp = design.pad_by_name[p.pad_name]
        if rp.is_dual_pad_secondary:
            continue
        per_ip_candidates: dict[str, list[tuple[int, str, list[str]]]] = {}
        for f_idx, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            attr = ir.signal_attrs.get(sig_name)
            ip_name = to_sv_ident(attr.owner_ip) if attr else "misc"
            props: list[str] = []
            if p.rst_pull == "PU":
                props.append("bias-pull-up;")
            elif p.rst_pull == "PD":
                props.append("bias-pull-down;")
            elif p.rst_pull == "KEEPER":
                props.append("bias-bus-hold;")
            elif p.rst_pull == "NONE":
                props.append("bias-disable;")
            if attr and attr.is_od:
                props.append("drive-open-drain;")
            if p.rst_smt:
                props.append("input-schmitt-enable;")
            props.append(f"slew-rate = <{SLEW_ENCODE.get(p.rst_sr, 0)}>;")
            im = ir.in_muxes.get(sig_name)
            is_alt_inmux = bool(
                im
                and im.sources
                and 0 <= im.rst_sel_idx < len(im.sources)
                and im.sources[im.rst_sel_idx].pad_name != p.pad_name
            )
            if is_alt_inmux:
                ip_alt_groups.setdefault(ip_name, []).append(
                    (p.pad_name, sig_name, props, f"Alternative IN_MUX source for {sig_name}")
                )
            else:
                per_ip_candidates.setdefault(ip_name, []).append((f_idx, sig_name, props))

        for ip_name, candidates in per_ip_candidates.items():
            if len(candidates) == 1:
                _, sig_name, props = candidates[0]
                ip_groups.setdefault(ip_name, []).append((p.pad_name, sig_name, props))
            else:
                chosen_idx = next(
                    (i for i, (fi, _, _) in enumerate(candidates) if fi == p.rst_func_idx),
                    0,
                )
                for i, (_, sig_name, props) in enumerate(candidates):
                    if i == chosen_idx:
                        ip_groups.setdefault(ip_name, []).append((p.pad_name, sig_name, props))
                    else:
                        ip_alt_groups.setdefault(ip_name, []).append(
                            (p.pad_name, sig_name, props, f"Alternative function on {p.pad_name} for {sig_name}")
                        )

    lines = [
        hdr.rstrip(),
        f"&{chip_l}_pinctrl {{",
    ]
    for ip_name in sorted(ip_groups.keys() | ip_alt_groups.keys()):
        entries = ip_groups.get(ip_name, [])
        if entries:
            lines.append(f"    {ip_name}_default: {ip_name}-default {{")
            for idx, (pad_name, sig_name, props) in enumerate(entries):
                node_name = f"{to_sv_ident(pad_name)}_{to_sv_ident(sig_name)}"
                lines.append(f"        pin{idx}_{node_name} {{")
                lines.append(f'            pins = "{pad_name}";')
                lines.append(f'            function = "{sig_name}";')
                for prop in props:
                    lines.append(f"            {prop}")
                lines.append("        };")
            lines.append("    };")
        for pad_name, sig_name, props, alt_comment in ip_alt_groups.get(ip_name, []):
            pad_slug = to_sv_ident(pad_name)
            sig_slug = to_sv_ident(sig_name)
            lines.append(f"    /* {alt_comment} */")
            lines.append(
                f"    {ip_name}_alt_{pad_slug}_{sig_slug}: "
                f"{ip_name}-alt-{pad_slug.replace('_', '-')}-{sig_slug.replace('_', '-')} {{"
            )
            lines.append(f"        pin_{pad_slug}_{sig_slug} {{")
            lines.append(f'            pins = "{pad_name}";')
            lines.append(f'            function = "{sig_name}";')
            for prop in props:
                lines.append(f"            {prop}")
            lines.append("        };")
            lines.append("    };")
    lines.append("};")
    return "\n".join(lines) + "\n"


def emit_sw(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> dict[str, str]:
    """Emit C header and Device Tree pinctrl fragment under out/sw/."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    paths = design.symbols.artifact_paths

    h_rel = paths["sw:c_header"]
    dtsi_rel = paths["sw:dtsi"]
    write_text_file(out_root / h_rel, _emit_c_header(design, ir))
    write_text_file(out_root / dtsi_rel, _emit_dtsi(design, ir))
    return {"c_header": h_rel, "dtsi": dtsi_rel}
