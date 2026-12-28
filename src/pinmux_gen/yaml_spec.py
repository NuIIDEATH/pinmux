"""Bidirectional LLM-friendly YAML <-> Excel spec converter for pinmux_gen."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import openpyxl
import yaml
from openpyxl.styles import Alignment, Border, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .template_gen import (
    BODY_FONT,
    DFT_MODES_COLS,
    DFT_PINMAP_COLS,
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
    TIMING_COLS,
    _add_enum_dv,
    _col_letter,
    _style_header,
)
from .utils import save_workbook_deterministic, write_text_file

YAML_SPEC_SCHEMA_VERSION = "1.0"

_ALLOWED_TOP_KEYS = frozenset(
    {
        "schema_version",
        "global",
        "io_banks",
        "signals",
        "pads",
        "dft_modes",
        "dft_pin_maps",
        "timing_modes",
        "timing_scenarios",
    }
)

_GLOBAL_DEFAULTS: list[tuple[str, Any, str]] = [
    ("chip_name", "soc_top", "Chip prefix and top module name"),
    ("max_func_num", 8, "Maximum mux functions per pad"),
    ("split_by_domain", "true", "Split pinmux_core and dft_pad_bypass by Power_Domain"),
    ("split_by_side", "false", "Split padring into N/S/E/W wrappers"),
    ("pkg_style", "wire_bond_single", "wire_bond_single | wire_bond_staggered | flip_chip"),
    ("pg_in_rtl", "false", "Instantiate PG/Corner/Breaker/POC in padring RTL"),
    ("dft_bypass_gen", "rtl_mux", "rtl_mux | port_hook"),
    ("default_oe_pol", "high", "Default OE polarity when 02_SignalAttr.OE_Pol is empty"),
    ("reg_addr_step", "0x4", "Auto-increment register address step inside a CSR_Group"),
    ("aon_domains", "AON,PD_AON", "Comma-separated Always-On power domain names"),
    ("upf_version", "2.1", "IEEE 1801 UPF version: 2.1 | 1.0"),
    ("padring_inst", "u_padring", "Top-level padring instance name"),
    (
        "iso_ctrl_pattern",
        "pd_{domain_lower}_iso_en",
        "Default UPF isolation signal pattern decoupled from Hold_Ctrl",
    ),
]
_GLOBAL_DESC = {k: desc for k, _, desc in _GLOBAL_DEFAULTS}
_GLOBAL_ALIASES = {"dft_bypass_mode": "dft_bypass_gen"}
_GLOBAL_BOOL_KEYS = frozenset({"split_by_domain", "split_by_side", "pg_in_rtl"})

_ZEBRA_FILL = PatternFill(start_color="F7FAFC", end_color="F7FAFC", fill_type="solid")
_CELL_BORDER = Border(
    left=Side(style="thin", color="D9E2EC"),
    right=Side(style="thin", color="D9E2EC"),
    top=Side(style="thin", color="D9E2EC"),
    bottom=Side(style="thin", color="D9E2EC"),
)
_BODY_ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
_BODY_ALIGN_CENTER = Alignment(horizontal="center", vertical="center")
_CENTER_COLS = frozenset(
    {
        "Ring_Order",
        "Pad_Kind",
        "Ball_No",
        "Side",
        "Ring_Row",
        "IO_Voltage",
        "Rst_Func",
        "Rst_Pull",
        "Rst_DS",
        "Rst_SMT",
        "Rst_SR",
        "Rst_IE",
        "Rst_OE",
        "Sleep_Mode",
        "Rst_Ana_En",
        "Pad_Role",
        "Dir",
        "Idle_Val",
        "OE_Pol",
        "Is_Clock",
        "Is_OD",
        "Priority",
        "Force_Ana_Off",
        "Nominal_Voltage",
        "Max_SSO_Ratio",
    }
)


_FUNC_HDR_RE = re.compile(r"^func(\d+)$", re.IGNORECASE)


def _norm_key(k: str) -> str:
    return str(k).strip().lower().replace("-", "_")


def _ensure_scalar(val: Any, context: str) -> Any:
    if val is None or isinstance(val, (str, int, bool)):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float '{val}' in {context}")
        return val
    raise ValueError(f"Expected scalar value for {context}, got {type(val).__name__}")


def _to_yn(val: Any) -> str:
    if isinstance(val, bool):
        return "Y" if val else "N"
    s = str(val).strip()
    if s.lower() in ("true", "1", "yes", "y"):
        return "Y"
    if s.lower() in ("false", "0", "no", "n"):
        return "N"
    return s


def _to_bool_str(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    s = str(val).strip()
    if s.lower() in ("true", "1", "yes", "y"):
        return "true"
    if s.lower() in ("false", "0", "no", "n"):
        return "false"
    return s


def _str_or_empty(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _map_record(raw: dict[str, Any], col_map: dict[str, str], context: str) -> dict[str, Any]:
    """Normalize snake_case or Excel-header keys to canonical Excel column names."""
    out: dict[str, Any] = {}
    for k, v in raw.items():
        nk = _norm_key(k)
        if nk not in col_map:
            raise ValueError(f"Unknown key '{k}' in {context}")
        col = col_map[nk]
        if col in out:
            raise ValueError(f"Duplicate/conflicting key '{k}' (maps to '{col}') in {context}")
        out[col] = _ensure_scalar(v, f"{context}.{k}")
    return out


def _load_yaml_mapping(yaml_path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected YAML mapping at top level in {yaml_path}")
    unknown = sorted(set(raw.keys()) - _ALLOWED_TOP_KEYS)
    if unknown:
        raise ValueError(f"Unknown top-level key(s) in {yaml_path}: {', '.join(unknown)}")
    return raw


def load_yaml_sheet_tables(
    yaml_path: str | Path,
) -> dict[str, tuple[list[str], list[tuple[int, dict[str, Any]]]]]:
    """Convert an LLM-friendly YAML pinmux spec into sheet-dict tables identical to Excel parsing."""
    path = Path(yaml_path)
    data = _load_yaml_mapping(path)

    # --- 00_Global ---
    g_raw = data.get("global") or {}
    if not isinstance(g_raw, dict):
        raise ValueError(f"'global' must be a YAML mapping in {path}")
    # Omit reg_addr_step from pre-populated defaults so parser falls back to reg_layout.addr_step (e.g. 8 for 64-bit)
    g_merged: dict[str, Any] = {k: v for k, v, _ in _GLOBAL_DEFAULTS if k != "reg_addr_step"}
    seen_global: set[str] = set()
    for k, v in g_raw.items():
        nk = _GLOBAL_ALIASES.get(_norm_key(k), _norm_key(k))
        if nk not in _GLOBAL_DESC:
            raise ValueError(f"Unknown key '{k}' in global")
        if nk in seen_global:
            raise ValueError(f"Duplicate key '{k}' in global")
        seen_global.add(nk)
        if v is None:
            continue
        if nk == "aon_domains":
            if isinstance(v, list):
                items = [_ensure_scalar(x, "global.aon_domains[]") for x in v]
                g_merged[nk] = ",".join(str(x).strip() for x in items if x is not None and str(x).strip())
            else:
                g_merged[nk] = _ensure_scalar(v, "global.aon_domains")
        elif nk in _GLOBAL_BOOL_KEYS:
            g_merged[nk] = _to_bool_str(_ensure_scalar(v, f"global.{k}"))
        elif nk == "upf_version":
            sv = _ensure_scalar(v, "global.upf_version")
            g_merged[nk] = f"{sv:.1f}" if isinstance(sv, float) else sv
        else:
            g_merged[nk] = _ensure_scalar(v, f"global.{k}")
    max_func_num = 8
    try:
        max_func_num = max(8, int(str(g_merged.get("max_func_num", 8)), 0))
    except ValueError:
        max_func_num = 8

    global_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, (k, v) in enumerate(g_merged.items(), start=2):
        global_rows.append((idx, {"Key": k, "Value": v, "Description": _GLOBAL_DESC.get(k, "")}))

    # --- 05_IoBanks ---
    banks_raw = data.get("io_banks") or []
    if not isinstance(banks_raw, list):
        raise ValueError(f"'io_banks' must be a YAML list in {path}")
    bank_col_map = {_norm_key(c): c for c in IO_BANKS_COLS}
    bank_col_map["vsel_ctrl"] = "Vsel_Ctrl"
    bank_col_map["name"] = "IO_Bank"
    has_vsel = False
    bank_voltages: dict[str, str] = {}
    bank_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, item in enumerate(banks_raw, start=2):
        if not isinstance(item, dict):
            raise ValueError(f"io_banks[{idx - 2}] must be a mapping in {path}")
        rec = _map_record(item, bank_col_map, f"io_banks[{idx - 2}]")
        if _str_or_empty(rec.get("Vsel_Ctrl")):
            has_vsel = True
        bname = _str_or_empty(rec.get("IO_Bank"))
        bvolt = _str_or_empty(rec.get("Nominal_Voltage"))
        if bname and bvolt:
            bank_voltages[bname] = bvolt
        bank_rows.append((idx, rec))
    bank_headers = list(IO_BANKS_COLS) + (["Vsel_Ctrl"] if has_vsel else [])

    # --- 02_SignalAttr ---
    sigs_raw = data.get("signals") or []
    if not isinstance(sigs_raw, list):
        raise ValueError(f"'signals' must be a YAML list in {path}")
    sig_col_map = {_norm_key(c): c for c in SIGNAL_ATTR_COLS}
    sig_col_map["name"] = "Signal_Name"
    sig_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, item in enumerate(sigs_raw, start=2):
        if not isinstance(item, dict):
            raise ValueError(f"signals[{idx - 2}] must be a mapping in {path}")
        rec = _map_record(item, sig_col_map, f"signals[{idx - 2}]")
        if "Owner_IP" not in rec or rec["Owner_IP"] is None or str(rec["Owner_IP"]).strip() == "":
            rec["Owner_IP"] = "misc"
        if "Is_Clock" in rec and rec["Is_Clock"] is not None:
            rec["Is_Clock"] = _to_yn(rec["Is_Clock"])
        else:
            rec["Is_Clock"] = "N"
        if "Is_OD" in rec and rec["Is_OD"] is not None:
            rec["Is_OD"] = _to_yn(rec["Is_OD"])
        else:
            rec["Is_OD"] = "N"
        if "Port_Style" not in rec or not _str_or_empty(rec.get("Port_Style")):
            rec["Port_Style"] = "expand"
        sig_rows.append((idx, rec))

    # --- 03_DftModes ---
    dm_raw = data.get("dft_modes") or []
    if not isinstance(dm_raw, list):
        raise ValueError(f"'dft_modes' must be a YAML list in {path}")
    dm_col_map = {_norm_key(c): c for c in DFT_MODES_COLS}
    dm_col_map["name"] = "Mode_Name"
    dm_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, item in enumerate(dm_raw, start=2):
        if not isinstance(item, dict):
            raise ValueError(f"dft_modes[{idx - 2}] must be a mapping in {path}")
        rec = _map_record(item, dm_col_map, f"dft_modes[{idx - 2}]")
        if "Force_Ana_Off" in rec and rec["Force_Ana_Off"] is not None:
            rec["Force_Ana_Off"] = _to_yn(rec["Force_Ana_Off"])
        else:
            rec["Force_Ana_Off"] = "Y"
        if "Unused_Pad_Policy" not in rec or not _str_or_empty(rec.get("Unused_Pad_Policy")):
            rec["Unused_Pad_Policy"] = "OE0_IE0_KEEP_PULL"
        dm_rows.append((idx, rec))

    # --- 04_DftPinMap ---
    dp_raw = data.get("dft_pin_maps") or []
    if not isinstance(dp_raw, list):
        raise ValueError(f"'dft_pin_maps' must be a YAML list in {path}")
    dp_col_map = {_norm_key(c): c for c in DFT_PINMAP_COLS}
    dp_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, item in enumerate(dp_raw, start=2):
        if not isinstance(item, dict):
            raise ValueError(f"dft_pin_maps[{idx - 2}] must be a mapping in {path}")
        rec = _map_record(item, dp_col_map, f"dft_pin_maps[{idx - 2}]")
        dp_rows.append((idx, rec))

    # --- 06_TimingModes ---
    if "timing_modes" in data and "timing_scenarios" in data:
        raise ValueError(f"Specify only one of 'timing_modes' or 'timing_scenarios' in {path}")
    tm_raw = data.get("timing_modes")
    if tm_raw is None:
        tm_raw = data.get("timing_scenarios") or []
    if not isinstance(tm_raw, list):
        raise ValueError(f"'timing_modes' must be a YAML list in {path}")
    tm_col_map = {_norm_key(c): c for c in TIMING_COLS}
    tm_rows: list[tuple[int, dict[str, Any]]] = []
    for idx, item in enumerate(tm_raw, start=2):
        if not isinstance(item, dict):
            raise ValueError(f"timing_modes[{idx - 2}] must be a mapping in {path}")
        rec = _map_record(item, tm_col_map, f"timing_modes[{idx - 2}]")
        tm_rows.append((idx, rec))

    # --- 01_PinList ---
    pads_raw = data.get("pads") or []
    if not isinstance(pads_raw, list):
        raise ValueError(f"'pads' must be a YAML list in {path}")
    base_pin_cols = [c for c in PINLIST_COLS if not c.startswith("Func")]
    pin_col_map = {_norm_key(c): c for c in base_pin_cols}
    pin_col_map["name"] = "Pad_Name"
    pin_col_map["iso_ctrl"] = "Iso_Ctrl"
    pin_col_map["pad_role"] = "Pad_Role"
    pin_col_map["ext_max_voltage"] = "Ext_Max_Voltage"

    has_iso_ctrl = False
    has_pad_role = False
    has_ext_max_voltage = False
    pkg_ball_cols: list[str] = []
    pkg_ball_lower_to_col: dict[str, str] = {}
    max_func_seen = 7
    pad_rows: list[tuple[int, dict[str, Any]]] = []

    def _register_pkg_col(raw_pkg: str, context: str) -> str:
        pkg_clean = raw_pkg.strip()
        if not pkg_clean:
            raise ValueError(f"Empty package variant name in {context}")
        col_name = f"Ball_No_{pkg_clean}"
        col_low = col_name.lower()
        prev = pkg_ball_lower_to_col.get(col_low)
        if prev is not None and prev != col_name:
            raise ValueError(f"Case-colliding package variant '{pkg_clean}' conflicts with '{prev[8:]}' in {context}")
        if prev is None:
            pkg_ball_lower_to_col[col_low] = col_name
            pkg_ball_cols.append(col_name)
        return col_name

    for seq_idx, item in enumerate(pads_raw, start=1):
        row_num = seq_idx + 1
        pad_ctx = f"pads[{seq_idx - 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{pad_ctx} must be a mapping in {path}")
        rec: dict[str, Any] = {}

        def _set_pad_col(col: str, val: Any, raw_k: str, _rec: dict[str, Any] = rec, _ctx: str = pad_ctx) -> None:
            if col in _rec:
                raise ValueError(f"Duplicate/conflicting key '{raw_k}' (maps to '{col}') in {_ctx}")
            _rec[col] = _ensure_scalar(val, f"{_ctx}.{raw_k}")

        for k, v in item.items():
            nk = _norm_key(k)
            if nk == "funcs":
                if isinstance(v, dict):
                    for fk, fv in v.items():
                        if isinstance(fk, bool):
                            raise ValueError(f"Invalid funcs key '{fk}' in {pad_ctx}")
                        fk_s = str(fk).strip()
                        if fk_s.lower().startswith("func"):
                            fk_s = fk_s[4:]
                        if not fk_s.isdigit():
                            raise ValueError(f"Invalid funcs key '{fk}' in {pad_ctx}")
                        fi = int(fk_s)
                        max_func_seen = max(max_func_seen, fi)
                        _set_pad_col(f"Func{fi}", fv, f"funcs[{fk}]")
                elif isinstance(v, list):
                    for fi, fv in enumerate(v):
                        if fv is not None and _str_or_empty(_ensure_scalar(fv, f"{pad_ctx}.funcs[{fi}]")) != "":
                            max_func_seen = max(max_func_seen, fi)
                            _set_pad_col(f"Func{fi}", fv, f"funcs[{fi}]")
                elif v is not None:
                    raise ValueError(f"'funcs' must be a dict or list in {pad_ctx}")
            elif nk == "pkg_balls":
                if isinstance(v, dict):
                    for pkg_k, ball_v in v.items():
                        if isinstance(pkg_k, bool):
                            raise ValueError(f"Invalid pkg_balls key '{pkg_k}' in {pad_ctx}")
                        col_name = _register_pkg_col(str(pkg_k), f"{pad_ctx}.pkg_balls")
                        _set_pad_col(col_name, ball_v, f"pkg_balls.{pkg_k}")
                elif v is not None:
                    raise ValueError(f"'pkg_balls' must be a mapping in {pad_ctx}")
            elif nk.startswith("func") and nk[4:].isdigit():
                fi = int(nk[4:])
                max_func_seen = max(max_func_seen, fi)
                _set_pad_col(f"Func{fi}", v, str(k))
            elif nk.startswith("ball_no_"):
                pkg_suffix = str(k).strip()[8:]
                col_name = _register_pkg_col(pkg_suffix, f"{pad_ctx}.{k}")
                _set_pad_col(col_name, v, str(k))
            elif nk in pin_col_map:
                _set_pad_col(pin_col_map[nk], v, str(k))
            else:
                raise ValueError(f"Unknown key '{k}' in {pad_ctx}")

        # Normalize YAML booleans on 0/1 flags for LLM ergonomics
        for flag_col in ("Rst_SMT", "Rst_Ana_En"):
            if isinstance(rec.get(flag_col), bool):
                rec[flag_col] = 1 if rec[flag_col] else 0

        # Ergonomic defaults for LLM-authored YAML
        if not _str_or_empty(rec.get("Ring_Order")):
            rec["Ring_Order"] = seq_idx
        pad_kind = (_str_or_empty(rec.get("Pad_Kind")) or "DIGITAL").upper()
        rec["Pad_Kind"] = pad_kind
        if not _str_or_empty(rec.get("Ring_Row")):
            rec["Ring_Row"] = "OUTER"
        if not _str_or_empty(rec.get("Sleep_Mode")):
            rec["Sleep_Mode"] = "NONE"
        bank_name = _str_or_empty(rec.get("IO_Bank"))
        if not _str_or_empty(rec.get("IO_Voltage")) and bank_name in bank_voltages:
            rec["IO_Voltage"] = bank_voltages[bank_name]
        if pad_kind in ("DIGITAL", "ANA_MIXED"):
            if not _str_or_empty(rec.get("Rst_Pull")):
                rec["Rst_Pull"] = "NONE"
            if _str_or_empty(rec.get("Rst_SMT")) == "":
                rec["Rst_SMT"] = 0
            if not _str_or_empty(rec.get("Rst_SR")):
                rec["Rst_SR"] = "SLOW"
            if not _str_or_empty(rec.get("Rst_IE")):
                rec["Rst_IE"] = "AUTO"
            if not _str_or_empty(rec.get("Rst_OE")):
                rec["Rst_OE"] = "AUTO"
            if pad_kind == "ANA_MIXED" and _str_or_empty(rec.get("Rst_Ana_En")) == "":
                rec["Rst_Ana_En"] = 0
        elif pad_kind in ("PG", "CORNER", "BREAKER", "POC"):
            if not _str_or_empty(rec.get("Signal_Class")):
                rec["Signal_Class"] = "PG"
        elif pad_kind in ("ANA_CELL", "ANA_DIRECT"):
            if not _str_or_empty(rec.get("Signal_Class")):
                rec["Signal_Class"] = "Analog"

        if _str_or_empty(rec.get("Iso_Ctrl")):
            has_iso_ctrl = True
        if _str_or_empty(rec.get("Pad_Role")):
            has_pad_role = True
        if _str_or_empty(rec.get("Ext_Max_Voltage")):
            has_ext_max_voltage = True

        pad_rows.append((row_num, rec))

    func_count = max(max_func_num, max_func_seen + 1)
    pin_headers = list(base_pin_cols)
    if has_ext_max_voltage:
        volt_idx = pin_headers.index("IO_Voltage") + 1
        pin_headers.insert(volt_idx, "Ext_Max_Voltage")
    if has_iso_ctrl:
        hold_idx = pin_headers.index("Hold_Ctrl") + 1
        pin_headers.insert(hold_idx, "Iso_Ctrl")
    if has_pad_role:
        dp_idx = pin_headers.index("Diff_Pair") + 1
        pin_headers.insert(dp_idx, "Pad_Role")
    if pkg_ball_cols:
        ball_idx = pin_headers.index("Ball_No") + 1
        for offset, col_name in enumerate(pkg_ball_cols):
            pin_headers.insert(ball_idx + offset, col_name)
    pin_headers.extend([f"Func{i}" for i in range(func_count)])

    return {
        "00_Global": (["Key", "Value", "Description"], global_rows),
        "01_PinList": (pin_headers, pad_rows),
        "02_SignalAttr": (list(SIGNAL_ATTR_COLS), sig_rows),
        "03_DftModes": (list(DFT_MODES_COLS), dm_rows),
        "04_DftPinMap": (list(DFT_PINMAP_COLS), dp_rows),
        "05_IoBanks": (bank_headers, bank_rows),
        "06_TimingModes": (list(TIMING_COLS), tm_rows),
    }


def _populate_and_style_sheet(
    ws: Any,
    headers: list[str],
    rows: list[tuple[int, dict[str, Any]]],
) -> None:
    _style_header(ws, headers)
    widths = [len(h) for h in headers]
    for r_idx, (_, rec) in enumerate(rows, start=2):
        vals = [rec.get(h, "") for h in headers]
        ws.append(["" if v is None else v for v in vals])
        is_zebra = (r_idx % 2) == 1
        for c_idx, (h, v) in enumerate(zip(headers, vals, strict=True), start=1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = BODY_FONT
            cell.border = _CELL_BORDER
            cell.alignment = _BODY_ALIGN_CENTER if h in _CENTER_COLS else _BODY_ALIGN_LEFT
            if is_zebra:
                cell.fill = _ZEBRA_FILL
            v_len = len(str(v)) if v is not None else 0
            if v_len > widths[c_idx - 1]:
                widths[c_idx - 1] = v_len
    for c_idx, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(c_idx)].width = max(12, min(36, w + 4))


def yaml_to_excel(
    yaml_path: str | Path,
    out_path: str | Path,
    tech_path: str | Path | None = None,
    *,
    overwrite: bool = False,
) -> Path:
    """Compile an LLM-authored pinmux_spec.yaml into a formatted, readable 7-sheet pinmux_spec.xlsx."""
    out = Path(out_path)
    if out.exists() and not overwrite:
        raise FileExistsError(f"Output file already exists: {out} (use --force to overwrite)")

    tables = load_yaml_sheet_tables(yaml_path)

    cell_names: list[str] = []
    pulls = ["NONE", "PU", "PD", "KEEPER"]
    slews = ["SLOW", "FAST"]
    if tech_path is not None:
        raw_tech = yaml.safe_load(Path(tech_path).read_text(encoding="utf-8"))
        if raw_tech is not None and not isinstance(raw_tech, dict):
            raise ValueError(f"Expected YAML mapping in {tech_path}")
        tech_data = raw_tech or {}
        cell_names = sorted(
            c
            for c in list((tech_data.get("io_cells") or {}).keys()) + list((tech_data.get("phys_cells") or {}).keys())
            if c != "FILLERS"
        )
        pulls = (tech_data.get("electrical_enums") or {}).get("pull", pulls)
        slews = (tech_data.get("electrical_enums") or {}).get("slew", slews)

    wb = openpyxl.Workbook()
    ws_global = wb.active
    ws_global.title = "00_Global"
    _populate_and_style_sheet(ws_global, *tables["00_Global"])

    sheet_order = [
        "01_PinList",
        "02_SignalAttr",
        "03_DftModes",
        "04_DftPinMap",
        "05_IoBanks",
        "06_TimingModes",
    ]
    ws_map: dict[str, Any] = {"00_Global": ws_global}
    for sname in sheet_order:
        ws = wb.create_sheet(sname)
        _populate_and_style_sheet(ws, *tables[sname])
        ws_map[sname] = ws

    # Hidden _Enums sheet for clean Excel dropdowns
    ws_enum = wb.create_sheet("_Enums")
    ws_enum.sheet_state = "hidden"
    e_col = 1

    global_enum_specs: dict[str, list[str]] = {
        "split_by_domain": ["true", "false"],
        "split_by_side": ["true", "false"],
        "pkg_style": ["wire_bond_single", "wire_bond_staggered", "flip_chip"],
        "pg_in_rtl": ["true", "false"],
        "dft_bypass_gen": ["rtl_mux", "port_hook"],
        "default_oe_pol": ["high", "low"],
        "upf_version": ["2.1", "1.0"],
    }
    for row_idx, (_, rec) in enumerate(tables["00_Global"][1], start=2):
        g_key = str(rec.get("Key", ""))
        if g_key in global_enum_specs:
            vals = global_enum_specs[g_key]
            col_let = get_column_letter(e_col)
            ws_enum.cell(row=1, column=e_col, value=f"Global_{g_key}")
            for r_i, v in enumerate(vals, start=2):
                ws_enum.cell(row=r_i, column=e_col, value=v)
            dv = DataValidation(
                type="list", formula1=f"='_Enums'!${col_let}$2:${col_let}${len(vals) + 1}", allow_blank=True
            )
            ws_global.add_data_validation(dv)
            dv.add(f"B{row_idx}")
            e_col += 1

    pin_hdrs = tables["01_PinList"][0]
    ws_pin = ws_map["01_PinList"]
    pin_last_row = max(2000, len(tables["01_PinList"][1]) + 50)
    pin_dvs: list[tuple[str, list[str]]] = [
        ("Pad_Kind", ["DIGITAL", "ANA_MIXED", "ANA_CELL", "ANA_DIRECT", "PG", "BREAKER", "CORNER", "POC"]),
        ("Side", ["N", "S", "E", "W", "NE", "NW", "SE", "SW"]),
        ("Ring_Row", ["OUTER", "INNER"]),
        ("Rst_Pull", pulls),
        ("Rst_SMT", ["0", "1"]),
        ("Rst_SR", slews),
        ("Rst_IE", ["AUTO", "0", "1"]),
        ("Rst_OE", ["AUTO", "0", "1"]),
        ("Sleep_Mode", ["NONE", "HIGHZ", "TIE0", "TIE1", "KEEP"]),
        ("Rst_Ana_En", ["0", "1"]),
        ("Signal_Class", ["PG", "Analog", "Clock", "HighSpeed", "GPIO", "Reset"]),
    ]
    if cell_names:
        pin_dvs.insert(3, ("Cell_Type", cell_names))
    if "Pad_Role" in pin_hdrs:
        pin_dvs.append(("Pad_Role", ["P", "N"]))
    for col_name, vals in pin_dvs:
        if col_name in pin_hdrs:
            e_col = _add_enum_dv(
                ws_pin, ws_enum, e_col, col_name, _col_letter(pin_hdrs, col_name), vals, last_row=pin_last_row
            )

    ws_sig = ws_map["02_SignalAttr"]
    sig_hdrs = tables["02_SignalAttr"][0]
    sig_last_row = max(2000, len(tables["02_SignalAttr"][1]) + 50)
    for col_name, vals in [
        ("Dir", ["I", "O", "IO"]),
        ("OE_Pol", ["high", "low"]),
        ("Is_Clock", ["Y", "N"]),
        ("Is_OD", ["Y", "N"]),
        ("Multi_Src_Mode", ["REG_SEL", "PRI_ORDER"]),
        ("Port_Style", ["expand", "pack"]),
    ]:
        e_col = _add_enum_dv(
            ws_sig, ws_enum, e_col, col_name, _col_letter(sig_hdrs, col_name), vals, last_row=sig_last_row
        )

    ws_dm = ws_map["03_DftModes"]
    dm_hdrs = tables["03_DftModes"][0]
    dm_last_row = max(2000, len(tables["03_DftModes"][1]) + 50)
    for col_name, vals in [
        ("Unused_Pad_Policy", ["OE0_IE0_PULL_NONE", "OE0_IE0_KEEP_PULL", "FUNC_HOLD", "FUNC_KEEP"]),
        ("Force_Ana_Off", ["Y", "N"]),
    ]:
        e_col = _add_enum_dv(
            ws_dm, ws_enum, e_col, col_name, _col_letter(dm_hdrs, col_name), vals, last_row=dm_last_row
        )

    ws_dp = ws_map["04_DftPinMap"]
    dp_hdrs = tables["04_DftPinMap"][0]
    dp_last_row = max(2000, len(tables["04_DftPinMap"][1]) + 50)
    _add_enum_dv(
        ws_dp,
        ws_enum,
        e_col,
        "Dft_Role",
        _col_letter(dp_hdrs, "Dft_Role"),
        ["SCAN_CLK", "SCAN_RST", "SCAN_IN", "SCAN_OUT", "SCAN_BI", "MODE_ENTRY", "ANA_FORCE"],
        last_row=dp_last_row,
    )

    out.parent.mkdir(parents=True, exist_ok=True)
    save_workbook_deterministic(wb, out)
    return out


def _clean_excel_val(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, float) and val.is_integer():
        return int(val)
    if isinstance(val, str):
        s = val.strip()
        return s if s != "" else None
    return val


def _maybe_bool(val: Any) -> Any:
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("true", "1", "y", "yes"):
        return True
    if s in ("false", "0", "n", "no"):
        return False
    return val


def _maybe_int(val: Any) -> Any:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    s = str(val).strip()
    if s.isdigit() or (s.startswith("-") and s[1:].isdigit()):
        return int(s)
    return val


def _read_raw_sheet(
    wb: openpyxl.Workbook, name: str, *, preserve_float_keys: frozenset[str] = frozenset()
) -> tuple[list[str], list[dict[str, Any]]]:
    if name not in wb.sheetnames:
        return [], []
    ws = wb[name]
    for row in ws.iter_rows():
        for cell in row:
            if cell.data_type in ("f", "e"):
                raise ValueError(
                    f"Formula or error cell at {name}!{cell.coordinate}: provide literal values before exporting"
                )
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    headers = [_str_or_empty(h) for h in rows[0]]
    seen_hdrs: set[str] = set()
    for h in headers:
        if h:
            if h in seen_hdrs:
                raise ValueError(f"Duplicate header '{h}' in sheet '{name}'")
            seen_hdrs.add(h)
    out: list[dict[str, Any]] = []
    for raw_row in rows[1:]:
        if all(_clean_excel_val(v) is None for v in raw_row):
            continue
        rec: dict[str, Any] = {}
        row_key_hint = _str_or_empty(raw_row[0]) if raw_row else ""
        for h, v in zip(headers, raw_row, strict=False):
            if not h:
                continue
            if (
                row_key_hint in preserve_float_keys
                and h == "Value"
                and isinstance(v, (int, float))
                and not isinstance(v, bool)
            ):
                rec[h] = f"{float(v):.1f}"
                continue
            cv = _clean_excel_val(v)
            if cv is not None:
                rec[h] = cv
        if rec:
            out.append(rec)
    return headers, out


def excel_to_yaml(
    excel_path: str | Path,
    out_path: str | Path,
    *,
    overwrite: bool = False,
) -> Path:
    """Export a 7-sheet pinmux_spec.xlsx into a clean, LLM-friendly pinmux_spec.yaml."""
    out = Path(out_path)
    if out.exists() and not overwrite:
        raise FileExistsError(f"Output file already exists: {out} (use --force to overwrite)")

    wb = openpyxl.load_workbook(Path(excel_path), data_only=False)
    try:
        for req_sheet in ("01_PinList", "05_IoBanks"):
            if req_sheet not in wb.sheetnames:
                raise ValueError(f"Missing required sheet '{req_sheet}' in {excel_path}")
        _, g_rows = _read_raw_sheet(wb, "00_Global", preserve_float_keys=frozenset({"upf_version"}))
        _, b_rows = _read_raw_sheet(wb, "05_IoBanks")
        _, s_rows = _read_raw_sheet(wb, "02_SignalAttr")
        _, p_rows = _read_raw_sheet(wb, "01_PinList")
        _, dm_rows = _read_raw_sheet(wb, "03_DftModes")
        _, dp_rows = _read_raw_sheet(wb, "04_DftPinMap")
        _, tm_rows = _read_raw_sheet(wb, "06_TimingModes")
    finally:
        wb.close()

    # Global
    g_out: dict[str, Any] = {}
    for rec in g_rows:
        k = _str_or_empty(rec.get("Key"))
        if not k or "Value" not in rec:
            continue
        v = rec["Value"]
        if k in _GLOBAL_BOOL_KEYS:
            v = _maybe_bool(v)
        elif k == "aon_domains":
            v = [d.strip() for d in str(v).split(",") if d.strip()]
        elif k == "max_func_num":
            v = _maybe_int(v)
        elif k == "upf_version":
            v = str(v)
        g_out[k] = v

    # IO Banks
    banks_out: list[dict[str, Any]] = []
    for rec in b_rows:
        item: dict[str, Any] = {}
        for col in (*IO_BANKS_COLS, "Vsel_Ctrl"):
            if col in rec:
                val = _maybe_int(rec[col]) if col == "Max_SSO_Ratio" else rec[col]
                item[_norm_key(col)] = val
        if item:
            banks_out.append(item)

    # Signals
    sigs_out: list[dict[str, Any]] = []
    for rec in s_rows:
        item = {}
        for col in SIGNAL_ATTR_COLS:
            if col not in rec:
                continue
            val = rec[col]
            if col in ("Is_Clock", "Is_OD"):
                val = _maybe_bool(val)
            elif col == "Idle_Val":
                val = _maybe_int(val)
            item[_norm_key(col)] = val
        if item:
            sigs_out.append(item)

    # Pads
    base_pin_order = [
        "Ring_Order",
        "Pad_Name",
        "Pad_Kind",
        "Ball_No",
        "Side",
        "Ring_Row",
        "Bump_Coord",
        "IO_Bank",
        "Power_Domain",
        "CSR_Group",
        "IO_Voltage",
        "Ext_Max_Voltage",
        "Cell_Type",
        "Reg_Offset",
        "Rst_Func",
        "Rst_Pull",
        "Rst_DS",
        "Rst_SMT",
        "Rst_SR",
        "Rst_IE",
        "Rst_OE",
        "Sleep_Mode",
        "Hold_Ctrl",
        "Iso_Ctrl",
        "Analog_Sig",
        "Rst_Ana_En",
        "Strap_Sig",
        "Diff_Pair",
        "Pad_Role",
        "Signal_Class",
    ]
    pads_out: list[dict[str, Any]] = []
    for rec in p_rows:
        item = {}
        for col in base_pin_order:
            if col not in rec:
                continue
            val = rec[col]
            if col in ("Ring_Order", "Rst_SMT", "Rst_Ana_En"):
                val = _maybe_int(val)
            elif col in ("Rst_Func", "Rst_IE", "Rst_OE", "Ball_No"):
                val = str(val)
            item[_norm_key(col)] = val
        pkg_balls: dict[str, str] = {}
        pkg_seen_lower: dict[str, str] = {}
        funcs: dict[int, str] = {}
        func_seen_hdr: dict[int, str] = {}
        for k, v in rec.items():
            kl = k.lower()
            if kl.startswith("ball_no_") and len(k) > 8:
                pkg_key = k[8:]
                pkg_low = pkg_key.lower()
                if pkg_low in pkg_seen_lower:
                    raise ValueError(
                        f"Case-colliding Ball_No columns '{pkg_seen_lower[pkg_low]}' and '{k}' in 01_PinList"
                    )
                pkg_seen_lower[pkg_low] = k
                pkg_balls[pkg_key] = str(v)
            else:
                m_func = _FUNC_HDR_RE.match(k)
                if m_func:
                    fi = int(m_func.group(1))
                    if fi in func_seen_hdr:
                        raise ValueError(f"Case-colliding Func columns '{func_seen_hdr[fi]}' and '{k}' in 01_PinList")
                    func_seen_hdr[fi] = k
                    funcs[fi] = str(v)
        if pkg_balls:
            item["pkg_balls"] = pkg_balls
        if funcs:
            item["funcs"] = {fi: funcs[fi] for fi in sorted(funcs)}
        if item:
            pads_out.append(item)

    # DFT modes
    dm_out: list[dict[str, Any]] = []
    for rec in dm_rows:
        item = {}
        for col in DFT_MODES_COLS:
            if col not in rec:
                continue
            val = rec[col]
            if col == "Priority":
                val = _maybe_int(val)
            elif col == "Force_Ana_Off":
                val = _maybe_bool(val)
            item[_norm_key(col)] = val
        if item:
            dm_out.append(item)

    # DFT pin maps
    dp_out: list[dict[str, Any]] = []
    for rec in dp_rows:
        item = {_norm_key(col): rec[col] for col in DFT_PINMAP_COLS if col in rec}
        if item:
            dp_out.append(item)

    # Timing modes
    tm_out: list[dict[str, Any]] = []
    for rec in tm_rows:
        item = {_norm_key(col): rec[col] for col in TIMING_COLS if col in rec}
        if item:
            tm_out.append(item)

    doc: dict[str, Any] = {
        "schema_version": YAML_SPEC_SCHEMA_VERSION,
        "global": g_out,
        "io_banks": banks_out,
        "signals": sigs_out,
        "pads": pads_out,
        "dft_modes": dm_out,
        "dft_pin_maps": dp_out,
        "timing_modes": tm_out,
    }

    header = "# pinmux_gen LLM-friendly YAML spec (convert with: pinmux_gen yaml2excel)\n"
    write_text_file(out, header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=False, width=120))
    return out
