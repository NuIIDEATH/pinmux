"""RTL emitter: pinmux_pkg, pinmux_core_{domain}, dft_pad_bypass_{domain}, pinmux_ret_aon, padring."""

from __future__ import annotations

import re
from pathlib import Path

from ..elaborator import (
    ElaboratedDesign,
    _collect_all_poc_nets,
    _poc_has_rtl_driver,
    _poc_net_sides,
    ensure_elaborated,
)
from ..ir import (
    PULL_ENCODE,
    SLEW_ENCODE,
    BankPocNet,
    DftMode,
    DftPinMap,
    DomainInfo,
    Pad,
    PinmuxIR,
    get_reg_field_width,
)
from ..utils import (
    ceil_log2,
    extract_expr_identifiers,
    make_header,
    parse_int_auto,
    signal_to_port_base,
    to_sv_ident,
    write_text_file,
)

_BUS_IDX_RE = re.compile(r"^([A-Za-z0-9_]+)\[(\d+)\]$")

_ROLE_DEFAULTS: dict[str, dict[str, str]] = {
    "SCAN_CLK": {"ie": "1'b1", "oe": "1'b0", "od": "1'b0", "ana": "1'b0", "smt": "1'b1"},
    "SCAN_RST": {"ie": "1'b1", "oe": "1'b0", "od": "1'b0", "ana": "1'b0", "smt": "1'b1"},
    "SCAN_IN": {"ie": "1'b1", "oe": "1'b0", "od": "1'b0", "ana": "1'b0"},
    "SCAN_OUT": {"ie": "1'b0", "oe": "1'b1", "od": "1'b0", "ana": "1'b0"},
    "SCAN_BI": {"ie": "1'b1", "oe": "sig_oe", "od": "1'b0", "ana": "1'b0"},
    "MODE_ENTRY": {"ie": "1'b1", "oe": "1'b0", "od": "1'b0", "ana": "1'b0"},
    "ANA_FORCE": {"ie": "1'b0", "oe": "1'b0", "od": "1'b0", "ana": "1'b1"},
}


def pad_warl_fields(ir: PinmuxIR, pad: Pad) -> list[tuple[str, int]]:
    """Backward-compatible helper delegating to ElaboratedDesign."""
    return list(ensure_elaborated(ir).pad_by_name[pad.pad_name].warl_fields)


def _ip_sig_expr(ir: PinmuxIR, sig_name: str, suffix: str) -> str:
    """Return IP-side port expression supporting both expand (default) and pack styles."""
    attr = ir.signal_attrs.get(sig_name)
    if attr and attr.port_style == "pack":
        m = _BUS_IDX_RE.match(sig_name)
        if m:
            base = f"pin_{to_sv_ident(m.group(1))}{suffix}"
            return f"{base}[{m.group(2)}]"
    return f"{signal_to_port_base(sig_name)}{suffix}"


def _strip_last_comma(ports: list[str]) -> None:
    for i in range(len(ports) - 1, -1, -1):
        if ports[i].rstrip().endswith(","):
            idx = ports[i].rfind(",")
            ports[i] = ports[i][:idx] + ports[i][idx + 1 :]
            break


def emit_rtl(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> list[Path]:
    """Emit all RTL artifacts under out/rtl/."""
    design = ensure_elaborated(target)
    ir = design.ir
    paths = []
    for name, text in render_rtl(design, ir).items():
        path = Path(out_dir) / name
        write_text_file(path, text)
        paths.append(path)
    return paths


def render_rtl(design: ElaboratedDesign, ir: PinmuxIR) -> dict[str, str]:
    paths = design.symbols.artifact_paths
    files = {paths["rtl:pkg"]: _emit_pkg(ir)}
    for dom in ir.domains:
        files[paths[f"rtl:core:{dom.name}"]] = _emit_core(design, dom, ir)
        files[paths[f"rtl:dft:{dom.name}"]] = _emit_dft_bypass(design, dom, ir)
    if "rtl:ret_aon" in paths:
        files[paths["rtl:ret_aon"]] = _emit_ret_aon(design, ir)
    if ir.global_cfg.split_by_side:
        sides = list(design.active_padring_sides)
        for side in sides:
            files[paths[f"rtl:padring:{side}"]] = _emit_padring_side(design, side, ir)
        files[paths["rtl:padring"]] = _emit_padring_top_split(design, sides, ir)
    else:
        files[paths["rtl:padring"]] = _emit_padring_flat(design, ir)
    return files


def _emit_pkg(ir: PinmuxIR) -> str:
    hdr = make_header(ir.spec_sha256, style="slash", extra_lines=["Package: pinmux_pkg"])
    return f"""{hdr}
`timescale 1ns/1ps

package pinmux_pkg;

  typedef enum logic [1:0] {{
    PULL_NONE   = 2'd0,
    PULL_PU     = 2'd1,
    PULL_PD     = 2'd2,
    PULL_KEEPER = 2'd3
  }} pull_e;

  typedef enum logic [0:0] {{
    SLEW_SLOW = 1'b0,
    SLEW_FAST = 1'b1
  }} slew_e;

  typedef enum logic [2:0] {{
    SLEEP_NONE  = 3'd0,
    SLEEP_TIE0  = 3'd1,
    SLEEP_TIE1  = 3'd2,
    SLEEP_HIGHZ = 3'd3,
    SLEEP_KEEP  = 3'd4
  }} sleep_mode_e;

  typedef struct packed {{
    pull_e      pull;
    logic [2:0] ds;
    logic       smt;
    slew_e      sr;
    logic       od_en;
    logic       virt_od_en;
    logic       ana_en;
    logic       ie;
    logic       oe;
  }} pad_attr_t;

endpackage : pinmux_pkg
"""


def _cfg_port_name(ir: PinmuxIR, reg_lower: str, field_lower: str) -> str:
    return ir.reg_layout.external_csr_tool.core_cfg_port_pattern.format(
        reg_lower=reg_lower,
        field_lower=field_lower,
    )


def _emit_core(design: ElaboratedDesign, dom: DomainInfo, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    pads = ir.get_domain_pads(dom.name)
    in_muxes = [ir.in_muxes[s] for s in dom.in_mux_signals if s in ir.in_muxes]
    fs_w = get_reg_field_width(ir.reg_layout, "FUNC_SEL", 4)
    total_fs_vals = 1 << fs_w

    ports: list[str] = []
    body: list[str] = []
    unused_inputs: list[str] = []

    # 1. CSR boundary ports
    ports.append("  // CSR configuration boundary ports")
    for p in pads:
        if not p.has_csr:
            continue
        for fname, width in design.pad_by_name[p.pad_name].warl_fields:
            pname = _cfg_port_name(ir, p.reg_lower, fname)
            if width == 1:
                ports.append(f"  input  logic       {pname},")
            else:
                ports.append(f"  input  logic [{width - 1}:0] {pname},")

    for im in in_muxes:
        if im.multi_src_mode == "REG_SEL":
            fld = ir.reg_layout.in_mux_reg.field_name.lower()
            pname = _cfg_port_name(ir, im.reg_name.lower(), fld)
            w = ceil_log2(len(im.sources))
            if w == 1:
                ports.append(f"  input  logic       {pname},")
            else:
                ports.append(f"  input  logic [{w - 1}:0] {pname},")

    # 2. IP side ports grouped by Owner_IP (supports expand default and pack vectors)
    ip_signals: dict[str, dict[str, list[str]]] = {}
    global_pack_groups: dict[str, tuple[str, int, set[int], set[str], set[str], int]] = {}
    for p in pads:
        for _, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            attr = ir.signal_attrs.get(sig_name)
            if not attr:
                continue
            m_pk = _BUS_IDX_RE.match(sig_name) if attr.port_style == "pack" else None
            if m_pk:
                bus_base = m_pk.group(1)
                idx = int(m_pk.group(2))
                idle_v = attr.idle_val if attr.idle_val is not None else 0
                if bus_base in global_pack_groups:
                    p_dir, p_max, p_idxs, p_pads, p_owners, p_idle = global_pack_groups[bus_base]
                    global_pack_groups[bus_base] = (
                        p_dir,
                        max(p_max, idx),
                        p_idxs | {idx},
                        p_pads | {p.pad_name},
                        p_owners | {attr.owner_ip},
                        p_idle,
                    )
                else:
                    global_pack_groups[bus_base] = (attr.dir, idx, {idx}, {p.pad_name}, {attr.owner_ip}, idle_v)
                ip_signals.setdefault(attr.owner_ip, {})
            else:
                ip_signals.setdefault(attr.owner_ip, {}).setdefault(sig_name, []).append(p.pad_name)

    pack_by_owner: dict[str, list[str]] = {}
    for bus_base, (_, _, _, _, owners, _) in sorted(global_pack_groups.items()):
        primary_owner = min(owners)
        pack_by_owner.setdefault(primary_owner, []).append(bus_base)
        ip_signals.setdefault(primary_owner, {})

    ports.append("  // IP-side functional ports (grouped by Owner_IP)")
    emitted_ip_ports: set[str] = set()
    pack_in_buses: dict[str, tuple[int, set[int], int]] = {}
    for owner in sorted(ip_signals.keys()):
        owner_sigs = sorted(ip_signals[owner].keys())
        owner_packs = pack_by_owner.get(owner, [])
        if not owner_sigs and not owner_packs:
            continue
        ports.append(f"  // -- IP: {owner}")
        for sig_name in owner_sigs:
            attr = ir.signal_attrs[sig_name]
            pad_set = set(ip_signals[owner][sig_name])
            base = signal_to_port_base(sig_name)
            pad_comment = ", ".join(sorted(pad_set))
            if attr.dir == "O":
                p_o = f"{base}_o"
                if p_o not in emitted_ip_ports:
                    ports.append(f"  input  logic       {p_o}, // {pad_comment}")
                    emitted_ip_ports.add(p_o)
            elif attr.dir == "I":
                p_i = f"{base}_i"
                if p_i not in emitted_ip_ports:
                    ports.append(f"  output logic       {p_i}, // {pad_comment}")
                    emitted_ip_ports.add(p_i)
            else:
                for suffix, d in (("_o", "input "), ("_i", "output"), ("_oe", "input ")):
                    pn = f"{base}{suffix}"
                    if pn not in emitted_ip_ports:
                        ports.append(f"  {d} logic       {pn}, // {pad_comment}")
                        emitted_ip_ports.add(pn)

        for bus_base in sorted(owner_packs):
            bdir, max_idx, mapped_idxs, pad_set, _, idle_v = global_pack_groups[bus_base]
            base = f"pin_{to_sv_ident(bus_base)}"
            pad_comment = ", ".join(sorted(pad_set))
            rng = f"[{max_idx}:0]"
            if bdir == "O":
                ports.append(f"  input  logic {rng:<6} {base}_o, // packed: {pad_comment}")
                for k in range(max_idx + 1):
                    if k not in mapped_idxs:
                        unused_inputs.append(f"{base}_o[{k}]")
            elif bdir == "I":
                ports.append(f"  output logic {rng:<6} {base}_i, // packed: {pad_comment}")
                pack_in_buses[base] = (max_idx, mapped_idxs, idle_v)
            else:
                ports.append(f"  input  logic {rng:<6} {base}_o, // packed: {pad_comment}")
                ports.append(f"  output logic {rng:<6} {base}_i, // packed: {pad_comment}")
                ports.append(f"  input  logic {rng:<6} {base}_oe, // packed: {pad_comment}")
                pack_in_buses[base] = (max_idx, mapped_idxs, idle_v)
                for k in range(max_idx + 1):
                    if k not in mapped_idxs:
                        unused_inputs.append(f"{base}_o[{k}]")
                        unused_inputs.append(f"{base}_oe[{k}]")

    # 3. Strap bypass ports
    strap_pads = [p for p in pads if p.strap_sig]
    if strap_pads:
        ports.append("  // Strap bypass")
        for p in strap_pads:
            strap_id = to_sv_ident(p.strap_sig)
            ports.append(f"  output logic       strap_{strap_id},")

    # 4. Pad-side (toward dft_pad_bypass_{domain}) ports
    ports.append("  // To/From dft_pad_bypass")
    for p in pads:
        pl = p.reg_lower
        ports.append(f"  output logic       {pl}_core_o,")
        ports.append(f"  input  logic       {pl}_core_c,")
        ports.append(f"  output logic       {pl}_core_oe,")
        ports.append(f"  output logic       {pl}_core_ie,")
        ports.append(f"  output logic       {pl}_core_od_en,")
        ports.append(f"  output logic       {pl}_core_virt_od_en,")
        ports.append(f"  output logic       {pl}_core_ana_en,")
        ports.append(f"  output logic [1:0] {pl}_core_pull,")
        ports.append(f"  output logic [2:0] {pl}_core_ds,")
        ports.append(f"  output logic       {pl}_core_smt,")
        ports.append(f"  output logic       {pl}_core_sr,")
        ports.append(f"  output logic [2:0] {pl}_core_sleep_mode,")
        ports.append(f"  input  logic       {pl}_core_in_iso,")

    _strip_last_comma(ports)

    # Body: per-pad mux, qualification gating, CKMUX, IE/OE override
    in_sig_sources: dict[str, list[tuple[str, str, str, str, int]]] = {}
    clk_in_ckmux_sigs = {
        s
        for s, a in ir.signal_attrs.items()
        if a.is_clock
        and a.dir in ("I", "IO")
        and ir.tech.ckmux2 is not None
        and (s not in ir.in_muxes or ir.in_muxes[s].multi_src_mode == "REG_SEL")
    }

    for p in pads:
        pl = p.reg_lower
        rp = design.pad_by_name[p.pad_name]
        cell_def = ir.tech.io_cells.get(p.cell_type)
        native_od = bool(cell_def and cell_def.native_od)
        warl_map = dict(rp.warl_fields)
        warl_names = set(warl_map.keys())
        fb = rp.static_fallbacks
        fs_port = _cfg_port_name(ir, pl, "func_sel") if "func_sel" in warl_names else f"{fs_w}'d{p.rst_func_idx}"
        is_mode_entry_pad = any(dm.dft_role == "MODE_ENTRY" for dm in p.dft_mappings)
        if is_mode_entry_pad:
            if "ana_en" in warl_names:
                unused_inputs.append(_cfg_port_name(ir, pl, "ana_en"))
            ana_port = "1'b0"
        else:
            ana_port = _cfg_port_name(ir, pl, "ana_en") if "ana_en" in warl_names else fb["ana_en"]

        body.append(f"  // ---- Pad: {p.pad_name} ({p.cell_type}, has_mux={p.has_mux}) ----")

        pull_expr = _cfg_port_name(ir, pl, "pull") if "pull" in warl_names else fb["pull"]
        if "ds" in warl_names:
            ds_w = warl_map["ds"]
            ds_port = _cfg_port_name(ir, pl, "ds")
            if ds_w < 3:
                ds_expr = f"{{{3 - ds_w}'d0, {ds_port}}}"
            elif ds_w == 3:
                ds_expr = ds_port
            else:
                ds_expr = f"{ds_port}[2:0]"
        else:
            ds_expr = fb["ds"]
        smt_expr = _cfg_port_name(ir, pl, "smt") if "smt" in warl_names else fb["smt"]
        sr_expr = _cfg_port_name(ir, pl, "sr") if "sr" in warl_names else fb["sr"]
        sleep_expr = _cfg_port_name(ir, pl, "sleep_mode") if "sleep_mode" in warl_names else fb["sleep_mode"]

        body.append(f"  assign {pl}_core_pull       = {pull_expr};")
        body.append(f"  assign {pl}_core_ds         = {ds_expr};")
        body.append(f"  assign {pl}_core_smt        = {smt_expr};")
        body.append(f"  assign {pl}_core_sr         = {sr_expr};")
        body.append(f"  assign {pl}_core_ana_en     = {ana_port};")
        body.append(f"  assign {pl}_core_sleep_mode = {sleep_expr};")

        pad_uses_c = False
        pad_uses_in_iso = False
        if p.strap_sig:
            strap_id = to_sv_ident(p.strap_sig)
            body.append(f"  assign strap_{strap_id} = {pl}_core_c;")
            pad_uses_c = True

        active = [(idx, name) for idx, name in p.active_func_entries if name != "RSVD"]
        if not active:
            body.append(f"  assign {pl}_core_o          = 1'b0;")
            body.append(f"  assign {pl}_core_od_en      = 1'b0;")
            body.append(f"  assign {pl}_core_virt_od_en = 1'b0;")
            _append_ie_oe_ovr(body, ir, p, pl, warl_names, "1'b0", "1'b0", unused_inputs)
        elif p.is_passthrough:
            f_idx, sig_name = active[0]
            attr = ir.signal_attrs.get(sig_name)
            oe_pol = attr.oe_pol if attr and attr.oe_pol else ir.global_cfg.default_oe_pol
            if attr and attr.dir == "O":
                raw_o = _ip_sig_expr(ir, sig_name, "_o")
                raw_oe = "1'b1"
                raw_ie = "1'b0"
            elif attr and attr.dir == "I":
                raw_o = "1'b0"
                raw_oe = "1'b0"
                raw_ie = "1'b1"
            else:
                raw_o = _ip_sig_expr(ir, sig_name, "_o")
                oe_sig = _ip_sig_expr(ir, sig_name, "_oe")
                raw_oe = f"~{oe_sig}" if oe_pol == "low" else oe_sig
                raw_ie = "1'b1"

            od_flag = "1'b1" if (attr and attr.is_od and native_od) else "1'b0"
            vod_flag = "1'b1" if (attr and attr.is_od and not native_od) else "1'b0"

            body.append(f"  assign {pl}_core_o          = {raw_o};")
            body.append(f"  assign {pl}_core_od_en      = {od_flag};")
            body.append(f"  assign {pl}_core_virt_od_en = {vod_flag};")
            _append_ie_oe_ovr(body, ir, p, pl, warl_names, raw_ie, raw_oe, unused_inputs)

            if attr and attr.dir in ("I", "IO"):
                en_w = f"{pl}_{to_sv_ident(sig_name)}_en"
                q_w = f"{to_sv_ident(sig_name)}_from_{pl}"
                idle = attr.idle_val if attr.idle_val is not None else 0
                body.append(f"  logic {en_w};")
                body.append(f"  assign {en_w} = ~{pl}_core_in_iso & {pl}_core_ie;")
                if sig_name not in clk_in_ckmux_sigs:
                    body.append(f"  logic {q_w};")
                    body.append(f"  assign {q_w} = {en_w} ? {pl}_core_c : 1'b{idle};")
                in_sig_sources.setdefault(sig_name, []).append((en_w, q_w, pl, p.pad_name, f_idx))
                pad_uses_c = True
                pad_uses_in_iso = True
        else:
            # Muxed pad: split clock outputs vs data outputs
            clk_out_entries = [
                (idx, name)
                for idx, name in active
                if name in ir.signal_attrs
                and ir.signal_attrs[name].dir in ("O", "IO")
                and ir.signal_attrs[name].is_clock
            ]
            data_out_entries = [
                (idx, name)
                for idx, name in active
                if name in ir.signal_attrs
                and ir.signal_attrs[name].dir in ("O", "IO")
                and not ir.signal_attrs[name].is_clock
            ]
            use_ckmux = len(clk_out_entries) >= 1 and ir.tech.ckmux2 is not None
            if use_ckmux:
                covered_ids = {idx for idx, _ in clk_out_entries} | {idx for idx, _ in data_out_entries}
                ck_items: list[tuple[str, list[int]]] = []
                if len(covered_ids) < total_fs_vals:
                    ck_items.append(("1'b0", []))
                for idx, name in clk_out_entries:
                    ck_items.append((_ip_sig_expr(ir, name, "_o"), [idx]))
                if data_out_entries:
                    body.append(f"  logic {pl}_data_o;")
                    body.append("  always_comb begin")
                    body.append(f"    {pl}_data_o = 1'b0;")
                    body.append(f"    case ({fs_port})")
                    for f_idx, sig_name in data_out_entries:
                        body.append(f"      {fs_w}'d{f_idx}: {pl}_data_o = {_ip_sig_expr(ir, sig_name, '_o')};")
                    body.append("      default: ;")
                    body.append("    endcase")
                    body.append("  end")
                    ck_items.append((f"{pl}_data_o", [idx for idx, _ in data_out_entries]))
                _emit_ckmux_tree(body, ir, f"u_ckmux_{pl}", pl, ck_items, fs_port, fs_w, f"{pl}_core_o")
            else:
                body.append(f"  logic {pl}_mux_o;")
                body.append("  always_comb begin")
                body.append(f"    {pl}_mux_o = 1'b0;")
                body.append(f"    case ({fs_port})")
                for f_idx, sig_name in active:
                    attr = ir.signal_attrs.get(sig_name)
                    if attr and attr.dir in ("O", "IO"):
                        body.append(f"      {fs_w}'d{f_idx}: {pl}_mux_o = {_ip_sig_expr(ir, sig_name, '_o')};")
                body.append("      default: ;")
                body.append("    endcase")
                body.append("  end")
                body.append(f"  assign {pl}_core_o = {pl}_mux_o;")

            body.append(f"  logic {pl}_mux_oe, {pl}_mux_ie, {pl}_mux_od, {pl}_mux_vod;")
            body.append("  always_comb begin")
            body.append(f"    {pl}_mux_oe  = 1'b0;")
            body.append(f"    {pl}_mux_ie  = 1'b0;")
            body.append(f"    {pl}_mux_od  = 1'b0;")
            body.append(f"    {pl}_mux_vod = 1'b0;")
            body.append(f"    case ({fs_port})")
            for f_idx, sig_name in active:
                attr = ir.signal_attrs.get(sig_name)
                if not attr:
                    continue
                oe_pol = attr.oe_pol or ir.global_cfg.default_oe_pol
                if attr.dir == "O":
                    oe_s, ie_s = "1'b1", "1'b0"
                elif attr.dir == "I":
                    oe_s, ie_s = "1'b0", "1'b1"
                else:
                    oe_sig = _ip_sig_expr(ir, sig_name, "_oe")
                    oe_s = f"~{oe_sig}" if oe_pol == "low" else oe_sig
                    ie_s = "1'b1"
                od_s = "1'b1" if (attr.is_od and native_od) else "1'b0"
                vod_s = "1'b1" if (attr.is_od and not native_od) else "1'b0"
                body.append(
                    f"      {fs_w}'d{f_idx}: begin {pl}_mux_oe = {oe_s}; {pl}_mux_ie = {ie_s}; {pl}_mux_od = {od_s}; {pl}_mux_vod = {vod_s}; end"
                )
            body.append("      default: ;")
            body.append("    endcase")
            body.append("  end")
            body.append(f"  assign {pl}_core_od_en      = {pl}_mux_od;")
            body.append(f"  assign {pl}_core_virt_od_en = {pl}_mux_vod;")
            _append_ie_oe_ovr(body, ir, p, pl, warl_names, f"{pl}_mux_ie", f"{pl}_mux_oe", unused_inputs)

            for f_idx, sig_name in active:
                attr = ir.signal_attrs.get(sig_name)
                if attr and attr.dir in ("I", "IO"):
                    en_w = f"{pl}_{to_sv_ident(sig_name)}_en"
                    q_w = f"{to_sv_ident(sig_name)}_from_{pl}"
                    idle = attr.idle_val if attr.idle_val is not None else 0
                    body.append(f"  logic {en_w};")
                    body.append(f"  assign {en_w} = ({fs_port} == {fs_w}'d{f_idx}) & ~{pl}_core_in_iso & {pl}_core_ie;")
                    if sig_name not in clk_in_ckmux_sigs:
                        body.append(f"  logic {q_w};")
                        body.append(f"  assign {q_w} = {en_w} ? {pl}_core_c : 1'b{idle};")
                    in_sig_sources.setdefault(sig_name, []).append((en_w, q_w, pl, p.pad_name, f_idx))
                    pad_uses_c = True
                    pad_uses_in_iso = True

        if not pad_uses_c:
            unused_inputs.append(f"{pl}_core_c")
        if not pad_uses_in_iso:
            unused_inputs.append(f"{pl}_core_in_iso")
        body.append("")

    # Connect qualified inputs to IP ports (single-source direct or multi-source IN_MUX)
    body.append("  // ---- Input connections & IN_MUX ----")
    for sig_name in sorted(in_sig_sources.keys()):
        attr = ir.signal_attrs[sig_name]
        ip_in = _ip_sig_expr(ir, sig_name, "_i")
        srcs = in_sig_sources[sig_name]
        if len(srcs) == 1:
            en_w, q_w, pl, _, _ = srcs[0]
            if sig_name in clk_in_ckmux_sigs:
                sig_id = to_sv_ident(sig_name)
                idle = attr.idle_val if attr.idle_val is not None else 0
                _emit_ckmux_tree(
                    body,
                    ir,
                    f"u_ckmux_in_{sig_id}",
                    f"in_{sig_id}",
                    [(f"1'b{idle}", []), (f"{pl}_core_c", [0])],
                    en_w,
                    1,
                    ip_in,
                    custom_sel_terms={0: en_w},
                )
            else:
                body.append(f"  assign {ip_in} = {q_w};")
        else:
            im = ir.in_muxes.get(sig_name)
            idle = attr.idle_val if attr.idle_val is not None else 0
            if im and im.multi_src_mode == "REG_SEL":
                fld = ir.reg_layout.in_mux_reg.field_name.lower()
                sel_p = _cfg_port_name(ir, im.reg_name.lower(), fld)
                w = ceil_log2(len(im.sources))
                if im.is_clock and ir.tech.ckmux2 is not None:
                    sig_id = to_sv_ident(sig_name)
                    # Zero pre-comb gates on clock path: permanent 1'b{idle} leaf 0 + raw {pl}_core_c leaves
                    ck_items = [(f"1'b{idle}", [])]
                    custom_terms: dict[int, str] = {}
                    for idx, (en_w, _, pl, _, _) in enumerate(srcs):
                        ck_items.append((f"{pl}_core_c", [idx]))
                        custom_terms[idx] = f"(({sel_p} == {w}'d{idx}) & {en_w})"
                    _emit_ckmux_tree(
                        body,
                        ir,
                        f"u_ckmux_in_{sig_id}",
                        f"in_{sig_id}",
                        ck_items,
                        sel_p,
                        w,
                        ip_in,
                        custom_sel_terms=custom_terms,
                    )
                else:
                    body.append("  always_comb begin")
                    body.append(f"    {ip_in} = 1'b{idle};")
                    body.append(f"    case ({sel_p})")
                    for idx, (_, q_w, _, pname, _) in enumerate(srcs):
                        body.append(f"      {w}'d{idx}: {ip_in} = {q_w}; // {pname}")
                    body.append(f"      default: {ip_in} = 1'b{idle};")
                    body.append("    endcase")
                    body.append("  end")
            else:
                # PRI_ORDER: cascade by qualification enable en_w (NOT value comparison!)
                expr = f"1'b{idle}"
                for en_w, q_w, pl, _, _ in reversed(srcs):
                    unused_inputs.append(q_w)
                    expr = f"({en_w} ? {pl}_core_c : ({expr}))"
                body.append(f"  assign {ip_in} = {expr};")

    # Explicitly drive unmapped hole bits on packed input buses (zero UNDRIVEN)
    for base, (max_idx, mapped_idxs, idle_v) in sorted(pack_in_buses.items()):
        for k in range(max_idx + 1):
            if k not in mapped_idxs:
                body.append(f"  assign {base}_i[{k}] = 1'b{idle_v};")

    if unused_inputs:
        body.append("  logic _unused_ok;")
        body.append(f"  assign _unused_ok = &{{1'b0, {', '.join(unused_inputs)}}};")

    hdr = make_header(ir.spec_sha256, style="slash", extra_lines=[f"Domain: {dom.name} (zero tech dependency)"])
    return f"""{hdr}
`timescale 1ns/1ps

module {dom.core_module} (
{chr(10).join(ports)}
);

{chr(10).join(body)}

endmodule : {dom.core_module}
"""


def _append_ie_oe_ovr(
    body: list[str],
    ir: PinmuxIR,
    pad: Pad,
    pl: str,
    warl_names: set[str],
    raw_ie: str,
    raw_oe: str,
    unused_inputs: list[str],
) -> None:
    is_mode_entry = any(dm.dft_role == "MODE_ENTRY" for dm in pad.dft_mappings)
    if is_mode_entry:
        if "ie_ovr_en" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "ie_ovr_en"))
        if "ie_ovr_val" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "ie_ovr_val"))
        body.append(f"  assign {pl}_core_ie = 1'b1;")
        if raw_ie not in ("1'b0", "1'b1"):
            unused_inputs.append(raw_ie)
    elif "ie_ovr_en" in warl_names and "ie_ovr_val" in warl_names:
        en_p = _cfg_port_name(ir, pl, "ie_ovr_en")
        val_p = _cfg_port_name(ir, pl, "ie_ovr_val")
        body.append(f"  assign {pl}_core_ie = {en_p} ? {val_p} : ({raw_ie});")
    else:
        if "ie_ovr_en" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "ie_ovr_en"))
        if "ie_ovr_val" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "ie_ovr_val"))
        if pad.rst_ie in ("0", "1"):
            body.append(f"  assign {pl}_core_ie = 1'b{pad.rst_ie};")
            if raw_ie not in ("1'b0", "1'b1"):
                unused_inputs.append(raw_ie)
        else:
            body.append(f"  assign {pl}_core_ie = {raw_ie};")

    if is_mode_entry:
        if "oe_ovr_en" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "oe_ovr_en"))
        if "oe_ovr_val" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "oe_ovr_val"))
        body.append(f"  assign {pl}_core_oe = 1'b0;")
        if raw_oe not in ("1'b0", "1'b1"):
            unused_inputs.append(raw_oe)
    elif "oe_ovr_en" in warl_names and "oe_ovr_val" in warl_names:
        en_p = _cfg_port_name(ir, pl, "oe_ovr_en")
        val_p = _cfg_port_name(ir, pl, "oe_ovr_val")
        body.append(f"  assign {pl}_core_oe = {en_p} ? {val_p} : ({raw_oe});")
    else:
        if "oe_ovr_en" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "oe_ovr_en"))
        if "oe_ovr_val" in warl_names:
            unused_inputs.append(_cfg_port_name(ir, pl, "oe_ovr_val"))
        if pad.rst_oe in ("0", "1"):
            body.append(f"  assign {pl}_core_oe = 1'b{pad.rst_oe};")
            if raw_oe not in ("1'b0", "1'b1"):
                unused_inputs.append(raw_oe)
        else:
            body.append(f"  assign {pl}_core_oe = {raw_oe};")


def _emit_ckmux_tree(
    body: list[str],
    ir: PinmuxIR,
    inst_base: str,
    net_prefix: str,
    items: list[tuple[str, list[int]]],
    sel_port: str,
    sel_width: int,
    out_sig: str,
    custom_sel_terms: dict[int, str] | None = None,
) -> None:
    """Emit a balanced binary CKMUX tree with exact match expressions and leak-free fallback."""
    ck = ir.tech.ckmux2
    assert ck is not None
    p_i0 = ck.ports.get("i0", "I0")
    p_i1 = ck.ports.get("i1", "I1")
    p_sel = ck.ports.get("sel", "S")
    p_z = ck.ports.get("z", "Z")

    cur_items = list(items)
    stage = 0
    while len(cur_items) > 1:
        next_items: list[tuple[str, list[int]]] = []
        for idx in range(0, len(cur_items), 2):
            if idx + 1 < len(cur_items):
                sig0, ids0 = cur_items[idx]
                sig1, ids1 = cur_items[idx + 1]
                is_root = len(cur_items) == 2
                z_net = out_sig if is_root else f"{net_prefix}_ckmux_s{stage}_{idx}"
                if not is_root:
                    body.append(f"  logic {z_net};")
                inst = inst_base if is_root else f"{inst_base}_s{stage}_{idx}"
                if custom_sel_terms is not None:
                    sel_terms = [custom_sel_terms[i] for i in ids1]
                else:
                    sel_terms = [f"({sel_port} == {sel_width}'d{i})" for i in ids1]
                sel_expr = " | ".join(sel_terms) if len(sel_terms) > 1 else (sel_terms[0] if sel_terms else "1'b0")
                body.append(
                    f"  {ck.module} {inst} (.{p_i0}({sig0}), .{p_i1}({sig1}), .{p_sel}({sel_expr}), .{p_z}({z_net}));"
                )
                next_items.append((z_net, ids0 + ids1))
            else:
                next_items.append(cur_items[idx])
        cur_items = next_items
        stage += 1


def _emit_dft_bypass(design: ElaboratedDesign, dom: DomainInfo, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    pads = ir.get_domain_pads(dom.name)
    modes = ir.get_dft_modes_sorted()
    is_port_hook = ir.global_cfg.dft_bypass_gen == "port_hook"

    ports: list[str] = []
    unused_inputs: list[str] = []

    # DFT mode enable inputs (extract all individual identifiers from boolean Enable_Expr)
    ports.append("  // DFT mode enable inputs")
    en_idents: list[str] = []
    seen_en: set[str] = set()
    for m in modes:
        for ident in extract_expr_identifiers(m.enable_expr):
            if ident not in seen_en:
                seen_en.add(ident)
                en_idents.append(ident)
                ports.append(f"  input  logic       {ident},")

    # DFT pin signals
    dft_sig_ports: set[str] = set()
    dft_in_drivers: dict[str, list[tuple[int, str, str]]] = {}
    mode_pri = {m.mode_name: (m.priority, m.enable_expr) for m in modes}

    for p in pads:
        pl = p.reg_lower
        for dm in p.dft_mappings:
            if not dm.dft_sig:
                continue
            sn = to_sv_ident(dm.dft_sig)
            pri, expr = mode_pri.get(dm.mode_name, (0, "1'b0"))
            if dm.dft_role in ("SCAN_CLK", "SCAN_RST", "SCAN_IN", "MODE_ENTRY"):
                if sn not in dft_sig_ports:
                    ports.append(f"  output logic       {sn},")
                    dft_sig_ports.add(sn)
                dft_in_drivers.setdefault(sn, []).append((pri, expr, f"{pl}_pad_c"))
            elif dm.dft_role == "SCAN_OUT":
                if sn not in dft_sig_ports:
                    ports.append(f"  input  logic       {sn},")
                    dft_sig_ports.add(sn)
                    if is_port_hook:
                        unused_inputs.append(sn)
            elif dm.dft_role == "SCAN_BI":
                for suf, d in (("_i", "output"), ("_o", "input "), ("_oe", "input ")):
                    nm = f"{sn}{suf}"
                    if nm not in dft_sig_ports:
                        ports.append(f"  {d} logic       {nm},")
                        dft_sig_ports.add(nm)
                        if is_port_hook and d.strip() == "input":
                            unused_inputs.append(nm)
                dft_in_drivers.setdefault(f"{sn}_i", []).append((pri, expr, f"{pl}_pad_c"))

    hold_ctrls = sorted({to_sv_ident(p.hold_ctrl) for p in pads if p.hold_ctrl})
    for hc in hold_ctrls:
        ports.append(f"  input  logic       {hc},")

    for p in pads:
        pl = p.reg_lower
        ports.append(f"  // Pad {p.pad_name}")
        ports.append(f"  input  logic       {pl}_core_o,")
        ports.append(f"  output logic       {pl}_core_c,")
        ports.append(f"  input  logic       {pl}_core_oe,")
        ports.append(f"  input  logic       {pl}_core_ie,")
        ports.append(f"  input  logic       {pl}_core_od_en,")
        ports.append(f"  input  logic       {pl}_core_virt_od_en,")
        ports.append(f"  input  logic       {pl}_core_ana_en,")
        ports.append(f"  input  logic [1:0] {pl}_core_pull,")
        ports.append(f"  input  logic [2:0] {pl}_core_ds,")
        ports.append(f"  input  logic       {pl}_core_smt,")
        ports.append(f"  input  logic       {pl}_core_sr,")
        ports.append(f"  input  logic [2:0] {pl}_core_sleep_mode,")
        ports.append(f"  output logic       {pl}_core_in_iso,")
        ports.append(f"  output logic       {pl}_pad_o,")
        ports.append(f"  input  logic       {pl}_pad_c,")
        ports.append(f"  output logic       {pl}_pad_oe,")
        ports.append(f"  output logic       {pl}_pad_ie,")
        ports.append(f"  output logic       {pl}_pad_od_en,")
        ports.append(f"  output logic       {pl}_pad_virt_od_en,")
        ports.append(f"  output logic       {pl}_pad_ana_en,")
        ports.append(f"  output logic [1:0] {pl}_pad_pull,")
        ports.append(f"  output logic [2:0] {pl}_pad_ds,")
        ports.append(f"  output logic       {pl}_pad_smt,")
        ports.append(f"  output logic       {pl}_pad_sr,")
        if design.pad_by_name[p.pad_name].has_hw_hold:
            ports.append(f"  output logic       {pl}_pad_hold_en,")
        if design.pad_by_name[p.pad_name].needs_soft_ret:
            ports.append(f"  output logic       {pl}_soft_hold_en,")
        if not p.hold_ctrl:
            unused_inputs.append(f"{pl}_core_sleep_mode")

    _strip_last_comma(ports)

    body: list[str] = []
    if is_port_hook:
        body.append("  // port_hook mode: replace DFT routing only. Preserve sleep and safety interlocks.")
        unused_inputs.extend(en_idents)
        for p in pads:
            _emit_dft_pad_logic(design, body, p, [])
        # Emit single driver per dft_in signal (avoid MULTIDRIVEN)
        for sn, drv_list in sorted(dft_in_drivers.items()):
            uniq_pads = list(dict.fromkeys(pad_c for _, _, pad_c in drv_list))
            body.append(f"  assign {sn} = {uniq_pads[0]};")
    else:
        # Emit single-pad pure passthrough OR multi-pad priority mux for each dft_in signal
        for sn, drv_list in sorted(dft_in_drivers.items()):
            uniq_pads = list(dict.fromkeys(pad_c for _, _, pad_c in drv_list))
            if len(uniq_pads) == 1:
                body.append(f"  assign {sn} = {uniq_pads[0]}; // direct zero-comb passthrough")
            else:
                sorted_drvs = sorted(drv_list, key=lambda x: -x[0])
                body.append("  always_comb begin")
                body.append(f"    {sn} = 1'b0;")
                for idx, (_, expr, pad_c) in enumerate(sorted_drvs):
                    kw = "if" if idx == 0 else "else if"
                    body.append(f"    {kw} ({expr}) {sn} = {pad_c};")
                body.append("  end")
        if dft_in_drivers:
            body.append("")

        for p in pads:
            _emit_dft_pad_logic(design, body, p, modes)

        if not pads:
            unused_inputs.extend(en_idents)

    if unused_inputs:
        uniq_u = list(dict.fromkeys(unused_inputs))
        body.append("  logic _unused_ok;")
        body.append(f"  assign _unused_ok = &{{1'b0, {', '.join(uniq_u)}}};")

    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=[f"Domain: {dom.name}", f"DFT bypass mode: {ir.global_cfg.dft_bypass_gen}"],
    )
    pragma = '(* dont_touch = "true" *) ' if is_port_hook else ""
    return f"""{hdr}
`timescale 1ns/1ps

{pragma}module {dom.dft_bypass_module} (
{chr(10).join(ports)}
);

{chr(10).join(body)}

endmodule : {dom.dft_bypass_module}
"""


def _emit_dft_pad_logic(design: ElaboratedDesign, body: list[str], p: Pad, modes: list[DftMode]) -> None:
    pl = p.reg_lower
    rp = design.pad_by_name[p.pad_name]
    ds_enc = rp.ds_encode
    has_hw_hold = rp.has_hw_hold
    has_soft_ret = rp.needs_soft_ret

    body.append(f"  // ---- Pad {p.pad_name} ----")
    body.append(f"  assign {pl}_core_c = {pl}_pad_c;")

    body.append(
        f"  logic {pl}_pre_o, {pl}_pre_oe, {pl}_pre_ie, {pl}_pre_od, {pl}_pre_vod, {pl}_pre_ana, {pl}_pre_smt, {pl}_pre_sr, {pl}_pre_in_iso;"
    )
    body.append(f"  logic [1:0] {pl}_pre_pull;")
    body.append(f"  logic [2:0] {pl}_pre_ds;")
    if has_hw_hold:
        body.append(f"  logic {pl}_pre_hold;")
    if has_soft_ret:
        body.append(f"  logic {pl}_pre_soft_hold;")
    body.append("  always_comb begin")
    body.append(f"    {pl}_pre_o      = {pl}_core_o;")
    body.append(f"    {pl}_pre_oe     = {pl}_core_oe;")
    body.append(f"    {pl}_pre_ie     = {pl}_core_ie;")
    body.append(f"    {pl}_pre_od     = {pl}_core_od_en;")
    body.append(f"    {pl}_pre_vod    = {pl}_core_virt_od_en;")
    body.append(f"    {pl}_pre_ana    = {pl}_core_ana_en;")
    body.append(f"    {pl}_pre_pull   = {pl}_core_pull;")
    body.append(f"    {pl}_pre_ds     = {pl}_core_ds;")
    body.append(f"    {pl}_pre_smt    = {pl}_core_smt;")
    body.append(f"    {pl}_pre_sr     = {pl}_core_sr;")
    body.append(f"    {pl}_pre_in_iso = 1'b0;")
    if has_hw_hold:
        body.append(f"    {pl}_pre_hold   = 1'b0;")
    if has_soft_ret:
        body.append(f"    {pl}_pre_soft_hold = 1'b0;")

    # Stage 3: Dynamic SLEEP_MODE handling driven by CSR/static sleep_mode
    if p.hold_ctrl:
        hc = to_sv_ident(p.hold_ctrl)
        body.append(f"    if ({hc}) begin")
        body.append(f"      case ({pl}_core_sleep_mode)")
        body.append(
            f"        3'd1: begin {pl}_pre_o = 1'b0; {pl}_pre_oe = 1'b1; {pl}_pre_ie = 1'b0; {pl}_pre_in_iso = 1'b1; {pl}_pre_od = 1'b0; {pl}_pre_vod = 1'b0; end // TIE0"
        )
        tie1_oe = 0 if rp.od_capable else 1
        body.append(
            f"        3'd2: begin {pl}_pre_o = 1'b1; {pl}_pre_oe = 1'b{tie1_oe}; {pl}_pre_ie = 1'b0; {pl}_pre_in_iso = 1'b1; {pl}_pre_od = 1'b0; {pl}_pre_vod = 1'b0; end // TIE1"
        )
        body.append(f"        3'd3: begin {pl}_pre_oe = 1'b0; {pl}_pre_ie = 1'b0; {pl}_pre_in_iso = 1'b1; end // HIGHZ")
        if has_hw_hold:
            body.append(f"        3'd4: begin {pl}_pre_hold = 1'b1; end // KEEP (hw RTE)")
        elif has_soft_ret:
            body.append(f"        3'd4: begin {pl}_pre_soft_hold = 1'b1; end // KEEP (soft pinmux_ret_aon)")
        else:
            body.append("        3'd4: ; // KEEP")
        body.append("        default: ;")
        body.append("      endcase")
        body.append("    end")

    # Stage 4: DFT priority arbitration (overrides sleep hold, hw RTE & soft retention!)
    dm_by_mode: dict[str, DftPinMap] = {dm.mode_name: dm for dm in p.dft_mappings}
    is_mode_entry_pad = any(dm.dft_role == "MODE_ENTRY" for dm in p.dft_mappings)
    if modes:
        for idx, m in enumerate(modes):
            kw = "if" if idx == 0 else "else if"
            body.append(f"    {kw} ({m.enable_expr}) begin // {m.mode_name} (pri={m.priority})")
            branch_start = len(body)
            dm = dm_by_mode.get(m.mode_name)
            if dm:
                body.append(f"      {pl}_pre_in_iso = 1'b1;")
                if has_hw_hold:
                    body.append(f"      {pl}_pre_hold   = 1'b0;")
                if has_soft_ret:
                    body.append(f"      {pl}_pre_soft_hold = 1'b0;")
                role = dm.dft_role
                defaults = _ROLE_DEFAULTS.get(role, {})
                sn = to_sv_ident(dm.dft_sig) if dm.dft_sig else ""
                if role == "SCAN_OUT" and sn:
                    body.append(f"      {pl}_pre_o   = {sn};")
                elif role == "SCAN_BI" and sn:
                    body.append(f"      {pl}_pre_o   = {sn}_o;")
                    body.append(f"      {pl}_pre_oe  = {sn}_oe;")
                if "ie" in defaults:
                    body.append(f"      {pl}_pre_ie  = {defaults['ie']};")
                if "oe" in defaults and defaults["oe"] != "sig_oe":
                    body.append(f"      {pl}_pre_oe  = {defaults['oe']};")
                if "od" in defaults:
                    body.append(f"      {pl}_pre_od  = {defaults['od']};")
                    body.append(f"      {pl}_pre_vod = {defaults['od']};")
                if "ana" in defaults:
                    body.append(f"      {pl}_pre_ana = {defaults['ana']};")
                if "smt" in defaults:
                    body.append(f"      {pl}_pre_smt = {defaults['smt']};")
                for ov_k, ov_v in sorted(dm.attr_override.items()):
                    if ov_k == "PULL" and ov_v.upper() in PULL_ENCODE:
                        body.append(f"      {pl}_pre_pull = 2'd{PULL_ENCODE[ov_v.upper()]}; // {ov_v.upper()}")
                    elif ov_k == "DS" and ov_v in ds_enc:
                        body.append(f"      {pl}_pre_ds   = 3'd{parse_int_auto(ds_enc[ov_v], 0)}; // {ov_v}")
                    elif ov_k == "SMT":
                        body.append(f"      {pl}_pre_smt  = 1'b{1 if ov_v.upper() in ('1', 'Y', 'TRUE') else 0};")
                    elif ov_k == "SR" and ov_v.upper() in SLEW_ENCODE:
                        body.append(f"      {pl}_pre_sr   = 1'b{SLEW_ENCODE[ov_v.upper()]}; // {ov_v.upper()}")
                    elif ov_k == "IE":
                        body.append(f"      {pl}_pre_ie   = 1'b{1 if ov_v.upper() in ('1', 'Y', 'TRUE') else 0};")
                    elif ov_k == "OE":
                        body.append(f"      {pl}_pre_oe   = 1'b{1 if ov_v.upper() in ('1', 'Y', 'TRUE') else 0};")
            elif is_mode_entry_pad:
                body.append(f"      {pl}_pre_in_iso = 1'b1;")
                if has_hw_hold:
                    body.append(f"      {pl}_pre_hold   = 1'b0;")
                if has_soft_ret:
                    body.append(f"      {pl}_pre_soft_hold = 1'b0;")
                body.append(f"      {pl}_pre_ie  = 1'b1; // MODE_ENTRY exempt")
                body.append(f"      {pl}_pre_oe  = 1'b0;")
                body.append(f"      {pl}_pre_od  = 1'b0;")
                body.append(f"      {pl}_pre_vod = 1'b0;")
                body.append(f"      {pl}_pre_ana = 1'b0;")
            else:
                pol = m.unused_pad_policy
                if pol == "OE0_IE0_PULL_NONE":
                    body.append(f"      {pl}_pre_in_iso = 1'b1;")
                    if has_hw_hold:
                        body.append(f"      {pl}_pre_hold   = 1'b0;")
                    if has_soft_ret:
                        body.append(f"      {pl}_pre_soft_hold = 1'b0;")
                    body.append(f"      {pl}_pre_oe   = 1'b0;")
                    body.append(f"      {pl}_pre_ie   = 1'b0;")
                    body.append(f"      {pl}_pre_pull = 2'd0;")
                elif pol == "OE0_IE0_KEEP_PULL":
                    body.append(f"      {pl}_pre_in_iso = 1'b1;")
                    if has_hw_hold:
                        body.append(f"      {pl}_pre_hold   = 1'b0;")
                    if has_soft_ret:
                        body.append(f"      {pl}_pre_soft_hold = 1'b0;")
                    body.append(f"      {pl}_pre_oe   = 1'b0;")
                    body.append(f"      {pl}_pre_ie   = 1'b0;")
                elif pol == "FUNC_HOLD":
                    if has_hw_hold:
                        body.append(f"      {pl}_pre_hold = 1'b1;")
                    if has_soft_ret:
                        body.append(f"      {pl}_pre_soft_hold = 1'b1;")
                elif pol == "FUNC_KEEP":
                    if has_hw_hold:
                        body.append(f"      {pl}_pre_hold = 1'b0;")
                    if has_soft_ret:
                        body.append(f"      {pl}_pre_soft_hold = 1'b0;")
                if m.force_ana_off and p.pad_kind == "ANA_MIXED":
                    body.append(f"      {pl}_pre_ana  = 1'b0;")
            if len(body) == branch_start:
                body.append("      ; // no-op")
            body.append("    end")
    if is_mode_entry_pad:
        body.append(f"    {pl}_pre_ie = 1'b1; {pl}_pre_oe = 1'b0; {pl}_pre_ana = 1'b0; // MODE_ENTRY always listening")
        body.append(f"    {pl}_pre_od = 1'b0; {pl}_pre_vod = 1'b0;")
        if has_hw_hold:
            body.append(f"    {pl}_pre_hold = 1'b0;")
        if has_soft_ret:
            body.append(f"    {pl}_pre_soft_hold = 1'b0;")
    body.append("  end")

    # Stage 5: Analog anti-shoot-through hardware interlock (unconditional)
    body.append(f"  assign {pl}_core_in_iso    = {pl}_pre_in_iso | {pl}_pre_ana;")
    body.append(f"  assign {pl}_pad_ana_en     = {pl}_pre_ana;")
    body.append(f"  assign {pl}_pad_ie         = {pl}_pre_ana ? 1'b0 : {pl}_pre_ie;")
    body.append(f"  assign {pl}_pad_oe         = {pl}_pre_ana ? 1'b0 : {pl}_pre_oe;")
    body.append(f"  assign {pl}_pad_pull       = {pl}_pre_ana ? 2'd0 : {pl}_pre_pull;")
    body.append(f"  assign {pl}_pad_od_en      = {pl}_pre_ana ? 1'b0 : {pl}_pre_od;")
    body.append(f"  assign {pl}_pad_virt_od_en = {pl}_pre_ana ? 1'b0 : {pl}_pre_vod;")
    body.append(f"  assign {pl}_pad_o          = {pl}_pre_o;")
    body.append(f"  assign {pl}_pad_ds         = {pl}_pre_ds;")
    body.append(f"  assign {pl}_pad_smt        = {pl}_pre_smt;")
    body.append(f"  assign {pl}_pad_sr         = {pl}_pre_sr;")
    if has_hw_hold:
        body.append(f"  assign {pl}_pad_hold_en    = {pl}_pre_hold;")
    if has_soft_ret:
        body.append(f"  assign {pl}_soft_hold_en   = {pl}_pre_soft_hold;")
    body.append("")


def _emit_ret_aon(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    """Freeze final controls before ISO. A soft KEEP closes immediately at hold."""
    hdr = make_header(
        ir.spec_sha256, style="slash", extra_lines=["Always-on pad controls: DFT -> ISO -> pinmux_ret_aon -> padring"]
    )
    ports = ["  input logic clk,", "  input logic rst_n,"]
    body = [
        "  // clk retained for interface compatibility. Observe latch setup/hold at each gate.",
        "  logic _unused_ok;",
        "  assign _unused_ok = &{1'b0,clk};",
    ]
    for save in sorted({p.save_port for p in design.pads if p.save_port}):
        ports.append(f"  input logic {save},")
    for rp in design.pads:
        if not rp.needs_aon_stage:
            continue
        pl = rp.reg_lower
        fields = {
            "o": "",
            "oe": "",
            "ie": "",
            "od_en": "",
            "virt_od_en": "",
            "ana_en": "",
            "pull": "[1:0]",
            "ds": "[2:0]",
            "smt": "",
            "sr": "",
        }
        gates = [rp.save_port] if rp.save_port else []
        if rp.needs_soft_ret:
            ports.append(f"  input logic {pl}_soft_hold_en,")
            gates.append(f"{pl}_soft_hold_en")
        if rp.has_hw_hold:
            fields["hold_en"] = ""
        if rp.emulate_rte:
            gates.append(f"{pl}_in_hold_en")
        for name, width in fields.items():
            ports.extend([f"  input logic {width} {pl}_in_{name},", f"  output logic {width} {pl}_out_{name},"])
        # RTE itself is data, frozen by PMU save independently of the emulated KEEP gate.
        if rp.emulate_rte:
            del fields["hold_en"]
            if rp.save_port:
                body.extend(
                    [
                        "  /* verilator lint_off COMBDLY */",
                        "  always_latch begin",
                        f"    if (!rst_n) {pl}_out_hold_en <= 1'b0;",
                        f"    else if (!{rp.save_port}) {pl}_out_hold_en <= {pl}_in_hold_en;",
                        "  end",
                        "  /* verilator lint_on COMBDLY */",
                    ]
                )
            else:
                body.append(f"  assign {pl}_out_hold_en = {pl}_in_hold_en;")
        outputs = ", ".join(f"{pl}_out_{name}" for name in fields)
        inputs = ", ".join(f"{pl}_in_{name}" for name in fields)
        block = " || ".join(gates)
        # Preserve each pad's safe reset electrical state during POR (pull/ds/smt/sr/ie/ana_en).
        fb = rp.static_fallbacks
        if rp.is_ana_active_at_reset:
            por = {
                "ana_en": "1'b1",
                "pull": "2'd0",
                "ds": fb.get("ds", "3'd0"),
                "smt": fb.get("smt", "1'b0"),
                "sr": fb.get("sr", "1'b0"),
            }
        else:
            por = {
                "ana_en": "1'b0",
                "ie": "1'b1" if rp.input_on_reset else "1'b0",
                "pull": fb.get("pull", "2'd0"),
                "ds": fb.get("ds", "3'd0"),
                "smt": fb.get("smt", "1'b0"),
                "sr": fb.get("sr", "1'b0"),
            }
        reset = "{" + ", ".join(por.get(key, "1'b0") for key in fields) + "}"
        body.extend(
            [
                "  /* verilator lint_off COMBDLY */",
                "  always_latch begin",
                f"    if (!rst_n) {{{outputs}}} <= {reset};",
                f"    else if (!({block})) {{{outputs}}} <= {{{inputs}}};",
                "  end",
                "  /* verilator lint_on COMBDLY */",
            ]
        )
    _strip_last_comma(ports)
    return f"""{hdr}
`timescale 1ns/1ps

module pinmux_ret_aon (
{chr(10).join(ports)}
);

{chr(10).join(body)}

endmodule : pinmux_ret_aon
"""


def _emit_padring_body(
    design: ElaboratedDesign,
    pads: list[Pad],
    *,
    side_filter: str | None = None,
    ir: PinmuxIR | None = None,
) -> tuple[list[str], list[str]]:
    ir = ir if ir is not None else design.ir
    ports: list[str] = []
    body: list[str] = []
    unused_inputs: list[str] = []
    is_fpga = ir.tech.target == "fpga"

    # Resolve POC net port/wire roles for this module scope
    poc_lookup: dict[tuple[str, str], BankPocNet] = {}
    for bnet in _collect_all_poc_nets(ir):
        poc_lookup[(bnet.io_bank, bnet.net_suffix)] = bnet
        has_internal_drv = ir.global_cfg.pg_in_rtl and _poc_has_rtl_driver(ir, bnet)
        if bnet.sink_count == 0 and not has_internal_drv:
            continue
        drv_side, sink_sides = _poc_net_sides(ir, bnet)
        all_sides = sink_sides | ({drv_side} if drv_side else set())
        if side_filter is None:
            # Flat padring
            if not has_internal_drv:
                if bnet.sink_count > 0:
                    ports.append(f"  input  wire        {bnet.net_name},")
            else:
                body.append(f"  wire {bnet.net_name};")
                if bnet.sink_count == 0:
                    unused_inputs.append(bnet.net_name)
        else:
            if side_filter not in all_sides:
                continue
            cross_side = len(all_sides) > 1
            if not has_internal_drv:
                if side_filter in sink_sides:
                    ports.append(f"  input  wire        {bnet.net_name},")
            else:
                if cross_side:
                    if side_filter == drv_side:
                        ports.append(f"  output wire        {bnet.net_name},")
                    else:
                        ports.append(f"  input  wire        {bnet.net_name},")
                else:
                    body.append(f"  wire {bnet.net_name};")
                    if bnet.sink_count == 0:
                        unused_inputs.append(bnet.net_name)

    # Emit unique dynamic dual-voltage VSEL / MS input ports for this padring scope
    seen_vsel: set[str] = set()
    for p in pads:
        rp_v = design.pad_by_name[p.pad_name]
        if (
            rp_v.vsel_signal
            and not rp_v.is_dual_pad_secondary
            and rp_v.effective_module
            and not (p.pad_kind == "ANA_CELL" and is_fpga and ir.tech.fpga_analog_mode == "omit")
            and rp_v.vsel_signal not in seen_vsel
        ):
            seen_vsel.add(rp_v.vsel_signal)
            ports.append(f"  input  logic       {rp_v.vsel_signal},")

    for p in pads:
        pl = p.reg_lower
        rp = design.pad_by_name[p.pad_name]
        eff_mod = rp.effective_module
        if p.pad_kind == "ANA_DIRECT":
            # ANA_DIRECT is wired directly at chip_top (no isolated ports in padring)
            body.append(f"  // ANA_DIRECT {p.pad_name} <-> {p.analog_sig} (direct wire at chip_top; no padring port)")
            continue

        if rp.is_dual_pad_secondary:
            if not (p.pad_kind == "ANA_CELL" and is_fpga and ir.tech.fpga_analog_mode == "omit"):
                ports.append(f"  inout  wire        {p.pad_name},")
                body.append(f"  // Dual-pad secondary {p.pad_name} (instantiated via primary {rp.dual_pad_partner})")
            continue

        if p.pad_kind == "ANA_CELL":
            if is_fpga and ir.tech.fpga_analog_mode == "omit":
                continue
            cell_def = ir.tech.io_cells.get(p.cell_type)
            ports.append(f"  inout  wire        {p.pad_name},")
            ports.append(f"  inout  wire        {p.analog_sig},")
            if cell_def and eff_mod:
                aio_p = cell_def.analog.get("aio_port") or "AIO"
                if cell_def.dual_pad:
                    pp = cell_def.port_name("pad_p") or "PADP"
                    pn = cell_def.port_name("pad_n") or "PADN"
                    conns_a = [
                        f".{pp}({p.pad_name})",
                        f".{pn}({rp.dual_pad_partner})",
                        f".{aio_p}({p.analog_sig})",
                    ]
                else:
                    pad_p = cell_def.port_name("pad") or "PAD"
                    conns_a = [f".{pad_p}({p.pad_name})", f".{aio_p}({p.analog_sig})"]
                if rp.vsel_signal and cell_def.port_name("vsel"):
                    v_expr = f"~{rp.vsel_signal}" if cell_def.port_active("vsel") == "low" else rp.vsel_signal
                    conns_a.append(f".{cell_def.port_name('vsel')}({v_expr})")
                for sink, suffix in sorted(cell_def.bank_net_sinks.items()):
                    bnet = poc_lookup.get((p.io_bank, suffix))
                    if bnet is not None:
                        conns_a.append(f".{sink}({bnet.net_name})")
                for tpin, tval in sorted(cell_def.tie_offs.items()):
                    conns_a.append(f".{tpin}({tval})")
                body.append(f"  {eff_mod} u_{pl} ({', '.join(conns_a)});")
            else:
                body.append(f"  // ANA_CELL stub for {p.pad_name} ({p.analog_sig})")
                unused_inputs.extend([p.pad_name, p.analog_sig])
                if cell_def and cell_def.dual_pad and rp.dual_pad_partner:
                    unused_inputs.append(rp.dual_pad_partner)
            continue

        if p.is_phys_pad:
            if not ir.global_cfg.pg_in_rtl:
                continue
            pc = ir.tech.phys_cells.get(p.cell_type)
            if not pc or not eff_mod:
                continue
            conns: list[str] = []
            if p.pad_kind == "POC":
                for drv_pin, net_suffix in sorted(pc.bank_net_drivers.items()):
                    bnet_opt = poc_lookup.get((p.io_bank, net_suffix))
                    if bnet_opt:
                        conns.append(f".{drv_pin}({bnet_opt.net_name})")
            body.append(f"  {eff_mod} u_{pl} ({', '.join(conns)});")
            continue

        # DIGITAL or ANA_MIXED
        cell_def = ir.tech.io_cells.get(p.cell_type)
        has_hw_hold = rp.has_hw_hold
        ports.append(f"  inout  wire        {p.pad_name},")
        if p.pad_kind == "ANA_MIXED" and p.analog_sig and not (is_fpga and ir.tech.fpga_analog_mode == "omit"):
            ports.append(f"  inout  wire        {p.analog_sig},")
        ports.append(f"  input  logic       {pl}_pad_o,")
        ports.append(f"  output logic       {pl}_pad_c,")
        ports.append(f"  input  logic       {pl}_pad_oe,")
        ports.append(f"  input  logic       {pl}_pad_ie,")
        ports.append(f"  input  logic       {pl}_pad_od_en,")
        ports.append(f"  input  logic       {pl}_pad_virt_od_en,")
        ports.append(f"  input  logic       {pl}_pad_ana_en,")
        ports.append(f"  input  logic [1:0] {pl}_pad_pull,")
        ports.append(f"  input  logic [2:0] {pl}_pad_ds,")
        ports.append(f"  input  logic       {pl}_pad_smt,")
        ports.append(f"  input  logic       {pl}_pad_sr,")
        if has_hw_hold:
            ports.append(f"  input  logic       {pl}_pad_hold_en,")

        if not cell_def or not eff_mod:
            body.append(f"  // Unmapped cell {p.cell_type} for {p.pad_name}")
            body.append(f"  assign {pl}_pad_c = 1'b0;")
            unused_inputs.extend(
                [
                    p.pad_name,
                    f"{pl}_pad_o",
                    f"{pl}_pad_oe",
                    f"{pl}_pad_ie",
                    f"{pl}_pad_od_en",
                    f"{pl}_pad_virt_od_en",
                    f"{pl}_pad_ana_en",
                    f"{pl}_pad_pull",
                    f"{pl}_pad_ds",
                    f"{pl}_pad_smt",
                    f"{pl}_pad_sr",
                ]
            )
            if p.pad_kind == "ANA_MIXED" and p.analog_sig and not (is_fpga and ir.tech.fpga_analog_mode == "omit"):
                unused_inputs.append(p.analog_sig)
            if cell_def and cell_def.dual_pad and rp.dual_pad_partner:
                unused_inputs.append(rp.dual_pad_partner)
            if has_hw_hold:
                unused_inputs.append(f"{pl}_pad_hold_en")
            continue

        body.append(f"  // ---- {p.pad_name} ({eff_mod}) ----")
        has_i_or_oe = bool(cell_def.port_name("i") or cell_def.port_name("oe"))
        if has_i_or_oe:
            body.append(f"  logic {pl}_cell_i, {pl}_cell_oe;")
            body.append(f"  assign {pl}_cell_i  = {pl}_pad_virt_od_en ? 1'b0 : {pl}_pad_o;")
            body.append(f"  assign {pl}_cell_oe = {pl}_pad_virt_od_en ? ({pl}_pad_oe & ~{pl}_pad_o) : {pl}_pad_oe;")
        else:
            unused_inputs.extend([f"{pl}_pad_o", f"{pl}_pad_oe", f"{pl}_pad_virt_od_en"])

        conns = []
        if cell_def.dual_pad:
            pp = cell_def.port_name("pad_p") or "PADP"
            pn = cell_def.port_name("pad_n") or "PADN"
            conns.append(f".{pp}({p.pad_name})")
            conns.append(f".{pn}({rp.dual_pad_partner})")
        else:
            pad_port = cell_def.port_name("pad") or "PAD"
            conns.append(f".{pad_port}({p.pad_name})")

        if cell_def.port_name("i"):
            i_expr = f"~{pl}_cell_i" if cell_def.port_active("i") == "low" else f"{pl}_cell_i"
            conns.append(f".{cell_def.port_name('i')}({i_expr})")
        elif has_i_or_oe:
            unused_inputs.append(f"{pl}_cell_i")

        if cell_def.port_name("c"):
            if cell_def.port_active("c") == "low":
                body.append(f"  logic {pl}_cell_c_n;")
                conns.append(f".{cell_def.port_name('c')}({pl}_cell_c_n)")
                body.append(f"  assign {pl}_pad_c = ~{pl}_cell_c_n;")
            else:
                conns.append(f".{cell_def.port_name('c')}({pl}_pad_c)")
        else:
            body.append(f"  assign {pl}_pad_c = 1'b0;")

        if cell_def.port_name("oe"):
            oe_expr = f"~{pl}_cell_oe" if cell_def.port_active("oe") == "low" else f"{pl}_cell_oe"
            conns.append(f".{cell_def.port_name('oe')}({oe_expr})")
        elif has_i_or_oe:
            unused_inputs.append(f"{pl}_cell_oe")

        if cell_def.port_name("ie"):
            ie_expr = f"~{pl}_pad_ie" if cell_def.port_active("ie") == "low" else f"{pl}_pad_ie"
            conns.append(f".{cell_def.port_name('ie')}({ie_expr})")
        else:
            unused_inputs.append(f"{pl}_pad_ie")

        if cell_def.port_name("od"):
            od_expr = f"~{pl}_pad_od_en" if cell_def.port_active("od") == "low" else f"{pl}_pad_od_en"
            conns.append(f".{cell_def.port_name('od')}({od_expr})")
        else:
            unused_inputs.append(f"{pl}_pad_od_en")

        if cell_def.port_name("smt"):
            smt_expr = f"~{pl}_pad_smt" if cell_def.port_active("smt") == "low" else f"{pl}_pad_smt"
            conns.append(f".{cell_def.port_name('smt')}({smt_expr})")
        else:
            unused_inputs.append(f"{pl}_pad_smt")

        if cell_def.port_name("sr"):
            slew_enc = cell_def.encode.get("slew") or {}
            if "SLOW" in slew_enc or "FAST" in slew_enc:
                slow_lit = slew_enc.get("SLOW", "1'b0")
                fast_lit = slew_enc.get("FAST", "1'b1")
                body.append(f"  logic {pl}_sr_enc;")
                body.append(f"  assign {pl}_sr_enc = {pl}_pad_sr ? {fast_lit} : {slow_lit};")
                conns.append(f".{cell_def.port_name('sr')}({pl}_sr_enc)")
            else:
                sr_expr = f"~{pl}_pad_sr" if cell_def.port_active("sr") == "low" else f"{pl}_pad_sr"
                conns.append(f".{cell_def.port_name('sr')}({sr_expr})")
        else:
            unused_inputs.append(f"{pl}_pad_sr")

        ds_ports = cell_def.ports.get("ds_ports") or []
        if ds_ports:
            dw = len(ds_ports)
            for idx, dp_name in enumerate(ds_ports):
                bit_idx = dw - 1 - idx
                conns.append(f".{dp_name}({pl}_pad_ds[{bit_idx}])")
            if dw < 3:
                unused_inputs.append(f"{pl}_pad_ds[2:{dw}]")
        elif cell_def.port_name("ds"):
            dw = cell_def.port_width("ds")
            ds_slice = f"{pl}_pad_ds[{dw - 1}:0]" if dw > 1 else f"{pl}_pad_ds[0]"
            conns.append(f".{cell_def.port_name('ds')}({ds_slice})")
            if dw < 3:
                unused_inputs.append(f"{pl}_pad_ds[2:{dw}]")
        else:
            unused_inputs.append(f"{pl}_pad_ds")

        if rp.vsel_signal and cell_def.port_name("vsel"):
            v_expr = f"~{rp.vsel_signal}" if cell_def.port_active("vsel") == "low" else rp.vsel_signal
            conns.append(f".{cell_def.port_name('vsel')}({v_expr})")

        pull_ports = cell_def.ports.get("pull_ports") or []
        if pull_ports:
            p_enc = cell_def.encode.get("pull") or {}
            none_lit = p_enc.get("NONE", f"{len(pull_ports)}'b" + "0" * len(pull_ports))
            pu_lit = p_enc.get("PU", none_lit)
            pd_lit = p_enc.get("PD", none_lit)
            bw = len(pull_ports)
            body.append(f"  logic [{bw - 1}:0] {pl}_pull_enc;")
            body.append("  always_comb begin")
            body.append(f"    case ({pl}_pad_pull)")
            body.append(f"      2'd1:    {pl}_pull_enc = {pu_lit}; // PU")
            body.append(f"      2'd2:    {pl}_pull_enc = {pd_lit}; // PD")
            if "KEEPER" in p_enc:
                body.append(f"      2'd3:    {pl}_pull_enc = {p_enc['KEEPER']}; // KEEPER")
            body.append(f"      default: {pl}_pull_enc = {none_lit}; // NONE")
            body.append("    endcase")
            body.append("  end")
            for idx, pp_name in enumerate(pull_ports):
                bit_idx = len(pull_ports) - 1 - idx
                conns.append(f".{pp_name}({pl}_pull_enc[{bit_idx}])")
        else:
            unused_inputs.append(f"{pl}_pad_pull")

        if rp.phys_hold_port:
            if has_hw_hold:
                h_expr = f"~{pl}_pad_hold_en" if rp.phys_hold_active == "low" else f"{pl}_pad_hold_en"
            else:
                h_expr = "1'b1" if rp.phys_hold_active == "low" else "1'b0"
            conns.append(f".{rp.phys_hold_port}({h_expr})")
        elif has_hw_hold:
            unused_inputs.append(f"{pl}_pad_hold_en")

        ana_en_used = False
        if p.pad_kind == "ANA_MIXED":
            ana_cfg = cell_def.analog or {}
            aio_p = ana_cfg.get("aio_port")
            if aio_p and p.analog_sig and not (is_fpga and ir.tech.fpga_analog_mode == "omit"):
                conns.append(f".{aio_p}({p.analog_sig})")
            elif p.analog_sig and not (is_fpga and ir.tech.fpga_analog_mode == "omit"):
                unused_inputs.append(p.analog_sig)
            sw_en = ana_cfg.get("sw_en_port")
            if isinstance(sw_en, dict) and sw_en.get("name"):
                sw_expr = f"~{pl}_pad_ana_en" if sw_en.get("active") == "low" else f"{pl}_pad_ana_en"
                conns.append(f".{sw_en['name']}({sw_expr})")
                ana_en_used = True
        if not ana_en_used:
            unused_inputs.append(f"{pl}_pad_ana_en")

        if cell_def.bank_net_sinks:
            for sink_pin, net_suffix in sorted(cell_def.bank_net_sinks.items()):
                bnet_opt = poc_lookup.get((p.io_bank, net_suffix))
                if bnet_opt:
                    conns.append(f".{sink_pin}({bnet_opt.net_name})")

        for tpin, tval in sorted(cell_def.tie_offs.items()):
            conns.append(f".{tpin}({tval})")

        body.append(f"  {eff_mod} u_{pl} (")
        for ci, c in enumerate(conns):
            comma = "," if ci < len(conns) - 1 else ""
            body.append(f"    {c}{comma}")
        body.append("  );")
        body.append("")

    if unused_inputs:
        uniq_u = list(dict.fromkeys(unused_inputs))
        body.append("  logic _unused_ok;")
        body.append(f"  assign _unused_ok = &{{1'b0, {', '.join(uniq_u)}}};")

    _strip_last_comma(ports)
    return ports, body


def _emit_padring_flat(design: ElaboratedDesign, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    hdr = make_header(ir.spec_sha256, style="slash", extra_lines=[f"Target: {ir.tech.target}"])
    ports, body = _emit_padring_body(design, ir.pads, side_filter=None, ir=ir)
    mod_name = f"padring_{ir.tech.target}"
    return f"""{hdr}
`timescale 1ns/1ps

module {mod_name} (
{chr(10).join(ports)}
);

{chr(10).join(body)}

endmodule : {mod_name}
"""


def _emit_padring_side(design: ElaboratedDesign, side: str, ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    side_pads = [p for p in ir.pads if p.side and p.side[0] == side]
    hdr = make_header(ir.spec_sha256, style="slash", extra_lines=[f"Target: {ir.tech.target}, Side: {side}"])
    ports, body = _emit_padring_body(design, side_pads, side_filter=side, ir=ir)
    mod_name = f"padring_{ir.tech.target}_{side.lower()}"
    return f"""{hdr}
`timescale 1ns/1ps

module {mod_name} (
{chr(10).join(ports)}
);

{chr(10).join(body)}

endmodule : {mod_name}
"""


def _emit_padring_top_split(design: ElaboratedDesign, sides: list[str], ir: PinmuxIR | None = None) -> str:
    ir = ir if ir is not None else design.ir
    hdr = make_header(ir.spec_sha256, style="slash", extra_lines=[f"Target: {ir.tech.target} (split by side)"])
    all_ports, _ = _emit_padring_body(design, ir.pads, side_filter=None, ir=ir)

    body: list[str] = []
    # Declare internal wires for cross-side POC nets when pg_in_rtl=true and driver has RTL module
    if ir.global_cfg.pg_in_rtl:
        for bnet in _collect_all_poc_nets(ir):
            if not _poc_has_rtl_driver(ir, bnet):
                continue
            drv_side, sink_sides = _poc_net_sides(ir, bnet)
            all_sides = sink_sides | ({drv_side} if drv_side else set())
            if len(all_sides) > 1:
                body.append(f"  wire {bnet.net_name};")

    for s in sides:
        s_pads = [p for p in ir.pads if p.side and p.side[0] == s]
        s_ports, _ = _emit_padring_body(design, s_pads, side_filter=s, ir=ir)
        sub_mod = f"padring_{ir.tech.target}_{s.lower()}"
        conns = []
        for line in s_ports:
            tok = line.strip().rstrip(",").split()[-1]
            conns.append(f".{tok}({tok})")
        body.append(f"  {sub_mod} u_{sub_mod} (")
        for ci, c in enumerate(conns):
            comma = "," if ci < len(conns) - 1 else ""
            body.append(f"    {c}{comma}")
        body.append("  );")
        body.append("")
    mod_name = f"padring_{ir.tech.target}"
    return f"""{hdr}
`timescale 1ns/1ps

module {mod_name} (
{chr(10).join(all_ports)}
);

{chr(10).join(body)}

endmodule : {mod_name}
"""
