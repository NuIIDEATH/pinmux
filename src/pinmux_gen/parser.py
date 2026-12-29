"""Parser for Excel pinmux_spec.xlsx, pad_tech_*.yaml, and reg_layout.yaml."""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Any

import openpyxl
import yaml

from .ir import (
    BankPocNet,
    ClockPinInfo,
    DftMode,
    DftPinMap,
    DomainInfo,
    ExternalCsrToolDef,
    GlobalConfig,
    InMux,
    InMuxRegDef,
    InMuxSource,
    IoBank,
    IoCellDef,
    Pad,
    PhysCellDef,
    PinmuxIR,
    RegFieldDef,
    RegLayoutConfig,
    SignalAttr,
    StdCellCkmux,
    TechConfig,
    TimingScenarioEntry,
    check_field_warl,
    default_reg_layout,
    get_reg_field_width,
)
from .utils import align_up, parse_int_auto, sha256_file, to_sv_ident, to_upper_ident, write_text_file
from .yaml_spec import load_yaml_sheet_tables

_BUS_RANGE_RE = re.compile(r"^([A-Za-z0-9_]+)\[(\d+):(\d+)\]$")
_BUS_WILDCARD_RE = re.compile(r"^([A-Za-z0-9_]+)\[\*\]$")
_BUS_IDX_RE = re.compile(r"^([A-Za-z0-9_]+)\[(\d+)\]$")
_FUNC_COL_RE = re.compile(r"^func(\d+)$", re.IGNORECASE)


def _cell_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _safe_parse_int(
    val: Any,
    default: int,
    loc: str,
    parse_errors: list[tuple[str, str, str]],
) -> int:
    """Safely parse integer from Excel cell; record E_PARSE_INT on invalid text."""
    try:
        return parse_int_auto(val, default)
    except (ValueError, TypeError):
        parse_errors.append(("E_PARSE_INT", loc, f"Invalid integer value '{val}'"))
        return default


def _safe_parse_bool(
    val: Any,
    default: bool,
    loc: str,
    parse_errors: list[tuple[str, str, str]],
) -> bool:
    """Safely parse boolean from Excel cell; record E_PARSE_BOOL on invalid text."""
    s = _cell_str(val).lower()
    if not s:
        return default
    if s in ("true", "1", "yes", "y"):
        return True
    if s in ("false", "0", "no", "n"):
        return False
    parse_errors.append(("E_PARSE_BOOL", loc, f"Invalid boolean value '{val}'"))
    return default


def _parse_bump_origin_offset(raw_val: Any, tech_path: Path) -> tuple[float, float]:
    if raw_val is None:
        return (0.0, 0.0)
    if not isinstance(raw_val, (list, tuple)) or len(raw_val) != 2:
        raise ValueError(f"Invalid bump_origin_offset in {tech_path}: {raw_val!r} (expected 2-element list [dx, dy])")
    out: list[float] = []
    for item in raw_val:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"Invalid bump_origin_offset entry in {tech_path}: {item!r} (expected number)")
        fval = float(item)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite bump_origin_offset in {tech_path}: {raw_val!r}")
        out.append(fval)
    return (out[0], out[1])


def load_tech_config(tech_path: str | Path) -> TechConfig:
    """Load pad_tech_{asic,fpga}.yaml into TechConfig."""
    path = Path(tech_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    raw = raw or {}
    meta = raw.get("meta") or {}
    std_cells = raw.get("std_cells") or {}
    ckmux_raw = std_cells.get("ckmux2")
    ckmux = StdCellCkmux(**ckmux_raw) if ckmux_raw else None

    phys_raw = raw.get("phys_cells") or {}
    fillers = list(phys_raw.get("FILLERS") or [])
    phys_cells: dict[str, PhysCellDef] = {}
    for name, data in phys_raw.items():
        if name == "FILLERS":
            continue
        if isinstance(data, dict):
            phys_cells[name] = PhysCellDef(**data)

    io_cells: dict[str, IoCellDef] = {}
    for name, data in (raw.get("io_cells") or {}).items():
        io_cells[name] = IoCellDef(**(data or {}))

    bump_cell = str(raw.get("bump_cell") or meta.get("bump_cell") or "BUMP")
    raw_bump_offset = raw.get("bump_origin_offset")
    if raw_bump_offset is None:
        raw_bump_offset = meta.get("bump_origin_offset")
    bump_origin_offset = _parse_bump_origin_offset(raw_bump_offset, path)

    return TechConfig(
        source_file=path.name,
        target=meta.get("target", "asic"),
        foundry=str(meta.get("foundry", "")),
        process=str(meta.get("process", "")),
        version=str(meta.get("version", "1.2")),
        fpga_analog_mode=meta.get("fpga_analog_mode", "stub"),
        bump_cell=bump_cell,
        bump_origin_offset=bump_origin_offset,
        side_orient=dict(raw.get("side_orient") or {}),
        ckmux2=ckmux,
        electrical_enums=dict(raw.get("electrical_enums") or {}),
        phys_cells=phys_cells,
        fillers=fillers,
        io_cells=io_cells,
    )


def load_reg_layout(reg_layout_path: str | Path | None) -> RegLayoutConfig:
    """Load reg_layout.yaml into RegLayoutConfig (defaults to standard 11-field v1.2 layout)."""
    if reg_layout_path is None:
        return default_reg_layout()
    path = Path(reg_layout_path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is not None and not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping in {path}")
    raw = raw or {}
    if "pad_reg_fields" in raw:
        fields = [RegFieldDef(**f) for f in (raw.get("pad_reg_fields") or [])]
    else:
        fields = default_reg_layout().pad_reg_fields
    in_mux_raw = dict(raw.get("in_mux_reg") or {})
    if "base_align" in in_mux_raw:
        in_mux_raw["base_align"] = parse_int_auto(in_mux_raw["base_align"], 0x100)
    ext_raw = dict(raw.get("external_csr_tool") or {})
    layout = RegLayoutConfig(
        reg_width=parse_int_auto(raw.get("reg_width", 32), 32),
        addr_step=parse_int_auto(raw.get("addr_step", 4), 4),
        pad_reg_fields=fields,
        in_mux_reg=InMuxRegDef(**in_mux_raw) if in_mux_raw else InMuxRegDef(),
        external_csr_tool=ExternalCsrToolDef(**ext_raw) if ext_raw else ExternalCsrToolDef(),
    )

    ext = layout.external_csr_tool
    for pattern, keys, required_keys in (
        (layout.in_mux_reg.name_template, ("signal_upper",), ("signal_upper",)),
        (ext.core_cfg_port_pattern, ("reg_lower", "field_lower"), ("reg_lower", "field_lower")),
        (ext.csr_hwif_expr, ("reg_lower", "field_lower"), ()),
        (ext.command, ("tool_path", "rdl_file", "out_dir", "csr_group"), ()),
    ):
        for req_k in required_keys:
            if "{" + req_k + "}" not in pattern:
                raise ValueError(f"Template {pattern!r} must include required placeholder '{{{req_k}}}'")
        literal = pattern
        for key in keys:
            literal = literal.replace("{" + key + "}", "")
        if "{" in literal or "}" in literal:
            raise ValueError(f"Invalid template {pattern!r}, allowed placeholders {keys}")
    return layout


def compute_ckmux_tree_insts(inst_base: str, item_count: int) -> list[str]:
    """Compute exact balanced-binary CKMUX instance names (mirrors rtl._emit_ckmux_tree)."""
    if item_count < 2:
        return []
    insts: list[str] = []
    cur = item_count
    stage = 0
    while cur > 1:
        nxt = 0
        for idx in range(0, cur, 2):
            if idx + 1 < cur:
                is_root = cur == 2
                insts.append(inst_base if is_root else f"{inst_base}_s{stage}_{idx}")
                nxt += 1
            else:
                nxt += 1
        cur = nxt
        stage += 1
    return insts


_REQUIRED_SHEET_FIELDS: dict[str, tuple[str, ...]] = {
    "00_Global": ("Key",),
    "01_PinList": ("Pad_Name", "Side", "IO_Bank", "IO_Voltage", "Cell_Type"),
    "02_SignalAttr": ("Signal_Name", "Dir"),
    "03_DftModes": ("Mode_Name", "Enable_Expr", "Priority", "Unused_Pad_Policy"),
    "04_DftPinMap": ("Mode_Name", "Pad_Name", "Dft_Role"),
    "05_IoBanks": ("IO_Bank",),
    "06_TimingModes": ("Scenario_Name", "Pad_Name", "Lock_Func"),
}


def _validate_sheet_records(
    sheet_name: str,
    headers: list[str],
    raw_records: list[tuple[int, dict[str, Any]]],
    errors: list[tuple[str, str, str]],
    ws: Any = None,
) -> list[tuple[int, dict[str, Any]]]:
    """Validate required fields and duplicate keys consistently for Excel and YAML specs."""
    required = _REQUIRED_SHEET_FIELDS[sheet_name]
    seen: dict[str, int] = {}
    records: list[tuple[int, dict[str, Any]]] = []
    for row_idx, rec in raw_records:
        for field in required:
            if not _cell_str(rec.get(field)):
                if ws is not None and field in headers:
                    loc = f"{sheet_name}!{ws.cell(row_idx, headers.index(field) + 1).coordinate}"
                else:
                    loc = f"{sheet_name}!row{row_idx}"
                errors.append(("E_SHEET_INVALID", loc, f"missing {field}"))
        if sheet_name in ("00_Global", "05_IoBanks") and required[0] in rec:
            name = _cell_str(rec[required[0]])
            if name:
                if name in seen:
                    errors.append(
                        ("E_SHEET_INVALID", f"{sheet_name}!row{row_idx}", f"duplicate {name} from row {seen[name]}")
                    )
                    continue
                seen[name] = row_idx
        records.append((row_idx, rec))
    return records


def _read_sheet_dicts(
    wb: openpyxl.Workbook, sheet_name: str, errors: list[tuple[str, str, str]]
) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    if sheet_name not in wb.sheetnames:
        return [], []
    ws = wb[sheet_name]
    for row in ws.iter_rows():
        for cell in row:
            if cell.data_type in ("f", "e"):
                errors.append(
                    (
                        "E_SHEET_INVALID",
                        f"{sheet_name}!{cell.coordinate}",
                        "provide a literal value instead of a formula or error",
                    )
                )
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    headers = [_cell_str(h) for h in rows[0]]
    for col, header in enumerate(headers, 1):
        if header and header in headers[: col - 1]:
            errors.append(
                ("E_SHEET_INVALID", f"{sheet_name}!{ws.cell(1, col).coordinate}", f"duplicate header {header}")
            )
    raw_records: list[tuple[int, dict[str, Any]]] = []
    for row_idx, row in enumerate(rows[1:], start=2):
        if all(c is None or _cell_str(c) == "" for c in row):
            continue
        rec: dict[str, Any] = {}
        for col_idx, key in enumerate(headers):
            if not key:
                continue
            rec[key] = row[col_idx] if col_idx < len(row) else None
        raw_records.append((row_idx, rec))
    return headers, _validate_sheet_records(sheet_name, headers, raw_records, errors, ws=ws)


def _parse_attr_override(raw: str, loc: str, parse_errors: list[tuple[str, str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    if not raw:
        return out
    for part in raw.replace(",", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            parse_errors.append(
                ("E_DFT_ATTR_INVALID", loc, f"Malformed Attr_Override token '{part}' (expected KEY=VALUE)")
            )
            continue
        k, v = part.split("=", 1)
        ks, vs = k.strip().upper(), v.strip()
        if not ks or not vs:
            parse_errors.append(
                ("E_DFT_ATTR_INVALID", loc, f"Malformed Attr_Override token '{part}' (expected KEY=VALUE)")
            )
            continue
        out[ks] = vs
    return out


class SignalAttrIndex:
    """Pre-built O(1)/range index for 02_SignalAttr matching."""

    def __init__(self, raw_attrs: list[SignalAttr]) -> None:
        self.exact_map: dict[str, SignalAttr] = {}
        self.range_list: list[tuple[str, int, int, SignalAttr]] = []
        self.wildcard_map: dict[str, SignalAttr] = {}
        self.matched_raw_names: set[str] = set()

        for attr in raw_attrs:
            name = attr.signal_name
            m_range = _BUS_RANGE_RE.match(name)
            m_wild = _BUS_WILDCARD_RE.match(name)
            if m_range:
                base, hi, lo = m_range.group(1), int(m_range.group(2)), int(m_range.group(3))
                self.range_list.append((base, min(hi, lo), max(hi, lo), attr))
            elif m_wild:
                self.wildcard_map[m_wild.group(1)] = attr
            else:
                self.exact_map[name] = attr

    def match(self, sig_name: str) -> SignalAttr | None:
        """Resolve SignalAttr with priority: exact > range [hi:lo] > wildcard [*]."""
        if sig_name in self.exact_map:
            attr = self.exact_map[sig_name]
            self.matched_raw_names.add(attr.signal_name)
            return attr
        m_idx = _BUS_IDX_RE.match(sig_name)
        if m_idx:
            base, idx = m_idx.group(1), int(m_idx.group(2))
            for r_base, lo, hi, attr in self.range_list:
                if r_base == base and lo <= idx <= hi:
                    self.matched_raw_names.add(attr.signal_name)
                    return attr.model_copy(update={"signal_name": sig_name})
            if base in self.wildcard_map:
                attr = self.wildcard_map[base]
                self.matched_raw_names.add(attr.signal_name)
                return attr.model_copy(update={"signal_name": sig_name})
        return None


def match_signal_attr(sig_name: str, raw_attrs: list[SignalAttr]) -> SignalAttr | None:
    """Backward-compatible wrapper around SignalAttrIndex."""
    return SignalAttrIndex(raw_attrs).match(sig_name)


def parse_spec(
    spec_path: str | Path,
    tech_path: str | Path,
    reg_layout_path: str | Path | None = None,
    csr_tech_path: str | Path | None = None,
    pkg_variant: str | None = None,
) -> PinmuxIR:
    """Parse Excel spec + YAML configs into a unified PinmuxIR."""
    spec_file = Path(spec_path)
    tech = load_tech_config(tech_path)
    csr_tech = load_tech_config(csr_tech_path) if csr_tech_path is not None else None
    effective_csr_tech = csr_tech if csr_tech is not None else tech
    reg_layout = load_reg_layout(reg_layout_path)
    spec_hash = sha256_file(spec_file)
    pkg_var = pkg_variant.strip() if pkg_variant else ""

    parse_errors: list[tuple[str, str, str]] = []
    if spec_file.suffix.lower() in (".yaml", ".yml"):
        tables = load_yaml_sheet_tables(spec_file)
        sheetnames = set(tables.keys())
        g_hdrs, g_raw_rows = tables["00_Global"]
        b_hdrs, b_raw_rows = tables["05_IoBanks"]
        s_hdrs, s_raw_rows = tables["02_SignalAttr"]
        dm_hdrs, dm_raw_rows = tables["03_DftModes"]
        dp_hdrs, dp_raw_rows = tables["04_DftPinMap"]
        tm_hdrs, tm_raw_rows = tables["06_TimingModes"]
        p_headers, p_raw_rows = tables["01_PinList"]
        g_rows = _validate_sheet_records("00_Global", g_hdrs, g_raw_rows, parse_errors)
        b_rows = _validate_sheet_records("05_IoBanks", b_hdrs, b_raw_rows, parse_errors)
        s_rows = _validate_sheet_records("02_SignalAttr", s_hdrs, s_raw_rows, parse_errors)
        dm_rows = _validate_sheet_records("03_DftModes", dm_hdrs, dm_raw_rows, parse_errors)
        dp_rows = _validate_sheet_records("04_DftPinMap", dp_hdrs, dp_raw_rows, parse_errors)
        tm_rows = _validate_sheet_records("06_TimingModes", tm_hdrs, tm_raw_rows, parse_errors)
        p_rows = _validate_sheet_records("01_PinList", p_headers, p_raw_rows, parse_errors)
    else:
        wb = openpyxl.load_workbook(spec_file, data_only=False)
        try:
            sheetnames = set(wb.sheetnames)
            for req_sheet in ("01_PinList", "05_IoBanks"):
                if req_sheet not in sheetnames:
                    parse_errors.append(("E_SPEC_EMPTY", "Workbook", f"Missing required sheet '{req_sheet}'"))
            _, g_rows = _read_sheet_dicts(wb, "00_Global", parse_errors)
            _, b_rows = _read_sheet_dicts(wb, "05_IoBanks", parse_errors)
            _, s_rows = _read_sheet_dicts(wb, "02_SignalAttr", parse_errors)
            _, dm_rows = _read_sheet_dicts(wb, "03_DftModes", parse_errors)
            _, dp_rows = _read_sheet_dicts(wb, "04_DftPinMap", parse_errors)
            _, tm_rows = _read_sheet_dicts(wb, "06_TimingModes", parse_errors)
            p_headers, p_rows = _read_sheet_dicts(wb, "01_PinList", parse_errors)
        finally:
            wb.close()

    # 00_Global
    g_map: dict[str, str] = {}
    g_row_map: dict[str, int] = {}
    for row_num, rec in g_rows:
        key = _cell_str(rec.get("Key"))
        if key:
            g_map[key] = _cell_str(rec.get("Value"))
            g_row_map[key] = row_num

    aon_raw = g_map.get("aon_domains", "")
    aon_domains = [d.strip() for d in aon_raw.split(",") if d.strip()] if aon_raw else ["AON", "PD_AON"]

    global_cfg = GlobalConfig(
        chip_name=g_map.get("chip_name") or "soc_top",
        max_func_num=_safe_parse_int(
            g_map.get("max_func_num"), 8, f"00_Global!row{g_row_map.get('max_func_num', 0)}:max_func_num", parse_errors
        ),
        split_by_domain=_safe_parse_bool(
            g_map.get("split_by_domain"),
            True,
            f"00_Global!row{g_row_map.get('split_by_domain', 0)}:split_by_domain",
            parse_errors,
        ),
        split_by_side=_safe_parse_bool(
            g_map.get("split_by_side"),
            False,
            f"00_Global!row{g_row_map.get('split_by_side', 0)}:split_by_side",
            parse_errors,
        ),
        pkg_style=g_map.get("pkg_style") or "wire_bond_single",
        pg_in_rtl=_safe_parse_bool(
            g_map.get("pg_in_rtl"),
            False,
            f"00_Global!row{g_row_map.get('pg_in_rtl', 0)}:pg_in_rtl",
            parse_errors,
        ),
        dft_bypass_gen=g_map.get("dft_bypass_gen") or "rtl_mux",
        default_oe_pol=g_map.get("default_oe_pol") or "high",
        reg_addr_step=_safe_parse_int(
            g_map.get("reg_addr_step"),
            reg_layout.addr_step,
            f"00_Global!row{g_row_map.get('reg_addr_step', 0)}:reg_addr_step",
            parse_errors,
        ),
        aon_domains=aon_domains,
        upf_version=g_map.get("upf_version") or "2.1",
        padring_inst=g_map.get("padring_inst") or "u_padring",
        iso_ctrl_pattern=g_map.get("iso_ctrl_pattern") or "pd_{domain_lower}_iso_en",
    )

    # 05_IoBanks
    io_banks: dict[str, IoBank] = {}
    for row_num, rec in b_rows:
        name = _cell_str(rec.get("IO_Bank"))
        if not name:
            continue
        sso_raw = _cell_str(rec.get("Max_SSO_Ratio"))
        io_banks[name] = IoBank(
            io_bank=name,
            io_supply_net=_cell_str(rec.get("IO_Supply_Net")),
            io_ground_net=_cell_str(rec.get("IO_Ground_Net")),
            core_supply_net=_cell_str(rec.get("Core_Supply_Net")),
            core_ground_net=_cell_str(rec.get("Core_Ground_Net")),
            nominal_voltage=_cell_str(rec.get("Nominal_Voltage")),
            max_sso_ratio=(
                _safe_parse_int(sso_raw, 0, f"05_IoBanks!row{row_num}:{name}.Max_SSO_Ratio", parse_errors)
                if sso_raw
                else None
            ),
            vsel_ctrl=_cell_str(rec.get("Vsel_Ctrl")),
            row_num=row_num,
        )

    # 02_SignalAttr
    signal_attrs_raw: list[SignalAttr] = []
    for row_num, rec in s_rows:
        sig = _cell_str(rec.get("Signal_Name"))
        if not sig:
            continue
        dir_val = (_cell_str(rec.get("Dir")) or "I").upper()
        idle_raw = _cell_str(rec.get("Idle_Val"))
        idle_parsed: int | None = None
        if idle_raw == "-":
            if dir_val == "O":
                idle_raw = ""
                idle_parsed = None
            else:
                idle_parsed = -1
        elif idle_raw != "":
            try:
                idle_parsed = parse_int_auto(idle_raw)
            except ValueError:
                idle_parsed = -1
        oe_pol_raw = _cell_str(rec.get("OE_Pol")).lower()
        multi_raw = (_cell_str(rec.get("Multi_Src_Mode")) or "REG_SEL").upper()
        port_style = (_cell_str(rec.get("Port_Style")) or "expand").lower()
        signal_attrs_raw.append(
            SignalAttr(
                signal_name=sig,
                owner_ip=_cell_str(rec.get("Owner_IP")) or "misc",
                dir=dir_val,
                idle_val=idle_parsed,
                idle_val_raw=idle_raw,
                oe_pol=oe_pol_raw if oe_pol_raw else None,
                is_clock=_safe_parse_bool(
                    rec.get("Is_Clock"),
                    False,
                    f"02_SignalAttr!row{row_num}:{sig}.Is_Clock",
                    parse_errors,
                ),
                is_od=_safe_parse_bool(
                    rec.get("Is_OD"),
                    False,
                    f"02_SignalAttr!row{row_num}:{sig}.Is_OD",
                    parse_errors,
                ),
                multi_src_mode=multi_raw,
                port_style=port_style,
                row_num=row_num,
            )
        )
    sig_index = SignalAttrIndex(signal_attrs_raw)

    # 03_DftModes
    dft_modes: list[DftMode] = []
    for row_num, rec in dm_rows:
        mode_name = _cell_str(rec.get("Mode_Name"))
        if not mode_name:
            continue
        dft_modes.append(
            DftMode(
                mode_name=mode_name,
                priority=_safe_parse_int(
                    rec.get("Priority"), 0, f"03_DftModes!row{row_num}:{mode_name}.Priority", parse_errors
                ),
                enable_expr=re.sub(r"(?<![\w'])\b([01])\b(?!')", r"1'b\1", _cell_str(rec.get("Enable_Expr"))),
                unused_pad_policy=(_cell_str(rec.get("Unused_Pad_Policy")) or "OE0_IE0_KEEP_PULL").upper(),
                force_ana_off=_safe_parse_bool(
                    rec.get("Force_Ana_Off"),
                    True,
                    f"03_DftModes!row{row_num}:{mode_name}.Force_Ana_Off",
                    parse_errors,
                ),
                row_num=row_num,
            )
        )

    # 04_DftPinMap
    dft_pin_maps: list[DftPinMap] = []
    for row_num, rec in dp_rows:
        mode_name = _cell_str(rec.get("Mode_Name"))
        pad_name = _cell_str(rec.get("Pad_Name"))
        if not mode_name or not pad_name:
            continue
        dft_pin_maps.append(
            DftPinMap(
                mode_name=mode_name,
                pad_name=pad_name,
                dft_role=(_cell_str(rec.get("Dft_Role")) or "SCAN_IN").upper(),
                dft_sig=_cell_str(rec.get("Dft_Sig")),
                attr_override=_parse_attr_override(
                    _cell_str(rec.get("Attr_Override")),
                    f"04_DftPinMap!row{row_num}:{pad_name}.Attr_Override",
                    parse_errors,
                ),
                row_num=row_num,
            )
        )

    # 06_TimingModes
    timing_scenarios: list[TimingScenarioEntry] = []
    for row_num, rec in tm_rows:
        sc = _cell_str(rec.get("Scenario_Name"))
        pn = _cell_str(rec.get("Pad_Name"))
        if not sc or not pn:
            continue
        timing_scenarios.append(
            TimingScenarioEntry(
                scenario_name=sc,
                pad_name=pn,
                lock_func=_cell_str(rec.get("Lock_Func")),
                lock_inmux_pad=_cell_str(rec.get("Lock_InMux_Pad")),
                row_num=row_num,
            )
        )

    # 01_PinList
    func_cols: list[tuple[int, str]] = []
    for h in p_headers:
        m = _FUNC_COL_RE.match(h)
        if m:
            index = int(m.group(1))
            if any(idx == index for idx, _ in func_cols):
                parse_errors.append(("E_SHEET_INVALID", "01_PinList!row1", f"Duplicate function index {h}"))
            func_cols.append((index, h))
    func_cols.sort(key=lambda x: x[0])

    # Optional multi-package bond-out column: Ball_No_<pkg>
    ball_col_key = "Ball_No"
    if pkg_var:
        target_col = f"ball_no_{pkg_var}".lower()
        matched_ball_col = next((h for h in p_headers if h.lower() == target_col), None)
        if matched_ball_col is not None:
            ball_col_key = matched_ball_col
        else:
            parse_errors.append(
                (
                    "E_PKG_COL_MISSING",
                    "01_PinList!row1",
                    f"Missing package column 'Ball_No_{pkg_var}' for --pkg {pkg_var}",
                )
            )

    pads: list[Pad] = []
    signal_attrs: dict[str, SignalAttr] = {}

    for seq_idx, (row_num, rec) in enumerate(p_rows, start=1):
        pad_name = _cell_str(rec.get("Pad_Name"))
        if not pad_name:
            continue
        order_raw = _cell_str(rec.get("Ring_Order"))
        ring_order = (
            _safe_parse_int(order_raw, seq_idx, f"01_PinList!row{row_num}:{pad_name}.Ring_Order", parse_errors)
            if order_raw not in ("", "-")
            else seq_idx
        )
        pad_kind = (_cell_str(rec.get("Pad_Kind")) or "DIGITAL").upper()
        power_domain = _cell_str(rec.get("Power_Domain"))
        csr_group = _cell_str(rec.get("CSR_Group")) or power_domain
        reg_off_raw = _cell_str(rec.get("Reg_Offset"))
        reg_offset = (
            _safe_parse_int(reg_off_raw, 0, f"01_PinList!row{row_num}:{pad_name}.Reg_Offset", parse_errors)
            if reg_off_raw not in ("", "-")
            else None
        )
        reg_offset_manual = reg_off_raw not in ("", "-")

        funcs: dict[int, str] = {}
        for f_idx, col_name in func_cols:
            val = _cell_str(rec.get(col_name))
            if val and val != "-":
                if val.upper() == "RSVD":
                    funcs[f_idx] = "RSVD"
                else:
                    funcs[f_idx] = val
                    matched = sig_index.match(val)
                    if matched is not None:
                        signal_attrs[val] = matched

        active = [(i, name) for i, name in sorted(funcs.items()) if name and name != "-"]
        real_active = [(i, name) for i, name in active if name != "RSVD"]
        if not real_active:
            has_func = False
            has_mux = False
            is_passthrough = False
        elif len(active) == 1 and active[0][0] == 0 and active[0][1] != "RSVD":
            has_func = True
            has_mux = False
            is_passthrough = True
        else:
            has_func = True
            has_mux = True
            is_passthrough = False

        rst_func_raw = _cell_str(rec.get("Rst_Func"))
        rst_func_idx = _resolve_rst_func_idx(rst_func_raw, funcs)
        cell_type_val = _cell_str(rec.get("Cell_Type"))
        pad_role_val = (_cell_str(rec.get("Pad_Role")) or "").upper()
        phys_cd = tech.io_cells.get(cell_type_val)
        is_dual_sec = bool(phys_cd and phys_cd.dual_pad and pad_role_val == "N")

        pad_obj = Pad(
            ring_order=ring_order,
            row_num=row_num,
            pad_name=pad_name,
            pad_kind=pad_kind,
            ball_no=_cell_str(rec.get(ball_col_key)),
            side=(_cell_str(rec.get("Side")) or "N").upper(),
            ring_row=(_cell_str(rec.get("Ring_Row")) or "OUTER").upper(),
            bump_coord=_cell_str(rec.get("Bump_Coord")),
            io_bank=_cell_str(rec.get("IO_Bank")),
            power_domain=power_domain,
            csr_group=csr_group,
            io_voltage=_cell_str(rec.get("IO_Voltage")),
            ext_max_voltage=_cell_str(rec.get("Ext_Max_Voltage")),
            cell_type=cell_type_val,
            reg_offset=reg_offset,
            reg_offset_manual=reg_offset_manual,
            rst_func_raw=rst_func_raw,
            rst_func_idx=rst_func_idx,
            rst_pull=(_cell_str(rec.get("Rst_Pull")) or "NONE").upper(),
            rst_ds=_cell_str(rec.get("Rst_DS")),
            rst_smt=_safe_parse_int(rec.get("Rst_SMT"), 0, f"01_PinList!row{row_num}:{pad_name}.Rst_SMT", parse_errors),
            rst_smt_raw=_cell_str(rec.get("Rst_SMT")),
            rst_sr=(_cell_str(rec.get("Rst_SR")) or "SLOW").upper(),
            rst_ie=(_cell_str(rec.get("Rst_IE")) or "AUTO").upper(),
            rst_oe=(_cell_str(rec.get("Rst_OE")) or "AUTO").upper(),
            sleep_mode=(_cell_str(rec.get("Sleep_Mode")) or "NONE").upper(),
            hold_ctrl=_cell_str(rec.get("Hold_Ctrl")),
            iso_ctrl=_cell_str(rec.get("Iso_Ctrl")),
            analog_sig=_cell_str(rec.get("Analog_Sig")),
            rst_ana_en=_safe_parse_int(
                rec.get("Rst_Ana_En"), 0, f"01_PinList!row{row_num}:{pad_name}.Rst_Ana_En", parse_errors
            ),
            rst_ana_en_raw=_cell_str(rec.get("Rst_Ana_En")),
            strap_sig=_cell_str(rec.get("Strap_Sig")),
            diff_pair=_cell_str(rec.get("Diff_Pair")),
            pad_role=pad_role_val,
            signal_class=_cell_str(rec.get("Signal_Class")) or "GPIO",
            funcs=funcs,
            has_mux=has_mux,
            has_func=has_func,
            is_passthrough=is_passthrough,
            is_dual_pad_secondary=is_dual_sec,
        )
        pad_obj.dft_mappings = [m for m in dft_pin_maps if m.pad_name == pad_name]

        # Unified WARL-driven CSR allocation (never emits empty registers)
        if not pad_obj.is_signal_pad or pad_obj.is_dual_pad_secondary:
            pad_obj.has_csr = False
        elif reg_layout.pad_reg_fields:
            if reg_layout.external_csr_tool.omitted_field_policy == "ro_zero":
                pad_obj.has_csr = True
            else:
                pad_obj.has_csr = any(
                    check_field_warl(rf, pad_obj, effective_csr_tech) for rf in reg_layout.pad_reg_fields
                )
        else:
            pad_obj.has_csr = False

        hold_cell_def = effective_csr_tech.io_cells.get(pad_obj.cell_type)
        if (
            pad_obj.is_signal_pad
            and not pad_obj.is_dual_pad_secondary
            and (
                pad_obj.hold_ctrl
                or any(
                    mode.unused_pad_policy == "FUNC_HOLD"
                    and not any(
                        dm.mode_name == mode.mode_name or dm.dft_role == "MODE_ENTRY" for dm in pad_obj.dft_mappings
                    )
                    for mode in dft_modes
                )
            )
            and not (hold_cell_def and hold_cell_def.port_name("hold"))
        ):
            pad_obj.needs_soft_ret = True
        pads.append(pad_obj)

    if "01_PinList" in sheetnames and not pads:
        parse_errors.append(("E_SPEC_EMPTY", "01_PinList", "01_PinList contains no valid pad rows"))

    pads.sort(key=lambda p: (p.ring_order, p.pad_name))

    _allocate_reg_offsets(pads, global_cfg.reg_addr_step)
    in_muxes = _build_in_muxes(pads, signal_attrs, reg_layout, global_cfg)
    bank_poc_nets, bank_poc_nets_all, poc_drivers_raw = _build_bank_poc_nets(pads, tech)
    domains = _build_domains(pads, in_muxes, global_cfg)
    clock_pins = _build_clock_pins(pads, signal_attrs, dft_pin_maps, in_muxes, tech, reg_layout, domains, global_cfg)
    has_soft_ret_aon = any(p.needs_soft_ret for p in pads)

    return PinmuxIR(
        spec_file=str(spec_file),
        spec_sha256=spec_hash,
        pkg_variant=pkg_var,
        input_hashes={
            "workbook": spec_hash,
            "tech": sha256_file(tech_path),
            "csr_tech": sha256_file(csr_tech_path or tech_path),
            "reg_layout": sha256_file(reg_layout_path)
            if reg_layout_path
            else hashlib.sha256(reg_layout.model_dump_json().encode()).hexdigest(),
            "pkg_variant": pkg_var,
        },
        global_cfg=global_cfg,
        tech=tech,
        csr_tech=csr_tech,
        reg_layout=reg_layout,
        io_banks=io_banks,
        signal_attrs_raw=signal_attrs_raw,
        signal_attrs=signal_attrs,
        dft_modes=dft_modes,
        dft_pin_maps=dft_pin_maps,
        timing_scenarios=timing_scenarios,
        pads=pads,
        in_muxes=in_muxes,
        bank_poc_nets=bank_poc_nets,
        bank_poc_nets_all=bank_poc_nets_all,
        poc_drivers_raw=poc_drivers_raw,
        domains=domains,
        clock_pins=clock_pins,
        has_soft_ret_aon=has_soft_ret_aon,
        parse_errors=parse_errors,
    )


def _resolve_rst_func_idx(rst_func_raw: str, funcs: dict[int, str]) -> int:
    if not rst_func_raw or rst_func_raw == "-":
        return 0
    if rst_func_raw.isdigit():
        return int(rst_func_raw)
    for idx, name in sorted(funcs.items()):
        if name == rst_func_raw:
            return idx
    return 0


def _allocate_reg_offsets(pads: list[Pad], step: int) -> None:
    eff_step = step if step > 0 else 4
    used_by_group: dict[str, set[int]] = {}
    for p in pads:
        if p.has_csr and p.reg_offset_manual and p.reg_offset is not None:
            used_by_group.setdefault(p.csr_group, set()).add(p.reg_offset)
    cursor_by_group: dict[str, int] = {}
    for p in pads:
        if not p.has_csr or p.reg_offset_manual:
            continue
        used = used_by_group.setdefault(p.csr_group, set())
        cur = cursor_by_group.get(p.csr_group, 0)
        while cur in used:
            cur += eff_step
        p.reg_offset = cur
        used.add(cur)
        cursor_by_group[p.csr_group] = cur + eff_step


def _build_in_muxes(
    pads: list[Pad],
    signal_attrs: dict[str, SignalAttr],
    reg_layout: RegLayoutConfig,
    global_cfg: GlobalConfig,
) -> dict[str, InMux]:
    step = global_cfg.reg_addr_step if global_cfg.reg_addr_step > 0 else 4
    sig_to_pads: dict[str, list[tuple[Pad, int]]] = {}
    for p in pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        for f_idx, sig_name in p.active_func_entries:
            if sig_name == "RSVD":
                continue
            attr = signal_attrs.get(sig_name)
            if attr and attr.dir in ("I", "IO"):
                sig_to_pads.setdefault(sig_name, []).append((p, f_idx))

    max_off_by_group: dict[str, int] = {}
    for p in pads:
        if p.has_csr and p.reg_offset is not None:
            prev = max_off_by_group.get(p.csr_group, -step)
            if p.reg_offset > prev:
                max_off_by_group[p.csr_group] = p.reg_offset

    next_inmux_off: dict[str, int] = {}
    in_muxes: dict[str, InMux] = {}
    for sig_name in sorted(sig_to_pads.keys()):
        entries = sig_to_pads[sig_name]
        if len(entries) < 2:
            continue
        attr = signal_attrs[sig_name]
        first_pad = entries[0][0]
        csr_group = first_pad.csr_group
        domain = first_pad.power_domain if global_cfg.split_by_domain else "ALL"
        reg_name = reg_layout.in_mux_reg.name_template.format(signal_upper=to_upper_ident(sig_name))

        reg_offset: int | None = None
        if attr.multi_src_mode == "REG_SEL":
            if csr_group not in next_inmux_off:
                base = max_off_by_group.get(csr_group, -step) + step
                next_inmux_off[csr_group] = align_up(base, reg_layout.in_mux_reg.base_align)
            reg_offset = next_inmux_off[csr_group]
            next_inmux_off[csr_group] = reg_offset + step

        sources = [
            InMuxSource(
                sel_idx=idx,
                pad_name=p.pad_name,
                domain=p.power_domain,
                csr_group=p.csr_group,
                func_idx=f_idx,
            )
            for idx, (p, f_idx) in enumerate(entries)
        ]
        # Default reset selection: first digital-at-reset source pad whose Rst_Func selects this signal
        rst_sel_idx = 0
        for idx, (p, f_idx) in enumerate(entries):
            if p.pad_kind == "ANA_MIXED" and p.rst_ana_en == 1:
                continue
            if p.rst_func_idx == f_idx:
                rst_sel_idx = idx
                break

        in_muxes[sig_name] = InMux(
            signal_name=sig_name,
            owner_ip=attr.owner_ip,
            dir=attr.dir,
            idle_val=attr.idle_val if attr.idle_val is not None else 0,
            is_clock=attr.is_clock,
            multi_src_mode=attr.multi_src_mode,
            reg_name=reg_name,
            csr_group=csr_group,
            domain=domain,
            reg_offset=reg_offset,
            rst_sel_idx=rst_sel_idx,
            sources=sources,
        )
    return in_muxes


def _build_bank_poc_nets(
    pads: list[Pad], tech: TechConfig
) -> tuple[dict[str, BankPocNet], dict[str, list[BankPocNet]], dict[tuple[str, str], list[Pad]]]:
    drivers_raw: dict[tuple[str, str], list[Pad]] = {}
    driver_pin_map: dict[tuple[str, str], str] = {}
    sinks_by_key: dict[tuple[str, str], int] = {}

    for p in pads:
        if p.pad_kind == "POC":
            pc = tech.phys_cells.get(p.cell_type)
            if pc and pc.bank_net_drivers:
                for drv_pin, net_suffix in sorted(pc.bank_net_drivers.items()):
                    key = (p.io_bank, net_suffix)
                    drivers_raw.setdefault(key, []).append(p)
                    driver_pin_map.setdefault(key, drv_pin)
        elif p.cell_type in tech.io_cells and not p.is_dual_pad_secondary:
            if p.pad_kind == "ANA_CELL" and tech.target == "fpga" and tech.fpga_analog_mode == "omit":
                continue
            ic = tech.io_cells[p.cell_type]
            if ic.bank_net_sinks:
                for net_suffix in ic.bank_net_sinks.values():
                    key = (p.io_bank, net_suffix)
                    sinks_by_key[key] = sinks_by_key.get(key, 0) + 1

    primary: dict[str, BankPocNet] = {}
    multi: dict[str, list[BankPocNet]] = {}
    for (bank, net_suffix), drv_pads in sorted(drivers_raw.items()):
        first_drv = drv_pads[0]
        bnet = BankPocNet(
            io_bank=bank,
            driver_cell=first_drv.pad_name,
            net_name=f"{bank.lower()}_{net_suffix}",
            sink_count=sinks_by_key.get((bank, net_suffix), 0),
            driver_side=first_drv.side[0] if first_drv.side else "",
            driver_pin=driver_pin_map[(bank, net_suffix)],
            net_suffix=net_suffix,
        )
        multi.setdefault(bank, []).append(bnet)
        primary.setdefault(bank, bnet)
    return primary, multi, drivers_raw


def _build_domains(pads: list[Pad], in_muxes: dict[str, InMux], global_cfg: GlobalConfig) -> list[DomainInfo]:
    if not global_cfg.split_by_domain:
        csr_groups = sorted(
            {p.csr_group for p in pads if p.has_csr and p.csr_group}
            | {m.csr_group for m in in_muxes.values() if m.multi_src_mode == "REG_SEL" and m.csr_group}
        )
        sig_pads = [p for p in pads if p.is_signal_pad and not p.is_dual_pad_secondary]
        im_sigs = sorted(in_muxes.keys())
        return [
            DomainInfo(
                name="ALL",
                core_module="pinmux_core",
                dft_bypass_module="dft_pad_bypass",
                csr_groups=csr_groups,
                pad_count=len(sig_pads),
                in_mux_signals=im_sigs,
            )
        ]

    domain_names = sorted(
        {p.power_domain for p in pads if p.is_signal_pad and not p.is_dual_pad_secondary and p.power_domain}
    )
    out: list[DomainInfo] = []
    for dname in domain_names:
        d_pads = [p for p in pads if p.is_signal_pad and not p.is_dual_pad_secondary and p.power_domain == dname]
        csr_groups = sorted(
            {p.csr_group for p in d_pads if p.has_csr and p.csr_group}
            | {
                m.csr_group
                for m in in_muxes.values()
                if m.domain == dname and m.multi_src_mode == "REG_SEL" and m.csr_group
            }
        )
        im_sigs = sorted([s for s, m in in_muxes.items() if m.domain == dname])
        out.append(
            DomainInfo(
                name=dname,
                core_module=f"pinmux_core_{dname.lower()}",
                dft_bypass_module=f"dft_pad_bypass_{dname.lower()}",
                csr_groups=csr_groups,
                pad_count=len(d_pads),
                in_mux_signals=im_sigs,
            )
        )
    return out


def _build_clock_pins(
    pads: list[Pad],
    signal_attrs: dict[str, SignalAttr],
    dft_pin_maps: list[DftPinMap],
    in_muxes: dict[str, InMux],
    tech: TechConfig,
    reg_layout: RegLayoutConfig,
    domains: list[DomainInfo],
    global_cfg: GlobalConfig,
) -> list[ClockPinInfo]:
    dom_mod_map = {d.name: d.core_module for d in domains}
    fs_w = get_reg_field_width(reg_layout, "FUNC_SEL", 4)
    total_fs_vals = 1 << fs_w
    clk_map: dict[str, ClockPinInfo] = {}

    for p in pads:
        if not p.is_signal_pad or p.is_dual_pad_secondary:
            continue
        dom_key = p.power_domain if global_cfg.split_by_domain else "ALL"
        owner_mod = dom_mod_map.get(dom_key, "pinmux_core")
        active = [(idx, name) for idx, name in p.active_func_entries if name != "RSVD"]
        clk_out_entries = [
            (idx, name)
            for idx, name in active
            if name in signal_attrs and signal_attrs[name].dir in ("O", "IO") and signal_attrs[name].is_clock
        ]
        data_out_entries = [
            (idx, name)
            for idx, name in active
            if name in signal_attrs and signal_attrs[name].dir in ("O", "IO") and not signal_attrs[name].is_clock
        ]
        use_out_ckmux = p.has_mux and len(clk_out_entries) >= 1 and tech.ckmux2 is not None
        out_ck_insts: list[str] = []
        if use_out_ckmux:
            covered_ids = {idx for idx, _ in clk_out_entries} | {idx for idx, _ in data_out_entries}
            leaf_cnt = (
                len(clk_out_entries) + (1 if data_out_entries else 0) + (1 if len(covered_ids) < total_fs_vals else 0)
            )
            out_ck_insts = compute_ckmux_tree_insts(f"u_ckmux_{p.reg_lower}", leaf_cnt)

        for f_idx, sig_name in active:
            attr = signal_attrs.get(sig_name)
            if attr and attr.is_clock:
                info = clk_map.setdefault(sig_name, ClockPinInfo(signal=sig_name, dir=attr.dir))
                insts = list(out_ck_insts) if (attr.dir in ("O", "IO") and use_out_ckmux) else []
                if attr.dir in ("I", "IO") and sig_name not in in_muxes and tech.ckmux2 is not None:
                    in_inst = f"u_ckmux_in_{to_sv_ident(sig_name)}"
                    if in_inst not in insts:
                        insts.append(in_inst)
                info.pads.append(
                    {
                        "pad_name": p.pad_name,
                        "has_mux": p.has_mux,
                        "func_idx": f_idx,
                        "owner_module": owner_mod,
                        "ckmux_inst": insts[-1] if insts else None,
                        "ckmux_insts": insts,
                    }
                )

    # Merge multi-pad clock IN_MUX tree instances onto existing entries (no duplicates)
    for sig_name, im in sorted(in_muxes.items()):
        if im.is_clock and im.multi_src_mode == "REG_SEL" and len(im.sources) >= 2 and tech.ckmux2 is not None:
            sig_id = to_sv_ident(sig_name)
            # Always len(im.sources) + 1 leaves: permanent 1'b{idle} fallback leaf + N raw source leaves
            in_insts = compute_ckmux_tree_insts(f"u_ckmux_in_{sig_id}", len(im.sources) + 1)
            owner_mod = dom_mod_map.get(im.domain, "pinmux_core")
            info = clk_map.setdefault(sig_name, ClockPinInfo(signal=sig_name, dir=im.dir))
            existing_by_pad = {entry["pad_name"]: entry for entry in info.pads}
            for src in im.sources:
                if src.pad_name in existing_by_pad:
                    entry = existing_by_pad[src.pad_name]
                    merged = list(dict.fromkeys(list(entry.get("ckmux_insts") or []) + in_insts))
                    entry["ckmux_insts"] = merged
                    entry["ckmux_inst"] = in_insts[-1] if in_insts else entry.get("ckmux_inst")
                    entry["owner_module"] = owner_mod
                else:
                    info.pads.append(
                        {
                            "pad_name": src.pad_name,
                            "has_mux": True,
                            "func_idx": src.func_idx,
                            "owner_module": owner_mod,
                            "ckmux_inst": in_insts[-1] if in_insts else None,
                            "ckmux_insts": list(in_insts),
                        }
                    )

    # DFT clocks: aggregate dft_modes per signal without duplicating pad entries
    for dm in sorted(dft_pin_maps, key=lambda x: (x.dft_sig or x.dft_role, x.mode_name, x.pad_name)):
        if dm.dft_role in ("SCAN_CLK", "SCAN_RST"):
            sig = dm.dft_sig or dm.dft_role.lower()
            info = clk_map.setdefault(sig, ClockPinInfo(signal=sig, dir="I"))
            if dm.mode_name not in info.dft_modes:
                info.dft_modes.append(dm.mode_name)
            if info.dft_mode is None:
                info.dft_mode = dm.mode_name
            if not any(ep.get("pad_name") == dm.pad_name for ep in info.pads):
                info.pads.append({"pad_name": dm.pad_name, "passthrough_to_crg": True})

    return [clk_map[k] for k in sorted(clk_map.keys())]


def write_snapshot(ir: PinmuxIR, out_path: str | Path) -> Path:
    """Write deterministic pinmux_spec.snapshot.yaml."""
    path = Path(out_path)
    from .publication import source_digest

    snapshot = ir.to_snapshot_dict()
    snapshot["inputs"] = ir.input_hashes
    snapshot["generator_sha256"] = source_digest()
    content = yaml.safe_dump(snapshot, sort_keys=False, allow_unicode=True)
    write_text_file(path, content)
    return path
