"""Generate standardized 7-sheet pinmux_spec.xlsx templates with hidden _Enums validations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import openpyxl
import yaml
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .utils import save_workbook_deterministic

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri", size=11)
BODY_FONT = Font(name="Calibri", size=10)
HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)

PINLIST_COLS = [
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
    "Analog_Sig",
    "Rst_Ana_En",
    "Strap_Sig",
    "Diff_Pair",
    "Signal_Class",
    "Func0",
    "Func1",
    "Func2",
    "Func3",
    "Func4",
    "Func5",
    "Func6",
    "Func7",
]

SIGNAL_ATTR_COLS = [
    "Signal_Name",
    "Owner_IP",
    "Dir",
    "Idle_Val",
    "OE_Pol",
    "Is_Clock",
    "Is_OD",
    "Multi_Src_Mode",
    "Port_Style",
]

DFT_MODES_COLS = [
    "Mode_Name",
    "Priority",
    "Enable_Expr",
    "Unused_Pad_Policy",
    "Force_Ana_Off",
]

DFT_PINMAP_COLS = [
    "Mode_Name",
    "Pad_Name",
    "Dft_Role",
    "Dft_Sig",
    "Attr_Override",
]

IO_BANKS_COLS = [
    "IO_Bank",
    "IO_Supply_Net",
    "IO_Ground_Net",
    "Core_Supply_Net",
    "Core_Ground_Net",
    "Nominal_Voltage",
    "Max_SSO_Ratio",
]

TIMING_COLS = [
    "Scenario_Name",
    "Pad_Name",
    "Lock_Func",
    "Lock_InMux_Pad",
]


def _style_header(ws: Any, headers: list[str]) -> None:
    ws.append(headers)
    for col_idx, name in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = HEADER_ALIGN
        ws.column_dimensions[get_column_letter(col_idx)].width = max(12, min(28, len(name) + 6))
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 24


def _col_letter(cols: list[str], col_name: str) -> str:
    return get_column_letter(cols.index(col_name) + 1)


def _add_enum_dv(
    ws: Any,
    ws_enum: Any,
    enum_col_idx: int,
    enum_title: str,
    target_col: str,
    values: list[str],
    last_row: int = 2000,
) -> int:
    """Write enum values into hidden _Enums sheet and bind cross-sheet DataValidation (no 255-char cap)."""
    if not values:
        return enum_col_idx
    col_let = get_column_letter(enum_col_idx)
    ws_enum.cell(row=1, column=enum_col_idx, value=enum_title)
    for r_idx, v in enumerate(values, start=2):
        ws_enum.cell(row=r_idx, column=enum_col_idx, value=v)
    last_enum_row = len(values) + 1
    formula = f"='_Enums'!${col_let}$2:${col_let}${last_enum_row}"
    dv = DataValidation(type="list", formula1=formula, allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{target_col}2:{target_col}{last_row}")
    return enum_col_idx + 1


def generate_excel_template(
    tech_path: str | Path,
    out_path: str | Path,
    *,
    with_examples: bool = False,
    overwrite: bool = False,
) -> Path:
    """Generate a standardized 7-sheet pinmux_spec.xlsx with hidden _Enums dropdown validations."""
    out = Path(out_path)
    if out.exists() and not overwrite:
        raise FileExistsError(f"Output file already exists: {out} (use --force to overwrite)")

    raw_tech = yaml.safe_load(Path(tech_path).read_text(encoding="utf-8"))
    if raw_tech is not None and not isinstance(raw_tech, dict):
        raise ValueError(f"Expected YAML mapping in {tech_path}")
    tech_data = raw_tech or {}
    cell_names = sorted(
        list((tech_data.get("io_cells") or {}).keys()) + list((tech_data.get("phys_cells") or {}).keys())
    )
    cell_names = [c for c in cell_names if c != "FILLERS"]
    pulls = (tech_data.get("electrical_enums") or {}).get("pull", ["NONE", "PU", "PD", "KEEPER"])
    slews = (tech_data.get("electrical_enums") or {}).get("slew", ["SLOW", "FAST"])

    wb = openpyxl.Workbook()

    # 00_Global
    ws_global = wb.active
    ws_global.title = "00_Global"
    _style_header(ws_global, ["Key", "Value", "Description"])
    global_rows = [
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
    for r in global_rows:
        ws_global.append(list(r))

    # 7 core sheets + hidden _Enums sheet
    ws_pin = wb.create_sheet("01_PinList")
    _style_header(ws_pin, PINLIST_COLS)

    ws_sig = wb.create_sheet("02_SignalAttr")
    _style_header(ws_sig, SIGNAL_ATTR_COLS)

    ws_dft = wb.create_sheet("03_DftModes")
    _style_header(ws_dft, DFT_MODES_COLS)

    ws_dft_map = wb.create_sheet("04_DftPinMap")
    _style_header(ws_dft_map, DFT_PINMAP_COLS)

    ws_bank = wb.create_sheet("05_IoBanks")
    _style_header(ws_bank, IO_BANKS_COLS)

    ws_tm = wb.create_sheet("06_TimingModes")
    _style_header(ws_tm, TIMING_COLS)

    ws_enum = wb.create_sheet("_Enums")
    ws_enum.sheet_state = "hidden"
    e_col = 1

    # 00_Global Value cell dropdowns
    global_enum_specs: dict[str, list[str]] = {
        "split_by_domain": ["true", "false"],
        "split_by_side": ["true", "false"],
        "pkg_style": ["wire_bond_single", "wire_bond_staggered", "flip_chip"],
        "pg_in_rtl": ["true", "false"],
        "dft_bypass_gen": ["rtl_mux", "port_hook"],
        "default_oe_pol": ["high", "low"],
        "upf_version": ["2.1", "1.0"],
    }
    for row_idx, (g_key, _, _) in enumerate(global_rows, start=2):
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

    # 01_PinList dropdowns (all dynamically located via column name)
    e_col = _add_enum_dv(
        ws_pin,
        ws_enum,
        e_col,
        "Pad_Kind",
        _col_letter(PINLIST_COLS, "Pad_Kind"),
        ["DIGITAL", "ANA_MIXED", "ANA_CELL", "ANA_DIRECT", "PG", "BREAKER", "CORNER", "POC"],
    )
    e_col = _add_enum_dv(
        ws_pin, ws_enum, e_col, "Side", _col_letter(PINLIST_COLS, "Side"), ["N", "S", "E", "W", "NE", "NW", "SE", "SW"]
    )
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Ring_Row", _col_letter(PINLIST_COLS, "Ring_Row"), ["OUTER", "INNER"])
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Cell_Type", _col_letter(PINLIST_COLS, "Cell_Type"), cell_names)
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Rst_Pull", _col_letter(PINLIST_COLS, "Rst_Pull"), pulls)
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Rst_SMT", _col_letter(PINLIST_COLS, "Rst_SMT"), ["0", "1"])
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Rst_SR", _col_letter(PINLIST_COLS, "Rst_SR"), slews)
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Rst_IE", _col_letter(PINLIST_COLS, "Rst_IE"), ["AUTO", "0", "1"])
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Rst_OE", _col_letter(PINLIST_COLS, "Rst_OE"), ["AUTO", "0", "1"])
    e_col = _add_enum_dv(ws_pin, ws_enum, e_col, "Rst_Ana_En", _col_letter(PINLIST_COLS, "Rst_Ana_En"), ["0", "1"])
    e_col = _add_enum_dv(
        ws_pin,
        ws_enum,
        e_col,
        "Sleep_Mode",
        _col_letter(PINLIST_COLS, "Sleep_Mode"),
        ["NONE", "TIE0", "TIE1", "HIGHZ", "KEEP"],
    )
    e_col = _add_enum_dv(
        ws_pin,
        ws_enum,
        e_col,
        "Signal_Class",
        _col_letter(PINLIST_COLS, "Signal_Class"),
        ["PG", "Analog", "Clock", "HighSpeed", "GPIO", "Reset"],
    )

    # 02_SignalAttr dropdowns
    e_col = _add_enum_dv(ws_sig, ws_enum, e_col, "Dir", _col_letter(SIGNAL_ATTR_COLS, "Dir"), ["I", "O", "IO"])
    e_col = _add_enum_dv(ws_sig, ws_enum, e_col, "OE_Pol", _col_letter(SIGNAL_ATTR_COLS, "OE_Pol"), ["high", "low"])
    e_col = _add_enum_dv(ws_sig, ws_enum, e_col, "Is_Clock", _col_letter(SIGNAL_ATTR_COLS, "Is_Clock"), ["Y", "N"])
    e_col = _add_enum_dv(ws_sig, ws_enum, e_col, "Is_OD", _col_letter(SIGNAL_ATTR_COLS, "Is_OD"), ["Y", "N"])
    e_col = _add_enum_dv(
        ws_sig,
        ws_enum,
        e_col,
        "Multi_Src_Mode",
        _col_letter(SIGNAL_ATTR_COLS, "Multi_Src_Mode"),
        ["REG_SEL", "PRI_ORDER"],
    )
    e_col = _add_enum_dv(
        ws_sig, ws_enum, e_col, "Port_Style", _col_letter(SIGNAL_ATTR_COLS, "Port_Style"), ["expand", "pack"]
    )

    # 03_DftModes dropdowns
    e_col = _add_enum_dv(
        ws_dft,
        ws_enum,
        e_col,
        "Unused_Pad_Policy",
        _col_letter(DFT_MODES_COLS, "Unused_Pad_Policy"),
        ["OE0_IE0_PULL_NONE", "OE0_IE0_KEEP_PULL", "FUNC_HOLD", "FUNC_KEEP"],
    )
    e_col = _add_enum_dv(
        ws_dft, ws_enum, e_col, "Force_Ana_Off", _col_letter(DFT_MODES_COLS, "Force_Ana_Off"), ["Y", "N"]
    )

    # 04_DftPinMap dropdowns
    _add_enum_dv(
        ws_dft_map,
        ws_enum,
        e_col,
        "Dft_Role",
        _col_letter(DFT_PINMAP_COLS, "Dft_Role"),
        ["SCAN_CLK", "SCAN_RST", "SCAN_IN", "SCAN_OUT", "SCAN_BI", "MODE_ENTRY", "ANA_FORCE"],
    )

    if with_examples:
        _populate_examples(ws_pin, ws_sig, ws_dft, ws_dft_map, ws_bank, ws_tm)

    for ws in wb.worksheets:
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.font = BODY_FONT

    save_workbook_deterministic(wb, out)
    return out


def _populate_examples(
    ws_pin: Any,
    ws_sig: Any,
    ws_dft: Any,
    ws_dft_map: Any,
    ws_bank: Any,
    ws_tm: Any,
) -> None:
    # 05_IoBanks
    banks = [
        ("BANK0_1V8", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 12),
        ("BANK1_1V8", "VDDIO_1V8", "VSSIO", "VDD_AON", "VSS", "1.8V", 8),
        ("BANK_ANA", "AVDD18", "AVSS", "VDD_AON", "VSS", "1.8V", None),
    ]
    for b in banks:
        ws_bank.append(list(b))

    # 02_SignalAttr (with wildcard expansion for GPIO0[*])
    signals = [
        ("GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"),
        ("UART0_TX", "uart0", "O", "", "high", "N", "N", "REG_SEL", "expand"),
        ("UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"),
        ("QSPI0_CLK", "qspi0", "O", "", "high", "Y", "N", "REG_SEL", "expand"),
        ("EXT_CLK_OUT", "crg", "O", "", "high", "Y", "N", "REG_SEL", "expand"),
        ("I2C0_SDA", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"),
        ("I2C0_SCL", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"),
        ("I2C1_SDA", "i2c1", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"),
        ("WKUP_UART_RX", "aon_uart", "I", 1, "high", "N", "N", "REG_SEL", "expand"),
        ("WKUP_IRQ_N", "aon_pmu", "I", 1, "high", "N", "N", "REG_SEL", "expand"),
        ("TEST_MODE_IN", "dft", "I", 0, "high", "N", "N", "REG_SEL", "expand"),
    ]
    for s in signals:
        ws_sig.append(list(s))

    # 03_DftModes
    dft_modes = [
        ("IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"),
        ("SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"),
        ("ATB", 60, "dft_atb_mode", "FUNC_HOLD", "N"),
    ]
    for d in dft_modes:
        ws_dft.append(list(d))

    # 04_DftPinMap
    dft_pins = [
        ("SCAN", "PAD_GPIO0_0", "SCAN_CLK", "dft_scan_clk", ""),
        ("SCAN", "PAD_UART0_RX", "SCAN_IN", "dft_scan_in0", ""),
        ("SCAN", "PAD_UART0_TX", "SCAN_OUT", "dft_scan_out0", "DS=8mA;PULL=NONE"),
        ("SCAN", "PAD_MODE_EN", "MODE_ENTRY", "dft_mode_entry", ""),
        ("IDDQ", "PAD_MODE_EN", "MODE_ENTRY", "dft_mode_entry", ""),
        ("ATB", "PAD_ADC_IN0", "ANA_FORCE", "", ""),
    ]
    for dp in dft_pins:
        ws_dft_map.append(list(dp))

    # 06_TimingModes
    timings = [
        ("func_qspi_boot", "PAD_QSPI_CLK", "QSPI0_CLK", ""),
        ("func_qspi_boot", "PAD_UART0_RX", "UART0_RX", "PAD_UART0_RX"),
    ]
    for t in timings:
        ws_tm.append(list(t))

    # 01_PinList (35 columns matching PINLIST_COLS including Func0..Func7; PG pairs in BANK0/BANK1/BANK_ANA; wrap-around breaker)
    def _row(*vals: Any) -> list[Any]:
        lst = list(vals)
        while len(lst) < len(PINLIST_COLS):
            lst.append("")
        return lst

    pins = [
        _row(
            1,
            "PAD_CORNER_NW",
            "CORNER",
            "",
            "NW",
            "OUTER",
            "",
            "BANK0_1V8",
            "",
            "",
            "1.8V",
            "CORNER",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            2,
            "PAD_VDDIO_B0",
            "PG",
            "P1",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "",
            "",
            "1.8V",
            "VDDIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            3,
            "PAD_VSSIO_B0",
            "PG",
            "P2",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "",
            "",
            "1.8V",
            "VSSIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            4,
            "PAD_POC_B0",
            "POC",
            "",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "",
            "",
            "1.8V",
            "POC_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            5,
            "PAD_UART0_TX",
            "DIGITAL",
            "A1",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "UART0_TX",
            "PU",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "HIGHZ",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "GPIO0[0]",
            "UART0_TX",
        ),
        _row(
            6,
            "PAD_UART0_RX",
            "DIGITAL",
            "A2",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "UART0_RX",
            "PU",
            "4mA",
            1,
            "SLOW",
            "AUTO",
            "AUTO",
            "HIGHZ",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "GPIO0[1]",
            "UART0_RX",
        ),
        _row(
            7,
            "PAD_GPIO1_2",
            "DIGITAL",
            "A3",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
            "PD",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "TIE0",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "GPIO0[2]",
            "UART0_RX",
        ),
        _row(
            8,
            "PAD_QSPI_CLK",
            "DIGITAL",
            "A4",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_SEC",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "QSPI0_CLK",
            "NONE",
            "8mA",
            0,
            "FAST",
            "AUTO",
            "AUTO",
            "TIE0",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "Clock",
            "QSPI0_CLK",
            "EXT_CLK_OUT",
        ),
        _row(
            9,
            "PAD_GPIO0_0",
            "DIGITAL",
            "A5",
            "N",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_SEC",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
            "PD",
            "4mA",
            1,
            "SLOW",
            1,
            0,
            "KEEP",
            "main_pad_hold",
            "",
            0,
            "boot_mode[0]",
            "",
            "GPIO",
            "GPIO0[3]",
        ),
        # I2C0_SDA uses Sleep_Mode=KEEP without RTE -> exercises pinmux_ret_aon.sv
        _row(
            10,
            "PAD_I2C0_SDA",
            "DIGITAL",
            "B1",
            "E",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "I2C_1V8_FS",
            "",
            "I2C0_SDA",
            "NONE",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "KEEP",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "I2C0_SDA",
        ),
        _row(
            11,
            "PAD_I2C0_SCL",
            "DIGITAL",
            "B2",
            "E",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "I2C_1V8_FS",
            "",
            "I2C0_SCL",
            "NONE",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "HIGHZ",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "I2C0_SCL",
        ),
        _row(
            12,
            "PAD_I2C1_SDA",
            "DIGITAL",
            "B3",
            "E",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "I2C1_SDA",
            "PU",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "HIGHZ",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "I2C1_SDA",
        ),
        _row(
            13,
            "PAD_NC_SPARE",
            "DIGITAL",
            "NC",
            "E",
            "OUTER",
            "",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
            "PD",
            "2mA",
            0,
            "SLOW",
            0,
            0,
            "HIGHZ",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "GPIO0[4]",
        ),
        _row(
            14,
            "PAD_BRK_01",
            "BREAKER",
            "",
            "S",
            "OUTER",
            "",
            "BANK0_1V8",
            "",
            "",
            "1.8V",
            "BREAKER",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            15,
            "PAD_VDDIO_B1",
            "PG",
            "P3",
            "S",
            "OUTER",
            "",
            "BANK1_1V8",
            "",
            "",
            "1.8V",
            "VDDIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            16,
            "PAD_VSSIO_B1",
            "PG",
            "P4",
            "S",
            "OUTER",
            "",
            "BANK1_1V8",
            "",
            "",
            "1.8V",
            "VSSIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            17,
            "PAD_POC_B1",
            "POC",
            "",
            "S",
            "OUTER",
            "",
            "BANK1_1V8",
            "",
            "",
            "1.8V",
            "POC_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            18,
            "PAD_WKUP_RX",
            "DIGITAL",
            "C1",
            "S",
            "OUTER",
            "",
            "BANK1_1V8",
            "AON",
            "AON",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
            "PU",
            "4mA",
            1,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "GPIO",
            "WKUP_UART_RX",
        ),
        _row(
            19,
            "PAD_WKUP_IRQ",
            "DIGITAL",
            "C2",
            "S",
            "OUTER",
            "",
            "BANK1_1V8",
            "AON",
            "AON",
            "1.8V",
            "DIN_1V8",
            "",
            "0",
            "PU",
            "",
            1,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "GPIO",
            "WKUP_IRQ_N",
        ),
        _row(
            20,
            "PAD_MODE_EN",
            "DIGITAL",
            "C3",
            "S",
            "OUTER",
            "",
            "BANK1_1V8",
            "AON",
            "AON",
            "1.8V",
            "DIN_1V8",
            "",
            "0",
            "PD",
            "",
            1,
            "SLOW",
            1,
            "AUTO",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "Reset",
            "TEST_MODE_IN",
        ),
        _row(
            21,
            "PAD_BRK_1A",
            "BREAKER",
            "",
            "W",
            "OUTER",
            "",
            "BANK1_1V8",
            "",
            "",
            "1.8V",
            "BREAKER",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            22,
            "PAD_VDDIO_BA",
            "PG",
            "P5",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "VDDIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            23,
            "PAD_VSSIO_BA",
            "PG",
            "P6",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "VSSIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            24,
            "PAD_POC_BA",
            "POC",
            "",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "POC_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
        _row(
            25,
            "PAD_ADC_IN0",
            "ANA_MIXED",
            "D1",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "AON",
            "AON",
            "1.8V",
            "GPIO_ANA_SW_1V8",
            "",
            "0",
            "NONE",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "",
            "adc0_ch0",
            0,
            "",
            "",
            "Analog",
            "GPIO0[5]",
        ),
        _row(
            26,
            "PAD_VREF_1V2",
            "ANA_CELL",
            "D2",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "PAD_ANA_ONLY_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "vref_1v2",
            "",
            "",
            "",
            "Analog",
        ),
        _row(
            27,
            "PAD_USB0_DP",
            "ANA_DIRECT",
            "D3",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "HARD_MACRO_BYPASS",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "usb0_dp",
            "",
            "",
            "USB0_D",
            "HighSpeed",
        ),
        _row(
            28,
            "PAD_USB0_DM",
            "ANA_DIRECT",
            "D4",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "HARD_MACRO_BYPASS",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "usb0_dm",
            "",
            "",
            "USB0_D",
            "HighSpeed",
        ),
        _row(
            29,
            "PAD_BRK_A0",
            "BREAKER",
            "",
            "W",
            "OUTER",
            "",
            "BANK_ANA",
            "",
            "",
            "1.8V",
            "BREAKER",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
        ),
    ]
    for p in pins:
        ws_pin.append(p)
