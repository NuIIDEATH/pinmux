"""Standalone offline single-file HTML viewer emitter (out/html/pinmux_viewer.html)."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from .. import __version__
from ..elaborator import ElaboratedDesign, ResolvedPadControl, ensure_elaborated
from ..ir import PULL_ENCODE, SLEEP_ENCODE, SLEW_ENCODE, DftMode, DftPinMap, Pad, PinmuxIR
from ..utils import parse_bit_range, parse_int_auto, write_text_file

_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

_ROLE_DEFAULTS: dict[str, dict[str, Any]] = {
    "SCAN_CLK": {"ie": 1, "oe": 0, "od": "NONE", "ana_en": 0, "smt": 1},
    "SCAN_RST": {"ie": 1, "oe": 0, "od": "NONE", "ana_en": 0, "smt": 1},
    "SCAN_IN": {"ie": 1, "oe": 0, "od": "NONE", "ana_en": 0},
    "SCAN_OUT": {"ie": 0, "oe": 1, "od": "NONE", "ana_en": 0},
    "SCAN_BI": {"ie": 1, "oe": "DYN", "od": "NONE", "ana_en": 0},
    "MODE_ENTRY": {"ie": 1, "oe": 0, "od": "NONE", "ana_en": 0},
    "ANA_FORCE": {"ie": 0, "oe": 0, "od": "NONE", "ana_en": 1},
}

_SLEEP_LABELS = {0: "NONE", 1: "TIE0", 2: "TIE1", 3: "HIGHZ", 4: "KEEP"}


def escape_json_for_html(payload: Any) -> str:
    """Serialize payload deterministically and escape HTML-sensitive characters for <script> embedding."""
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _parse_bump_coord(raw: str) -> list[float] | None:
    if not raw:
        return None
    parts = [c.strip() for c in raw.split(",")]
    if len(parts) != 2:
        return None
    try:
        x, y = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return [x, y]


def _apply_ana_interlock(state: dict[str, Any]) -> dict[str, Any]:
    """Mirror Stage 5 S2 analog anti-crowbar hardware interlock."""
    if state.get("ana_en") == 1:
        state["ie"] = 0
        state["oe"] = 0
        state["pull"] = "NONE"
        state["od"] = "NONE"
        state["in_iso"] = 1
    return state


def _pad_active_func_info(ir: PinmuxIR, p: Pad, func_idx: int) -> tuple[str, str, bool]:
    sig = p.funcs.get(func_idx, "")
    if not sig or sig == "RSVD":
        return "", "", False
    attr = ir.signal_attrs.get(sig)
    if not attr:
        return sig, "", False
    return sig, attr.dir, attr.is_od


def _compute_func_state(
    ir: PinmuxIR,
    p: Pad,
    rp: ResolvedPadControl,
    *,
    func_idx: int | None = None,
    force_ana_zero: bool = False,
    badge: str = "FUNC",
    note: str = "",
    apply_interlock: bool = True,
    is_mode_entry: bool = False,
) -> dict[str, Any]:
    fidx = p.rst_func_idx if func_idx is None else func_idx
    sig, direction, is_od = _pad_active_func_info(ir, p, fidx)
    if direction == "O":
        ie, oe = 0, 1
    elif direction == "I":
        ie, oe = 1, 0
    elif direction == "IO":
        ie, oe = 1, "DYN"
    else:
        ie, oe = 0, 0

    if p.rst_ie == "0":
        ie = 0
    elif p.rst_ie == "1":
        ie = 1
    if p.rst_oe == "0":
        oe = 0
    elif p.rst_oe == "1":
        oe = 1

    cd = ir.tech.io_cells.get(p.cell_type)
    native_od = bool(cd and cd.native_od)
    od_mode = "NONE"
    if is_od:
        od_mode = "NATIVE_OD" if native_od else "VIRT_OD"

    ana_en = 0 if force_ana_zero else (1 if rp.is_ana_active_at_reset else 0)
    if is_mode_entry:
        ie = 1
        oe = 0
        ana_en = 0
        od_mode = "NONE"
    state: dict[str, Any] = {
        "badge": badge,
        "role": "ANALOG" if ana_en else (direction or "IDLE"),
        "ie": ie,
        "oe": oe,
        "pull": p.rst_pull or "NONE",
        "ds": p.rst_ds or "",
        "smt": p.rst_smt,
        "sr": p.rst_sr or "SLOW",
        "ana_en": ana_en,
        "od": od_mode,
        "in_iso": 0,
        "hold": "NONE",
        "active_func": fidx if sig else None,
        "active_signal": sig,
        "note": note or ("Analog active (S2 interlock)" if ana_en else (sig or "No active function")),
    }
    return _apply_ana_interlock(state) if apply_interlock else state


def _compute_por_state(
    ir: PinmuxIR,
    p: Pad,
    rp: ResolvedPadControl,
    *,
    is_mode_entry: bool = False,
) -> dict[str, Any]:
    sig, direction, _ = _pad_active_func_info(ir, p, p.rst_func_idx)
    if is_mode_entry:
        return {
            "badge": "POR",
            "role": "MODE_ENTRY",
            "ie": 1,
            "oe": 0,
            "pull": p.rst_pull or "NONE",
            "ds": p.rst_ds or "",
            "smt": p.rst_smt,
            "sr": p.rst_sr or "SLOW",
            "ana_en": 0,
            "od": "NONE",
            "in_iso": 0,
            "hold": "NONE",
            "active_func": p.rst_func_idx if sig else None,
            "active_signal": sig,
            "note": "MODE_ENTRY forced-input POR state",
        }
    if rp.is_ana_active_at_reset:
        return {
            "badge": "POR",
            "role": "ANA_POR",
            "ie": 0,
            "oe": 0,
            "pull": "NONE",
            "ds": p.rst_ds or "",
            "smt": p.rst_smt,
            "sr": p.rst_sr or "SLOW",
            "ana_en": 1,
            "od": "NONE",
            "in_iso": 1,
            "hold": "NONE",
            "active_func": p.rst_func_idx if sig else None,
            "active_signal": sig,
            "note": "POR analog active (S2 interlock)",
        }

    if rp.needs_aon_stage:
        ie = 1 if rp.input_on_reset else 0
        oe: int | str = 0
        note = "AON POR strap/mode input" if rp.input_on_reset else "AON POR safe state"
    else:
        ie = 1 if (rp.input_on_reset or p.rst_ie == "1" or (p.rst_ie == "AUTO" and direction in ("I", "IO"))) else 0
        if p.rst_ie == "0" and not rp.input_on_reset:
            ie = 0
        oe = (
            0
            if p.rst_oe == "0"
            else (1 if p.rst_oe == "1" else (1 if direction == "O" else ("DYN" if direction == "IO" else 0)))
        )
        note = "Direct reset state (no AON stage)"

    return {
        "badge": "POR",
        "role": "RESET",
        "ie": ie,
        "oe": oe,
        "pull": p.rst_pull or "NONE",
        "ds": p.rst_ds or "",
        "smt": p.rst_smt,
        "sr": p.rst_sr or "SLOW",
        "ana_en": 0,
        "od": "NONE",
        "in_iso": 1 if ie == 0 else 0,
        "hold": "NONE",
        "active_func": p.rst_func_idx if sig else None,
        "active_signal": sig,
        "note": note,
    }


def _keep_hold_kind(rp: ResolvedPadControl) -> str:
    if rp.has_hw_hold and not rp.emulate_rte:
        return "HW_RTE"
    if rp.emulate_rte:
        return "EMULATE_RTE"
    if rp.needs_soft_ret:
        return "SOFT_RET"
    return "NONE"


def _compute_sleep_state(
    ir: PinmuxIR,
    p: Pad,
    rp: ResolvedPadControl,
    is_mode_entry: bool,
) -> dict[str, Any]:
    st = _compute_func_state(ir, p, rp, badge="FUNC", apply_interlock=False)
    if p.hold_ctrl and p.sleep_mode != "NONE":
        sm = p.sleep_mode
        if sm == "TIE0":
            st.update(
                {
                    "badge": "TIE0",
                    "role": "TIE0",
                    "oe": "1(0)",
                    "ie": 0,
                    "in_iso": 1,
                    "od": "NONE",
                    "hold": "NONE",
                    "note": "Sleep TIE0 drive low",
                }
            )
        elif sm == "TIE1":
            if rp.od_capable:
                st.update(
                    {
                        "badge": "TIE1",
                        "role": "OD_REL",
                        "oe": 0,
                        "ie": 0,
                        "in_iso": 1,
                        "od": "NONE",
                        "hold": "NONE",
                        "note": "Sleep TIE1 OD Release",
                    }
                )
            else:
                st.update(
                    {
                        "badge": "TIE1",
                        "role": "TIE1",
                        "oe": "1(1)",
                        "ie": 0,
                        "in_iso": 1,
                        "od": "NONE",
                        "hold": "NONE",
                        "note": "Sleep TIE1 drive high",
                    }
                )
        elif sm == "HIGHZ":
            st.update(
                {
                    "badge": "HIGHZ",
                    "role": "HIGHZ",
                    "oe": 0,
                    "ie": 0,
                    "in_iso": 1,
                    "od": "NONE",
                    "hold": "NONE",
                    "note": "Sleep HIGHZ input isolated",
                }
            )
        elif sm == "KEEP":
            hk = _keep_hold_kind(rp)
            st.update({"badge": "KEEP", "role": "KEEP", "hold": hk, "note": f"Sleep KEEP ({hk})"})
    if is_mode_entry:
        st.update(
            {
                "badge": "MODE_ENTRY",
                "role": "MODE_ENTRY",
                "ie": 1,
                "oe": 0,
                "ana_en": 0,
                "od": "NONE",
                "hold": "NONE",
                "note": "MODE_ENTRY always-on input",
            }
        )
    return _apply_ana_interlock(st)


def _apply_dft_attr_overrides(st: dict[str, Any], attr_override: dict[str, str]) -> None:
    for k, v in attr_override.items():
        ku = k.upper()
        vu = v.upper()
        if ku == "PULL":
            st["pull"] = vu
        elif ku == "DS":
            st["ds"] = v
        elif ku == "SR":
            st["sr"] = vu
        elif ku == "SMT":
            st["smt"] = 1 if vu in ("1", "Y", "TRUE") else 0
        elif ku == "IE":
            st["ie"] = 1 if vu in ("1", "Y", "TRUE") else 0
        elif ku == "OE":
            st["oe"] = 1 if vu in ("1", "Y", "TRUE") else 0


def _compute_dft_state(
    ir: PinmuxIR,
    p: Pad,
    rp: ResolvedPadControl,
    mode: DftMode,
    dm: DftPinMap | None,
    is_mode_entry: bool,
) -> dict[str, Any]:
    st = _compute_func_state(ir, p, rp, badge=mode.mode_name, apply_interlock=False)
    if is_mode_entry:
        if dm is not None:
            _apply_dft_attr_overrides(st, dm.attr_override)
        st.update(
            {
                "badge": "MODE_ENTRY",
                "role": "MODE_ENTRY",
                "ie": 1,
                "oe": 0,
                "ana_en": 0,
                "od": "NONE",
                "in_iso": 1,
                "hold": "NONE",
                "note": (
                    f"MODE_ENTRY: {dm.dft_sig}"
                    if (dm is not None and dm.dft_sig)
                    else f"MODE_ENTRY exempt in {mode.mode_name}"
                ),
            }
        )
        return _apply_ana_interlock(st)

    if dm is not None:
        role = dm.dft_role
        defs = _ROLE_DEFAULTS.get(role, {})
        st.update(defs)
        st["badge"] = role
        st["role"] = role
        st["in_iso"] = 1
        st["hold"] = "NONE"
        st["note"] = f"{role}: {dm.dft_sig}" if dm.dft_sig else role
        _apply_dft_attr_overrides(st, dm.attr_override)
        return _apply_ana_interlock(st)

    # Unmapped signal pad follows Unused_Pad_Policy + Force_Ana_Off
    pol = mode.unused_pad_policy
    st["badge"] = "UNUSED"
    st["role"] = pol
    st["hold"] = "NONE"
    if pol == "OE0_IE0_PULL_NONE":
        st.update({"ie": 0, "oe": 0, "pull": "NONE", "od": "NONE", "in_iso": 1, "note": f"Unused ({pol})"})
    elif pol == "OE0_IE0_KEEP_PULL":
        st.update({"ie": 0, "oe": 0, "od": "NONE", "in_iso": 1, "note": f"Unused ({pol})"})
    elif pol == "FUNC_HOLD":
        hk = _keep_hold_kind(rp)
        st.update({"badge": "HOLD", "hold": hk, "note": f"Unused FUNC_HOLD ({hk})"})
    else:
        st.update({"badge": "FUNC_KEEP", "note": "Unused FUNC_KEEP"})

    if mode.force_ana_off and p.pad_kind == "ANA_MIXED":
        st["ana_en"] = 0
    return _apply_ana_interlock(st)


def _compute_scenario_locks(ir: PinmuxIR) -> dict[str, dict[str, int]]:
    """Compute per-scenario {pad_name: locked_func_idx}, including implicit Lock_InMux_Pad locks."""
    locks: dict[str, dict[str, int]] = {}
    for entry in ir.timing_scenarios:
        sc_map = locks.setdefault(entry.scenario_name, {})
        p = ir.get_pad(entry.pad_name)
        if not p or not p.is_signal_pad:
            continue
        f_idx: int | None = None
        if entry.lock_func.isdigit():
            f_idx = int(entry.lock_func)
        else:
            for idx, sig in p.active_func_entries:
                if sig == entry.lock_func:
                    f_idx = idx
                    break
        if f_idx is None:
            continue
        sc_map[p.pad_name] = f_idx
        sig_name = p.funcs.get(f_idx, "")
        if entry.lock_inmux_pad and sig_name in ir.in_muxes:
            for src in ir.in_muxes[sig_name].sources:
                if src.pad_name == entry.lock_inmux_pad:
                    sc_map[src.pad_name] = src.func_idx
                    break
    return locks


def _static_non_signal_state(p: Pad) -> dict[str, Any]:
    return {
        "badge": p.pad_kind,
        "role": p.pad_kind,
        "ie": 0,
        "oe": 0,
        "pull": "NONE",
        "ds": "",
        "smt": 0,
        "sr": "",
        "ana_en": 1 if p.is_analog_only else 0,
        "od": "NONE",
        "in_iso": 0,
        "hold": "NONE",
        "active_func": None,
        "active_signal": p.analog_sig or "",
        "note": p.analog_sig or p.cell_type or p.pad_kind,
    }


def _build_csr_info(ir: PinmuxIR, p: Pad, rp: ResolvedPadControl) -> dict[str, Any]:
    if not p.has_csr:
        return {
            "has_csr": False,
            "group": "",
            "offset": None,
            "offset_hex": "",
            "reg_width": ir.reg_layout.reg_width,
            "fields": [],
        }

    warl_map = dict(rp.warl_fields)
    fields: list[dict[str, Any]] = []
    for rf in ir.reg_layout.pad_reg_fields:
        msb, lsb = parse_bit_range(rf.bits)
        fl = rf.name.lower()
        pruned = fl not in warl_map
        eff_w = warl_map.get(fl, msb - lsb + 1)
        eff_msb = lsb + eff_w - 1

        rst_val = 0
        rst_label = ""
        src = rf.rst_from
        if not pruned:
            if src == "Rst_Func":
                rst_val = p.rst_func_idx
                rst_label = p.funcs.get(p.rst_func_idx, "") or f"FUNC{p.rst_func_idx}"
            elif src == "Rst_Pull":
                rst_val = PULL_ENCODE.get(p.rst_pull.upper(), 0)
                rst_label = p.rst_pull or "NONE"
            elif src == "Rst_DS":
                lit = rp.ds_encode.get(p.rst_ds, "0")
                rst_val = parse_int_auto(lit, 0)
                rst_label = p.rst_ds or ""
            elif src == "Rst_SMT":
                rst_val = p.rst_smt
                rst_label = str(p.rst_smt)
            elif src == "Rst_SR":
                rst_val = SLEW_ENCODE.get(p.rst_sr.upper(), 0)
                rst_label = p.rst_sr or "SLOW"
            elif src == "Rst_IE_OvrEn":
                rst_val = 1 if p.rst_ie in ("0", "1") else 0
            elif src == "Rst_IE_OvrVal":
                rst_val = 1 if p.rst_ie == "1" else 0
            elif src == "Rst_OE_OvrEn":
                rst_val = 1 if p.rst_oe in ("0", "1") else 0
            elif src == "Rst_OE_OvrVal":
                rst_val = 1 if p.rst_oe == "1" else 0
            elif src == "Rst_Ana_En":
                rst_val = p.rst_ana_en
            elif src == "Sleep_Mode":
                rst_val = SLEEP_ENCODE.get(p.sleep_mode, 0)
                rst_label = _SLEEP_LABELS.get(rst_val, p.sleep_mode)
            rst_val &= (1 << eff_w) - 1

        fields.append(
            {
                "name": rf.name,
                "msb": msb,
                "lsb": lsb,
                "eff_msb": eff_msb,
                "width": eff_w,
                "pruned": pruned,
                "sw": rf.sw if not pruned else "r",
                "hw": rf.hw if not pruned else "na",
                "reset": rst_val,
                "reset_hex": f"0x{rst_val:X}",
                "reset_label": rst_label,
            }
        )

    off = p.reg_offset
    return {
        "has_csr": True,
        "group": p.csr_group,
        "offset": off,
        "offset_hex": f"0x{off:X}" if off is not None else "",
        "reg_width": ir.reg_layout.reg_width,
        "fields": fields,
    }


def _build_payload(design: ElaboratedDesign, ir: PinmuxIR) -> dict[str, Any]:
    aon_set = {d.upper() for d in ir.global_cfg.aon_domains}
    modes_sorted = ir.get_dft_modes_sorted()
    scen_locks = _compute_scenario_locks(ir)
    mode_entry_pads = {dm.pad_name for dm in ir.dft_pin_maps if dm.dft_role == "MODE_ENTRY"}

    # Diff pairs & rank adjacency (non-CORNER/BREAKER/POC)
    ring_rank = {
        p.pad_name: idx for idx, p in enumerate(p for p in ir.pads if p.pad_kind not in ("CORNER", "BREAKER", "POC"))
    }
    dp_groups: dict[str, list[Pad]] = {}
    for p in ir.pads:
        if p.diff_pair:
            dp_groups.setdefault(p.diff_pair, []).append(p)
    diff_pairs: list[dict[str, Any]] = []
    for dp_name in sorted(dp_groups):
        members = dp_groups[dp_name]
        ranks = [ring_rank[m.pad_name] for m in members if m.pad_name in ring_rank]
        adjacent = len(ranks) == 2 and abs(ranks[0] - ranks[1]) == 1
        diff_pairs.append(
            {
                "name": dp_name,
                "pads": [m.pad_name for m in members],
                "side": members[0].side if members else "",
                "io_bank": members[0].io_bank if members else "",
                "adjacent": adjacent,
            }
        )

    # Banks with SSO & POC summary
    scan_out_pads = {d.pad_name for d in ir.dft_pin_maps if d.dft_role in ("SCAN_OUT", "SCAN_BI")}
    banks: list[dict[str, Any]] = []
    for bname, bank in sorted(ir.io_banks.items()):
        io_vdd_cnt = 0
        io_vss_cnt = 0
        out_hs_cnt = 0
        for p in ir.pads:
            if p.io_bank != bname:
                continue
            if p.pad_kind == "PG":
                pc = ir.tech.phys_cells.get(p.cell_type)
                roles = set(pc.supply_roles.values()) if pc else set()
                if "io_vdd" in roles:
                    io_vdd_cnt += 1
                if "io_vss" in roles:
                    io_vss_cnt += 1
            elif p.is_signal_pad and (
                p.signal_class in ("HighSpeed", "Clock")
                or any(ir.signal_attrs[s].dir in ("O", "IO") for s in p.funcs.values() if s in ir.signal_attrs)
                or p.pad_name in scan_out_pads
            ):
                out_hs_cnt += 1
        pg_pairs = min(io_vdd_cnt, io_vss_cnt)
        sso_limit = (pg_pairs * bank.max_sso_ratio) if bank.max_sso_ratio else None
        sso_warn = bool(sso_limit is not None and out_hs_cnt > sso_limit)
        poc_nets = [
            {
                "net_name": bn.net_name,
                "driver_cell": bn.driver_cell,
                "sink_count": bn.sink_count,
            }
            for bn in ir.bank_poc_nets_all.get(bname, [])
        ]
        banks.append(
            {
                "name": bname,
                "nominal_voltage": bank.nominal_voltage,
                "io_vdd": bank.io_supply_net,
                "io_vss": bank.io_ground_net,
                "core_vdd": bank.core_supply_net,
                "core_vss": bank.core_ground_net,
                "max_sso_ratio": bank.max_sso_ratio,
                "vsel_ctrl": bank.vsel_ctrl,
                "io_vdd_cnt": io_vdd_cnt,
                "io_vss_cnt": io_vss_cnt,
                "pg_pairs": pg_pairs,
                "out_hs_cnt": out_hs_cnt,
                "sso_limit": sso_limit,
                "sso_warn": sso_warn,
                "poc_nets": poc_nets,
            }
        )

    # Domains summary (grouped by physical p.power_domain even when split_by_domain=False)
    dom_pads_map: dict[str, list[Pad]] = {}
    for p in ir.pads:
        if p.is_signal_pad and not p.is_dual_pad_secondary and p.power_domain:
            dom_pads_map.setdefault(p.power_domain, []).append(p)
    domains: list[dict[str, Any]] = []
    for dom_name in sorted(dom_pads_map):
        d_pads = dom_pads_map[dom_name]
        rps = [design.pad_by_name[p.pad_name] for p in d_pads]
        upf_dom = rps[0].upf_domain
        core_mod = rps[0].core_module
        dft_mod = rps[0].dft_bypass_module
        csr_groups = sorted({p.csr_group for p in d_pads if p.has_csr and p.csr_group})
        save_ports = sorted({rp.save_port for rp in rps if rp.save_port})
        iso_sigs = sorted({rp.iso_signal for rp in rps if rp.iso_signal})
        domains.append(
            {
                "name": dom_name,
                "upf_domain": upf_dom,
                "is_aon": dom_name.upper() in aon_set,
                "core_module": core_mod,
                "dft_bypass_module": dft_mod,
                "csr_groups": csr_groups,
                "pad_count": len(d_pads),
                "save_port": save_ports[0] if save_ports else None,
                "iso_signals": iso_sigs,
            }
        )

    # Modes catalog
    modes: list[dict[str, Any]] = [
        {"id": "por", "kind": "por", "label": "POR (Reset)", "desc": "Power-on reset state before software init"},
        {"id": "func", "kind": "func", "label": "Func (Default)", "desc": "Normal functional mode with reset Rst_Func"},
        {
            "id": "sleep",
            "kind": "sleep",
            "label": "Sleep (Hold)",
            "desc": "Active Hold_Ctrl / Sleep_Mode & AON retention",
        },
    ]
    for m in modes_sorted:
        modes.append(
            {
                "id": f"dft:{m.mode_name}",
                "kind": "dft",
                "label": f"DFT: {m.mode_name} (P{m.priority})",
                "priority": m.priority,
                "enable_expr": m.enable_expr,
                "unused_policy": m.unused_pad_policy,
                "force_ana_off": m.force_ana_off,
            }
        )
    for sc_name in sorted(scen_locks.keys()):
        modes.append(
            {
                "id": f"scen:{sc_name}",
                "kind": "scen",
                "label": f"Timing: {sc_name}",
                "desc": "Locked STA scenario",
            }
        )

    # IN_MUX summary
    in_muxes: list[dict[str, Any]] = []
    for sig_name, im in sorted(ir.in_muxes.items()):
        attr = ir.signal_attrs.get(sig_name)
        in_muxes.append(
            {
                "signal": sig_name,
                "owner_ip": attr.owner_ip if attr else "",
                "dir": attr.dir if attr else "I",
                "idle_val": im.idle_val,
                "is_clock": im.is_clock,
                "mode": im.multi_src_mode,
                "reg_name": im.reg_name if im.multi_src_mode == "REG_SEL" else "",
                "csr_group": im.csr_group,
                "reg_offset_hex": f"0x{im.reg_offset:X}" if im.reg_offset is not None else "",
                "rst_sel_idx": im.rst_sel_idx,
                "sources": [
                    {
                        "sel_idx": s.sel_idx,
                        "pad_name": s.pad_name,
                        "func_idx": s.func_idx,
                        "domain": (ir.get_pad(s.pad_name).power_domain if ir.get_pad(s.pad_name) else ""),
                    }
                    for s in im.sources
                ],
            }
        )

    # Pads payload
    pads_out: list[dict[str, Any]] = []
    for p in ir.pads:
        rp = design.pad_by_name[p.pad_name]
        ctrl_p = (ir.get_pad(rp.dual_pad_partner) or p) if (rp.is_dual_pad_secondary and rp.dual_pad_partner) else p
        ctrl_rp = design.pad_by_name[ctrl_p.pad_name]
        cd = ir.tech.io_cells.get(ctrl_p.cell_type)
        cell_module = rp.effective_module or ""
        is_me = ctrl_p.pad_name in mode_entry_pads

        funcs_out: list[dict[str, Any]] = []
        for idx, sig in ctrl_p.active_func_entries:
            attr = ir.signal_attrs.get(sig)
            funcs_out.append(
                {
                    "idx": idx,
                    "signal": sig,
                    "owner_ip": attr.owner_ip if attr else "",
                    "dir": attr.dir if attr else "",
                    "idle_val": attr.idle_val if attr else None,
                    "is_clock": bool(attr and attr.is_clock),
                    "is_od": bool(attr and attr.is_od),
                    "in_mux": sig in ir.in_muxes,
                }
            )

        dft_by_mode = {dm.mode_name: dm for dm in ctrl_p.dft_mappings}
        dft_rows: list[dict[str, Any]] = []
        if ctrl_p.is_signal_pad:
            for m in modes_sorted:
                dm = dft_by_mode.get(m.mode_name)
                if dm is not None:
                    ovr = ";".join(f"{k}={v}" for k, v in sorted(dm.attr_override.items()))
                    dft_rows.append(
                        {
                            "mode": m.mode_name,
                            "role": dm.dft_role,
                            "sig": dm.dft_sig,
                            "override": ovr,
                            "policy": "",
                        }
                    )
                elif is_me:
                    dft_rows.append(
                        {
                            "mode": m.mode_name,
                            "role": "MODE_ENTRY",
                            "sig": "",
                            "override": "",
                            "policy": "EXEMPT",
                        }
                    )
                else:
                    dft_rows.append(
                        {
                            "mode": m.mode_name,
                            "role": "UNUSED",
                            "sig": "",
                            "override": "",
                            "policy": m.unused_pad_policy,
                        }
                    )

        states: dict[str, dict[str, Any]] = {}
        if ctrl_p.is_signal_pad:
            states["por"] = _compute_por_state(ir, ctrl_p, ctrl_rp, is_mode_entry=is_me)
            states["func"] = _compute_func_state(ir, ctrl_p, ctrl_rp, is_mode_entry=is_me)
            states["sleep"] = _compute_sleep_state(ir, ctrl_p, ctrl_rp, is_me)
            for m in modes_sorted:
                states[f"dft:{m.mode_name}"] = _compute_dft_state(
                    ir, ctrl_p, ctrl_rp, m, dft_by_mode.get(m.mode_name), is_me
                )
            for sc_name, sc_map in sorted(scen_locks.items()):
                if ctrl_p.pad_name in sc_map:
                    l_idx = sc_map[ctrl_p.pad_name]
                    states[f"scen:{sc_name}"] = _compute_func_state(
                        ir,
                        ctrl_p,
                        ctrl_rp,
                        func_idx=l_idx,
                        force_ana_zero=(ctrl_p.pad_kind == "ANA_MIXED"),
                        badge="LOCKED",
                        note=f"Scenario {sc_name}: Func{l_idx}",
                        is_mode_entry=is_me,
                    )
                else:
                    states[f"scen:{sc_name}"] = _compute_func_state(
                        ir, ctrl_p, ctrl_rp, badge="FUNC", is_mode_entry=is_me
                    )
            if rp.is_dual_pad_secondary and rp.dual_pad_partner:
                for st_obj in states.values():
                    st_obj["note"] = f"{st_obj['note']} (via {rp.dual_pad_partner})"
        else:
            static_st = _static_non_signal_state(p)
            for mode_entry in modes:
                states[mode_entry["id"]] = static_st

        pads_out.append(
            {
                "ring_order": p.ring_order,
                "pad_name": p.pad_name,
                "pad_kind": p.pad_kind,
                "ball_no": p.ball_no,
                "is_nc": p.ball_no.upper() == "NC",
                "side": p.side,
                "ring_row": p.ring_row,
                "bump_coord": _parse_bump_coord(p.bump_coord),
                "io_bank": p.io_bank,
                "io_voltage": p.io_voltage,
                "power_domain": p.power_domain,
                "csr_group": p.csr_group,
                "signal_class": p.signal_class,
                "cell_type": p.cell_type,
                "cell_module": cell_module,
                "ibis_model": (cd.ibis_model or "") if cd else "",
                "fail_safe": bool(cd and cd.fail_safe),
                "native_od": bool(cd and cd.native_od),
                "od_capable": rp.od_capable,
                "analog_sig": p.analog_sig,
                "strap_sig": p.strap_sig,
                "diff_pair": p.diff_pair,
                "pad_role": p.pad_role,
                "is_dual_pad_secondary": rp.is_dual_pad_secondary,
                "dual_pad_partner": rp.dual_pad_partner,
                "has_mux": p.has_mux,
                "is_passthrough": p.is_passthrough,
                "rst_func_idx": p.rst_func_idx,
                "rst_pull": p.rst_pull,
                "rst_ds": p.rst_ds,
                "rst_smt": p.rst_smt,
                "rst_sr": p.rst_sr,
                "rst_ie": p.rst_ie,
                "rst_oe": p.rst_oe,
                "rst_ana_en": p.rst_ana_en,
                "sleep_mode": p.sleep_mode,
                "hold_ctrl": p.hold_ctrl,
                "aon": {
                    "needs_aon_stage": rp.needs_aon_stage,
                    "has_hw_hold": rp.has_hw_hold,
                    "needs_soft_ret": rp.needs_soft_ret,
                    "emulate_rte": rp.emulate_rte,
                    "save_port": rp.save_port,
                    "iso_signal": rp.iso_signal,
                    "hold_port": rp.hold_port_name,
                },
                "funcs": funcs_out,
                "csr": _build_csr_info(ir, p, rp),
                "dft_rows": dft_rows,
                "states": states,
            }
        )

    counts = {
        "total": len(ir.pads),
        "signal": sum(1 for p in ir.pads if p.is_signal_pad),
        "analog_only": sum(1 for p in ir.pads if p.is_analog_only),
        "pg": sum(1 for p in ir.pads if p.pad_kind == "PG"),
        "phys_aux": sum(1 for p in ir.pads if p.pad_kind in ("CORNER", "BREAKER", "POC")),
        "nc": sum(1 for p in ir.pads if p.ball_no.upper() == "NC"),
        "aon_stage": sum(1 for rp in design.pads if rp.needs_aon_stage),
        "soft_ret": sum(1 for rp in design.pads if rp.needs_soft_ret),
        "in_mux": len(in_muxes),
        "diff_pairs": len(diff_pairs),
    }

    return {
        "schema_version": "1.0",
        "meta": {
            "chip_name": ir.global_cfg.chip_name,
            "target": ir.tech.target,
            "pkg_style": ir.global_cfg.pkg_style,
            "pkg_variant": ir.pkg_variant or None,
            "tech_file": ir.tech.source_file,
            "csr_tech_file": ir.csr_tech.source_file if ir.csr_tech is not None else None,
            "spec_sha256": ir.spec_sha256,
            "generated_by": f"pinmux_gen v{__version__}",
            "counts": counts,
        },
        "banks": banks,
        "domains": domains,
        "modes": modes,
        "in_muxes": in_muxes,
        "diff_pairs": diff_pairs,
        "pads": pads_out,
    }


def emit_html(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> Path:
    """Emit standalone offline single-file HTML viewer at out/html/pinmux_viewer.html."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    path = out_root / design.symbols.artifact_paths["html:viewer"]

    payload = _build_payload(design, ir)
    escaped_json = escape_json_for_html(payload)

    html_tpl = (_ASSETS_DIR / "viewer.html").read_text(encoding="utf-8")
    css_text = (_ASSETS_DIR / "viewer.css").read_text(encoding="utf-8")
    js_text = (_ASSETS_DIR / "viewer.js").read_text(encoding="utf-8")

    banner = (
        f"<!-- AUTO-GENERATED by pinmux_gen v{__version__} - DO NOT EDIT MANUALLY | Spec SHA256: {ir.spec_sha256} -->"
    )
    replacements = {
        "<!--__PINMUX_BANNER__-->": banner,
        "/*__PINMUX_CSS__*/": css_text,
        "__PINMUX_JSON__": escaped_json,
        "/*__PINMUX_JS__*/": js_text,
    }
    token_re = re.compile("|".join(re.escape(k) for k in replacements))
    rendered = token_re.sub(lambda m: replacements[m.group(0)], html_tpl)
    write_text_file(path, rendered)
    return path
