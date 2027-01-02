"""Static rule checker (Spec Linter) for pinmux_gen v1.4."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .ir import (
    PULL_ENCODE,
    SLEW_ENCODE,
    VALID_CORNER_SIDES,
    VALID_DFT_BYPASS_GENS,
    VALID_DFT_ROLES,
    VALID_EDGE_SIDES,
    VALID_MULTI_SRC_MODES,
    VALID_OE_POLS,
    VALID_PAD_KINDS,
    VALID_PAD_ROLES,
    VALID_PKG_STYLES,
    VALID_PORT_STYLES,
    VALID_RING_ROWS,
    VALID_RST_OVR,
    VALID_SIDES,
    VALID_SIGNAL_DIRS,
    VALID_SLEEP_MODES,
    VALID_UNUSED_POLICIES,
    VALID_UPF_VERSIONS,
    Pad,
    PinmuxIR,
    get_reg_field_width,
)
from .parser import SignalAttrIndex
from .utils import (
    _IDENT_RE,
    _SV_LITERAL_RE,
    SV_KEYWORDS,
    extract_expr_identifiers,
    is_valid_sv_ident,
    parse_bit_range,
    parse_int_auto,
    signal_to_port_base,
    sv_bit_width,
    to_sv_ident,
)

_BUS_IDX_RE = re.compile(r"^([A-Za-z0-9_]+)\[(\d+)\]$")
_RAW_SIG_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\[\d+\])?$")
_VALID_ATTR_OVERRIDE_KEYS = frozenset({"PULL", "DS", "SMT", "SR", "IE", "OE"})
_SINGLE_BIT_REG_FIELDS = frozenset({"SMT", "SR", "IE_OVR_EN", "IE_OVR_VAL", "OE_OVR_EN", "OE_OVR_VAL", "ANA_EN"})
_RDL_INTERNAL_RESERVED = frozenset({"arst_n", "pull_e", "slew_e", "sleep_mode_e"})
_RESERVED_MODE_NAMES = frozenset({"func", "func_base", "exceptions"})
_RESERVED_SCENARIO_NAMES = frozenset({"base", "func_base", "exceptions"})
_VALID_WARL_REQS = frozenset({"", "has_mux", "is_mixed_ana", "has_sleep"})
_VALID_RST_FROMS = frozenset(
    {
        "",
        "Rst_Func",
        "Rst_Pull",
        "Rst_DS",
        "Rst_SMT",
        "Rst_SR",
        "Rst_IE_OvrEn",
        "Rst_IE_OvrVal",
        "Rst_OE_OvrEn",
        "Rst_OE_OvrVal",
        "Rst_Ana_En",
        "Sleep_Mode",
    }
)
_DIGITAL_DFT_ROLES = frozenset({"SCAN_CLK", "SCAN_RST", "SCAN_IN", "SCAN_OUT", "SCAN_BI", "MODE_ENTRY"})
_DFT_IN_ROLES = frozenset({"SCAN_CLK", "SCAN_RST", "SCAN_IN", "MODE_ENTRY"})
_DFT_OUT_ROLES = frozenset({"SCAN_OUT"})
_DFT_BI_ROLES = frozenset({"SCAN_BI"})


@dataclass
class LintIssue:
    """Single lint diagnostic."""

    code: str
    level: str  # ERROR | WARNING
    location: str
    message: str

    def format_line(self) -> str:
        return f"[{self.level}] {self.code} ({self.location}): {self.message}"


@dataclass
class LintResult:
    """Aggregated lint result."""

    issues: list[LintIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[LintIssue]:
        return [i for i in self.issues if i.level == "ERROR"]

    @property
    def warnings(self) -> list[LintIssue]:
        return [i for i in self.issues if i.level == "WARNING"]

    def add_error(self, code: str, location: str, message: str) -> None:
        self.issues.append(LintIssue(code=code, level="ERROR", location=location, message=message))

    def add_warning(self, code: str, location: str, message: str) -> None:
        self.issues.append(LintIssue(code=code, level="WARNING", location=location, message=message))

    def has_failure(self, strict: bool = False) -> bool:
        return bool(self.errors) or (strict and bool(self.warnings))


def _pad_loc(p: Pad) -> str:
    return f"01_PinList!row{p.row_num}:{p.pad_name}"


def lint_ir(ir: PinmuxIR) -> LintResult:
    """Run all Spec Linter rules from spec.md §7 and audit remediation."""
    res = LintResult()
    for code, loc, msg in ir.parse_errors:
        res.add_error(code, loc, msg)

    _check_enums_and_format(ir, res)
    _check_uniqueness_and_collisions(ir, res)
    _check_diff_pairs(ir, res)
    _check_dual_pad_rules(ir, res)
    _check_tech_and_voltage(ir, res)
    _check_funcs_and_signals(ir, res)
    _check_bank_poc_closure(ir, res)
    _check_analog_compliance(ir, res)
    _check_dft_rules(ir, res)
    _check_strap_safety(ir, res)
    _check_nc_anti_floating(ir, res)
    _check_csr_domain_consistency(ir, res)
    _check_clock_cell_readiness(ir, res)
    _check_sleep_hold_ctrl(ir, res)
    _check_timing_scenarios(ir, res)
    _check_warnings(ir, res)
    if not res.errors:
        try:
            _check_lowered_design(ir, res)
        except ValueError as exc:
            res.add_error("E_LOWERING", "design", str(exc))

    return res


def _check_enums_and_format(ir: PinmuxIR, res: LintResult) -> None:
    g = ir.global_cfg
    parse_err_locs = {loc for code, loc, _ in ir.parse_errors if code == "E_PARSE_INT"}
    reg_align = max(1, ir.reg_layout.reg_width // 8)

    if not is_valid_sv_ident(g.chip_name):
        res.add_error("E_IDENT_INVALID", "00_Global:chip_name", f"Invalid SV identifier chip_name '{g.chip_name}'")
    if not is_valid_sv_ident(g.padring_inst):
        res.add_error(
            "E_IDENT_INVALID", "00_Global:padring_inst", f"Invalid SV identifier padring_inst '{g.padring_inst}'"
        )
    if g.pkg_style not in VALID_PKG_STYLES:
        res.add_error("E_ENUM_INVALID", "00_Global:pkg_style", f"Invalid pkg_style '{g.pkg_style}'")
    if g.dft_bypass_gen not in VALID_DFT_BYPASS_GENS:
        res.add_error("E_ENUM_INVALID", "00_Global:dft_bypass_gen", f"Invalid dft_bypass_gen '{g.dft_bypass_gen}'")
    if g.default_oe_pol not in VALID_OE_POLS:
        res.add_error("E_ENUM_INVALID", "00_Global:default_oe_pol", f"Invalid default_oe_pol '{g.default_oe_pol}'")
    if g.max_func_num <= 0:
        res.add_error("E_ENUM_INVALID", "00_Global:max_func_num", f"max_func_num must be > 0, got {g.max_func_num}")
    if g.reg_addr_step <= 0:
        res.add_error("E_ENUM_INVALID", "00_Global:reg_addr_step", f"reg_addr_step must be > 0, got {g.reg_addr_step}")
    elif g.reg_addr_step < reg_align or g.reg_addr_step % reg_align != 0:
        res.add_error(
            "E_REG_OFFSET_ALIGN",
            "00_Global:reg_addr_step",
            f"reg_addr_step={g.reg_addr_step} must be >= {reg_align} and aligned to {reg_align} bytes",
        )
    if g.upf_version not in VALID_UPF_VERSIONS:
        res.add_error(
            "E_ENUM_INVALID", "00_Global:upf_version", f"Invalid upf_version '{g.upf_version}' (must be 1.0 or 2.1)"
        )

    iso_pattern_ok = True
    try:
        if re.search("[{}]", g.iso_ctrl_pattern.replace("{domain_lower}", "")):
            raise ValueError("Only {domain_lower} is supported")
        test_iso = g.iso_ctrl_pattern.format(domain_lower="main")
        if not is_valid_sv_ident(test_iso):
            iso_pattern_ok = False
            res.add_error(
                "E_ISO_PATTERN_INVALID",
                "00_Global:iso_ctrl_pattern",
                f"iso_ctrl_pattern '{g.iso_ctrl_pattern}' produces invalid SV identifier '{test_iso}'",
            )
    except (KeyError, ValueError, IndexError) as exc:
        iso_pattern_ok = False
        res.add_error(
            "E_ISO_PATTERN_INVALID",
            "00_Global:iso_ctrl_pattern",
            f"Invalid iso_ctrl_pattern '{g.iso_ctrl_pattern}': {exc}",
        )

    # Validate reg_layout.reg_width and pad_reg_fields bounds, duplicates, overlap, and exact widths
    if ir.reg_layout.reg_width not in (8, 16, 32, 64):
        res.add_error(
            "E_REG_LAYOUT_INVALID",
            "reg_layout:reg_width",
            f"reg_width must be one of (8, 16, 32, 64), got {ir.reg_layout.reg_width}",
        )
    mux_reg = ir.reg_layout.in_mux_reg
    if not is_valid_sv_ident(mux_reg.field_name) or not is_valid_sv_ident(
        mux_reg.name_template.format(signal_upper="SIG")
    ):
        res.add_error("E_REG_LAYOUT_INVALID", "in_mux_reg", "Invalid register or field name")
    cfg_port = ir.reg_layout.external_csr_tool.core_cfg_port_pattern.format(
        reg_lower="regname", field_lower="fieldname"
    )
    if not is_valid_sv_ident(cfg_port):
        res.add_error("E_REG_LAYOUT_INVALID", "core_cfg_port_pattern", "Invalid port identifier")
    align = ir.reg_layout.in_mux_reg.base_align
    if align <= 0 or align % reg_align:
        res.add_error("E_REG_OFFSET_ALIGN", "in_mux_reg", f"base_align must be a positive multiple of {reg_align}")
    bumps: dict[tuple[float, float], str] = {}
    used_bits: dict[int, str] = {}
    seen_rf_names: set[str] = set()
    for rf in ir.reg_layout.pad_reg_fields:
        fn_up_dup = rf.name.upper()
        if fn_up_dup in seen_rf_names:
            res.add_error(
                "E_REG_LAYOUT_INVALID",
                f"reg_layout:{rf.name}",
                f"Duplicate pad_reg_fields name '{rf.name}'",
            )
        seen_rf_names.add(fn_up_dup)
        req_s = rf.warl_require.strip()
        if req_s not in _VALID_WARL_REQS and not req_s.startswith("ports."):
            res.add_error(
                "E_REG_LAYOUT_INVALID",
                f"reg_layout:{rf.name}",
                f"Unknown warl_require '{rf.warl_require}'",
            )
        if rf.rst_from.strip() not in _VALID_RST_FROMS:
            res.add_error(
                "E_REG_LAYOUT_INVALID",
                f"reg_layout:{rf.name}",
                f"Unknown rst_from '{rf.rst_from}'",
            )
        try:
            msb, lsb = parse_bit_range(rf.bits)
        except ValueError:
            res.add_error("E_REG_LAYOUT_INVALID", f"reg_layout:{rf.name}", f"Invalid bit range '{rf.bits}'")
            continue
        if not (0 <= lsb <= msb < ir.reg_layout.reg_width):
            res.add_error(
                "E_REG_LAYOUT_INVALID",
                f"reg_layout:{rf.name}",
                f"Bit range [{msb}:{lsb}] out of bounds for reg_width={ir.reg_layout.reg_width}",
            )
            continue
        w = msb - lsb + 1
        fn_up = rf.name.upper()
        if fn_up == "PULL" and w != 2:
            res.add_error("E_REG_LAYOUT_INVALID", f"reg_layout:{rf.name}", f"PULL field width must be 2, got {w}")
        elif fn_up == "DS" and not (1 <= w <= 3):
            res.add_error("E_REG_LAYOUT_INVALID", f"reg_layout:{rf.name}", f"DS field width must be 1..3, got {w}")
        elif fn_up == "SLEEP_MODE" and w != 3:
            res.add_error("E_REG_LAYOUT_INVALID", f"reg_layout:{rf.name}", f"SLEEP_MODE field width must be 3, got {w}")
        elif fn_up in _SINGLE_BIT_REG_FIELDS and w != 1:
            res.add_error("E_REG_LAYOUT_INVALID", f"reg_layout:{rf.name}", f"{fn_up} field width must be 1, got {w}")
        for b in range(lsb, msb + 1):
            if b in used_bits:
                res.add_error(
                    "E_REG_LAYOUT_INVALID",
                    f"reg_layout:{rf.name}",
                    f"Bit {b} overlaps with field '{used_bits[b]}'",
                )
            else:
                used_bits[b] = rf.name

    from .ir import default_reg_layout

    standard = {f.name: f for f in default_reg_layout().pad_reg_fields}
    for rf in ir.reg_layout.pad_reg_fields:
        ref = standard.get(rf.name.upper())
        if ref and (rf.sw, rf.hw, rf.rst_from) != (ref.sw, ref.hw, ref.rst_from):
            res.add_error(
                "E_REG_LAYOUT_INVALID", rf.name, f"Expected sw={ref.sw}, hw={ref.hw}, rst_from={ref.rst_from}"
            )
    for direction in ("IE", "OE"):
        if (f"{direction}_OVR_EN" in seen_rf_names) != (f"{direction}_OVR_VAL" in seen_rf_names):
            res.add_error("E_REG_LAYOUT_INVALID", direction, "Override enable and value fields must be paired")
    if any(p.is_signal_pad and p.has_mux for p in ir.pads) and "FUNC_SEL" not in seen_rf_names:
        res.add_error(
            "E_REG_LAYOUT_INVALID",
            "reg_layout:FUNC_SEL",
            "Design has muxed pads but reg_layout.pad_reg_fields is missing 'FUNC_SEL'",
        )

    for bank_name, bank in sorted(ir.io_banks.items()):
        bloc = f"05_IoBanks!row{bank.row_num}:{bank_name}"
        if not is_valid_sv_ident(bank_name):
            res.add_error("E_IDENT_INVALID", bloc, f"IO_Bank '{bank_name}' is not a valid SV/RDL identifier")
        for net_col, net_val in (
            ("IO_Supply_Net", bank.io_supply_net),
            ("IO_Ground_Net", bank.io_ground_net),
            ("Core_Supply_Net", bank.core_supply_net),
            ("Core_Ground_Net", bank.core_ground_net),
        ):
            if not net_val or not is_valid_sv_ident(net_val):
                res.add_error(
                    "E_BANK_SUPPLY_INVALID",
                    bloc,
                    f"IO_Bank '{bank_name}' has missing or invalid {net_col} '{net_val}'",
                )
        if not bank.nominal_voltage:
            res.add_error(
                "E_BANK_SUPPLY_INVALID",
                bloc,
                f"IO_Bank '{bank_name}' must specify Nominal_Voltage",
            )
        if bank.max_sso_ratio is not None and bank.max_sso_ratio <= 0:
            res.add_error("E_ENUM_INVALID", bloc, f"Max_SSO_Ratio must be > 0, got {bank.max_sso_ratio}")

    for attr in ir.signal_attrs_raw:
        loc = f"02_SignalAttr!row{attr.row_num}:{attr.signal_name}"
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*(?:\[(?:\*|\d+(?::\d+)?)\])?$", attr.signal_name):
            res.add_error(
                "E_IDENT_INVALID",
                loc,
                f"Signal_Name '{attr.signal_name}' is not a valid signal identifier or bus pattern",
            )
        if attr.dir not in VALID_SIGNAL_DIRS:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Dir '{attr.dir}'")
        if attr.idle_val_raw != "" and attr.idle_val not in (0, 1):
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Idle_Val '{attr.idle_val_raw}' (must be 0 or 1)")
        if attr.oe_pol is not None and attr.oe_pol not in VALID_OE_POLS:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid OE_Pol '{attr.oe_pol}'")
        if attr.multi_src_mode not in VALID_MULTI_SRC_MODES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Multi_Src_Mode '{attr.multi_src_mode}'")
        if attr.port_style not in VALID_PORT_STYLES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Port_Style '{attr.port_style}'")

    for dm in ir.dft_modes:
        loc = f"03_DftModes!row{dm.row_num}:{dm.mode_name}"
        if not is_valid_sv_ident(dm.mode_name):
            res.add_error("E_IDENT_INVALID", loc, f"Mode_Name '{dm.mode_name}' is not a valid SV/RDL identifier")
        if dm.unused_pad_policy not in VALID_UNUSED_POLICIES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Unused_Pad_Policy '{dm.unused_pad_policy}'")

    for dp in ir.dft_pin_maps:
        loc = f"04_DftPinMap!row{dp.row_num}:{dp.pad_name}"
        if dp.dft_role not in VALID_DFT_ROLES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Dft_Role '{dp.dft_role}'")

    for entry in ir.timing_scenarios:
        loc = f"06_TimingModes!row{entry.row_num}:{entry.scenario_name}"
        if not is_valid_sv_ident(entry.scenario_name):
            res.add_error(
                "E_IDENT_INVALID", loc, f"Scenario_Name '{entry.scenario_name}' is not a valid SV/RDL identifier"
            )

    aon_set = {d.upper() for d in g.aon_domains}
    for p in ir.pads:
        loc = _pad_loc(p)
        if not is_valid_sv_ident(p.pad_name):
            res.add_error("E_IDENT_INVALID", loc, f"Pad_Name '{p.pad_name}' is not a valid SV/RDL identifier")
        elif p.has_csr and p.reg_lower in _RDL_INTERNAL_RESERVED:
            res.add_error(
                "E_IDENT_INVALID", loc, f"Pad_Name '{p.pad_name}' collides with internal SystemRDL name '{p.reg_lower}'"
            )
        if not p.is_signal_pad and (p.hold_ctrl or p.iso_ctrl or p.sleep_mode != "NONE"):
            res.add_error(
                "E_NON_SIGNAL_SLEEP",
                loc,
                f"Non-signal pad '{p.pad_name}' ({p.pad_kind}) must not define Hold_Ctrl, Iso_Ctrl, or Sleep_Mode",
            )
        if p.hold_ctrl and (
            not _RAW_SIG_IDENT_RE.match(p.hold_ctrl) or not is_valid_sv_ident(to_sv_ident(p.hold_ctrl))
        ):
            res.add_error("E_IDENT_INVALID", loc, f"Hold_Ctrl '{p.hold_ctrl}' is not a valid SV identifier")
        if p.analog_sig and not is_valid_sv_ident(p.analog_sig):
            res.add_error("E_IDENT_INVALID", loc, f"Analog_Sig '{p.analog_sig}' is not a valid SV/RDL identifier")
        if p.power_domain and not is_valid_sv_ident(p.power_domain):
            res.add_error("E_IDENT_INVALID", loc, f"Power_Domain '{p.power_domain}' is not a valid SV/RDL identifier")
        if p.csr_group and not is_valid_sv_ident(p.csr_group):
            res.add_error("E_IDENT_INVALID", loc, f"CSR_Group '{p.csr_group}' is not a valid SV/RDL identifier")
        if p.io_bank and not is_valid_sv_ident(p.io_bank):
            res.add_error("E_IDENT_INVALID", loc, f"IO_Bank '{p.io_bank}' is not a valid SV/RDL identifier")
        if p.pad_kind not in VALID_PAD_KINDS:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Pad_Kind '{p.pad_kind}'")
        if p.side not in VALID_SIDES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Side '{p.side}'")
        elif p.pad_kind == "CORNER" and p.side not in VALID_CORNER_SIDES:
            res.add_error(
                "E_SIDE_KIND_MISMATCH",
                loc,
                f"CORNER pad must use corner side {sorted(VALID_CORNER_SIDES)}, got '{p.side}'",
            )
        elif p.pad_kind in VALID_PAD_KINDS and p.pad_kind != "CORNER" and p.side not in VALID_EDGE_SIDES:
            res.add_error(
                "E_SIDE_KIND_MISMATCH",
                loc,
                f"Non-CORNER pad must use edge side {sorted(VALID_EDGE_SIDES)}, got '{p.side}'",
            )
        if p.ring_row not in VALID_RING_ROWS:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Ring_Row '{p.ring_row}'")
        if p.pad_role not in VALID_PAD_ROLES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Pad_Role '{p.pad_role}' (must be empty, P, or N)")
        if p.sleep_mode not in VALID_SLEEP_MODES:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Sleep_Mode '{p.sleep_mode}'")
        if p.rst_ie not in VALID_RST_OVR:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Rst_IE '{p.rst_ie}' (must be AUTO/0/1)")
        if p.rst_oe not in VALID_RST_OVR:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Rst_OE '{p.rst_oe}' (must be AUTO/0/1)")
        if p.is_signal_pad and p.rst_pull not in PULL_ENCODE:
            res.add_error(
                "E_ENUM_INVALID", loc, f"Invalid Rst_Pull '{p.rst_pull}' (must be one of {sorted(PULL_ENCODE)})"
            )
        if p.is_signal_pad and p.rst_sr not in SLEW_ENCODE:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Rst_SR '{p.rst_sr}' (must be one of {sorted(SLEW_ENCODE)})")
        if p.rst_smt_raw and p.rst_smt_raw not in ("0", "1") and f"{loc}.Rst_SMT" not in parse_err_locs:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Rst_SMT '{p.rst_smt_raw}' (must be 0 or 1)")
        if p.rst_ana_en_raw and p.rst_ana_en_raw not in ("0", "1") and f"{loc}.Rst_Ana_En" not in parse_err_locs:
            res.add_error("E_ENUM_INVALID", loc, f"Invalid Rst_Ana_En '{p.rst_ana_en_raw}' (must be 0 or 1)")
        if p.iso_ctrl:
            iso_id = to_sv_ident(p.iso_ctrl)
            if not _RAW_SIG_IDENT_RE.match(p.iso_ctrl) or not is_valid_sv_ident(iso_id):
                res.add_error("E_IDENT_INVALID", loc, f"Iso_Ctrl '{p.iso_ctrl}' is not a valid SV identifier")
        elif (
            p.is_signal_pad
            and p.hold_ctrl
            and p.power_domain
            and p.power_domain.upper() not in aon_set
            and iso_pattern_ok
        ):
            dom_stem = p.power_domain.lower().removeprefix("pd_")
            derived_iso = g.iso_ctrl_pattern.format(domain_lower=dom_stem)
            if not is_valid_sv_ident(derived_iso):
                res.add_error(
                    "E_ISO_PATTERN_INVALID",
                    loc,
                    f"Derived UPF isolation signal '{derived_iso}' for domain '{p.power_domain}' is not a valid SV identifier",
                )
        if p.is_signal_pad and not p.power_domain:
            res.add_error("E_DOMAIN_MISSING", loc, f"Signal pad '{p.pad_name}' must specify Power_Domain")
        if g.pkg_style == "flip_chip" and p.pad_kind not in ("CORNER", "BREAKER"):
            if p.bump_coord:
                parts = [c.strip() for c in p.bump_coord.split(",")]
                ok = len(parts) == 2
                if ok:
                    try:
                        coord = (float(parts[0]), float(parts[1]))
                        ok = all(math.isfinite(x) for x in coord)
                        if ok and p.ball_no.upper() != "NC":
                            if coord in bumps:
                                res.add_error("E_DUP_BUMP", loc, f"Duplicate bump {coord} also at {bumps[coord]}")
                            bumps[coord] = loc
                    except ValueError:
                        ok = False
                if not ok:
                    res.add_error("E_BUMP_COORD_INVALID", loc, f"Invalid Bump_Coord '{p.bump_coord}' (expected 'x,y')")
            elif p.pad_kind in ("DIGITAL", "ANA_MIXED", "ANA_CELL", "ANA_DIRECT", "PG") and p.ball_no.upper() != "NC":
                res.add_warning("W_BUMP_COORD_MISSING", loc, f"Flip-chip pad '{p.pad_name}' has empty Bump_Coord")

    for bank_name, bank in sorted(ir.io_banks.items()):
        if bank.vsel_ctrl and (
            not _RAW_SIG_IDENT_RE.match(bank.vsel_ctrl) or not is_valid_sv_ident(to_sv_ident(bank.vsel_ctrl))
        ):
            res.add_error(
                "E_IDENT_INVALID",
                f"05_IoBanks!row{bank.row_num}:{bank_name}",
                f"Vsel_Ctrl '{bank.vsel_ctrl}' is not a valid SV identifier",
            )

    hold_ports: set[str] = {to_sv_ident(p.hold_ctrl) for p in ir.pads if p.is_signal_pad and p.hold_ctrl}
    iso_ports: set[str] = set()
    for p in ir.pads:
        if not p.is_signal_pad or p.power_domain.upper() in aon_set:
            continue
        if p.iso_ctrl:
            iso_ports.add(to_sv_ident(p.iso_ctrl))
        elif p.hold_ctrl and p.power_domain and iso_pattern_ok:
            dom_stem = p.power_domain.lower().removeprefix("pd_")
            iso_ports.add(g.iso_ctrl_pattern.format(domain_lower=dom_stem))
    for port in sorted(hold_ports & iso_ports):
        res.add_error("E_ISO_CONFLICT", port, "ISO must be asserted after hold and save")


def _check_uniqueness_and_collisions(ir: PinmuxIR, res: LintResult) -> None:
    seen_pads: set[str] = set()
    seen_reg_lower: dict[str, str] = {}
    seen_ring_order: dict[int, str] = {}
    seen_balls: dict[str, str] = {}
    seen_offsets: dict[tuple[str, int], str] = {}
    seen_priorities: dict[int, str] = {}
    seen_modes_ci: dict[str, str] = {}
    seen_dom_ci: dict[str, str] = {}
    seen_dom_stem: dict[str, str] = {}
    seen_grp_ci: dict[str, str] = {}
    seen_bank_ci: dict[str, str] = {}

    for bname, bank in sorted(ir.io_banks.items()):
        bk = bname.lower()
        if bk in seen_bank_ci and seen_bank_ci[bk] != bname:
            res.add_error(
                "E_IDENT_COLLISION",
                f"05_IoBanks!row{bank.row_num}:{bname}",
                f"IO_Bank '{bname}' collides case-insensitively with '{seen_bank_ci[bk]}'",
            )
        seen_bank_ci[bk] = bname

    reg_align = max(1, ir.reg_layout.reg_width // 8)
    max_reg_offset = (1 << 32) - reg_align
    for p in ir.pads:
        if p.ring_order in seen_ring_order:
            res.add_error(
                "E_DUP_RING_ORDER",
                _pad_loc(p),
                f"Duplicate Ring_Order {p.ring_order} (already used by {seen_ring_order[p.ring_order]})",
            )
        else:
            seen_ring_order[p.ring_order] = p.pad_name
        if p.is_signal_pad and p.power_domain:
            dk = p.power_domain.lower()
            if dk in seen_dom_ci and seen_dom_ci[dk] != p.power_domain:
                res.add_error(
                    "E_IDENT_COLLISION",
                    _pad_loc(p),
                    f"Power_Domain '{p.power_domain}' collides case-insensitively with '{seen_dom_ci[dk]}'",
                )
            seen_dom_ci[dk] = p.power_domain
            dom_stem = dk.removeprefix("pd_")
            if not dom_stem:
                res.add_error(
                    "E_IDENT_INVALID",
                    _pad_loc(p),
                    f"Power_Domain '{p.power_domain}' has empty stem after stripping 'pd_' prefix",
                )
            elif dom_stem in seen_dom_stem and seen_dom_stem[dom_stem].lower() != dk:
                res.add_error(
                    "E_IDENT_COLLISION",
                    _pad_loc(p),
                    f"Power_Domain '{p.power_domain}' shares stem '{dom_stem}' with '{seen_dom_stem[dom_stem]}'",
                )
            else:
                seen_dom_stem[dom_stem] = p.power_domain
        if p.has_csr and p.csr_group:
            gk = p.csr_group.lower()
            if gk in seen_grp_ci and seen_grp_ci[gk] != p.csr_group:
                res.add_error(
                    "E_IDENT_COLLISION",
                    _pad_loc(p),
                    f"CSR_Group '{p.csr_group}' collides case-insensitively with '{seen_grp_ci[gk]}'",
                )
            seen_grp_ci[gk] = p.csr_group
        if p.pad_name in seen_pads:
            res.add_error("E_DUP_PAD", _pad_loc(p), f"Duplicate Pad_Name '{p.pad_name}'")
        else:
            seen_pads.add(p.pad_name)
            if p.reg_lower in seen_reg_lower:
                res.add_error(
                    "E_IDENT_COLLISION",
                    _pad_loc(p),
                    f"Pad identifier '{p.reg_lower}' collides with '{seen_reg_lower[p.reg_lower]}'",
                )
            seen_reg_lower[p.reg_lower] = p.pad_name

        if p.ball_no and p.ball_no.upper() != "NC":
            ball_key = p.ball_no.upper()
            if ball_key in seen_balls:
                res.add_error(
                    "E_DUP_BALL",
                    _pad_loc(p),
                    f"Duplicate Ball_No '{p.ball_no}' (already used by {seen_balls[ball_key]})",
                )
            seen_balls[ball_key] = p.pad_name

        if p.has_csr and p.reg_offset is not None:
            if p.reg_offset < 0 or p.reg_offset % reg_align != 0:
                res.add_error(
                    "E_REG_OFFSET_ALIGN",
                    _pad_loc(p),
                    f"Manual Reg_Offset {p.reg_offset} must be >= 0 and aligned to {reg_align} bytes",
                )
            if p.reg_offset > max_reg_offset:
                res.add_error(
                    "E_REG_OFFSET_RANGE",
                    _pad_loc(p),
                    f"Reg_Offset 0x{p.reg_offset:X} exceeds 32-bit CSR address space (max 0x{max_reg_offset:X})",
                )
            key = (p.csr_group, p.reg_offset)
            if key in seen_offsets:
                res.add_error(
                    "E_DUP_REG_OFFSET",
                    _pad_loc(p),
                    f"Duplicate Reg_Offset 0x{p.reg_offset:X} in CSR_Group '{p.csr_group}' (already used by {seen_offsets[key]})",
                )
            seen_offsets[key] = p.pad_name

    # Check Analog_Sig vs Pad_Name (case-insensitive)
    for p in ir.pads:
        if p.analog_sig and p.analog_sig.lower() in seen_reg_lower:
            res.add_error(
                "E_IDENT_COLLISION",
                _pad_loc(p),
                f"Analog_Sig '{p.analog_sig}' collides with Pad_Name '{seen_reg_lower[p.analog_sig.lower()]}'",
            )

    # Check IN_MUX reg_name vs Pad.reg_lower, IN_MUX vs IN_MUX, and IN_MUX reg_offset collisions in same CSR_Group
    grp_pad_regs: dict[tuple[str, str], str] = {(p.csr_group, p.reg_lower): p.pad_name for p in ir.pads if p.has_csr}
    seen_inmux_regs: dict[tuple[str, str], str] = {}
    for sig_name, im in sorted(ir.in_muxes.items()):
        if im.multi_src_mode != "REG_SEL":
            continue
        im_rl = im.reg_name.lower()
        if im_rl in _RDL_INTERNAL_RESERVED:
            res.add_error(
                "E_IDENT_INVALID",
                f"IN_MUX:{sig_name}",
                f"IN_MUX register '{im_rl}' collides with internal SystemRDL name",
            )
        if (im.csr_group, im_rl) in grp_pad_regs:
            res.add_error(
                "E_IDENT_COLLISION",
                f"IN_MUX:{sig_name}",
                f"IN_MUX register '{im_rl}' collides with pad register '{grp_pad_regs[(im.csr_group, im_rl)]}' in CSR_Group '{im.csr_group}'",
            )
        if (im.csr_group, im_rl) in seen_inmux_regs:
            res.add_error(
                "E_IDENT_COLLISION",
                f"IN_MUX:{sig_name}",
                f"IN_MUX register '{im_rl}' collides with IN_MUX '{seen_inmux_regs[(im.csr_group, im_rl)]}' in CSR_Group '{im.csr_group}'",
            )
        else:
            seen_inmux_regs[(im.csr_group, im_rl)] = sig_name
        if im.csr_group:
            gk = im.csr_group.lower()
            if gk in seen_grp_ci and seen_grp_ci[gk] != im.csr_group:
                res.add_error(
                    "E_IDENT_COLLISION",
                    f"IN_MUX:{sig_name}",
                    f"IN_MUX CSR_Group '{im.csr_group}' collides case-insensitively with '{seen_grp_ci[gk]}'",
                )
            seen_grp_ci[gk] = im.csr_group
        if im.reg_offset is not None:
            if im.reg_offset < 0 or im.reg_offset % reg_align:
                res.add_error("E_REG_OFFSET_ALIGN", im.reg_name, f"Unaligned offset {im.reg_offset}")
            if im.reg_offset > max_reg_offset:
                res.add_error(
                    "E_REG_OFFSET_RANGE",
                    f"IN_MUX:{sig_name}",
                    f"IN_MUX Reg_Offset 0x{im.reg_offset:X} exceeds 32-bit CSR address space (max 0x{max_reg_offset:X})",
                )
            key = (im.csr_group, im.reg_offset)
            if key in seen_offsets:
                res.add_error(
                    "E_DUP_REG_OFFSET",
                    f"IN_MUX:{sig_name}",
                    f"IN_MUX Reg_Offset 0x{im.reg_offset:X} collides with '{seen_offsets[key]}' in CSR_Group '{im.csr_group}'",
                )
            seen_offsets[key] = im.reg_name

    # Check duplicate Signal_Name in 02_SignalAttr
    seen_sig_raw: dict[str, int] = {}
    for attr in ir.signal_attrs_raw:
        if attr.signal_name in seen_sig_raw:
            res.add_error(
                "E_DUP_SIGNAL_ATTR",
                f"02_SignalAttr!row{attr.row_num}:{attr.signal_name}",
                f"Duplicate Signal_Name '{attr.signal_name}' (first seen at row {seen_sig_raw[attr.signal_name]})",
            )
        else:
            seen_sig_raw[attr.signal_name] = attr.row_num

    # Global sanitized signal identifier uniqueness (blocks GPIO[0] vs GPIO_0)
    sig_ident_owner: dict[str, str] = {}
    for sig_name in sorted(ir.signal_attrs.keys()):
        sid = to_sv_ident(sig_name)
        if sid in sig_ident_owner and sig_ident_owner[sid] != sig_name:
            attr = ir.signal_attrs[sig_name]
            res.add_error(
                "E_IDENT_COLLISION",
                f"02_SignalAttr!row{attr.row_num}:{sig_name}",
                f"Sanitized signal identifier '{sid}' collides with '{sig_ident_owner[sid]}'",
            )
        else:
            sig_ident_owner[sid] = sig_name

    # Unified IP port-base collision check across expand and pack styles
    port_base_owner: dict[str, tuple[str, str | None]] = {}
    for sig_name in sorted(ir.signal_attrs.keys()):
        attr = ir.signal_attrs[sig_name]
        m_bus = _BUS_IDX_RE.match(sig_name)
        if attr.port_style == "pack" and m_bus:
            bus_base = m_bus.group(1)
            base = f"pin_{to_sv_ident(bus_base)}"
            pack_key: str | None = bus_base
        else:
            base = signal_to_port_base(sig_name)
            pack_key = None
        if base in port_base_owner:
            prev_sig, prev_pack = port_base_owner[base]
            if not (pack_key is not None and prev_pack == pack_key):
                res.add_error(
                    "E_IDENT_COLLISION",
                    f"02_SignalAttr!row{attr.row_num}:{sig_name}",
                    f"RTL IP port base '{base}' collides with signal '{prev_sig}'",
                )
        else:
            port_base_owner[base] = (sig_name, pack_key)

    # Check same CSR_Group pad reg_lower vs generated enum names ({other}_func_e / {inmux}_e)
    grp_enums: dict[tuple[str, str], str] = {}
    for p in ir.pads:
        if p.has_csr and p.has_mux:
            grp_enums[(p.csr_group, f"{p.reg_lower}_func_e")] = p.pad_name
    for _sig_name, im in sorted(ir.in_muxes.items()):
        if im.multi_src_mode == "REG_SEL":
            grp_enums[(im.csr_group, f"{im.reg_name.lower()}_e")] = im.reg_name
    for p in ir.pads:
        if p.has_csr and (p.csr_group, p.reg_lower) in grp_enums:
            res.add_error(
                "E_IDENT_COLLISION",
                _pad_loc(p),
                f"Pad register '{p.reg_lower}' collides with generated SystemRDL enum '{p.reg_lower}' in CSR_Group '{p.csr_group}'",
            )
    for sig_name, im in sorted(ir.in_muxes.items()):
        if im.multi_src_mode == "REG_SEL" and (im.csr_group, im.reg_name.lower()) in grp_enums:
            res.add_error(
                "E_IDENT_COLLISION",
                f"IN_MUX:{sig_name}",
                f"IN_MUX register '{im.reg_name.lower()}' collides with generated SystemRDL enum in CSR_Group '{im.csr_group}'",
            )

    for dm in ir.dft_modes:
        loc = f"03_DftModes!row{dm.row_num}:{dm.mode_name}"
        mk = dm.mode_name.lower()
        if mk in _RESERVED_MODE_NAMES:
            res.add_error(
                "E_IDENT_INVALID",
                loc,
                f"Mode_Name '{dm.mode_name}' collides with reserved SDC/verify output name",
            )
        if mk in seen_modes_ci:
            res.add_error(
                "E_DFT_DUP_MODE", loc, f"Duplicate DFT Mode_Name '{dm.mode_name}' (collides with '{seen_modes_ci[mk]}')"
            )
        seen_modes_ci[mk] = dm.mode_name
        if dm.priority in seen_priorities:
            res.add_error(
                "E_DUP_DFT_PRI",
                loc,
                f"Duplicate DFT Priority {dm.priority} (already used by {seen_priorities[dm.priority]})",
            )
        seen_priorities[dm.priority] = dm.mode_name

    # Scenario_Name reserved/collision checks (against normalized SDC filename stem & DFT Mode_Name)
    seen_scen_stems: dict[str, str] = {}
    checked_scens: set[str] = set()
    for entry in ir.timing_scenarios:
        if entry.scenario_name in checked_scens:
            continue
        checked_scens.add(entry.scenario_name)
        sloc = f"06_TimingModes!row{entry.row_num}:{entry.scenario_name}"
        sc_low = entry.scenario_name.lower()
        sdc_stem = sc_low if sc_low.startswith("func_") else f"func_{sc_low}"
        if sc_low in _RESERVED_SCENARIO_NAMES or sdc_stem in _RESERVED_SCENARIO_NAMES:
            res.add_error(
                "E_IDENT_INVALID",
                sloc,
                f"Scenario_Name '{entry.scenario_name}' collides with reserved SDC filename '{sdc_stem}'",
            )
        elif sdc_stem in seen_scen_stems and seen_scen_stems[sdc_stem] != entry.scenario_name:
            res.add_error(
                "E_IDENT_COLLISION",
                sloc,
                f"Scenario_Name '{entry.scenario_name}' collides with '{seen_scen_stems[sdc_stem]}' on SDC stem '{sdc_stem}'",
            )
        else:
            seen_scen_stems[sdc_stem] = entry.scenario_name
        if sdc_stem in seen_modes_ci:
            res.add_error(
                "E_IDENT_COLLISION",
                sloc,
                f"Scenario_Name '{entry.scenario_name}' (SDC stem '{sdc_stem}') collides with DFT Mode_Name '{seen_modes_ci[sdc_stem]}'",
            )


def _check_diff_pairs(ir: PinmuxIR, res: LintResult) -> None:
    """Validate Diff_Pair membership count, side/bank unity, and ring adjacency."""
    non_internal = [p for p in ir.pads if p.pad_kind not in ("CORNER", "BREAKER", "POC")]
    rank_map = {p.pad_name: idx for idx, p in enumerate(non_internal)}
    groups: dict[str, list[Pad]] = {}
    for p in ir.pads:
        if p.diff_pair:
            groups.setdefault(p.diff_pair, []).append(p)
    for dp, members in sorted(groups.items()):
        loc = _pad_loc(members[0])
        if len(members) != 2:
            res.add_error(
                "E_DIFF_PAIR_COUNT",
                loc,
                f"Diff_Pair '{dp}' must have exactly 2 pads, got {len(members)}: {[m.pad_name for m in members]}",
            )
        sides = sorted({m.side for m in members})
        if len(sides) > 1:
            res.add_error(
                "E_DIFF_PAIR_SPLIT",
                loc,
                f"Diff_Pair '{dp}' spans multiple sides: {sides}",
            )
        banks = sorted({m.io_bank for m in members})
        if len(banks) > 1:
            res.add_error(
                "E_DIFF_PAIR_BANK",
                loc,
                f"Diff_Pair '{dp}' spans multiple IO_Banks: {banks}",
            )
        if len(members) == 2 and members[0].pad_name in rank_map and members[1].pad_name in rank_map:
            if abs(rank_map[members[0].pad_name] - rank_map[members[1].pad_name]) != 1:
                res.add_warning(
                    "W_DIFF_PAIR_NON_ADJ",
                    loc,
                    f"Diff_Pair '{dp}' pads ({members[0].pad_name}, {members[1].pad_name}) are not adjacent in Ring_Order",
                )


def _check_dual_pad_rules(ir: PinmuxIR, res: LintResult) -> None:
    """Validate dual_pad cell pairing (Diff_Pair, Pad_Role P/N, same bank/side/domain, no secondary control)."""
    dp_groups: dict[str, list[Pad]] = {}
    for p in ir.pads:
        cd = ir.tech.io_cells.get(p.cell_type)
        is_dual = bool(cd and cd.dual_pad)
        if is_dual and not p.diff_pair:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                _pad_loc(p),
                f"Dual-pad cell '{p.cell_type}' on '{p.pad_name}' must specify Diff_Pair",
            )
        if p.diff_pair:
            dp_groups.setdefault(p.diff_pair, []).append(p)

    for dp_name, members in sorted(dp_groups.items()):
        dual_members = [m for m in members if (cd := ir.tech.io_cells.get(m.cell_type)) and cd.dual_pad]
        if not dual_members:
            continue
        loc = _pad_loc(members[0])
        if len(members) != 2:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' must have exactly 2 pads, got {len(members)}",
            )
            continue
        if len({m.cell_type for m in members}) != 1:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' members must share the same Cell_Type",
            )
        if len({m.pad_kind for m in members}) != 1:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' members must share the same Pad_Kind",
            )
        if len({m.side for m in members}) != 1:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' members must share the same Side",
            )
        if len({m.io_bank for m in members}) != 1:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' members must share the same IO_Bank",
            )
        if len({m.power_domain for m in members}) != 1:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' members must share the same Power_Domain",
            )
        roles = {m.pad_role for m in members}
        if roles != {"P", "N"}:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' must have exactly one Pad_Role='P' and one 'N', got {sorted(roles)}",
            )
        if len({m.ball_no.upper() == "NC" for m in members}) != 1:
            res.add_error(
                "E_DUAL_PAD_INVALID",
                loc,
                f"Dual-pad Diff_Pair '{dp_name}' cannot be half-unbonded (both P and N must be bonded or both NC)",
            )
        for m in members:
            if m.pad_role == "N":
                if m.active_func_entries:
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(m),
                        f"Dual-pad secondary pad '{m.pad_name}' (Pad_Role=N) must not define Func* mappings",
                    )
                if m.reg_offset_manual:
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(m),
                        f"Dual-pad secondary pad '{m.pad_name}' (Pad_Role=N) must not define manual Reg_Offset",
                    )
                if m.dft_mappings:
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(m),
                        f"Dual-pad secondary pad '{m.pad_name}' (Pad_Role=N) must not define DFT mappings",
                    )
                if m.hold_ctrl or m.iso_ctrl or m.sleep_mode != "NONE":
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(m),
                        f"Dual-pad secondary pad '{m.pad_name}' (Pad_Role=N) must not define Hold_Ctrl, Iso_Ctrl, or Sleep_Mode",
                    )
                if m.strap_sig:
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(m),
                        f"Dual-pad secondary pad '{m.pad_name}' (Pad_Role=N) must not define Strap_Sig",
                    )
                if m.analog_sig or m.rst_ana_en != 0:
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(m),
                        f"Dual-pad secondary pad '{m.pad_name}' (Pad_Role=N) must not define Analog_Sig or Rst_Ana_En",
                    )


_VOLT_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*v(?:_tol)?$", re.IGNORECASE)


def _parse_voltage_v(raw: str) -> float | None:
    m = _VOLT_RE.fullmatch(raw.strip())
    return float(m.group(1)) if m else None


def _check_tech_and_voltage(ir: PinmuxIR, res: LintResult) -> None:
    _check_libraries(ir, res)
    ds_field_w = get_reg_field_width(ir.reg_layout, "DS", 3)

    for p in ir.pads:
        bank = ir.io_banks.get(p.io_bank)
        if bank is None:
            res.add_error("E_BANK_MISSING", _pad_loc(p), f"IO_Bank '{p.io_bank}' not found in 05_IoBanks")
        elif p.io_voltage and bank.nominal_voltage and p.io_voltage != bank.nominal_voltage:
            res.add_error(
                "E_VOLTAGE_MISMATCH",
                _pad_loc(p),
                f"IO_Voltage '{p.io_voltage}' mismatches bank '{p.io_bank}' Nominal_Voltage '{bank.nominal_voltage}'",
            )

        if p.is_phys_pad:
            pc = ir.tech.phys_cells.get(p.cell_type)
            if pc is None:
                res.add_error(
                    "E_CELL_UNKNOWN",
                    _pad_loc(p),
                    f"Physical Cell_Type '{p.cell_type}' not found in tech phys_cells",
                )
            elif pc.kind.upper() != p.pad_kind.upper():
                res.add_error(
                    "E_PHYS_CELL_KIND_MISMATCH",
                    _pad_loc(p),
                    f"Cell_Type '{p.cell_type}' has kind='{pc.kind}' but Pad_Kind='{p.pad_kind}'",
                )
            elif ir.tech.target == "asic" and not pc.resolve_module(p.side):
                res.add_error(
                    "E_CELL_MODULE",
                    _pad_loc(p),
                    f"Physical Cell_Type '{p.cell_type}' has no resolved module for side '{p.side}'",
                )
            continue

        cell_def = ir.tech.io_cells.get(p.cell_type)
        if cell_def is None:
            res.add_error(
                "E_CELL_UNKNOWN",
                _pad_loc(p),
                f"IO Cell_Type '{p.cell_type}' not found in tech io_cells",
            )
            continue

        is_ana_stub = cell_def.category == "ana_direct" or (
            ir.tech.target == "fpga"
            and cell_def.category == "ana_cell"
            and not (cell_def.module or cell_def.module_ns or cell_def.module_ew)
        )
        if not is_ana_stub and not cell_def.resolve_module(p.side):
            res.add_error(
                "E_CELL_MODULE",
                _pad_loc(p),
                f"IO Cell_Type '{p.cell_type}' has no resolved module for side '{p.side}'",
            )

        if cell_def.voltages and "ANY" not in cell_def.voltages and p.io_voltage not in cell_def.voltages:
            res.add_error(
                "E_CELL_VOLTAGE",
                _pad_loc(p),
                f"IO_Voltage '{p.io_voltage}' not supported by Cell_Type '{p.cell_type}' ({cell_def.voltages})",
            )

        if p.ext_max_voltage:
            ext_v = _parse_voltage_v(p.ext_max_voltage)
            if ext_v is None:
                res.add_error(
                    "E_ENUM_INVALID",
                    _pad_loc(p),
                    f"Invalid Ext_Max_Voltage '{p.ext_max_voltage}' (expected format like 1.8V, 3.3V, 5V)",
                )
            else:
                io_v = _parse_voltage_v(p.io_voltage)
                if io_v is not None and ext_v > io_v + 1e-6:
                    tol_ok = "ANY" in cell_def.voltages or any(
                        (cv := _parse_voltage_v(v)) is not None and cv >= ext_v - 1e-6 for v in cell_def.voltages
                    )
                    if not (cell_def.fail_safe and tol_ok):
                        res.add_error(
                            "E_EXT_VOLTAGE_UNSAFE",
                            _pad_loc(p),
                            f"Ext_Max_Voltage '{p.ext_max_voltage}' exceeds IO_Voltage '{p.io_voltage}', "
                            f"requiring fail_safe=true and voltage tolerance in Cell_Type '{p.cell_type}' "
                            f"(fail_safe={cell_def.fail_safe}, voltages={cell_def.voltages})",
                        )

        if cell_def.has_port_path("ports.ds") and cell_def.port_width("ds") > ds_field_w:
            res.add_error(
                "E_DS_WIDTH_OVERFLOW",
                _pad_loc(p),
                f"Cell '{p.cell_type}' DS port width ({cell_def.port_width('ds')}) exceeds CSR DS field width ({ds_field_w})",
            )

        if cell_def.port_name("vsel") and not (bank and bank.vsel_ctrl):
            res.add_error(
                "E_VSEL_UNCONNECTED",
                _pad_loc(p),
                f"Cell '{p.cell_type}' defines ports.vsel but bank '{p.io_bank}' has no Vsel_Ctrl",
            )

        pull_ports = cell_def.ports.get("pull_ports") or []
        if pull_ports:
            for enc_k, enc_lit in sorted((cell_def.encode.get("pull") or {}).items()):
                if sv_bit_width(enc_lit) > len(pull_ports):
                    res.add_error(
                        "E_TECH_PULL_WIDTH",
                        _pad_loc(p),
                        f"Cell '{p.cell_type}' encode.pull['{enc_k}']={enc_lit} width ({sv_bit_width(enc_lit)}) > pull_ports ({len(pull_ports)})",
                    )

        if p.is_signal_pad:
            pull_enc = cell_def.encode.get("pull") or {}
            if p.rst_pull and pull_enc and p.rst_pull not in pull_enc:
                res.add_error(
                    "E_RST_PULL_INVALID",
                    _pad_loc(p),
                    f"Rst_Pull '{p.rst_pull}' not valid for Cell_Type '{p.cell_type}' ({list(pull_enc.keys())})",
                )
            ds_enc = cell_def.encode.get("ds") or {}
            if p.rst_ds and ds_enc and p.rst_ds not in ds_enc:
                res.add_error(
                    "E_RST_DS_INVALID",
                    _pad_loc(p),
                    f"Rst_DS '{p.rst_ds}' not valid for Cell_Type '{p.cell_type}' ({list(ds_enc.keys())})",
                )
            slew_enc = cell_def.encode.get("slew") or {}
            if p.rst_sr and slew_enc and p.rst_sr not in slew_enc:
                res.add_error(
                    "E_RST_SR_INVALID",
                    _pad_loc(p),
                    f"Rst_SR '{p.rst_sr}' not valid for Cell_Type '{p.cell_type}' ({list(slew_enc.keys())})",
                )

        # Cross-validate against --csr-tech when specified
        if ir.csr_tech is not None and p.is_signal_pad:
            csr_cdef = ir.csr_tech.io_cells.get(p.cell_type)
            if csr_cdef is None:
                res.add_error(
                    "E_CELL_UNKNOWN",
                    _pad_loc(p),
                    f"IO Cell_Type '{p.cell_type}' not found in csr_tech io_cells",
                )
            else:
                if cell_def.dual_pad != csr_cdef.dual_pad:
                    res.add_error(
                        "E_DUAL_PAD_INVALID",
                        _pad_loc(p),
                        f"Cell_Type '{p.cell_type}' dual_pad mismatch between tech ({cell_def.dual_pad}) and csr_tech ({csr_cdef.dual_pad})",
                    )
                if csr_cdef.has_port_path("ports.ds") and csr_cdef.port_width("ds") > ds_field_w:
                    res.add_error(
                        "E_DS_WIDTH_OVERFLOW",
                        _pad_loc(p),
                        f"csr_tech cell '{p.cell_type}' DS width ({csr_cdef.port_width('ds')}) exceeds CSR DS field width ({ds_field_w})",
                    )
                c_pull = csr_cdef.encode.get("pull") or {}
                if p.rst_pull and c_pull and p.rst_pull not in c_pull:
                    res.add_error(
                        "E_RST_PULL_INVALID",
                        _pad_loc(p),
                        f"Rst_Pull '{p.rst_pull}' not valid in csr_tech '{p.cell_type}' ({list(c_pull.keys())})",
                    )
                c_ds = csr_cdef.encode.get("ds") or {}
                if p.rst_ds and c_ds and p.rst_ds not in c_ds:
                    res.add_error(
                        "E_RST_DS_INVALID",
                        _pad_loc(p),
                        f"Rst_DS '{p.rst_ds}' not valid in csr_tech '{p.cell_type}' ({list(c_ds.keys())})",
                    )
                c_sr = csr_cdef.encode.get("slew") or {}
                if p.rst_sr and c_sr and p.rst_sr not in c_sr:
                    res.add_error(
                        "E_RST_SR_INVALID",
                        _pad_loc(p),
                        f"Rst_SR '{p.rst_sr}' not valid in csr_tech '{p.cell_type}' ({list(c_sr.keys())})",
                    )


def _check_funcs_and_signals(ir: PinmuxIR, res: LintResult) -> None:
    fs_w = get_reg_field_width(ir.reg_layout, "FUNC_SEL", 4)
    max_fs_idx = (1 << fs_w) - 1

    # Check Idle_Val on ALL raw signal_attrs (even unreferenced ones)
    for attr in ir.signal_attrs_raw:
        if attr.dir in ("I", "IO") and attr.idle_val is None:
            res.add_error(
                "E_IDLE_VAL_MISSING",
                f"02_SignalAttr!row{attr.row_num}:{attr.signal_name}",
                f"Signal '{attr.signal_name}' with Dir='{attr.dir}' must specify Idle_Val",
            )

    # Check pack bus Dir, Owner_IP, and per-domain Idle_Val consistency
    pack_dirs: dict[str, tuple[str, str]] = {}
    pack_owners: dict[str, tuple[str, str]] = {}
    for sig_name, attr in sorted(ir.signal_attrs.items()):
        if attr.port_style == "pack":
            m = _BUS_IDX_RE.match(sig_name)
            if m:
                bus_base = m.group(1)
                if bus_base in pack_dirs and pack_dirs[bus_base][0] != attr.dir:
                    res.add_error(
                        "E_PACK_DIR_CONFLICT",
                        f"02_SignalAttr!row{attr.row_num}:{sig_name}",
                        f"Packed bus '{bus_base}' has conflicting Dir '{attr.dir}' vs '{pack_dirs[bus_base][0]}' ({pack_dirs[bus_base][1]})",
                    )
                else:
                    pack_dirs[bus_base] = (attr.dir, sig_name)
                if bus_base in pack_owners and pack_owners[bus_base][0] != attr.owner_ip:
                    res.add_error(
                        "E_PACK_OWNER_CONFLICT",
                        f"02_SignalAttr!row{attr.row_num}:{sig_name}",
                        f"Packed bus '{bus_base}' has conflicting Owner_IP '{attr.owner_ip}' vs '{pack_owners[bus_base][0]}' ({pack_owners[bus_base][1]})",
                    )
                else:
                    pack_owners[bus_base] = (attr.owner_ip, sig_name)

    dom_pack_indices: dict[tuple[str, str], set[int]] = {}
    dom_pack_idles: dict[tuple[str, str], set[int]] = {}
    pack_bus_domains: dict[str, set[str]] = {}
    for p in ir.pads:
        if not p.is_signal_pad:
            continue
        dom_key = p.power_domain if ir.global_cfg.split_by_domain else "ALL"
        for _, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            attr = ir.signal_attrs.get(sig_name)
            if not attr or attr.port_style != "pack":
                continue
            m = _BUS_IDX_RE.match(sig_name)
            if m:
                bus_base = m.group(1)
                bit_idx = int(m.group(2))
                dom_pack_indices.setdefault((dom_key, bus_base), set()).add(bit_idx)
                if ir.global_cfg.split_by_domain and p.power_domain:
                    pack_bus_domains.setdefault(bus_base, set()).add(p.power_domain)
                if attr.dir in ("I", "IO"):
                    dom_pack_idles.setdefault((dom_key, bus_base), set()).add(
                        attr.idle_val if attr.idle_val is not None else 0
                    )
    for bus_base, doms in sorted(pack_bus_domains.items()):
        if len(doms) > 1:
            res.add_error(
                "E_PACK_CROSS_DOMAIN",
                f"02_SignalAttr:{bus_base}[*]",
                f"Packed bus '{bus_base}' spans multiple Power_Domains {sorted(doms)} with split_by_domain=true (use Port_Style=expand or split bus names)",
            )
    for (dom_key, bus_base), idles in sorted(dom_pack_idles.items()):
        idxs = dom_pack_indices.get((dom_key, bus_base), set())
        has_holes = bool(idxs) and len(idxs) < (max(idxs) + 1)
        if len(idles) > 1 and has_holes:
            res.add_error(
                "E_PACK_IDLE_CONFLICT",
                f"02_SignalAttr:{bus_base}[*]({dom_key})",
                f"Packed bus '{bus_base}' in domain '{dom_key}' has unmapped hole bits and inconsistent Idle_Val values {sorted(idles)}",
            )

    for p in ir.pads:
        if not p.is_signal_pad:
            continue
        cell_def = ir.tech.io_cells.get(p.cell_type)
        is_dig_in = bool(cell_def and cell_def.category == "digital_in")
        is_dig_out = bool(cell_def and cell_def.category == "digital_out")
        if is_dig_in and p.rst_oe == "1":
            res.add_error("E_CELL_DIR_UNSUPPORTED", _pad_loc(p), f"Input-only cell '{p.cell_type}' cannot set Rst_OE=1")
        if is_dig_out and p.rst_ie == "1":
            res.add_error(
                "E_CELL_DIR_UNSUPPORTED", _pad_loc(p), f"Output-only cell '{p.cell_type}' cannot set Rst_IE=1"
            )

        seen_pad_funcs: set[str] = set()
        for f_idx, sig_name in p.active_func_entries:
            if f_idx >= ir.global_cfg.max_func_num or f_idx > max_fs_idx:
                res.add_error(
                    "E_FUNC_IDX_OVERFLOW",
                    _pad_loc(p),
                    f"Func{f_idx} exceeds max_func_num={ir.global_cfg.max_func_num} or FUNC_SEL width ({fs_w} bits)",
                )
            if sig_name == "RSVD":
                continue
            if sig_name in seen_pad_funcs:
                res.add_error(
                    "E_DUP_FUNC_ON_PAD",
                    _pad_loc(p),
                    f"Duplicate signal '{sig_name}' on multiple Func* slots of '{p.pad_name}'",
                )
            seen_pad_funcs.add(sig_name)

            attr = ir.signal_attrs.get(sig_name)
            if attr is None:
                res.add_error(
                    "E_SIG_ATTR_MISSING",
                    _pad_loc(p),
                    f"Func{f_idx} signal '{sig_name}' not matched in 02_SignalAttr",
                )
            elif is_dig_in and attr.dir in ("O", "IO"):
                res.add_error(
                    "E_CELL_DIR_UNSUPPORTED",
                    _pad_loc(p),
                    f"Input-only cell '{p.cell_type}' cannot map Dir='{attr.dir}' signal '{sig_name}'",
                )
            elif is_dig_out and attr.dir in ("I", "IO"):
                res.add_error(
                    "E_CELL_DIR_UNSUPPORTED",
                    _pad_loc(p),
                    f"Output-only cell '{p.cell_type}' cannot map Dir='{attr.dir}' signal '{sig_name}'",
                )

        if p.is_passthrough:
            f0_name = p.funcs.get(0, "")
            if p.rst_func_raw and p.rst_func_raw not in ("0", f0_name):
                res.add_error(
                    "E_PASSTHROUGH_RST_FUNC",
                    _pad_loc(p),
                    f"Auto-passthrough pad Rst_Func must be empty, '0', or '{f0_name}', got '{p.rst_func_raw}'",
                )
        elif p.has_mux:
            if p.rst_func_raw == "":
                res.add_error(
                    "E_MUX_RST_FUNC_MISSING",
                    _pad_loc(p),
                    "Muxed pad must specify Rst_Func",
                )
            elif p.rst_func_raw.isdigit():
                idx_val = int(p.rst_func_raw)
                # Allow 0 even if Func0 is empty (represents reset-idle state when Func1+ is populated)
                if idx_val != 0 and idx_val not in p.funcs:
                    res.add_error(
                        "E_MUX_RST_FUNC_INVALID",
                        _pad_loc(p),
                        f"Rst_Func index '{p.rst_func_raw}' is not defined in Func*",
                    )
            elif p.rst_func_raw not in p.funcs.values():
                res.add_error(
                    "E_MUX_RST_FUNC_INVALID",
                    _pad_loc(p),
                    f"Rst_Func signal '{p.rst_func_raw}' is not defined in Func*",
                )
        elif not p.has_func and not p.has_mux:
            if p.rst_func_raw not in ("", "-", "0"):
                res.add_error(
                    "E_NOFUNC_RST_FUNC",
                    _pad_loc(p),
                    f"Pad with no active Func* cannot set Rst_Func='{p.rst_func_raw}' (must be empty or '0')",
                )

    # Cross-domain / cross-CSR_Group / clock PRI_ORDER IN_MUX checks
    for sig, im in sorted(ir.in_muxes.items()):
        if im.is_clock and im.multi_src_mode == "PRI_ORDER":
            res.add_error(
                "E_CLOCK_PRI_ORDER",
                f"IN_MUX:{sig}",
                f"Multi-source clock input '{sig}' cannot use Multi_Src_Mode='PRI_ORDER' (must use REG_SEL + CKMUX)",
            )
        if im.multi_src_mode == "REG_SEL":
            grps = sorted({s.csr_group for s in im.sources if s.csr_group})
            if len(grps) > 1:
                res.add_error(
                    "E_CROSS_CSR_GROUP_IN",
                    f"IN_MUX:{sig}",
                    f"REG_SEL IN_MUX '{sig}' sources span multiple CSR_Groups: {grps}",
                )
        doms = sorted({s.domain for s in im.sources})
        if len(doms) > 1:
            if ir.global_cfg.split_by_domain:
                res.add_error(
                    "E_CROSS_DOMAIN_IN",
                    f"IN_MUX:{sig}",
                    f"Shared input '{sig}' crosses Power_Domains {doms} while split_by_domain=true",
                )
            else:
                res.add_warning(
                    "W_CROSS_DOMAIN_IN",
                    f"Signal:{sig}",
                    f"Shared input '{sig}' crosses Power_Domains {doms}; ensure ISO strategy",
                )


def _check_bank_poc_closure(ir: PinmuxIR, res: LintResult) -> None:
    required_by_bank: dict[str, set[str]] = {}
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        cell_def = ir.tech.io_cells.get(p.cell_type)
        if cell_def and cell_def.bank_net_sinks:
            for net in cell_def.bank_net_sinks.values():
                required_by_bank.setdefault(p.io_bank, set()).add(net)

    provided_by_bank: dict[str, set[str]] = {}
    for (bank, net_suffix), drv_pads in sorted(ir.poc_drivers_raw.items()):
        provided_by_bank.setdefault(bank, set()).add(net_suffix)
        if len(drv_pads) > 1:
            names = [p.pad_name for p in drv_pads]
            res.add_error(
                "E_POC_MULTI_DRIVER",
                f"IO_Bank:{bank}",
                f"Multiple POC cells drive '{bank}_{net_suffix}': {names}",
            )

    for bank, req_nets in sorted(required_by_bank.items()):
        prov = provided_by_bank.get(bank, set())
        missing = sorted(req_nets - prov)
        if missing:
            res.add_error(
                "E_POC_MISSING",
                f"IO_Bank:{bank}",
                f"IO_Bank '{bank}' cells require POC driver net(s) {missing} but no matching POC cell is present",
            )


def _check_analog_compliance(ir: PinmuxIR, res: LintResult) -> None:
    seen_analog: dict[str, str] = {}
    for p in ir.pads:
        if p.pad_kind in ("ANA_MIXED", "ANA_CELL", "ANA_DIRECT"):
            if not p.is_dual_pad_secondary:
                if not p.analog_sig:
                    res.add_error("E_ANA_SIG_MISSING", _pad_loc(p), f"{p.pad_kind} pad requires Analog_Sig")
                else:
                    ak = p.analog_sig.lower()
                    if ak in seen_analog:
                        res.add_error(
                            "E_ANA_SIG_DUP",
                            _pad_loc(p),
                            f"Duplicate Analog_Sig '{p.analog_sig}' (collides with {seen_analog[ak]})",
                        )
                    else:
                        seen_analog[ak] = p.pad_name
        elif p.pad_kind == "DIGITAL":
            if p.analog_sig:
                res.add_error("E_DIG_HAS_ANA_SIG", _pad_loc(p), "DIGITAL pad must not specify Analog_Sig")
            if p.rst_ana_en != 0:
                res.add_error("E_DIG_RST_ANA_EN", _pad_loc(p), "DIGITAL pad must not set Rst_Ana_En != 0")

        if p.is_analog_only:
            if p.has_func:
                res.add_error("E_ANA_HAS_FUNC", _pad_loc(p), f"{p.pad_kind} pad must not define Func*")
            if any(dm.dft_role in _DIGITAL_DFT_ROLES for dm in p.dft_mappings):
                res.add_error("E_ANA_HAS_DFT", _pad_loc(p), f"{p.pad_kind} pad must not have digital Dft_Role")

        cell_def = ir.tech.io_cells.get(p.cell_type)
        if cell_def:
            if p.pad_kind == "DIGITAL" and cell_def.category not in ("digital_bi", "digital_in", "digital_out"):
                res.add_error(
                    "E_CELL_CAT_MISMATCH",
                    _pad_loc(p),
                    f"DIGITAL pad '{p.pad_name}' cannot use non-digital cell '{p.cell_type}' (category='{cell_def.category}')",
                )
            if (
                ir.tech.target == "asic"
                and p.pad_kind in ("ANA_MIXED", "ANA_CELL")
                and not cell_def.analog.get("aio_port")
            ):
                res.add_error(
                    "E_ANA_AIO_MISSING",
                    _pad_loc(p),
                    f"ASIC {p.pad_kind} cell '{p.cell_type}' must define analog.aio_port",
                )
            if p.pad_kind == "ANA_MIXED" and cell_def.category != "mixed_ana":
                res.add_error(
                    "E_ANA_CELL_CAT",
                    _pad_loc(p),
                    f"ANA_MIXED pad must use category='mixed_ana' cell, got '{cell_def.category}'",
                )
            elif p.pad_kind == "ANA_CELL" and cell_def.category != "ana_cell":
                res.add_error(
                    "E_ANA_CELL_CAT",
                    _pad_loc(p),
                    f"ANA_CELL pad must use category='ana_cell' cell, got '{cell_def.category}'",
                )
            elif p.pad_kind == "ANA_DIRECT" and cell_def.category != "ana_direct":
                res.add_error(
                    "E_ANA_CELL_CAT",
                    _pad_loc(p),
                    f"ANA_DIRECT pad must use category='ana_direct' cell, got '{cell_def.category}'",
                )


def _check_dft_rules(ir: PinmuxIR, res: LintResult) -> None:
    mode_names = {m.mode_name for m in ir.dft_modes}
    mode_entry_pads = {dm.pad_name for dm in ir.dft_pin_maps if dm.dft_role == "MODE_ENTRY"}

    internal_dft_ports: set[str] = {"_unused_ok"}
    for p in ir.pads:
        if p.is_signal_pad:
            pl = p.reg_lower
            for suf in (
                "_core_o",
                "_core_c",
                "_core_oe",
                "_core_ie",
                "_core_od_en",
                "_core_virt_od_en",
                "_core_ana_en",
                "_core_pull",
                "_core_ds",
                "_core_smt",
                "_core_sr",
                "_core_sleep_mode",
                "_core_in_iso",
                "_pad_o",
                "_pad_c",
                "_pad_oe",
                "_pad_ie",
                "_pad_od_en",
                "_pad_virt_od_en",
                "_pad_ana_en",
                "_pad_pull",
                "_pad_ds",
                "_pad_smt",
                "_pad_sr",
                "_pad_hold_en",
                "_soft_hold_en",
            ):
                internal_dft_ports.add(f"{pl}{suf}")

    hold_ctrl_ids = {to_sv_ident(p.hold_ctrl) for p in ir.pads if p.hold_ctrl}
    for p in ir.pads:
        if p.hold_ctrl and to_sv_ident(p.hold_ctrl) in internal_dft_ports:
            res.add_error(
                "E_DFT_SIG_CONFLICT",
                _pad_loc(p),
                f"Hold_Ctrl '{p.hold_ctrl}' collides with internal dft_pad_bypass port",
            )
    for m in ir.dft_modes:
        mloc = f"03_DftModes!row{m.row_num}:{m.mode_name}"
        raw_toks = _IDENT_RE.findall(_SV_LITERAL_RE.sub(" ", m.enable_expr or ""))
        bad_tok = False
        for tok in raw_toks:
            if not is_valid_sv_ident(tok):
                res.add_error(
                    "E_IDENT_INVALID",
                    mloc,
                    f"Enable_Expr identifier '{tok}' in mode '{m.mode_name}' is not a valid SV/RDL identifier",
                )
                bad_tok = True
        idents = extract_expr_identifiers(m.enable_expr)
        if not m.enable_expr or (not idents and not bad_tok):
            res.add_error(
                "E_DFT_EMPTY_EXPR",
                mloc,
                f"DFT mode '{m.mode_name}' has empty or identifier-less Enable_Expr",
            )
        elif m.enable_expr:
            expr_s = m.enable_expr.strip()
            if not _validate_bool_expr_syntax(expr_s):
                res.add_error(
                    "E_DFT_EXPR_SYNTAX",
                    mloc,
                    f"DFT mode '{m.mode_name}' has malformed Enable_Expr syntax '{m.enable_expr}'",
                )
        for ident in idents:
            if ident in hold_ctrl_ids or ident in internal_dft_ports:
                res.add_error(
                    "E_DFT_SIG_CONFLICT",
                    mloc,
                    f"Enable_Expr identifier '{ident}' collides with Hold_Ctrl or internal dft_pad_bypass port '{ident}'",
                )

    # MODE_ENTRY power-on reset safety check (prevent power-on self-lockout)
    for p in ir.pads:
        if not p.is_signal_pad or p.pad_name not in mode_entry_pads:
            continue
        rst_sig = p.funcs.get(p.rst_func_idx, "")
        rst_attr = ir.signal_attrs.get(rst_sig)
        if rst_attr and rst_attr.dir == "O":
            res.add_error(
                "E_DFT_SELF_LOCKOUT",
                _pad_loc(p),
                f"MODE_ENTRY pad '{p.pad_name}' reset function '{rst_sig}' must not be pure output (IE=0)",
            )
        if p.rst_ie == "AUTO" and (not rst_sig or rst_sig == "RSVD"):
            res.add_error(
                "E_DFT_SELF_LOCKOUT",
                _pad_loc(p),
                f"MODE_ENTRY pad '{p.pad_name}' has Rst_IE=AUTO with empty/RSVD reset function (IE defaults to 0)",
            )
        if p.rst_ie not in ("1", "AUTO"):
            res.add_error(
                "E_DFT_SELF_LOCKOUT",
                _pad_loc(p),
                f"MODE_ENTRY pad '{p.pad_name}' must have Rst_IE=1 or AUTO at reset",
            )
        if p.rst_oe not in ("0", "AUTO"):
            res.add_error(
                "E_DFT_SELF_LOCKOUT",
                _pad_loc(p),
                f"MODE_ENTRY pad '{p.pad_name}' must have Rst_OE=0 or AUTO at reset",
            )
        if p.rst_ana_en != 0:
            res.add_error(
                "E_DFT_SELF_LOCKOUT",
                _pad_loc(p),
                f"MODE_ENTRY pad '{p.pad_name}' must have Rst_Ana_En=0 at reset",
            )

    seen_pair: set[tuple[str, str]] = set()
    sig_dir_map: dict[str, tuple[str, str]] = {}
    mode_sig_drivers: dict[tuple[str, str], str] = {}
    sig_domains: dict[str, set[str]] = {}
    dft_clk_pads: dict[str, set[str]] = {}
    reserved_dft_ports: set[str] = set(internal_dft_ports)
    for m in ir.dft_modes:
        reserved_dft_ports.update(extract_expr_identifiers(m.enable_expr))
    reserved_dft_ports.update(hold_ctrl_ids)

    for dm in ir.dft_pin_maps:
        loc = f"04_DftPinMap!row{dm.row_num}:{dm.pad_name}"
        if dm.mode_name not in mode_names:
            res.add_error("E_DFT_MODE_UNKNOWN", loc, f"Mode_Name '{dm.mode_name}' not found in 03_DftModes")
        pad = ir.get_pad(dm.pad_name)
        if pad is None:
            res.add_error("E_DFT_PAD_UNKNOWN", loc, f"Pad_Name '{dm.pad_name}' not found in 01_PinList")
            continue
        if not pad.is_signal_pad:
            res.add_error(
                "E_DFT_NON_SIGNAL_PAD",
                loc,
                f"Non-signal pad '{dm.pad_name}' (Pad_Kind='{pad.pad_kind}') cannot appear in 04_DftPinMap",
            )
            continue
        if dm.dft_role == "ANA_FORCE" and pad.pad_kind != "ANA_MIXED":
            res.add_error(
                "E_DFT_ANA_FORCE_INVALID",
                loc,
                f"Dft_Role='ANA_FORCE' requires Pad_Kind='ANA_MIXED', got '{pad.pad_kind}'",
            )

        # MODE_ENTRY self-lockout closure: cannot change role in other modes or force IE=0 / OE=1
        if dm.pad_name in mode_entry_pads:
            if dm.dft_role != "MODE_ENTRY":
                res.add_error(
                    "E_DFT_SELF_LOCKOUT",
                    loc,
                    f"MODE_ENTRY pad '{dm.pad_name}' cannot be reassigned to Dft_Role='{dm.dft_role}' in mode '{dm.mode_name}'",
                )
            ie_ov = dm.attr_override.get("IE", "").upper()
            oe_ov = dm.attr_override.get("OE", "").upper()
            if ie_ov in ("0", "N", "FALSE"):
                res.add_error(
                    "E_DFT_SELF_LOCKOUT",
                    loc,
                    f"MODE_ENTRY pad '{dm.pad_name}' cannot override IE={ie_ov}",
                )
            if oe_ov in ("1", "Y", "TRUE"):
                res.add_error(
                    "E_DFT_SELF_LOCKOUT",
                    loc,
                    f"MODE_ENTRY pad '{dm.pad_name}' cannot override OE={oe_ov}",
                )

        pair = (dm.mode_name, dm.pad_name)
        if pair in seen_pair:
            res.add_error("E_DFT_DUP_PINMAP", loc, f"Duplicate (Mode_Name, Pad_Name) mapping {pair}")
        seen_pair.add(pair)

        if dm.dft_role != "ANA_FORCE" and not dm.dft_sig:
            res.add_error("E_DFT_SIG_MISSING", loc, f"Dft_Role '{dm.dft_role}' requires Dft_Sig")

        # Global sanitized Dft_Sig direction consistency, reserved-port collision, same-mode multi-driver, cross-domain check
        if dm.dft_sig and dm.dft_role in VALID_DFT_ROLES:
            sn = to_sv_ident(dm.dft_sig)
            if not _RAW_SIG_IDENT_RE.match(dm.dft_sig) or not is_valid_sv_ident(sn):
                res.add_error(
                    "E_IDENT_INVALID",
                    loc,
                    f"Dft_Sig '{dm.dft_sig}' sanitizes to invalid/reserved SV identifier '{sn}'",
                )
            if dm.dft_role in ("SCAN_CLK", "SCAN_RST"):
                dft_clk_pads.setdefault(sn, set()).add(dm.pad_name)
            if dm.dft_role in _DFT_IN_ROLES:
                role_dir = "IN"
                cand_ports = [sn]
            elif dm.dft_role in _DFT_OUT_ROLES:
                role_dir = "OUT"
                cand_ports = [sn]
            elif dm.dft_role in _DFT_BI_ROLES:
                role_dir = "BI"
                cand_ports = [f"{sn}_i", f"{sn}_o", f"{sn}_oe"]
            else:
                role_dir = ""
                cand_ports = []

            for cp in cand_ports:
                if cp in reserved_dft_ports:
                    res.add_error(
                        "E_DFT_SIG_CONFLICT",
                        loc,
                        f"Dft_Sig port '{cp}' (from '{dm.dft_sig}') collides with Enable_Expr, Hold_Ctrl, or reserved dft_pad_bypass port",
                    )

            if role_dir:
                for key_sig in cand_ports if role_dir == "BI" else [sn]:
                    if key_sig in sig_dir_map and sig_dir_map[key_sig][0] != role_dir:
                        res.add_error(
                            "E_DFT_SIG_CONFLICT",
                            loc,
                            f"Sanitized Dft_Sig '{key_sig}' (from '{dm.dft_sig}') direction conflict: '{role_dir}' vs '{sig_dir_map[key_sig][0]}' ({sig_dir_map[key_sig][1]})",
                        )
                    else:
                        sig_dir_map[key_sig] = (role_dir, dm.pad_name)
                if role_dir in ("IN", "BI"):
                    drv_key = f"{sn}_i" if role_dir == "BI" else sn
                    ms_key = (dm.mode_name, drv_key)
                    if ms_key in mode_sig_drivers and mode_sig_drivers[ms_key] != dm.pad_name:
                        res.add_error(
                            "E_DFT_SIG_CONFLICT",
                            loc,
                            f"Multiple pads drive Dft_Sig '{drv_key}' in mode '{dm.mode_name}': '{mode_sig_drivers[ms_key]}' and '{dm.pad_name}'",
                        )
                    mode_sig_drivers[ms_key] = dm.pad_name
                    if pad.power_domain:
                        sig_domains.setdefault(drv_key, set()).add(pad.power_domain)

        cell_def = ir.tech.io_cells.get(pad.cell_type)
        csr_cell_def = ir.effective_csr_tech.io_cells.get(pad.cell_type)
        if cell_def and cell_def.category == "digital_in" and dm.dft_role in ("SCAN_OUT", "SCAN_BI"):
            res.add_error(
                "E_CELL_DIR_UNSUPPORTED",
                loc,
                f"Input-only cell '{pad.cell_type}' cannot use Dft_Role '{dm.dft_role}'",
            )
        if (
            cell_def
            and cell_def.category == "digital_out"
            and dm.dft_role in ("SCAN_CLK", "SCAN_RST", "SCAN_IN", "SCAN_BI", "MODE_ENTRY")
        ):
            res.add_error(
                "E_CELL_DIR_UNSUPPORTED",
                loc,
                f"Output-only cell '{pad.cell_type}' cannot use Dft_Role '{dm.dft_role}'",
            )

        # Validate Attr_Override keys and values against effective_csr_tech (no empty-dict short-circuit!)
        for k, v in sorted(dm.attr_override.items()):
            if k not in _VALID_ATTR_OVERRIDE_KEYS:
                res.add_error("E_DFT_ATTR_INVALID", loc, f"Unknown Attr_Override key '{k}'")
            elif k == "PULL" and csr_cell_def:
                enc = csr_cell_def.encode.get("pull") or {}
                if v.upper() not in enc:
                    res.add_error("E_DFT_ATTR_INVALID", loc, f"Attr_Override PULL='{v}' invalid for '{pad.cell_type}'")
            elif k == "DS" and csr_cell_def:
                enc = csr_cell_def.encode.get("ds") or {}
                if v not in enc:
                    res.add_error("E_DFT_ATTR_INVALID", loc, f"Attr_Override DS='{v}' invalid for '{pad.cell_type}'")
            elif k == "SR" and v.upper() not in ("SLOW", "FAST"):
                res.add_error("E_DFT_ATTR_INVALID", loc, f"Attr_Override SR='{v}' must be SLOW or FAST")
            elif k in ("SMT", "IE", "OE") and v.upper() not in ("0", "1", "Y", "N", "TRUE", "FALSE"):
                res.add_error("E_DFT_ATTR_INVALID", loc, f"Attr_Override {k}='{v}' must be 0 or 1")

    for entry in ir.dft_pin_maps:
        if not entry.dft_sig:
            continue
        key = to_sv_ident(entry.dft_sig)
        if key in dft_clk_pads and entry.dft_role in _DFT_IN_ROLES:
            dft_clk_pads[key].add(entry.pad_name)
            attrs = entry.attr_override
            if attrs.get("IE", "1").upper() not in ("1", "Y", "TRUE") or attrs.get("OE", "0").upper() not in (
                "0",
                "N",
                "FALSE",
            ):
                res.add_error("E_DFT_ATTR_INVALID", f"04_DftPinMap!row{entry.row_num}", f"{key} requires IE=1, OE=0")
    for clk_sig, pad_set in sorted(dft_clk_pads.items()):
        if len(pad_set) > 1:
            res.add_error(
                "E_DFT_CLK_MULTI_PAD",
                f"04_DftPinMap:{clk_sig}",
                f"SCAN_CLK/SCAN_RST signal '{clk_sig}' cannot be driven by multiple pads {sorted(pad_set)} (no comb mux on test clock/reset)",
            )

    if ir.global_cfg.split_by_domain:
        for dsig, doms in sorted(sig_domains.items()):
            if len(doms) > 1:
                res.add_error(
                    "E_DFT_SIG_CONFLICT",
                    f"04_DftPinMap:{dsig}",
                    f"Input/Bi Dft_Sig '{dsig}' spans multiple Power_Domains {sorted(doms)} while split_by_domain=true",
                )

    # Anti-self-lockout: ANY pad referenced in Enable_Expr MUST be marked MODE_ENTRY (no pure-in exemption!)
    for m in ir.dft_modes:
        tokens = {t.lower() for t in extract_expr_identifiers(m.enable_expr)}
        for p in ir.pads:
            if not p.is_signal_pad:
                continue
            cand_names = {p.pad_name.lower()}
            for _, sig_name in p.active_func_entries:
                if sig_name != "RSVD":
                    cand_names.add(sig_name.lower())
                    cand_names.add(to_sv_ident(sig_name))
            for dm in p.dft_mappings:
                if dm.dft_sig:
                    cand_names.add(dm.dft_sig.lower())
                    cand_names.add(to_sv_ident(dm.dft_sig))
            if cand_names & tokens and p.pad_name not in mode_entry_pads:
                res.add_error(
                    "E_DFT_SELF_LOCKOUT",
                    f"03_DftModes!row{m.row_num}:{m.mode_name}",
                    f"Pad '{p.pad_name}' referenced in Enable_Expr must be marked MODE_ENTRY in 04_DftPinMap",
                )


def _check_strap_safety(ir: PinmuxIR, res: LintResult) -> None:
    seen_straps: dict[str, str] = {}
    seen_strap_ids: dict[str, tuple[str, str]] = {}
    for p in ir.pads:
        if not p.strap_sig:
            continue
        if not p.is_signal_pad:
            res.add_error("E_STRAP_NON_SIGNAL", _pad_loc(p), f"Non-signal pad '{p.pad_name}' cannot define Strap_Sig")
            continue
        if not _RAW_SIG_IDENT_RE.match(p.strap_sig) or not is_valid_sv_ident(to_sv_ident(p.strap_sig)):
            res.add_error("E_IDENT_INVALID", _pad_loc(p), f"Strap_Sig '{p.strap_sig}' is not a valid SV identifier")
        if p.strap_sig in seen_straps:
            res.add_error(
                "E_STRAP_DUP",
                _pad_loc(p),
                f"Duplicate Strap_Sig '{p.strap_sig}' (already used by {seen_straps[p.strap_sig]})",
            )
        else:
            sid = to_sv_ident(p.strap_sig)
            if sid in seen_strap_ids:
                prev_raw, prev_pad = seen_strap_ids[sid]
                res.add_error(
                    "E_IDENT_COLLISION",
                    _pad_loc(p),
                    f"Sanitized Strap_Sig 'strap_{sid}' from '{p.strap_sig}' collides with '{prev_raw}' on {prev_pad}",
                )
            seen_strap_ids[sid] = (p.strap_sig, p.pad_name)
        seen_straps[p.strap_sig] = p.pad_name

        rst_sig = p.funcs.get(p.rst_func_idx, "")
        rst_attr = ir.signal_attrs.get(rst_sig)
        if p.rst_oe == "AUTO" and rst_attr and rst_attr.dir == "IO":
            res.add_error("E_STRAP_UNSAFE", _pad_loc(p), "Bidirectional strap requires Rst_OE=0")
        if rst_attr and rst_attr.dir == "O":
            res.add_error(
                "E_STRAP_UNSAFE",
                _pad_loc(p),
                f"Strap pad '{p.pad_name}' reset function '{rst_sig}' must not be pure output",
            )
        if p.rst_ie == "AUTO" and (not rst_sig or rst_sig == "RSVD"):
            res.add_error(
                "E_STRAP_UNSAFE",
                _pad_loc(p),
                f"Strap pad '{p.pad_name}' has Rst_IE=AUTO with empty/RSVD reset function (IE defaults to 0)",
            )
        if p.rst_ie not in ("1", "AUTO"):
            res.add_error("E_STRAP_UNSAFE", _pad_loc(p), f"Strap pad '{p.pad_name}' must have Rst_IE=1 or AUTO")
        if p.rst_oe not in ("0", "AUTO"):
            res.add_error("E_STRAP_UNSAFE", _pad_loc(p), f"Strap pad '{p.pad_name}' must have Rst_OE=0 or AUTO")
        if p.rst_ana_en != 0:
            res.add_error("E_STRAP_UNSAFE", _pad_loc(p), f"Strap pad '{p.pad_name}' must have Rst_Ana_En=0")


def _check_nc_anti_floating(ir: PinmuxIR, res: LintResult) -> None:
    for p in ir.pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        if p.ball_no.upper() == "NC":
            cd = ir.tech.io_cells.get(p.cell_type)
            has_hw_pull = bool(cd and cd.ports.get("pull_ports")) if ir.tech.target == "asic" else True
            pull_effective = p.rst_pull != "NONE" and has_hw_pull
            if p.rst_ie != "0" and not pull_effective:
                res.add_error(
                    "E_NC_FLOATING",
                    _pad_loc(p),
                    "Unbonded NC pad must have Rst_IE=0 or an effective Rst_Pull != NONE to prevent floating leakage",
                )


def _check_csr_domain_consistency(ir: PinmuxIR, res: LintResult) -> None:
    group_domains: dict[str, set[str]] = {}
    for p in ir.pads:
        if p.has_csr and p.csr_group:
            group_domains.setdefault(p.csr_group, set()).add(p.power_domain)
    for im in ir.in_muxes.values():
        if im.multi_src_mode == "REG_SEL" and im.csr_group:
            for src in im.sources:
                if src.domain:
                    group_domains.setdefault(im.csr_group, set()).add(src.domain)
    for grp, doms in sorted(group_domains.items()):
        if len(doms) > 1:
            res.add_error(
                "E_CSR_CROSS_DOMAIN",
                f"CSR_Group:{grp}",
                f"CSR_Group '{grp}' spans multiple Power_Domains: {sorted(doms)}",
            )


def _check_clock_cell_readiness(ir: PinmuxIR, res: LintResult) -> None:
    for p in ir.pads:
        if not p.is_signal_pad:
            continue
        clk_funcs = [
            name
            for _, name in p.active_func_entries
            if name in ir.signal_attrs
            and ir.signal_attrs[name].is_clock
            and (
                (p.has_mux and ir.signal_attrs[name].dir in ("I", "O", "IO"))
                or (not p.has_mux and ir.signal_attrs[name].dir in ("I", "IO"))
            )
        ]
        if len(clk_funcs) >= 1 and ir.tech.ckmux2 is None:
            res.add_error(
                "E_CKMUX_MISSING",
                _pad_loc(p),
                f"Pad '{p.pad_name}' carries clock signal(s) {clk_funcs} requiring std_cells.ckmux2 in tech config",
            )
    for sig_name, im in sorted(ir.in_muxes.items()):
        if im.is_clock and len(im.sources) >= 2 and ir.tech.ckmux2 is None:
            res.add_error(
                "E_CKMUX_MISSING",
                f"IN_MUX:{sig_name}",
                f"Multi-pad clock input '{sig_name}' requires std_cells.ckmux2 in tech config",
            )


def _check_sleep_hold_ctrl(ir: PinmuxIR, res: LintResult) -> None:
    for p in ir.pads:
        if p.is_signal_pad and p.sleep_mode != "NONE" and not p.hold_ctrl:
            res.add_error(
                "E_HOLD_CTRL_MISSING",
                _pad_loc(p),
                f"Pad '{p.pad_name}' with Sleep_Mode='{p.sleep_mode}' requires Hold_Ctrl",
            )


def _validate_bool_expr_syntax(expr_s: str) -> bool:
    """Lexical + state-machine validator for DFT Enable_Expr."""
    if not expr_s or re.search(r"[^A-Za-z0-9_\s()~!&|^'?]", expr_s):
        return False
    tok_re = re.compile(
        r"\s*(?:"
        r"(\d*'[sS]?[bBdDhHoO][0-9a-fA-FxXzZ_?]+|'[01xXzZ])"
        r"|(&&|\|\||[()~!&|^])"
        r"|([01]\b)"
        r"|([A-Za-z_][A-Za-z0-9_]*)"
        r"|(\S)"
        r")"
    )
    pos = 0
    n = len(expr_s)
    depth = 0
    expect_operand = True
    while pos < n:
        m = tok_re.match(expr_s, pos)
        if not m:
            return False
        pos = m.end()
        sv_lit, op, bit_lit, ident, bad = m.groups()
        if bad is not None:
            return False
        if sv_lit is not None and not re.fullmatch(r"1'[bBdDhHoO][01]|'[01]", sv_lit):
            return False
        if sv_lit is not None or bit_lit is not None or ident is not None:
            if not expect_operand:
                return False
            expect_operand = False
        elif op is not None:
            if op in ("~", "!"):
                if not expect_operand:
                    return False
            elif op == "(":
                if not expect_operand:
                    return False
                depth += 1
            elif op == ")":
                if expect_operand:
                    return False
                depth -= 1
                if depth < 0:
                    return False
            else:
                # Binary operator
                if expect_operand:
                    return False
                expect_operand = True
    return depth == 0 and not expect_operand


def _check_timing_scenarios(ir: PinmuxIR, res: LintResult) -> None:
    seen_entries: set[tuple[str, str]] = set()
    scen_pad_lock: dict[tuple[str, str], int] = {}
    scen_inmux_lock: dict[tuple[str, str], str] = {}
    scen_implicit_pad_lock: dict[tuple[str, str], tuple[int, str]] = {}
    inmux_checks: list[tuple[str, str, str, str]] = []
    for entry in ir.timing_scenarios:
        loc = f"06_TimingModes!row{entry.row_num}:{entry.scenario_name}"
        key = (entry.scenario_name, entry.pad_name)
        if key in seen_entries:
            res.add_error("E_TIMING_DUP_ENTRY", loc, f"Duplicate timing entry for {key}")
        seen_entries.add(key)

        pad = ir.get_pad(entry.pad_name)
        if pad is None or not pad.is_signal_pad:
            res.add_error("E_TIMING_INVALID", loc, f"Pad_Name '{entry.pad_name}' not found or not a signal pad")
            continue
        sig_name = ""
        f_idx = 0
        if entry.lock_func.isdigit():
            f_idx = int(entry.lock_func)
            if f_idx not in pad.funcs:
                res.add_error(
                    "E_TIMING_INVALID", loc, f"Lock_Func index '{entry.lock_func}' not defined on '{pad.pad_name}'"
                )
                continue
            sig_name = pad.funcs[f_idx]
        else:
            if entry.lock_func not in pad.funcs.values():
                res.add_error("E_TIMING_INVALID", loc, f"Lock_Func '{entry.lock_func}' not defined on '{pad.pad_name}'")
                continue
            sig_name = entry.lock_func
            f_idx = next((idx for idx, nm in pad.funcs.items() if nm == sig_name), 0)
        if sig_name == "RSVD":
            res.add_error("E_TIMING_INVALID", loc, f"Lock_Func cannot target 'RSVD' on '{pad.pad_name}'")
            continue
        scen_pad_lock[(entry.scenario_name, entry.pad_name)] = f_idx
        if entry.lock_inmux_pad:
            im = ir.in_muxes.get(sig_name)
            if im is None:
                res.add_error("E_TIMING_INVALID", loc, f"Lock_InMux_Pad specified but '{sig_name}' has no IN_MUX")
            elif im.multi_src_mode != "REG_SEL":
                res.add_error(
                    "E_TIMING_INVALID",
                    loc,
                    f"Lock_InMux_Pad requires Multi_Src_Mode='REG_SEL' on '{sig_name}', got '{im.multi_src_mode}'",
                )
            elif entry.lock_inmux_pad not in {s.pad_name for s in im.sources}:
                res.add_error(
                    "E_TIMING_INVALID",
                    loc,
                    f"Lock_InMux_Pad '{entry.lock_inmux_pad}' is not a source of '{sig_name}'",
                )
            else:
                im_key = (entry.scenario_name, sig_name)
                if im_key in scen_inmux_lock and scen_inmux_lock[im_key] != entry.lock_inmux_pad:
                    res.add_error(
                        "E_TIMING_CONFLICT",
                        loc,
                        f"Scenario '{entry.scenario_name}' locks IN_MUX '{sig_name}' to conflicting source pads "
                        f"'{scen_inmux_lock[im_key]}' vs '{entry.lock_inmux_pad}'",
                    )
                else:
                    scen_inmux_lock[im_key] = entry.lock_inmux_pad
                inmux_checks.append((loc, entry.scenario_name, sig_name, entry.lock_inmux_pad))

    for loc, sc_name, sig_name, src_pad_name in inmux_checks:
        im = ir.in_muxes[sig_name]
        src = next((s for s in im.sources if s.pad_name == src_pad_name), None)
        if src is None:
            continue
        if (sc_name, src_pad_name) in scen_pad_lock:
            locked_idx = scen_pad_lock[(sc_name, src_pad_name)]
            if locked_idx != src.func_idx:
                res.add_error(
                    "E_TIMING_CONFLICT",
                    loc,
                    f"Scenario '{sc_name}' selects Lock_InMux_Pad='{src_pad_name}' (needs Func{src.func_idx}='{sig_name}') "
                    f"but '{src_pad_name}' is explicitly locked to Func{locked_idx}",
                )
        else:
            imp_key = (sc_name, src_pad_name)
            if imp_key in scen_implicit_pad_lock:
                prev_idx, prev_sig = scen_implicit_pad_lock[imp_key]
                if prev_idx != src.func_idx:
                    res.add_error(
                        "E_TIMING_CONFLICT",
                        loc,
                        f"Scenario '{sc_name}' implicitly locks '{src_pad_name}' to conflicting functions: "
                        f"Func{prev_idx} ('{prev_sig}') vs Func{src.func_idx} ('{sig_name}')",
                    )
            else:
                scen_implicit_pad_lock[imp_key] = (src.func_idx, sig_name)


def _is_io_rail_pg(ir: PinmuxIR, p: Pad) -> tuple[bool, bool]:
    """Return (is_io_vdd, is_io_vss) excluding VDDCORE/VSSCORE."""
    if p.pad_kind != "PG":
        return False, False
    pc = ir.tech.phys_cells.get(p.cell_type)
    roles = set(pc.supply_roles.values()) if pc else set()
    return "io_vdd" in roles, "io_vss" in roles


def _check_warnings(ir: PinmuxIR, res: LintResult) -> None:
    # W_ISO_CTRL_IGNORED: Iso_Ctrl set on AON pad or pad without Hold_Ctrl has no effect in UPF
    aon_set = {d.upper() for d in ir.global_cfg.aon_domains}
    for p in ir.pads:
        if p.is_signal_pad and p.iso_ctrl and (p.power_domain.upper() in aon_set or not p.hold_ctrl):
            reason = (
                f"Power_Domain '{p.power_domain}' is always-on"
                if p.power_domain.upper() in aon_set
                else "Hold_Ctrl is empty"
            )
            res.add_warning(
                "W_ISO_CTRL_IGNORED",
                _pad_loc(p),
                f"Pad '{p.pad_name}' specifies Iso_Ctrl='{p.iso_ctrl}' but {reason}; no UPF isolation will be generated",
            )

    # W_RST_DS_MISSING: signal pad with DS port & encode.ds should specify Rst_DS (uses effective_csr_tech)
    for p in ir.pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        cd = ir.effective_csr_tech.io_cells.get(p.cell_type)
        if cd and cd.has_port_path("ports.ds") and (cd.encode.get("ds") or {}) and not p.rst_ds:
            res.add_warning(
                "W_RST_DS_MISSING",
                _pad_loc(p),
                f"Pad '{p.pad_name}' ({p.cell_type}) supports DS but Rst_DS is empty (defaults to 0)",
            )

    # W_OD_NON_FAILSAFE: switchable-domain pad mapping Is_OD=Y onto fail_safe=false cell
    if ir.tech.target == "asic":
        for p in ir.pads:
            if (
                not p.is_signal_pad
                or p.is_dual_pad_secondary
                or not p.power_domain
                or p.power_domain.upper() in aon_set
            ):
                continue
            has_od = any(ir.signal_attrs[s].is_od for _, s in p.active_func_entries if s in ir.signal_attrs)
            if not has_od:
                continue
            cd = ir.tech.io_cells.get(p.cell_type)
            if cd and not cd.fail_safe:
                res.add_warning(
                    "W_OD_NON_FAILSAFE",
                    _pad_loc(p),
                    f"Switchable-domain pad '{p.pad_name}' maps open-drain signal on non-fail-safe cell '{p.cell_type}' (external pull-up back-powering risk)",
                )

    # W_AON_SWITCHABLE_BANK: AON signal pad placed in non-AON core supply bank when an AON bank exists
    if any("AON" in b.core_supply_net.upper() for b in ir.io_banks.values()):
        for p in ir.pads:
            if not p.is_signal_pad or p.is_dual_pad_secondary or p.power_domain.upper() not in aon_set:
                continue
            bank = ir.io_banks.get(p.io_bank)
            if bank and "AON" not in bank.core_supply_net.upper():
                res.add_warning(
                    "W_AON_SWITCHABLE_BANK",
                    _pad_loc(p),
                    f"AON pad '{p.pad_name}' is placed in bank '{p.io_bank}' with switchable Core_Supply_Net '{bank.core_supply_net}'",
                )

    # W_DOMAIN_PARTIAL_HOLD: non-AON domain mixing pads with and without Hold_Ctrl
    dom_hold_pads: dict[str, list[Pad]] = {}
    dom_nohold_pads: dict[str, list[Pad]] = {}
    for p in ir.pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary or not p.power_domain or p.power_domain.upper() in aon_set:
            continue
        if p.hold_ctrl:
            dom_hold_pads.setdefault(p.power_domain, []).append(p)
        else:
            dom_nohold_pads.setdefault(p.power_domain, []).append(p)
    for dom, nohold_list in sorted(dom_nohold_pads.items()):
        if dom in dom_hold_pads:
            for p in nohold_list:
                res.add_warning(
                    "W_DOMAIN_PARTIAL_HOLD",
                    _pad_loc(p),
                    f"Non-AON domain '{dom}' has Hold_Ctrl on other pads, but '{p.pad_name}' has no Hold_Ctrl (UPF ISO gap)",
                )

    # W_ANA_SLEEP_CONFLICT: ANA_MIXED with Rst_Ana_En=1 + Sleep_Mode=TIE0/TIE1 conflicts with analog interlock
    for p in ir.pads:
        if p.pad_kind == "ANA_MIXED" and p.rst_ana_en == 1 and p.sleep_mode in ("TIE0", "TIE1"):
            res.add_warning(
                "W_ANA_SLEEP_CONFLICT",
                _pad_loc(p),
                f"ANA_MIXED pad '{p.pad_name}' has Rst_Ana_En=1 with Sleep_Mode='{p.sleep_mode}'; analog interlock overrides digital output",
            )

    # The actual TIE1 implementation releases any OD-capable pad.
    for p in ir.pads:
        if not p.is_signal_pad or p.sleep_mode != "TIE1":
            continue
        has_od = any(
            sig in ir.signal_attrs and ir.signal_attrs[sig].is_od for _, sig in p.active_func_entries if sig != "RSVD"
        )
        if has_od:
            res.add_warning(
                "W_OD_SLEEP_TIE1",
                _pad_loc(p),
                f"Open-Drain pad '{p.pad_name}' uses Sleep_Mode='TIE1', implemented as release (requires external pull-up)",
            )

    # 1-to-N output reset conflict (skip pads in analog mode at reset)
    out_rst_map: dict[str, list[str]] = {}
    for p in ir.pads:
        if not p.is_signal_pad or (p.pad_kind == "ANA_MIXED" and p.rst_ana_en == 1):
            continue
        rst_sig = p.funcs.get(p.rst_func_idx, "")
        attr = ir.signal_attrs.get(rst_sig)
        if attr and attr.dir == "O":
            out_rst_map.setdefault(rst_sig, []).append(p.pad_name)
    for sig, plist in sorted(out_rst_map.items()):
        if len(plist) > 1:
            res.add_warning(
                "W_MULTI_OUT_RST",
                f"Signal:{sig}",
                f"Output signal '{sig}' is selected as Rst_Func on multiple pads: {plist}",
            )

    # W_INMUX_MULTI_RST: multiple sources of same IN_MUX selected at reset (skip analog-at-reset pads)
    for sig, im in sorted(ir.in_muxes.items()):
        rst_selected = [
            s.pad_name
            for s in im.sources
            if (p := ir.get_pad(s.pad_name)) is not None
            and not (p.pad_kind == "ANA_MIXED" and p.rst_ana_en == 1)
            and p.rst_func_idx == s.func_idx
        ]
        if len(rst_selected) > 1:
            res.add_warning(
                "W_INMUX_MULTI_RST",
                f"IN_MUX:{sig}",
                f"Multiple source pads select '{sig}' at reset: {rst_selected}",
            )

    # W_UNUSED_SIGNAL_ATTR: entries in 02_SignalAttr never matched by 01_PinList
    idx = SignalAttrIndex(ir.signal_attrs_raw)
    for p in ir.pads:
        if p.is_signal_pad:
            for _, sig_name in p.active_func_entries:
                if sig_name != "RSVD":
                    idx.match(sig_name)
    for attr in ir.signal_attrs_raw:
        if attr.signal_name not in idx.matched_raw_names:
            res.add_warning(
                "W_UNUSED_SIGNAL_ATTR",
                f"02_SignalAttr!row{attr.row_num}:{attr.signal_name}",
                f"SignalAttr '{attr.signal_name}' is never referenced in 01_PinList",
            )

    # Bank SSO ratio check (IO-rail PG pairs only; 0 pairs warns!)
    for bank_name, bank in sorted(ir.io_banks.items()):
        if not bank.max_sso_ratio:
            continue
        b_pads = [p for p in ir.pads if p.io_bank == bank_name]
        vdd_cnt = sum(1 for p in b_pads if _is_io_rail_pg(ir, p)[0])
        vss_cnt = sum(1 for p in b_pads if _is_io_rail_pg(ir, p)[1])
        pg_pairs = min(vdd_cnt, vss_cnt)
        out_hs_cnt = sum(
            1
            for p in b_pads
            if p.is_signal_pad
            and (
                p.signal_class in ("HighSpeed", "Clock")
                or any(ir.signal_attrs[s].dir in ("O", "IO") for s in p.funcs.values() if s in ir.signal_attrs)
                or any(d.pad_name == p.pad_name and d.dft_role in ("SCAN_OUT", "SCAN_BI") for d in ir.dft_pin_maps)
            )
        )
        if out_hs_cnt > 0 and pg_pairs == 0:
            res.add_warning(
                "W_SSO_RATIO",
                f"IO_Bank:{bank_name}",
                f"Bank '{bank_name}' has {out_hs_cnt} output/HS pads but 0 IO VDD/VSS PG pairs",
            )
        elif out_hs_cnt > pg_pairs * bank.max_sso_ratio:
            res.add_warning(
                "W_SSO_RATIO",
                f"IO_Bank:{bank_name}",
                f"Bank '{bank_name}' has {out_hs_cnt} output/HS pads > {pg_pairs}*{bank.max_sso_ratio}",
            )

    # W_MISSING_BREAKER: do NOT reset across CORNER, and check ring wrap-around
    ring_items: list[Pad] = [p for p in ir.pads if p.pad_kind != "CORNER"]
    if ring_items:
        prev_bank = ""
        prev_side = ""
        saw_breaker = False
        first_non_brk: Pad | None = None
        last_non_brk: Pad | None = None
        breaker_before_first = False
        breaker_after_last = False

        for p in ring_items:
            if p.pad_kind == "BREAKER":
                saw_breaker = True
                if first_non_brk is None:
                    breaker_before_first = True
                else:
                    breaker_after_last = True
                continue
            if first_non_brk is None:
                first_non_brk = p
            last_non_brk = p
            breaker_after_last = False
            if prev_bank and p.io_bank and p.io_bank != prev_bank and not saw_breaker:
                res.add_warning(
                    "W_MISSING_BREAKER",
                    _pad_loc(p),
                    f"Bank transition '{prev_bank}' -> '{p.io_bank}' ({prev_side}->{p.side}) has no BREAKER cell",
                )
            prev_bank = p.io_bank
            prev_side = p.side
            saw_breaker = False

        # Ring wrap-around check (last -> first)
        if (
            first_non_brk is not None
            and last_non_brk is not None
            and first_non_brk.io_bank
            and last_non_brk.io_bank
            and first_non_brk.io_bank != last_non_brk.io_bank
            and not (breaker_before_first or breaker_after_last)
        ):
            res.add_warning(
                "W_MISSING_BREAKER",
                _pad_loc(first_non_brk),
                f"Ring wrap-around bank transition '{last_non_brk.io_bank}' -> '{first_non_brk.io_bank}' has no BREAKER cell",
            )


def _is_valid_sv_pin_ident(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)) and name not in SV_KEYWORDS


def _check_libraries(ir: PinmuxIR, res: LintResult) -> None:
    rails = {"core_vdd", "core_vss", "io_vdd", "io_vss"}
    for name, pc in ir.tech.phys_cells.items():
        if (
            set(pc.supply_pins) != set(pc.supply_roles)
            or len(set(pc.supply_pins)) != len(pc.supply_pins)
            or pc.kind == "PG"
            and len(set(pc.supply_roles.values())) != 1
            or any(not _is_valid_sv_pin_ident(pin) for pin in pc.supply_pins)
        ):
            res.add_error(
                "E_SUPPLY_ROLE", name, "Declare each supply_pins entry in supply_roles and exactly one rail per PG cell"
            )
        has_phys_mod = bool(pc.module or (pc.module_ns and pc.module_ew))
        if ir.tech.target == "asic" and not has_phys_mod:
            res.add_error("E_CELL_MODULE", name, "Missing or invalid physical module")
        elif pc.module is not None and (not pc.module or not _is_valid_sv_pin_ident(pc.module)):
            res.add_error("E_CELL_MODULE", name, "Invalid physical module")
        for m_attr in ("module_ns", "module_ew"):
            m_val = getattr(pc, m_attr)
            if m_val is not None and (not m_val or not _is_valid_sv_pin_ident(m_val)):
                res.add_error("E_CELL_MODULE", name, f"Invalid physical {m_attr} '{m_val}'")
        for pin, suffix in pc.bank_net_drivers.items():
            if not _is_valid_sv_pin_ident(pin) or not _is_valid_sv_pin_ident(suffix):
                res.add_error("E_CELL_PORT", name, f"Invalid bank_net_drivers entry '{pin}': '{suffix}'")
    for tech in (ir.tech, ir.csr_tech):
        if tech is None:
            continue
        for name, cd in tech.io_cells.items():
            has_any_io_mod = bool(cd.module or cd.module_ns or cd.module_ew)
            if (
                cd.category == "ana_direct"
                or tech.target == "fpga"
                and cd.category == "ana_cell"
                and not has_any_io_mod
            ):
                if cd.bank_net_sinks:
                    res.add_error("E_CELL_PORT", name, "A stub cannot receive bank nets")
                continue
            has_io_mod = bool(cd.module or (cd.module_ns and cd.module_ew))
            if not has_io_mod:
                res.add_error("E_CELL_MODULE", name, "Missing or invalid module")
            elif cd.module is not None and (not cd.module or not is_valid_sv_ident(cd.module)):
                res.add_error("E_CELL_MODULE", name, "Invalid module")
            for m_attr in ("module_ns", "module_ew"):
                m_val = getattr(cd, m_attr)
                if m_val is not None and (not m_val or not is_valid_sv_ident(m_val)):
                    res.add_error("E_CELL_MODULE", name, f"Invalid {m_attr} '{m_val}'")
            if not set(cd.supply_pins) <= rails or len(set(cd.supply_pins.values())) != len(cd.supply_pins):
                res.add_error("E_SUPPLY_ROLE", name, "Invalid or duplicated supply pin")
            required = {"pad_p", "pad_n"} if cd.dual_pad else {"pad"}
            if cd.category in ("digital_bi", "mixed_ana", "digital_in"):
                required.add("c")
                if tech.target == "asic":
                    required.add("ie")
            if cd.category in ("digital_bi", "mixed_ana", "digital_out"):
                required.update(("i", "oe"))
            if cd.native_od:
                required.add("od")
            for key in sorted(required):
                if not cd.port_name(key):
                    res.add_error("E_CELL_PORT", name, f"Missing required port {key}")
            if cd.port_name("ds") and cd.ports.get("ds_ports"):
                res.add_error("E_CELL_PORT", name, "Cell must not define both ports.ds and ports.ds_ports")
            for key in cd.ports:
                if cd.port_active(key) not in ("low", "high"):
                    res.add_error("E_CELL_PORT", name, f"Invalid polarity for {key}")
            pin_names = [cd.port_name(k) for k in cd.ports if cd.port_name(k)]
            pin_names.extend(cd.ports.get("pull_ports") or [])
            pin_names.extend(cd.ports.get("ds_ports") or [])
            pin_names.extend(cd.tie_offs)
            pin_names.extend(cd.bank_net_sinks)
            pin_names.extend(cd.supply_pins.values())
            if cd.analog.get("aio_port"):
                pin_names.append(cd.analog["aio_port"])
            switch = cd.analog.get("sw_en_port")
            if switch:
                if not isinstance(switch, dict) or switch.get("active", "high") not in ("low", "high"):
                    res.add_error("E_CELL_PORT", name, "Invalid sw_en_port")
                else:
                    pin_names.append(switch.get("name"))
            if any(
                not isinstance(pin, str) or not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*", pin) for pin in pin_names
            ) or len(pin_names) != len(set(pin_names)):
                res.add_error("E_CELL_PORT", name, "Invalid or duplicate cell pin")
            if cd.has_port_path("ports.ds"):
                width = cd.port_width("ds")
                ds_field_w = get_reg_field_width(ir.reg_layout, "DS", 3)
                if not 1 <= width <= 3 or width > ds_field_w or not cd.encode.get("ds"):
                    res.add_error("E_TECH_DS", name, "DS requires width 1..3 (<= CSR DS width) and encodings")
                    continue
                for label, lit in cd.encode["ds"].items():
                    try:
                        value = parse_int_auto(lit)
                        if (
                            not lit.strip()
                            or lit.strip() == "-"
                            or not 0 <= value < 2**width
                            or ("'" in lit and (not 1 <= sv_bit_width(lit) <= width or value >= 2 ** sv_bit_width(lit)))
                        ):
                            raise ValueError
                    except ValueError:
                        res.add_error("E_TECH_DS", name, f"DS {label}={lit} does not fit {width} bits")


# The emitter generates one declaration per line (possibly a comma-separated
# list of internal wires). Check the actual module namespace before writing.
_DECL = re.compile(r"^\s*(?:(?:input|output|inout)\s+)?(?:logic|wire)\s+(?:\[[^]]+\]\s+)?([^;\n]+)")
_INSTANCE = re.compile(r"^\s*\w+\s+(u_\w+)\s*\(")


def _check_lowered_design(ir: PinmuxIR, res: LintResult) -> None:
    from .elaborator import elaborate_design
    from .emitters.rtl import render_rtl

    for name, attr in ir.signal_attrs.items():
        if attr.port_style == "pack" and re.search(r"\[0\d+\]", name):
            res.add_error("E_IDENT_COLLISION", name, "Packed bit indices must use canonical decimal spelling")
    design = elaborate_design(ir)
    hold_ports = {to_sv_ident(p.hold_ctrl) for p in ir.pads if p.hold_ctrl}
    iso_ports = {p.iso_signal for p in design.pads if p.iso_signal}
    save_ports = {p.save_port for p in design.pads if p.save_port}
    for port in sorted(save_ports & (hold_ports | iso_ports | set(design.symbols.dft_enable_idents))):
        res.add_error("E_SAVE_CONFLICT", port, "PMU save must be independent of hold, ISO and DFT")
    if "rtl:ret_aon" in design.symbols.artifact_paths:
        aon_reserved = {"clk", "rst_n"}
        vsel_ports = {rp.vsel_signal for rp in design.pads if rp.vsel_signal}
        pad_port_names = {p.pad_name.lower() for p in ir.pads if p.pad_kind != "ANA_DIRECT"}
        analog_ports = {p.analog_sig.lower() for p in ir.pads if p.analog_sig and p.pad_kind != "ANA_DIRECT"}
        dft_sig_ports: set[str] = set()
        for dm in ir.dft_pin_maps:
            if dm.dft_sig:
                sid = to_sv_ident(dm.dft_sig)
                if dm.dft_role == "SCAN_BI":
                    dft_sig_ports.update({f"{sid}_i", f"{sid}_o", f"{sid}_oe"})
                else:
                    dft_sig_ports.add(sid)
        collisions = aon_reserved & (
            set(design.symbols.dft_enable_idents)
            | hold_ports
            | save_ports
            | vsel_ports
            | pad_port_names
            | analog_ports
            | dft_sig_ports
        )
        for cname in sorted(collisions):
            res.add_error(
                "E_IDENT_COLLISION",
                "pinmux_ret_aon",
                f"Port '{cname}' collides with reserved pinmux_ret_aon port name",
            )
    for p in ir.pads:
        if p.is_signal_pad:
            effective = dict(design.pad_by_name[p.pad_name].warl_fields)
            for direction in ("ie", "oe"):
                if (f"{direction}_ovr_en" in effective) != (f"{direction}_ovr_val" in effective):
                    res.add_error(
                        "E_REG_LAYOUT_INVALID", _pad_loc(p), f"Incomplete {direction} override after WARL pruning"
                    )
        if p.is_signal_pad and p.has_mux:
            fs = next((f for f in ir.reg_layout.pad_reg_fields if f.name.upper() == "FUNC_SEL"), None)
            width = dict(design.pad_by_name[p.pad_name].warl_fields).get("func_sel", 0)
            if (
                not p.has_csr
                or not width
                or fs is None
                or (fs.sw, fs.hw, fs.rst_from) != ("rw", "r", "Rst_Func")
                or max(p.funcs, default=0) >= 2**width
            ):
                res.add_error(
                    "E_REG_LAYOUT_INVALID",
                    _pad_loc(p),
                    "Mux requires a writable, reset-correct FUNC_SEL covering all functions",
                )
    rtl_map = render_rtl(design, ir)
    for path, src in rtl_map.items():
        seen: dict[str, int] = {}
        for row, line in enumerate(src.splitlines(), 1):
            match = _DECL.match(line.partition("//")[0]) or _INSTANCE.match(line)
            if not match:
                continue
            for token in match[1].split(","):
                name = token.partition("=")[0].strip()
                if not name:
                    continue
                if not is_valid_sv_ident(name) or name in seen:
                    res.add_error(
                        "E_IDENT_COLLISION",
                        f"{path}:{row}",
                        f"Invalid or duplicate identifier {name!r}, previous line {seen.get(name)}",
                    )
                seen[name] = row

    # Cross-layer port consistency check for domain wrappers and pinmux_ref_top
    from .emitters.wrappers import _emit_domain_wrapper, _emit_ref_top, _parse_module_ports

    paths = design.symbols.artifact_paths
    core_mods = [_parse_module_ports(rtl_map[paths[f"rtl:core:{d.name}"]]) for d in ir.domains]
    dft_mods = [_parse_module_ports(rtl_map[paths[f"rtl:dft:{d.name}"]]) for d in ir.domains]
    ret_aon_ports = _parse_module_ports(rtl_map[paths["rtl:ret_aon"]])[1] if "rtl:ret_aon" in paths else None
    pr_mod, pr_ports = _parse_module_ports(rtl_map[paths["rtl:padring"]])
    for dom, (c_mod, c_ports), (d_mod, d_ports) in zip(ir.domains, core_mods, dft_mods, strict=True):
        try:
            _emit_domain_wrapper(ir, dom.name, c_mod, c_ports, d_mod, d_ports)
        except ValueError as exc:
            res.add_error("E_IDENT_COLLISION", f"pinmux_domain_{dom.name.lower()}_wrap", str(exc))
    try:
        _emit_ref_top(ir, core_mods, dft_mods, ret_aon_ports, pr_mod, pr_ports)
    except ValueError as exc:
        res.add_error("E_IDENT_COLLISION", "pinmux_ref_top", str(exc))
