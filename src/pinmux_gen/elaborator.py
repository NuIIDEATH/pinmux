"""Read-only Elaborator / Lowering layer (Track B): single source of truth for all emitters."""

from __future__ import annotations

from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from .ir import (
    PULL_ENCODE,
    SLEEP_ENCODE,
    SLEW_ENCODE,
    BankPocNet,
    Pad,
    PinmuxIR,
    check_field_warl,
    get_effective_field_width,
    get_reg_field_width,
)
from .utils import (
    ceil_log2,
    eval_bool_expr,
    extract_expr_identifiers,
    parse_int_auto,
    to_sv_ident,
)


class ArtifactRegistry:
    """Case-insensitive unique output path registry populated during elaboration."""

    def __init__(self) -> None:
        self._paths: dict[str, str] = {}
        self._seen_lower: dict[str, tuple[str, str]] = {}

    def register(self, key: str, rel_path: str) -> str:
        low = rel_path.lower()
        if low in self._seen_lower:
            prev_key, prev_path = self._seen_lower[low]
            if prev_key != key:
                raise ValueError(
                    f"Artifact path collision: '{key}' ('{rel_path}') conflicts with '{prev_key}' ('{prev_path}')"
                )
        self._seen_lower[low] = (key, rel_path)
        self._paths[key] = rel_path
        return rel_path

    def as_dict(self) -> dict[str, str]:
        return dict(sorted(self._paths.items()))


class ResolvedPadControl(BaseModel):
    """Single-source-of-truth elaborated control record for one Pad across all emitters."""

    model_config = ConfigDict(frozen=True)

    pad_name: str
    reg_lower: str
    pad_kind: str
    domain_key: str
    upf_domain: str
    core_module: str
    dft_bypass_module: str
    padring_inst_rel: str
    effective_module: str | None = None
    vsel_signal: str | None = None
    is_dual_pad_secondary: bool = False
    dual_pad_partner: str | None = None
    # Hold / retention / isolation single truth
    has_hw_hold: bool
    phys_hold_port: str | None = None
    phys_hold_active: str = "high"
    needs_soft_ret: bool
    save_port: str | None
    emulate_rte: bool
    od_capable: bool
    input_on_reset: bool

    @property
    def needs_aon_stage(self) -> bool:
        return bool(self.save_port or self.emulate_rte or self.needs_soft_ret)

    hold_port_name: str | None = None
    iso_signal: str | None = None
    is_ana_active_at_reset: bool
    # WARL pruning & static fallback literals (shared by RTL and SystemRDL)
    warl_fields: tuple[tuple[str, int], ...] = ()
    ds_encode: dict[str, str] = Field(default_factory=dict)
    static_fallbacks: dict[str, str] = Field(default_factory=dict)
    # UPF clamp policies
    upf_clamp0_pins: tuple[str, ...] = ()
    upf_clamp1_pins: tuple[str, ...] = ()
    phys_clamp_oe: int | None = None


class ResolvedSdcCase(BaseModel):
    """Pre-solved, pre-verified SDC case_analysis artifact."""

    model_config = ConfigDict(frozen=True)

    key: str
    filename: str
    title: str
    assignments: tuple[tuple[str, int], ...] = ()
    warnings: tuple[str, ...] = ()


class ResolvedScenarioPadSelection(BaseModel):
    """Single pad selection in a timing scenario."""

    model_config = ConfigDict(frozen=True)

    signal: str
    func_idx: int
    dir: str
    is_clock: bool
    owner_ip: str
    clear_ana_en: bool = False


class ResolvedScenarioSelection(BaseModel):
    """Pre-solved pad and IN_MUX selections for a single timing scenario."""

    model_config = ConfigDict(frozen=True)

    pads: dict[str, ResolvedScenarioPadSelection] = Field(default_factory=dict)
    in_muxes: dict[str, str] = Field(default_factory=dict)


class SymbolTable(BaseModel):
    """Cross-module artifact paths and global DFT enable identifiers."""

    model_config = ConfigDict(frozen=True)

    artifact_paths: dict[str, str] = Field(default_factory=dict)
    dft_enable_idents: tuple[str, ...] = ()


class ElaboratedDesign(BaseModel):
    """Frozen full-chip elaborated model consumed read-only by all dumb emitters."""

    model_config = ConfigDict(frozen=True)

    _snapshot: PinmuxIR = PrivateAttr()

    @property
    def ir(self) -> PinmuxIR:
        """Give each consumer an isolated view of the same private snapshot."""
        return self._snapshot.model_copy(deep=True)

    pads: tuple[ResolvedPadControl, ...]
    pad_by_name: dict[str, ResolvedPadControl]
    aon_supply_nets: tuple[str, str]
    active_padring_sides: tuple[str, ...]
    sdc_cases: tuple[ResolvedSdcCase, ...]
    scenario_selections: dict[str, ResolvedScenarioSelection] = Field(default_factory=dict)
    symbols: SymbolTable


def _collect_all_poc_nets(ir: PinmuxIR) -> list[BankPocNet]:
    out: list[BankPocNet] = []
    for bank in sorted(ir.bank_poc_nets_all.keys()):
        out.extend(ir.bank_poc_nets_all[bank])
    return out


def _poc_has_rtl_driver(ir: PinmuxIR, bnet: BankPocNet) -> bool:
    drv_pad = ir.get_pad(bnet.driver_cell)
    pc = ir.tech.phys_cells.get(drv_pad.cell_type) if drv_pad else None
    return bool(pc and drv_pad and pc.resolve_module(drv_pad.side))


def _poc_net_sides(ir: PinmuxIR, bnet: BankPocNet) -> tuple[str, set[str]]:
    drv_side = bnet.driver_side
    sink_sides: set[str] = set()
    for p in ir.pads:
        if p.io_bank != bnet.io_bank or not p.side or p.is_dual_pad_secondary:
            continue
        if p.pad_kind == "ANA_CELL" and ir.tech.target == "fpga" and ir.tech.fpga_analog_mode == "omit":
            continue
        cd = ir.tech.io_cells.get(p.cell_type)
        if cd and bnet.net_suffix in cd.bank_net_sinks.values():
            sink_sides.add(p.side[0])
    return drv_side, sink_sides


def _compute_active_padring_sides(ir: PinmuxIR) -> tuple[str, ...]:
    if not ir.global_cfg.split_by_side:
        return ()
    is_fpga = ir.tech.target == "fpga"
    cand_sides = sorted({p.side[0] for p in ir.pads if p.side and p.pad_kind != "ANA_DIRECT"})
    poc_nets = _collect_all_poc_nets(ir)
    active: list[str] = []
    for s in cand_sides:
        has_content = False
        # Check POC net ports/wires scoped to this side
        for bnet in poc_nets:
            has_internal_drv = ir.global_cfg.pg_in_rtl and _poc_has_rtl_driver(ir, bnet)
            if bnet.sink_count == 0 and not has_internal_drv:
                continue
            drv_side, sink_sides = _poc_net_sides(ir, bnet)
            all_sides = sink_sides | ({drv_side} if drv_side else set())
            if s in all_sides:
                if has_internal_drv or s in sink_sides:
                    has_content = True
                    break
        if not has_content:
            for p in ir.pads:
                if not p.side or p.side[0] != s or p.pad_kind == "ANA_DIRECT":
                    continue
                if p.pad_kind == "ANA_CELL":
                    if not (is_fpga and ir.tech.fpga_analog_mode == "omit"):
                        has_content = True
                        break
                elif p.is_phys_pad:
                    if ir.global_cfg.pg_in_rtl:
                        pc = ir.tech.phys_cells.get(p.cell_type)
                        if pc and pc.resolve_module(p.side):
                            has_content = True
                            break
                else:
                    has_content = True
                    break
        if has_content:
            active.append(s)
    return tuple(active)


def _resolve_aon_supply_nets(ir: PinmuxIR) -> tuple[str, str]:
    aon_set = {d.upper() for d in ir.global_cfg.aon_domains}
    # 1. AON signal pad whose bank core_supply_net contains "AON"
    for p in ir.pads:
        if p.is_signal_pad and p.power_domain.upper() in aon_set:
            bank = ir.io_banks.get(p.io_bank)
            if bank and "AON" in bank.core_supply_net.upper() and bank.core_ground_net:
                return bank.core_supply_net, bank.core_ground_net
    # 2. Any bank whose core_supply_net contains "AON"
    for _, bank in sorted(ir.io_banks.items()):
        if "AON" in bank.core_supply_net.upper() and bank.core_ground_net:
            return bank.core_supply_net, bank.core_ground_net
    # 3. First AON signal pad bank (if non-empty)
    for p in ir.pads:
        if p.is_signal_pad and p.power_domain.upper() in aon_set:
            bank = ir.io_banks.get(p.io_bank)
            if bank and bank.core_supply_net and bank.core_ground_net:
                return bank.core_supply_net, bank.core_ground_net
    # 4. Fallback
    return "VDD_AON", "VSS"


def _upf_domain_name(domain: str) -> str:
    if not domain:
        return ""
    return domain if domain.upper().startswith("PD_") else f"PD_{domain}"


def _resolve_iso_signal(ir: PinmuxIR, p: Pad) -> str:
    if p.iso_ctrl:
        return to_sv_ident(p.iso_ctrl)
    dom_stem = p.power_domain.lower().removeprefix("pd_")
    try:
        return ir.global_cfg.iso_ctrl_pattern.format(domain_lower=dom_stem)
    except (KeyError, ValueError, IndexError) as exc:
        raise ValueError(f"Invalid iso_ctrl_pattern {ir.global_cfg.iso_ctrl_pattern!r}: {exc}") from exc


def _unique_dft_en_idents(ir: PinmuxIR) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in ir.get_dft_modes_sorted():
        for ident in extract_expr_identifiers(m.enable_expr):
            if ident not in seen:
                seen.add(ident)
                out.append(ident)
    return out


def solve_case(ir: PinmuxIR, target: str | None) -> dict[str, int]:
    """Activate the selected mode and suppress all higher-priority modes. Check each constraint as soon as its inputs are bound."""
    modes = ir.get_dft_modes_sorted()
    deps = {m.mode_name: set(extract_expr_identifiers(m.enable_expr)) for m in modes}
    constrained = modes
    if target:
        idx = next(i for i, m in enumerate(modes) if m.mode_name == target)
        constrained = modes[: idx + 1]
    pending = sorted(constrained, key=lambda m: len(deps[m.mode_name]))
    order = list(dict.fromkeys(k for m in pending for k in sorted(deps[m.mode_name])))
    values: dict[str, int] = {}
    remaining = 100_000

    def search(i: int) -> bool:
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            raise ValueError(f"DFT case {target}: search budget exceeded")
        for m in pending:
            if deps[m.mode_name].issubset(values):
                result = eval_bool_expr(m.enable_expr, values)
                if result is None:
                    raise ValueError(f"Invalid expression for {m.mode_name}: {m.enable_expr}")
                if result != (m.mode_name == target):
                    return False
        if i == len(order):
            return True
        key = order[i]
        for bit in (0, 1):
            values[key] = bit
            if search(i + 1):
                return True
        del values[key]
        return False

    try:
        if search(0):
            return {k: values.get(k, 0) for k in _unique_dft_en_idents(ir)}
    except RecursionError as exc:
        raise ValueError("DFT case too complex") from exc
    raise ValueError(f"No effective DFT assignment for {target or 'functional mode'}")


def _elaborate_sdc_cases(
    ir: PinmuxIR,
    pad_by_name: dict[str, ResolvedPadControl],
    all_idents: list[str],
    registry: ArtifactRegistry,
) -> tuple[tuple[ResolvedSdcCase, ...], dict[str, ResolvedScenarioSelection]]:
    cases: list[ResolvedSdcCase] = []
    scenario_selections: dict[str, ResolvedScenarioSelection] = {}
    inact = solve_case(ir, None)

    # 1. Functional base
    fb_rel = registry.register("sdc:func_base", "sdc/pinmux_case_func_base.sdc")
    cases.append(
        ResolvedSdcCase(
            key="func_base",
            filename=fb_rel,
            title="Functional base mode: all DFT modes forced inactive",
            assignments=tuple((f"*/{ident}", inact[ident]) for ident in all_idents),
        )
    )

    # 2. DFT modes
    modes_sorted = ir.get_dft_modes_sorted()
    for active_obj in modes_sorted:
        active_mode = active_obj.mode_name
        chosen_vals = solve_case(ir, active_mode)
        fname = f"pinmux_case_{active_mode.lower()}.sdc"
        rel = registry.register(f"sdc:dft:{active_mode}", f"sdc/{fname}")
        cases.append(
            ResolvedSdcCase(
                key=f"dft:{active_mode}",
                filename=rel,
                title=f"DFT mode: {active_mode}",
                assignments=tuple((f"*/{ident}", chosen_vals[ident]) for ident in all_idents),
            )
        )

    # 3. Timing scenarios
    pat = ir.reg_layout.external_csr_tool.core_cfg_port_pattern
    fs_w = get_reg_field_width(ir.reg_layout, "FUNC_SEL", 4)
    for sc_name, entries in ir.get_scenarios().items():
        sc_low = sc_name.lower()
        fname = f"pinmux_case_{sc_low}.sdc" if sc_low.startswith("func_") else f"pinmux_case_func_{sc_low}.sdc"
        rel = registry.register(f"sdc:scenario:{sc_name}", f"sdc/{fname}")

        assigns: list[tuple[str, int]] = [(f"*/{ident}", inact[ident]) for ident in all_idents]
        explicit_pads = {e.pad_name for e in entries}
        emitted_fs_pads: set[str] = set()
        emitted_ana_pads: set[str] = set()
        emitted_inmux: set[str] = set()
        sc_pads: dict[str, ResolvedScenarioPadSelection] = {}
        sc_in_muxes: dict[str, str] = {}

        def _record_pad_sel(
            p_obj: Pad,
            f_idx_val: int,
            target_pads: dict[str, ResolvedScenarioPadSelection],
        ) -> ResolvedScenarioPadSelection:
            sig_n = p_obj.funcs.get(f_idx_val, "")
            attr = ir.signal_attrs.get(sig_n)
            rp = pad_by_name[p_obj.pad_name]
            clear_ana_en = p_obj.pad_kind == "ANA_MIXED" and "ana_en" in {fn for fn, _ in rp.warl_fields}
            sel = ResolvedScenarioPadSelection(
                signal=sig_n,
                func_idx=f_idx_val,
                dir=attr.dir if attr else "",
                is_clock=bool(attr.is_clock) if attr else False,
                owner_ip=attr.owner_ip if attr else "",
                clear_ana_en=clear_ana_en,
            )
            target_pads[p_obj.pad_name] = sel
            return sel

        def _append_pad_fs_and_ana(
            p_obj: Pad,
            f_idx_val: int,
            target_assigns: list[tuple[str, int]],
            fs_seen: set[str],
            ana_seen: set[str],
            clear_ana_en: bool,
        ) -> None:
            rp = pad_by_name[p_obj.pad_name]
            if p_obj.has_mux and "func_sel" in dict(rp.warl_fields) and p_obj.pad_name not in fs_seen:
                fs_seen.add(p_obj.pad_name)
                fs_port = pat.format(reg_lower=p_obj.reg_lower, field_lower="func_sel")
                if fs_w == 1:
                    target_assigns.append((f"*/{fs_port}", f_idx_val & 1))
                else:
                    for b in range(fs_w):
                        target_assigns.append((f"*/{fs_port}\\[{b}\\]", (f_idx_val >> b) & 1))
            if clear_ana_en and p_obj.pad_name not in ana_seen:
                ana_seen.add(p_obj.pad_name)
                ana_port = pat.format(reg_lower=p_obj.reg_lower, field_lower="ana_en")
                target_assigns.append((f"*/{ana_port}", 0))

        for e in entries:
            pad = ir.get_pad(e.pad_name)
            if not pad:
                continue
            f_idx = (
                int(e.lock_func)
                if e.lock_func.isdigit()
                else next((idx for idx, name in pad.funcs.items() if name == e.lock_func), 0)
            )
            psel = _record_pad_sel(pad, f_idx, sc_pads)
            _append_pad_fs_and_ana(pad, f_idx, assigns, emitted_fs_pads, emitted_ana_pads, psel.clear_ana_en)
            if e.lock_inmux_pad:
                sig_name = e.lock_func if not e.lock_func.isdigit() else pad.funcs.get(int(e.lock_func), "")
                im = ir.in_muxes.get(sig_name)
                if im:
                    sc_in_muxes[sig_name] = e.lock_inmux_pad
                if im and im.multi_src_mode == "REG_SEL":
                    src = next((s for s in im.sources if s.pad_name == e.lock_inmux_pad), None)
                    sel_idx = src.sel_idx if src is not None else 0
                    if im.reg_name not in emitted_inmux:
                        emitted_inmux.add(im.reg_name)
                        fld = ir.reg_layout.in_mux_reg.field_name.lower()
                        port = pat.format(reg_lower=im.reg_name.lower(), field_lower=fld)
                        w = ceil_log2(len(im.sources))
                        if w == 1:
                            assigns.append((f"*/{port}", sel_idx & 1))
                        else:
                            for b in range(w):
                                assigns.append((f"*/{port}\\[{b}\\]", (sel_idx >> b) & 1))
                    if src is not None and src.pad_name not in explicit_pads:
                        src_pad = ir.get_pad(src.pad_name)
                        if src_pad is not None:
                            src_sel = _record_pad_sel(src_pad, src.func_idx, sc_pads)
                            _append_pad_fs_and_ana(
                                src_pad,
                                src.func_idx,
                                assigns,
                                emitted_fs_pads,
                                emitted_ana_pads,
                                src_sel.clear_ana_en,
                            )

        sc_sel = ResolvedScenarioSelection(
            pads=dict(sorted(sc_pads.items())),
            in_muxes=dict(sorted(sc_in_muxes.items())),
        )
        object.__setattr__(sc_sel, "pads", MappingProxyType(sc_sel.pads))
        object.__setattr__(sc_sel, "in_muxes", MappingProxyType(sc_sel.in_muxes))
        scenario_selections[sc_name] = sc_sel

        cases.append(
            ResolvedSdcCase(
                key=f"scenario:{sc_name}",
                filename=rel,
                title=f"Timing scenario: {sc_name}",
                assignments=tuple(assigns),
            )
        )

    return tuple(cases), scenario_selections


def elaborate_design(ir: PinmuxIR) -> ElaboratedDesign:
    """Lower PinmuxIR into a frozen, single-source-of-truth ElaboratedDesign."""
    csr_tech = ir.effective_csr_tech
    aon_set = {d.upper() for d in ir.global_cfg.aon_domains}
    dom_map = {d.name: d for d in ir.domains}
    active_sides = _compute_active_padring_sides(ir)
    aon_supply_nets = _resolve_aon_supply_nets(ir)
    all_en_idents = _unique_dft_en_idents(ir)

    resolved_pads: list[ResolvedPadControl] = []
    pad_by_name: dict[str, ResolvedPadControl] = {}

    dual_pad_partners: dict[str, str] = {}
    dp_groups: dict[str, list[Pad]] = {}
    for p in ir.pads:
        cd_p = ir.tech.io_cells.get(p.cell_type)
        if cd_p and cd_p.dual_pad and p.diff_pair:
            dp_groups.setdefault(p.diff_pair, []).append(p)
    for members in dp_groups.values():
        if len(members) == 2:
            dual_pad_partners[members[0].pad_name] = members[1].pad_name
            dual_pad_partners[members[1].pad_name] = members[0].pad_name

    for p in ir.pads:
        pl = p.reg_lower
        dom_key = (p.power_domain if ir.global_cfg.split_by_domain else "ALL") if p.is_signal_pad else ""
        dom_info = dom_map.get(dom_key)
        core_mod = dom_info.core_module if dom_info else "pinmux_core"
        dft_mod = dom_info.dft_bypass_module if dom_info else "dft_pad_bypass"
        padring_rel = (
            f"u_padring_{ir.tech.target}_{p.side[0].lower()}/u_{pl}"
            if ir.global_cfg.split_by_side and p.side
            else f"u_{pl}"
        )

        csr_cd = csr_tech.io_cells.get(p.cell_type)
        phys_cd = ir.tech.io_cells.get(p.cell_type)
        phys_pc = ir.tech.phys_cells.get(p.cell_type)
        eff_mod = (
            phys_cd.resolve_module(p.side)
            if phys_cd is not None
            else (phys_pc.resolve_module(p.side) if phys_pc is not None else None)
        )
        bank_obj = ir.io_banks.get(p.io_bank)
        vsel_sig = (
            to_sv_ident(bank_obj.vsel_ctrl)
            if (phys_cd and phys_cd.port_name("vsel") and bank_obj and bank_obj.vsel_ctrl)
            else None
        )
        is_sec = p.is_dual_pad_secondary
        partner = dual_pad_partners.get(p.pad_name)

        has_hw_hold = bool(p.is_signal_pad and not is_sec and csr_cd and csr_cd.port_name("hold"))
        phys_hold_port = phys_cd.port_name("hold") if phys_cd else None
        phys_hold_active = phys_cd.port_active("hold") if phys_cd else "high"
        needs_soft_ret = False if is_sec else p.needs_soft_ret
        hold_port_name = f"{pl}_pad_hold_en" if has_hw_hold else (f"{pl}_soft_hold_en" if needs_soft_ret else None)
        is_ana_active = p.pad_kind == "ANA_MIXED" and p.rst_ana_en == 1

        warl_list: list[tuple[str, int]] = []
        if p.is_signal_pad and not is_sec:
            for rf in ir.reg_layout.pad_reg_fields:
                if check_field_warl(rf, p, csr_tech):
                    warl_list.append((rf.name.lower(), get_effective_field_width(rf, p, csr_tech)))
        warl_fields = tuple(warl_list)

        ds_enc = dict((csr_cd.encode.get("ds") or {}) if csr_cd else {})
        ds_lit = ds_enc.get(p.rst_ds, "0")
        try:
            ds_val = parse_int_auto(ds_lit, 0) & 0x7
        except ValueError:
            ds_val = 0

        static_fallbacks = {
            "pull": f"2'd{PULL_ENCODE.get(p.rst_pull.upper(), 0)}",
            "ds": f"3'd{ds_val}",
            "smt": f"1'b{p.rst_smt & 1}",
            "sr": f"1'b{SLEW_ENCODE.get(p.rst_sr.upper(), 0)}",
            "ana_en": f"1'b{p.rst_ana_en & 1}" if p.pad_kind == "ANA_MIXED" else "1'b0",
            "sleep_mode": f"3'd{SLEEP_ENCODE.get(p.sleep_mode, 0)}",
        }

        iso_sig: str | None = None
        clamp0: tuple[str, ...] = ()
        clamp1: tuple[str, ...] = ()
        phys_clamp_oe: int | None = None

        if p.is_signal_pad and not is_sec and p.power_domain and p.power_domain.upper() not in aon_set and p.hold_ctrl:
            iso_sig = _resolve_iso_signal(ir, p)
            oe_active = phys_cd.port_active("oe") if phys_cd else "high"
            # These clamps terminate at the CLOSED AON latch, never at the pad.
            phys_clamp_oe = 1 if oe_active == "low" else 0

            dft_inst = f"${{PINMUX_HIER_PREFIX}}u_{dft_mod}"
            all_sigs = [
                f"{dft_inst}/{pl}_pad_o",
                f"{dft_inst}/{pl}_pad_oe",
                f"{dft_inst}/{pl}_pad_ie",
                f"{dft_inst}/{pl}_pad_od_en",
                f"{dft_inst}/{pl}_pad_virt_od_en",
                f"{dft_inst}/{pl}_pad_ana_en",
                f"{dft_inst}/{pl}_pad_pull",
                f"{dft_inst}/{pl}_pad_ds",
                f"{dft_inst}/{pl}_pad_smt",
                f"{dft_inst}/{pl}_pad_sr",
            ]
            if has_hw_hold:
                all_sigs.append(f"{dft_inst}/{pl}_pad_hold_en")
            if needs_soft_ret:
                all_sigs.append(f"{dft_inst}/{pl}_soft_hold_en")

            clamp_1_set: set[str] = set()
            if hold_port_name:
                clamp_1_set.add(f"{dft_inst}/{hold_port_name}")

            clamp0 = tuple(s for s in all_sigs if s not in clamp_1_set)
            clamp1 = tuple(s for s in all_sigs if s in clamp_1_set)

        rp = ResolvedPadControl(
            pad_name=p.pad_name,
            reg_lower=pl,
            pad_kind=p.pad_kind,
            domain_key=dom_key,
            upf_domain=_upf_domain_name(p.power_domain),
            core_module=core_mod,
            dft_bypass_module=dft_mod,
            padring_inst_rel=padring_rel,
            effective_module=eff_mod,
            vsel_signal=vsel_sig,
            is_dual_pad_secondary=is_sec,
            dual_pad_partner=partner,
            has_hw_hold=has_hw_hold,
            phys_hold_port=phys_hold_port,
            phys_hold_active=phys_hold_active,
            needs_soft_ret=needs_soft_ret,
            hold_port_name=hold_port_name,
            iso_signal=iso_sig,
            save_port="pmu_save_" + p.power_domain.lower().removeprefix("pd_") if iso_sig else None,
            emulate_rte=has_hw_hold and not phys_hold_port,
            input_on_reset=bool(p.strap_sig or any(m.dft_role == "MODE_ENTRY" for m in p.dft_mappings)),
            od_capable=any(ir.signal_attrs[s].is_od for s in p.funcs.values() if s in ir.signal_attrs),
            is_ana_active_at_reset=is_ana_active,
            warl_fields=warl_fields,
            ds_encode=ds_enc,
            static_fallbacks=static_fallbacks,
            upf_clamp0_pins=clamp0,
            upf_clamp1_pins=clamp1,
            phys_clamp_oe=phys_clamp_oe,
        )
        resolved_pads.append(rp)
        pad_by_name[p.pad_name] = rp

    # Register all canonical artifact paths (case-insensitive collision check)
    registry = ArtifactRegistry()
    registry.register("rtl:pkg", "rtl/pinmux_pkg.sv")
    for dom in ir.domains:
        registry.register(f"rtl:core:{dom.name}", f"rtl/{dom.core_module}.sv")
        registry.register(f"rtl:dft:{dom.name}", f"rtl/{dom.dft_bypass_module}.sv")
    if any(p.needs_aon_stage for p in resolved_pads):
        registry.register("rtl:ret_aon", "rtl/pinmux_ret_aon.sv")
    for s in active_sides:
        registry.register(f"rtl:padring:{s}", f"rtl/padring_{ir.tech.target}_{s.lower()}.sv")
    registry.register("rtl:padring", f"rtl/padring_{ir.tech.target}.sv")

    for grp in ir.get_csr_groups():
        registry.register(f"csr:{grp}", f"csr/pinmux_csr_{grp.lower()}.rdl")

    if ir.global_cfg.pkg_style == "flip_chip":
        registry.register("pnr:innovus", "pnr/innovus_bump.tcl")
    else:
        registry.register("pnr:innovus", "pnr/chip.io")
    if ir.tech.target == "asic":
        registry.register("pnr:innovus_check", "pnr/innovus_check.tcl")
    registry.register("pnr:icc2", "pnr/icc2_io_place.tcl")
    registry.register("pnr:preserve_snps", "pnr/pinmux_preserve_snps.tcl")
    registry.register("pnr:preserve_cdns", "pnr/pinmux_preserve_cdns.tcl")

    sdc_cases, scenario_selections = _elaborate_sdc_cases(ir, pad_by_name, all_en_idents, registry)
    registry.register("sdc:exceptions", "sdc/pinmux_exceptions.sdc")

    registry.register("upf:fragment", "upf/pinmux_upf_fragment.upf")

    registry.register("verify:formal_func", "verify/formal_conn_func.csv")
    for m in ir.get_dft_modes_sorted():
        registry.register(f"verify:formal_dft:{m.mode_name}", f"verify/formal_conn_{m.mode_name.lower()}.csv")
    registry.register("verify:safety_assertions", "verify/pinmux_safety_assertions.sv")
    registry.register("verify:smoke_tb", "verify/tb_pinmux_smoke.sv")
    registry.register("verify:jg_conn", "verify/jg_conn.tcl")
    registry.register("verify:jg_conn_map", "verify/jg_conn_map.csv")
    registry.register("verify:jg_fpv", "verify/jg_fpv.tcl")
    registry.register("verify:jg_superlint", "verify/jg_superlint.tcl")

    registry.register("pkg_pcb:pinmap", "pkg_pcb/pkg_pinmap.csv")
    registry.register("pkg_pcb:pcb_symbol", "pkg_pcb/pcb_symbol_pins.csv")
    registry.register("pkg_pcb:ibis", "pkg_pcb/ibis_map.csv")
    registry.register("pkg_pcb:hw_guide", "pkg_pcb/hw_pinout_guide.xlsx")

    for d in ir.domains:
        registry.register(f"wrappers:domain:{d.name}", f"wrappers/pinmux_domain_{d.name.lower()}_wrap.sv")
    registry.register("wrappers:ref_top", "wrappers/pinmux_ref_top.sv")

    chip_slug = to_sv_ident(ir.global_cfg.chip_name)
    registry.register("sw:c_header", f"sw/{chip_slug}_pinmux.h")
    registry.register("sw:dtsi", f"sw/{chip_slug}_pinctrl.dtsi")

    registry.register("html:viewer", "html/pinmux_viewer.html")

    registry.register("manifest", "manifest/pinmux_manifest.yaml")

    symbols = SymbolTable(
        artifact_paths=registry.as_dict(),
        dft_enable_idents=tuple(all_en_idents),
    )

    for pad in resolved_pads:
        for field in ("ds_encode", "static_fallbacks"):
            object.__setattr__(pad, field, MappingProxyType(getattr(pad, field)))
    object.__setattr__(symbols, "artifact_paths", MappingProxyType(symbols.artifact_paths))
    design = ElaboratedDesign(
        pads=tuple(resolved_pads),
        pad_by_name=pad_by_name,
        aon_supply_nets=aon_supply_nets,
        active_padring_sides=active_sides,
        sdc_cases=sdc_cases,
        scenario_selections=scenario_selections,
        symbols=symbols,
    )
    design._snapshot = ir.model_copy(deep=True)
    object.__setattr__(design, "pad_by_name", MappingProxyType(design.pad_by_name))
    object.__setattr__(design, "scenario_selections", MappingProxyType(design.scenario_selections))
    return design


def ensure_elaborated(target: ElaboratedDesign | PinmuxIR) -> ElaboratedDesign:
    """Accept either a pre-elaborated ElaboratedDesign or a raw PinmuxIR."""
    if isinstance(target, ElaboratedDesign):
        return target
    return elaborate_design(target)
