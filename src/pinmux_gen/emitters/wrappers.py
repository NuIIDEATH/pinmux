"""Optional RTL wrapper emitter: per-domain wrappers and 4-layer pinmux_ref_top."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import make_header, write_text_file
from .rtl import render_rtl

_PORT_DECL_RE = re.compile(
    r"^\s*(input|output|inout)\s+(logic|wire)(?:\s+(\[[^\]]+\]))?\s+([A-Za-z_][A-Za-z0-9_]*)\s*,?\s*(?://.*)?$"
)
_MOD_HEADER_RE = re.compile(r"module\s+([A-Za-z_][A-Za-z0-9_]*)\s*\((.*?)\)\s*;", re.S)
_AON_CTRL_FIELDS = frozenset({"o", "oe", "ie", "od_en", "virt_od_en", "ana_en", "pull", "ds", "smt", "sr", "hold_en"})


def _split_aon_port(
    port_name: str,
    marker: str,
    known_pad_lowers: frozenset[str] | set[str] | None = None,
) -> tuple[str, str] | None:
    if port_name.startswith("pmu_save_") or marker not in port_name:
        return None
    pl, fld = port_name.rsplit(marker, 1)
    if pl and fld in _AON_CTRL_FIELDS:
        if known_pad_lowers is not None and pl not in known_pad_lowers:
            return None
        return pl, fld
    return None


@dataclass(frozen=True)
class _Port:
    direction: str  # input | output | inout
    kind: str  # logic | wire
    width: str  # "" or "[N:0]"
    name: str

    def decl(self) -> str:
        w = f" {self.width}" if self.width else ""
        return f"  {self.direction} {self.kind}{w} {self.name}"

    def wire_decl(self, wire_name: str | None = None) -> str:
        nm = wire_name or self.name
        w = f" {self.width}" if self.width else ""
        return f"  logic{w} {nm};"


def _parse_module_ports(sv_text: str) -> tuple[str, list[_Port]]:
    m = _MOD_HEADER_RE.search(sv_text)
    if not m:
        return "", []
    mod_name = m.group(1)
    ports: list[_Port] = []
    for line in m.group(2).splitlines():
        pm = _PORT_DECL_RE.match(line)
        if pm:
            ports.append(_Port(pm.group(1), pm.group(2), pm.group(3) or "", pm.group(4)))
    return mod_name, ports


def _format_inst(mod_name: str, inst_name: str, conns: list[tuple[str, str]]) -> list[str]:
    if not conns:
        return [f"  {mod_name} {inst_name} ();"]
    lines = [f"  {mod_name} {inst_name} ("]
    for idx, (port_nm, sig_nm) in enumerate(conns):
        comma = "," if idx < len(conns) - 1 else ""
        lines.append(f"    .{port_nm}({sig_nm}){comma}")
    lines.append("  );")
    return lines


def _emit_domain_wrapper(
    ir: PinmuxIR,
    dom_name: str,
    core_mod: str,
    core_ports: list[_Port],
    dft_mod: str,
    dft_ports: list[_Port],
) -> str:
    """Emit pinmux_domain_<domain>_wrap.sv connecting pinmux_core and dft_pad_bypass."""
    wrap_mod = f"pinmux_domain_{dom_name.lower()}_wrap"
    dft_by_name = {p.name: p for p in dft_ports}

    # Internal core<->dft nets have matching names and opposite directions
    internal_names: set[str] = set()
    internal_decls: list[str] = []
    for p in core_ports:
        dp = dft_by_name.get(p.name)
        if dp is not None and p.direction != dp.direction:
            internal_names.add(p.name)
            internal_decls.append(p.wire_decl())

    ext_ports: list[_Port] = []
    ext_by_name: dict[str, _Port] = {}
    for p in (*core_ports, *dft_ports):
        if p.name in internal_names:
            continue
        prev = ext_by_name.get(p.name)
        if prev is not None:
            if (prev.direction, prev.kind, prev.width) != (p.direction, p.kind, p.width):
                raise ValueError(
                    f"Conflicting external port '{p.name}' in {wrap_mod}: {prev.decl().strip()} vs {p.decl().strip()}"
                )
            continue
        ext_by_name[p.name] = p
        ext_ports.append(p)

    # Guard against unused external ports? Every ext port connects to core or dft directly.
    core_conns = [(p.name, p.name) for p in core_ports]
    dft_conns = [(p.name, p.name) for p in dft_ports]

    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=[f"Domain wrapper: {wrap_mod} ({core_mod} + {dft_mod})"],
    )
    port_lines = [f"{p.decl()}{',' if i < len(ext_ports) - 1 else ''}" for i, p in enumerate(ext_ports)]
    body: list[str] = []
    if internal_decls:
        body.append("  // Internal core <-> dft_pad_bypass interconnect")
        body.extend(internal_decls)
        body.append("")
    body.extend(_format_inst(core_mod, f"u_{core_mod}", core_conns))
    body.append("")
    body.extend(_format_inst(dft_mod, f"u_{dft_mod}", dft_conns))

    return f"""{hdr}
`timescale 1ns/1ps

module {wrap_mod} (
{chr(10).join(port_lines)}
);

{chr(10).join(body)}

endmodule : {wrap_mod}
"""


def _emit_ref_top(
    ir: PinmuxIR,
    core_mods: list[tuple[str, list[_Port]]],
    dft_mods: list[tuple[str, list[_Port]]],
    ret_aon_ports: list[_Port] | None,
    padring_mod: str,
    padring_ports: list[_Port],
) -> str:
    """Emit pinmux_ref_top.sv auto-wiring all 4 layers (core -> dft -> ret_aon -> padring)."""
    known_pad_lowers = {p.reg_lower for p in ir.pads if p.is_signal_pad}
    ret_in_map: dict[str, _Port] = {}
    ret_out_map: dict[str, _Port] = {}
    ret_soft_hold: set[str] = set()
    if ret_aon_ports:
        for p in ret_aon_ports:
            if p.direction == "input":
                sp_in = _split_aon_port(p.name, "_in_", known_pad_lowers)
                if sp_in is not None:
                    pl, fld = sp_in
                    ret_in_map[f"{pl}_pad_{fld}"] = p
                    continue
            if p.direction == "output":
                sp_out = _split_aon_port(p.name, "_out_", known_pad_lowers)
                if sp_out is not None:
                    pl, fld = sp_out
                    ret_out_map[f"{pl}_pad_{fld}"] = p
                    continue
            if p.name.endswith("_soft_hold_en") and p.direction == "input":
                ret_soft_hold.add(p.name)

    padring_by_name = {p.name: p for p in padring_ports}
    all_dft_by_name: dict[str, _Port] = {}
    for _, dp_list in dft_mods:
        for p in dp_list:
            all_dft_by_name[p.name] = p

    wires: dict[str, str] = {}  # wire_name -> decl
    ext_ports: list[_Port] = []
    ext_by_name: dict[str, _Port] = {}

    def _add_ext(p: _Port) -> None:
        prev = ext_by_name.get(p.name)
        if prev is not None:
            if (prev.direction, prev.kind, prev.width) != (p.direction, p.kind, p.width):
                raise ValueError(
                    f"Conflicting top-level port '{p.name}' in pinmux_ref_top: "
                    f"{prev.decl().strip()} vs {p.decl().strip()}"
                )
            return
        ext_by_name[p.name] = p
        ext_ports.append(p)

    def _add_wire(wname: str, p: _Port) -> None:
        if wname not in wires:
            wires[wname] = p.wire_decl(wname)

    inst_blocks: list[str] = []

    # 1. Core & DFT instances per domain
    for (c_mod, c_ports), (d_mod, d_ports) in zip(core_mods, dft_mods, strict=True):
        d_map = {p.name: p for p in d_ports}
        c_conns: list[tuple[str, str]] = []
        for p in c_ports:
            dp = d_map.get(p.name)
            if dp is not None and p.direction != dp.direction:
                _add_wire(p.name, p)
                c_conns.append((p.name, p.name))
            else:
                _add_ext(p)
                c_conns.append((p.name, p.name))
        inst_blocks.extend(_format_inst(c_mod, f"u_{c_mod}", c_conns))
        inst_blocks.append("")

        c_map = {p.name: p for p in c_ports}
        d_conns: list[tuple[str, str]] = []
        for p in d_ports:
            cp = c_map.get(p.name)
            if cp is not None and p.direction != cp.direction:
                d_conns.append((p.name, p.name))
            elif p.name in ret_in_map:
                wname = f"{p.name}_pre_aon"
                _add_wire(wname, p)
                d_conns.append((p.name, wname))
            elif p.name in ret_soft_hold:
                _add_wire(p.name, p)
                d_conns.append((p.name, p.name))
            elif p.name in padring_by_name and p.direction != padring_by_name[p.name].direction:
                _add_wire(p.name, p)
                d_conns.append((p.name, p.name))
            else:
                _add_ext(p)
                d_conns.append((p.name, p.name))
        inst_blocks.extend(_format_inst(d_mod, f"u_{d_mod}", d_conns))
        inst_blocks.append("")

    # 2. AON retention stage (if present)
    if ret_aon_ports:
        r_conns: list[tuple[str, str]] = []
        for p in ret_aon_ports:
            sp_in = _split_aon_port(p.name, "_in_", known_pad_lowers) if p.direction == "input" else None
            sp_out = _split_aon_port(p.name, "_out_", known_pad_lowers) if p.direction == "output" else None
            if sp_in is not None:
                pl, fld = sp_in
                pad_sig = f"{pl}_pad_{fld}"
                wname = f"{pad_sig}_pre_aon"
                _add_wire(wname, p)
                r_conns.append((p.name, wname))
            elif sp_out is not None:
                pl, fld = sp_out
                pad_sig = f"{pl}_pad_{fld}"
                wname = f"{pad_sig}_post_aon"
                _add_wire(wname, p)
                r_conns.append((p.name, wname))
            elif p.name in ret_soft_hold:
                _add_wire(p.name, p)
                r_conns.append((p.name, p.name))
            else:
                _add_ext(p)
                r_conns.append((p.name, p.name))
        inst_blocks.extend(_format_inst("pinmux_ret_aon", "u_pinmux_ret_aon", r_conns))
        inst_blocks.append("")

    # 3. Padring
    pr_conns: list[tuple[str, str]] = []
    for p in padring_ports:
        if p.name in ret_out_map:
            wname = f"{p.name}_post_aon"
            _add_wire(wname, p)
            pr_conns.append((p.name, wname))
        elif p.name in all_dft_by_name and p.direction != all_dft_by_name[p.name].direction:
            _add_wire(p.name, p)
            pr_conns.append((p.name, p.name))
        else:
            _add_ext(p)
            pr_conns.append((p.name, p.name))
    inst_blocks.extend(_format_inst(padring_mod, ir.global_cfg.padring_inst, pr_conns))

    hdr = make_header(
        ir.spec_sha256,
        style="slash",
        extra_lines=[f"4-layer reference top: pinmux_ref_top (target={ir.tech.target})"],
    )
    port_lines = [f"{p.decl()}{',' if i < len(ext_ports) - 1 else ''}" for i, p in enumerate(ext_ports)]
    body: list[str] = []
    if wires:
        body.append("  // Internal 4-layer interconnect")
        body.extend(wires.values())
        body.append("")
    body.extend(inst_blocks)

    return f"""{hdr}
`timescale 1ns/1ps

module pinmux_ref_top (
{chr(10).join(port_lines)}
);

{chr(10).join(body)}

endmodule : pinmux_ref_top
"""


def emit_wrappers(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> dict[str, object]:
    """Emit optional domain wrappers and pinmux_ref_top under out/wrappers/."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    rtl_files = render_rtl(design, ir)
    paths = design.symbols.artifact_paths

    core_mods: list[tuple[str, list[_Port]]] = []
    dft_mods: list[tuple[str, list[_Port]]] = []
    domain_wraps: dict[str, str] = {}

    for dom in ir.domains:
        c_mod, c_ports = _parse_module_ports(rtl_files[paths[f"rtl:core:{dom.name}"]])
        d_mod, d_ports = _parse_module_ports(rtl_files[paths[f"rtl:dft:{dom.name}"]])
        core_mods.append((c_mod, c_ports))
        dft_mods.append((d_mod, d_ports))
        wrap_rel = paths[f"wrappers:domain:{dom.name}"]
        write_text_file(
            out_root / wrap_rel,
            _emit_domain_wrapper(ir, dom.name, c_mod, c_ports, d_mod, d_ports),
        )
        domain_wraps[dom.name] = wrap_rel

    ret_aon_ports: list[_Port] | None = None
    if "rtl:ret_aon" in paths:
        _, ret_aon_ports = _parse_module_ports(rtl_files[paths["rtl:ret_aon"]])

    pr_mod, pr_ports = _parse_module_ports(rtl_files[paths["rtl:padring"]])
    ref_top_rel = paths["wrappers:ref_top"]
    write_text_file(
        out_root / ref_top_rel,
        _emit_ref_top(ir, core_mods, dft_mods, ret_aon_ports, pr_mod, pr_ports),
    )

    return {
        "domain_wrappers": domain_wraps,
        "ref_top": ref_top_rel,
    }
