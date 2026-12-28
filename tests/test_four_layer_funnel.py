"""Full 4-layer verification funnel for pinmux_gen v1.2."""

from __future__ import annotations

import csv
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import openpyxl
import pytest
import yaml
from click.testing import CliRunner
from peakrdl_regblock import RegblockExporter
from peakrdl_regblock.cpuif.apb4 import APB4_Cpuif_flattened
from peakrdl_regblock.udps import ALL_UDPS
from systemrdl import RDLCompiler
from systemrdl.node import RegNode

from pinmux_gen.cli import main
from pinmux_gen.emitters.rtl import pad_warl_fields
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import (
    DFT_MODES_COLS,
    DFT_PINMAP_COLS,
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
    TIMING_COLS,
    generate_excel_template,
)
from tests._stubs import STUBS_SV

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"

GOLDEN_CELL_STUBS = STUBS_SV


def _build_golden_excel(out_path: Path) -> Path:
    """Build a 29-pin Golden Excel covering every v1.2 feature."""
    wb = openpyxl.Workbook()

    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    for row in [
        ("chip_name", "golden_soc", "Golden verification SoC"),
        ("max_func_num", 8, ""),
        ("split_by_domain", "true", ""),
        ("split_by_side", "false", ""),
        ("pkg_style", "wire_bond_single", ""),
        ("pg_in_rtl", "true", ""),
        ("dft_bypass_gen", "rtl_mux", ""),
        ("default_oe_pol", "high", ""),
        ("reg_addr_step", "0x4", ""),
    ]:
        ws_g.append(list(row))

    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append(IO_BANKS_COLS)
    ws_b.append(["BANK0_1V8", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16])
    ws_b.append(["BANK1_1V8", "VDDIO_1V8", "VSSIO", "VDD_AON", "VSS", "1.8V", 12])
    ws_b.append(["BANK_ANA", "AVDD18", "AVSS", "VDD_AON", "VSS", "1.8V", None])

    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    for row in [
        ("GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"),
        ("UART0_TX", "uart0", "O", "", "high", "N", "N", "REG_SEL", "expand"),
        ("UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"),
        ("QSPI0_CLK", "qspi0", "O", "", "high", "Y", "N", "REG_SEL", "expand"),
        ("EXT_CLK_OUT", "crg", "O", "", "high", "Y", "N", "REG_SEL", "expand"),
        ("EXT_CLK_IN", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"),
        ("I2C0_SDA", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"),
        ("I2C0_SCL", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"),
        ("I2C1_SDA", "i2c1", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"),
        ("WKUP_UART_RX", "aon_uart", "I", 1, "high", "N", "N", "REG_SEL", "expand"),
        ("WKUP_IRQ_N", "aon_pmu", "I", 1, "high", "N", "N", "REG_SEL", "expand"),
        ("DBG_SIG", "dbg", "O", "", "high", "N", "N", "REG_SEL", "expand"),
    ]:
        ws_s.append(list(row))

    ws_dm = wb.create_sheet("03_DftModes")
    ws_dm.append(DFT_MODES_COLS)
    ws_dm.append(["IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"])
    ws_dm.append(["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"])
    ws_dm.append(["ATB", 60, "dft_atb_mode", "FUNC_HOLD", "N"])

    ws_dp = wb.create_sheet("04_DftPinMap")
    ws_dp.append(DFT_PINMAP_COLS)
    for row in [
        ("SCAN", "PAD_GPIO0_0", "SCAN_CLK", "dft_scan_clk", ""),
        ("SCAN", "PAD_FUNC1_ONLY", "SCAN_RST", "dft_scan_rst_n", ""),
        ("SCAN", "PAD_UART0_RX", "SCAN_IN", "dft_scan_in0", ""),
        ("SCAN", "PAD_UART0_TX", "SCAN_OUT", "dft_scan_out0", "DS=8mA;PULL=NONE"),
        ("SCAN", "PAD_UART0_TX_B", "SCAN_BI", "dft_scan_bi0", ""),
        ("SCAN", "PAD_MODE_EN", "MODE_ENTRY", "dft_mode_entry", ""),
        ("ATB", "PAD_ADC_IN0", "ANA_FORCE", "", ""),
    ]:
        ws_dp.append(list(row))

    ws_tm = wb.create_sheet("06_TimingModes")
    ws_tm.append(TIMING_COLS)
    ws_tm.append(["func_qspi_boot", "PAD_QSPI_CLK", "QSPI0_CLK", ""])
    ws_tm.append(["func_qspi_boot", "PAD_UART0_RX", "UART0_RX", "PAD_GPIO1_3"])

    ws_p = wb.create_sheet("01_PinList")
    ws_p.append(PINLIST_COLS)
    # 29 pins covering every v1.2 feature
    rows = [
        (
            1,
            "PAD_CORNER_NW",
            "CORNER",
            "",
            "NW",
            "OUTER",
            "0,0",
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
            "",
            "",
            "",
            "",
        ),
        (
            2,
            "PAD_VDDIO_B0",
            "PG",
            "P1",
            "N",
            "OUTER",
            "10,0",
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
            "",
            "",
            "",
            "",
        ),
        (
            3,
            "PAD_VSSIO_B0",
            "PG",
            "P2",
            "N",
            "OUTER",
            "20,0",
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
            "",
            "",
            "",
            "",
        ),
        (
            4,
            "PAD_POC_B0",
            "POC",
            "",
            "N",
            "OUTER",
            "30,0",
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
            "",
            "",
            "",
            "",
        ),
        # UART0_TX (1-to-N output fanout: PAD_UART0_TX + PAD_UART0_TX_B, only first has Rst_Func=UART0_TX)
        (
            5,
            "PAD_UART0_TX",
            "DIGITAL",
            "A1",
            "N",
            "OUTER",
            "40,0",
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
            "",
            "",
        ),
        (
            6,
            "PAD_UART0_TX_B",
            "DIGITAL",
            "A2",
            "N",
            "OUTER",
            "50,0",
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
            "TIE1",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "GPIO0[1]",
            "UART0_TX",
            "",
            "",
        ),
        # 3-pad IN_MUX for UART0_RX (2-bit SEL; allows testing out-of-range SEL=3)
        (
            7,
            "PAD_UART0_RX",
            "DIGITAL",
            "A3",
            "N",
            "OUTER",
            "60,0",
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
            "GPIO0[2]",
            "UART0_RX",
            "",
            "",
        ),
        (
            8,
            "PAD_GPIO1_2",
            "DIGITAL",
            "A4",
            "N",
            "OUTER",
            "70,0",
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
            "GPIO0[3]",
            "UART0_RX",
            "",
            "",
        ),
        (
            9,
            "PAD_GPIO1_3",
            "DIGITAL",
            "A5",
            "N",
            "OUTER",
            "80,0",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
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
            "GPIO0[4]",
            "UART0_RX",
            "",
            "",
        ),
        # Multi-clock output mux + non-clock data func (CKMUX)
        (
            10,
            "PAD_QSPI_CLK",
            "DIGITAL",
            "A6",
            "N",
            "OUTER",
            "90,0",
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
            "DBG_SIG",
            "",
        ),
        # Multi-pad clock IN_MUX (EXT_CLK_IN -> CKMUX; PAD_CLK_IN1 at Func1 with Rst_Func=0 to avoid multi-reset)
        (
            11,
            "PAD_CLK_IN0",
            "DIGITAL",
            "A7",
            "N",
            "OUTER",
            "100,0",
            "BANK0_1V8",
            "MAIN",
            "MAIN_SEC",
            "1.8V",
            "DIN_1V8",
            "",
            "0",
            "PD",
            "",
            1,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "Clock",
            "EXT_CLK_IN",
            "",
            "",
            "",
        ),
        (
            12,
            "PAD_CLK_IN1",
            "DIGITAL",
            "A8",
            "N",
            "OUTER",
            "110,0",
            "BANK0_1V8",
            "MAIN",
            "MAIN_SEC",
            "1.8V",
            "DIN_1V8",
            "",
            "0",
            "PD",
            "",
            1,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "Clock",
            "",
            "EXT_CLK_IN",
            "",
            "",
        ),
        # Single func located at Func1 (Func0 empty -> has_mux=true)
        (
            13,
            "PAD_FUNC1_ONLY",
            "DIGITAL",
            "E1",
            "E",
            "OUTER",
            "120,10",
            "BANK0_1V8",
            "MAIN",
            "MAIN_SEC",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "1",
            "PD",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "main_pad_hold",
            "",
            "",
            "",
            "",
            "GPIO",
            "",
            "GPIO0[5]",
            "",
            "",
        ),
        # Strap pin (auto-passthrough, KEEP with RTE)
        (
            14,
            "PAD_GPIO0_0",
            "DIGITAL",
            "E2",
            "E",
            "OUTER",
            "120,20",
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
            "GPIO0[6]",
            "",
            "",
            "",
        ),
        # I2C native OD + KEEP without RTE (triggers pinmux_ret_aon.sv!)
        (
            15,
            "PAD_I2C0_SDA",
            "DIGITAL",
            "E3",
            "E",
            "OUTER",
            "120,30",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "I2C_1V8_FS",
            "",
            "0",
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
            "",
            "",
            "",
        ),
        (
            16,
            "PAD_I2C0_SCL",
            "DIGITAL",
            "E4",
            "E",
            "INNER",
            "120,40",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "I2C_1V8_FS",
            "",
            "0",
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
            "",
            "",
            "",
        ),
        # I2C virtual OD (native_od=false with active-low OEN)
        (
            17,
            "PAD_I2C1_SDA",
            "DIGITAL",
            "E5",
            "E",
            "INNER",
            "120,50",
            "BANK0_1V8",
            "MAIN",
            "MAIN_NS",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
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
            "",
            "",
            "",
        ),
        # Unbonded NC pad (anti-floating)
        (
            18,
            "PAD_NC_SPARE",
            "DIGITAL",
            "NC",
            "E",
            "INNER",
            "120,60",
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
            "GPIO0[7]",
            "",
            "",
            "",
        ),
        # Breaker between BANK0 and BANK1
        (
            19,
            "PAD_BRK_01",
            "BREAKER",
            "",
            "S",
            "OUTER",
            "100,120",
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
            "",
            "",
            "",
            "",
        ),
        (
            20,
            "PAD_VDDIO_B1",
            "PG",
            "P3",
            "S",
            "OUTER",
            "95,120",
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
            "",
            "",
            "",
            "",
        ),
        (
            21,
            "PAD_VSSIO_B1",
            "PG",
            "P4",
            "S",
            "OUTER",
            "92,120",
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
            "",
            "",
            "",
            "",
        ),
        (
            22,
            "PAD_POC_B1",
            "POC",
            "",
            "S",
            "OUTER",
            "90,120",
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
            "",
            "",
            "",
            "",
        ),
        # AON pads
        (
            23,
            "PAD_WKUP_RX",
            "DIGITAL",
            "S1",
            "S",
            "OUTER",
            "80,120",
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
            "",
            "",
            "",
        ),
        (
            24,
            "PAD_WKUP_IRQ",
            "DIGITAL",
            "S2",
            "S",
            "OUTER",
            "70,120",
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
            "",
            "",
            "",
        ),
        # All-empty Func pad used as MODE_ENTRY
        (
            25,
            "PAD_MODE_EN",
            "DIGITAL",
            "S3",
            "S",
            "OUTER",
            "60,120",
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
            "",
            "",
            "",
            "",
        ),
        # Breaker between BANK1 and BANK_ANA
        (
            26,
            "PAD_BRK_1A",
            "BREAKER",
            "",
            "W",
            "OUTER",
            "0,90",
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
            "",
            "",
            "",
            "",
        ),
        (
            27,
            "PAD_VDDIO_BA",
            "PG",
            "P5",
            "W",
            "OUTER",
            "0,86",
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
            "",
            "",
            "",
            "",
        ),
        (
            28,
            "PAD_VSSIO_BA",
            "PG",
            "P6",
            "W",
            "OUTER",
            "0,83",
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
            "",
            "",
            "",
            "",
        ),
        (
            29,
            "PAD_POC_BA",
            "POC",
            "",
            "W",
            "OUTER",
            "0,80",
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
            "",
            "",
            "",
            "",
        ),
        # ANA_MIXED switched (sw_en_port) + ANA_MIXED always-connected tap (sw_en_port=null)
        (
            30,
            "PAD_ADC_IN0",
            "ANA_MIXED",
            "W1",
            "W",
            "OUTER",
            "0,70",
            "BANK_ANA",
            "AON",
            "AON",
            "1.8V",
            "GPIO_ANA_SW_1V8",
            "",
            "0",
            "PU",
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
            "GPIO0[8]",
            "",
            "",
            "",
        ),
        (
            31,
            "PAD_ADC_TAP",
            "ANA_MIXED",
            "W2",
            "W",
            "OUTER",
            "0,60",
            "BANK_ANA",
            "AON",
            "AON",
            "1.8V",
            "GPIO_ANA_TAP_1V8",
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
            "adc0_tap",
            0,
            "",
            "",
            "Analog",
            "GPIO0[9]",
            "",
            "",
            "",
        ),
        # ANA_CELL & ANA_DIRECT (Diff_Pair)
        (
            32,
            "PAD_VREF_1V2",
            "ANA_CELL",
            "W3",
            "W",
            "OUTER",
            "0,50",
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
            "",
            "",
            "",
            "",
        ),
        (
            33,
            "PAD_USB0_DP",
            "ANA_DIRECT",
            "W4",
            "W",
            "OUTER",
            "0,40",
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
            "",
            "",
            "",
            "",
        ),
        (
            34,
            "PAD_USB0_DM",
            "ANA_DIRECT",
            "W5",
            "W",
            "OUTER",
            "0,30",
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
            "",
            "",
            "",
            "",
        ),
        (
            35,
            "PAD_BRK_A0",
            "BREAKER",
            "",
            "W",
            "OUTER",
            "0,10",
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
            "",
            "",
            "",
            "",
        ),
    ]
    for r in rows:
        ws_p.append(list(r))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def _set_global(spec_path: Path, key: str, value: str) -> None:
    wb = openpyxl.load_workbook(spec_path)
    ws = wb["00_Global"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == key:
            row[1].value = value
            break
    wb.save(spec_path)
    wb.close()


def _modify_pin_row(spec_path: Path, pad_name: str, col_name: str, value: object) -> None:
    wb = openpyxl.load_workbook(spec_path)
    ws = wb["01_PinList"]
    headers = [c.value for c in ws[1]]
    col_idx = headers.index(col_name) + 1
    for row in ws.iter_rows(min_row=2):
        if row[1].value == pad_name:
            row[col_idx - 1].value = value
            break
    wb.save(spec_path)
    wb.close()


def _tree_sha256(root: Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = str(p.relative_to(root))
        digests[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return digests


# =========================================================================
# LAYER 1: Golden Excel, Negative Linter, Determinism & Switch Matrix
# =========================================================================


def test_layer1_golden_lint_determinism_and_switch_matrix(tmp_path: Path) -> None:
    spec = _build_golden_excel(tmp_path / "golden.xlsx")
    runner = CliRunner()

    r_lint = runner.invoke(
        main, ["lint", "--spec", str(spec), "--tech", str(ASIC_TECH), "--reg-layout", str(REG_LAYOUT)]
    )
    assert r_lint.exit_code == 0, r_lint.output
    # The only expected warning on the golden spec is W_OD_NON_FAILSAFE on virtual-OD PAD_I2C1_SDA
    lint_check = lint_ir(parse_spec(spec, ASIC_TECH, REG_LAYOUT))
    assert not lint_check.errors
    assert all(w.code == "W_OD_NON_FAILSAFE" for w in lint_check.warnings)

    # Determinism check (SHA256 byte-for-byte)
    out1 = tmp_path / "det1"
    out2 = tmp_path / "det2"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(spec),
                "--tech",
                str(ASIC_TECH),
                "--reg-layout",
                str(REG_LAYOUT),
                "--out",
                str(out1),
                "--targets",
                "all",
            ],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(spec),
                "--tech",
                str(ASIC_TECH),
                "--reg-layout",
                str(REG_LAYOUT),
                "--out",
                str(out2),
                "--targets",
                "all",
            ],
        ).exit_code
        == 0
    )
    assert _tree_sha256(out1) == _tree_sha256(out2)
    assert (out1 / "rtl" / "pinmux_ret_aon.sv").is_file()

    # Full switch matrix
    matrix = [
        (ASIC_TECH, "false", "true", "rtl_mux", "wire_bond_single"),
        (ASIC_TECH, "true", "false", "port_hook", "wire_bond_staggered"),
        (ASIC_TECH, "false", "false", "rtl_mux", "flip_chip"),
        (FPGA_TECH, "false", "false", "rtl_mux", "wire_bond_single"),
        (FPGA_TECH, "true", "false", "port_hook", "flip_chip"),
    ]
    for idx, (tech, split_s, pg_rtl, dft_m, pkg_s) in enumerate(matrix):
        m_spec = _build_golden_excel(tmp_path / f"m_{idx}.xlsx")
        _set_global(m_spec, "split_by_side", split_s)
        _set_global(m_spec, "pg_in_rtl", pg_rtl)
        _set_global(m_spec, "dft_bypass_gen", dft_m)
        _set_global(m_spec, "pkg_style", pkg_s)
        m_out = tmp_path / f"m_out_{idx}"
        res = runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(m_spec),
                "--tech",
                str(tech),
                "--reg-layout",
                str(REG_LAYOUT),
                "--out",
                str(m_out),
                "--targets",
                "all",
            ],
        )
        assert res.exit_code == 0, f"Matrix {idx} failed:\n{res.output}"
        # Verify zero empty registers in SystemRDL on both ASIC and FPGA
        for rdl_file in sorted((m_out / "csr").glob("*.rdl")):
            rdlc = RDLCompiler()
            rdlc.compile_file(str(rdl_file))
            root = rdlc.elaborate()
            for node in root.top.descendants():
                if isinstance(node, RegNode):
                    assert list(node.fields()), f"Empty register {node.inst_name} in {rdl_file}"


def test_layer1_negative_linter_all_high_risk_errors(tmp_path: Path) -> None:
    runner = CliRunner()

    cases: list[tuple[str, object, str, str]] = []

    # 1. Self-lockout: Enable_Expr references non-MODE_ENTRY output pad
    s1 = _build_golden_excel(tmp_path / "neg_lockout.xlsx")
    wb = openpyxl.load_workbook(s1)
    wb["03_DftModes"].append(["LOCK", 10, "PAD_UART0_TX", "FUNC_HOLD", "Y"])
    wb.save(s1)
    wb.close()
    cases.append((str(s1), ASIC_TECH, "E_DFT_SELF_LOCKOUT", "03_DftModes"))

    # 2. Missing POC driver
    s2 = _build_golden_excel(tmp_path / "neg_poc.xlsx")
    wb = openpyxl.load_workbook(s2)
    ws = wb["01_PinList"]
    for r in range(2, ws.max_row + 1):
        if ws.cell(row=r, column=2).value == "PAD_POC_B0":
            ws.delete_rows(r)
            break
    wb.save(s2)
    wb.close()
    cases.append((str(s2), ASIC_TECH, "E_POC_MISSING", "BANK0_1V8"))

    # 3. Auto-passthrough Rst_Func=1
    s3 = _build_golden_excel(tmp_path / "neg_pt_rst.xlsx")
    _modify_pin_row(s3, "PAD_WKUP_RX", "Rst_Func", "1")
    cases.append((str(s3), ASIC_TECH, "E_PASSTHROUGH_RST_FUNC", "PAD_WKUP_RX"))

    # 4a. Strap unsafe (Rst_IE=0)
    s4a = _build_golden_excel(tmp_path / "neg_strap_ie.xlsx")
    _modify_pin_row(s4a, "PAD_GPIO0_0", "Rst_IE", "0")
    cases.append((str(s4a), ASIC_TECH, "E_STRAP_UNSAFE", "PAD_GPIO0_0"))

    # 4b. Strap unsafe (pure output reset func)
    s4b = _build_golden_excel(tmp_path / "neg_strap_out.xlsx")
    _modify_pin_row(s4b, "PAD_GPIO0_0", "Func0", "UART0_TX")
    cases.append((str(s4b), ASIC_TECH, "E_STRAP_UNSAFE", "PAD_GPIO0_0"))

    # 5. NC floating
    s5 = _build_golden_excel(tmp_path / "neg_nc.xlsx")
    _modify_pin_row(s5, "PAD_NC_SPARE", "Rst_IE", "1")
    _modify_pin_row(s5, "PAD_NC_SPARE", "Rst_Pull", "NONE")
    cases.append((str(s5), ASIC_TECH, "E_NC_FLOATING", "PAD_NC_SPARE"))

    # 6. CSR_Group crosses Power_Domain
    s6 = _build_golden_excel(tmp_path / "neg_csr_dom.xlsx")
    _modify_pin_row(s6, "PAD_UART0_TX", "CSR_Group", "AON")
    cases.append((str(s6), ASIC_TECH, "E_CSR_CROSS_DOMAIN", "AON"))

    # 7. ANA_MIXED using normal digital cell
    s7 = _build_golden_excel(tmp_path / "neg_ana_cat.xlsx")
    _modify_pin_row(s7, "PAD_ADC_IN0", "Cell_Type", "GPIO_1V8_BI")
    cases.append((str(s7), ASIC_TECH, "E_ANA_CELL_CAT", "PAD_ADC_IN0"))

    # 8. Duplicate Pad_Name
    s8 = _build_golden_excel(tmp_path / "neg_dup_pad.xlsx")
    _modify_pin_row(s8, "PAD_UART0_RX", "Pad_Name", "PAD_UART0_TX")
    cases.append((str(s8), ASIC_TECH, "E_DUP_PAD", "PAD_UART0_TX"))

    # 9. Duplicate Ball_No
    s9 = _build_golden_excel(tmp_path / "neg_dup_ball.xlsx")
    _modify_pin_row(s9, "PAD_UART0_RX", "Ball_No", "A1")
    cases.append((str(s9), ASIC_TECH, "E_DUP_BALL", "PAD_UART0_RX"))

    # 10. Duplicate Reg_Offset in same CSR_Group
    s10 = _build_golden_excel(tmp_path / "neg_dup_off.xlsx")
    _modify_pin_row(s10, "PAD_UART0_TX", "Reg_Offset", "0x0")
    _modify_pin_row(s10, "PAD_UART0_RX", "Reg_Offset", "0x0")
    cases.append((str(s10), ASIC_TECH, "E_DUP_REG_OFFSET", "PAD_UART0_RX"))

    # 11. Voltage mismatch
    s11 = _build_golden_excel(tmp_path / "neg_volt.xlsx")
    _modify_pin_row(s11, "PAD_UART0_TX", "IO_Voltage", "3.3V")
    cases.append((str(s11), ASIC_TECH, "E_VOLTAGE_MISMATCH", "PAD_UART0_TX"))

    # 12. Missing Hold_Ctrl
    s12 = _build_golden_excel(tmp_path / "neg_hold.xlsx")
    _modify_pin_row(s12, "PAD_UART0_TX", "Hold_Ctrl", "")
    cases.append((str(s12), ASIC_TECH, "E_HOLD_CTRL_MISSING", "PAD_UART0_TX"))

    # 13. Missing CKMUX cell in tech config
    s13 = _build_golden_excel(tmp_path / "neg_ckmux.xlsx")
    bad_tech = tmp_path / "no_ckmux.yaml"
    td = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    td.pop("std_cells", None)
    bad_tech.write_text(yaml.safe_dump(td), encoding="utf-8")
    cases.append((str(s13), bad_tech, "E_CKMUX_MISSING", "PAD_QSPI_CLK"))

    for spec_str, tech_p, code, loc_hint in cases:
        res = runner.invoke(main, ["lint", "--spec", spec_str, "--tech", str(tech_p), "--reg-layout", str(REG_LAYOUT)])
        assert res.exit_code != 0, f"Expected failure for {code}"
        assert code in res.output, f"Missing {code} in:\n{res.output}"
        assert loc_hint in res.output, f"Missing location hint '{loc_hint}' for {code} in:\n{res.output}"


# =========================================================================
# LAYER 2: Real PeakRDL CSR + pinmux_top Verilator + tclsh SDC/UPF/PnR
# =========================================================================


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_layer2_peakrdl_csr_and_pinmux_top_verilator(tmp_path: Path) -> None:
    spec = _build_golden_excel(tmp_path / "golden.xlsx")
    out = tmp_path / "out_l2"
    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--reg-layout",
            str(REG_LAYOUT),
            "--out",
            str(out),
            "--targets",
            "all",
        ],
    )
    assert res.exit_code == 0, res.output

    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    csr_sv_files: list[str] = []
    csr_pkgs: list[str] = []

    # Export real PeakRDL regblock RTL for every CSR_Group
    for rdl_file in sorted((out / "csr").glob("*.rdl")):
        rdlc = RDLCompiler()
        for udp in ALL_UDPS:
            rdlc.register_udp(udp, soft=False)
        rdlc.compile_file(str(rdl_file))
        root = rdlc.elaborate()
        # Verify enums and non-empty regs
        for node in root.top.descendants():
            if isinstance(node, RegNode):
                flds = list(node.fields())
                assert flds, f"Empty register {node.inst_name}"
                for f in flds:
                    enc = f.get_property("encode")
                    if enc is not None:
                        max_val = (1 << f.width) - 1
                        for member in enc:
                            assert member.value <= max_val, f"Enum {member.name}={member.value} overflows {f.inst_name}"
                            assert re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", member.name)
        csr_dir = tmp_path / "peakrdl_rtl" / rdl_file.stem
        csr_dir.mkdir(parents=True, exist_ok=True)
        RegblockExporter().export(root, str(csr_dir), cpuif_cls=APB4_Cpuif_flattened)
        pkg_f = csr_dir / f"{rdl_file.stem}_pkg.sv"
        mod_f = csr_dir / f"{rdl_file.stem}.sv"
        csr_pkgs.append(str(pkg_f))
        csr_sv_files.append(str(mod_f))

    # Build a minimal pinmux_top.sv wiring real PeakRDL hwif_out -> core -> dft -> padring
    hwif_lines: list[str] = []
    for grp in ir.get_csr_groups():
        gl = grp.lower()
        hwif_lines.append(f"  pinmux_csr_{gl}_pkg::pinmux_csr_{gl}__out_t hwif_{gl}_out;")
        hwif_lines.append(f"  pinmux_csr_{gl}_pkg::pinmux_csr_{gl}__in_t  hwif_{gl}_in;")
        hwif_lines.append(f"  assign hwif_{gl}_in.arst_n = arst_n;")
        hwif_lines.append(
            f"  pinmux_csr_{gl} u_csr_{gl} (.clk(clk), "
            f".s_apb_psel(1'b0), .s_apb_penable(1'b0), .s_apb_pwrite(1'b0), .s_apb_pprot(3'd0), "
            f".s_apb_paddr('0), .s_apb_pwdata('0), .s_apb_pstrb('0), "
            f".s_apb_pready(), .s_apb_prdata(), .s_apb_pslverr(), "
            f".hwif_in(hwif_{gl}_in), .hwif_out(hwif_{gl}_out));"
        )

    # Map each pad/inmux cfg port to its exact hwif_out.{reg_lower}.{field_lower}.value contract
    core_insts: list[str] = []
    for dom in ir.domains:
        d_pads = ir.get_domain_pads(dom.name)
        c_conns: list[str] = []
        d_conns: list[str] = []
        for p in d_pads:
            gl = p.csr_group.lower()
            for fname, _ in pad_warl_fields(ir, p):
                c_conns.append(f".cfg_{p.reg_lower}_{fname}(hwif_{gl}_out.{p.reg_lower}.{fname}.value)")
        for s in dom.in_mux_signals:
            im = ir.in_muxes[s]
            gl = im.csr_group.lower()
            rl = im.reg_name.lower()
            c_conns.append(f".cfg_{rl}_sel(hwif_{gl}_out.{rl}.sel.value)")
        # Wire core <-> dft <-> padring per pad
        for p in d_pads:
            pl = p.reg_lower
            cdef = ir.tech.io_cells[p.cell_type]
            for sig in ("o", "c", "oe", "ie", "od_en", "virt_od_en", "ana_en", "pull", "ds", "smt", "sr"):
                c_conns.append(f".{pl}_core_{sig}({pl}_core_{sig})")
                d_conns.append(f".{pl}_core_{sig}({pl}_core_{sig})")
                d_conns.append(f".{pl}_pad_{sig}({pl}_pad_{sig})")
            c_conns.append(f".{pl}_core_sleep_mode({pl}_core_sleep_mode)")
            d_conns.append(f".{pl}_core_sleep_mode({pl}_core_sleep_mode)")
            c_conns.append(f".{pl}_core_in_iso({pl}_core_in_iso)")
            d_conns.append(f".{pl}_core_in_iso({pl}_core_in_iso)")
            if cdef.port_name("hold"):
                d_conns.append(f".{pl}_pad_hold_en({pl}_pad_hold_en)")
        core_insts.append(f"  {dom.core_module} u_{dom.core_module} ({', '.join(c_conns)});")
        core_insts.append(f"  {dom.dft_bypass_module} u_{dom.dft_bypass_module} ({', '.join(d_conns)});")

    # Declare internal wires between core/dft/padring
    wire_decls: list[str] = []
    pad_ports: list[str] = []
    padring_conns: list[str] = []
    for p in ir.pads:
        if p.is_phys_pad or p.pad_kind == "ANA_DIRECT":
            continue
        pad_ports.append(f"  inout wire {p.pad_name},")
        padring_conns.append(f".{p.pad_name}({p.pad_name})")
        if p.analog_sig:
            pad_ports.append(f"  inout wire {p.analog_sig},")
            padring_conns.append(f".{p.analog_sig}({p.analog_sig})")
        if p.is_signal_pad:
            pl = p.reg_lower
            cdef = ir.tech.io_cells[p.cell_type]
            for prefix in ("core", "pad"):
                wire_decls.append(
                    f"  logic {pl}_{prefix}_o, {pl}_{prefix}_c, {pl}_{prefix}_oe, {pl}_{prefix}_ie, "
                    f"{pl}_{prefix}_od_en, {pl}_{prefix}_virt_od_en, {pl}_{prefix}_ana_en, {pl}_{prefix}_smt, {pl}_{prefix}_sr;"
                )
                wire_decls.append(f"  logic [1:0] {pl}_{prefix}_pull; logic [2:0] {pl}_{prefix}_ds;")
            wire_decls.append(f"  logic [2:0] {pl}_core_sleep_mode; logic {pl}_core_in_iso;")
            for sig in ("o", "c", "oe", "ie", "od_en", "virt_od_en", "ana_en", "pull", "ds", "smt", "sr"):
                padring_conns.append(f".{pl}_pad_{sig}({pl}_pad_{sig})")
            if cdef.port_name("hold"):
                wire_decls.append(f"  logic {pl}_pad_hold_en;")
                padring_conns.append(f".{pl}_pad_hold_en({pl}_pad_hold_en)")
    pad_ports_str = "\n".join(pad_ports)

    top_sv = tmp_path / "pinmux_top.sv"
    top_sv.write_text(
        f"""module pinmux_top (
  input logic clk,
  input logic arst_n,
{pad_ports_str}
  output logic dummy_keep
);
  assign dummy_keep = 1'b0;
{chr(10).join(wire_decls)}
{chr(10).join(hwif_lines)}
{chr(10).join(core_insts)}
  padring_asic u_padring ({", ".join(padring_conns)});
endmodule
""",
        encoding="utf-8",
    )

    stubs = tmp_path / "stubs.sv"
    stubs.write_text(GOLDEN_CELL_STUBS, encoding="utf-8")
    rtl_svs = sorted(str(p) for p in (out / "rtl").glob("*.sv"))
    # Strict Verilator config: waivers ONLY on third-party PeakRDL / behavioral stubs / test wrapper pinmux_top.sv.
    # Generated out/rtl/*.sv files have ZERO UNDRIVEN/UNUSEDSIGNAL/WIDTH/MULTIDRIVEN waivers!
    vlt_cfg = tmp_path / "peakrdl_waivers.vlt"
    vlt_cfg.write_text(
        "\n".join(
            [
                "`verilator_config",
                'lint_off -rule MULTIDRIVEN -file "*/peakrdl_rtl/*"',
                'lint_off -rule UNUSEDPARAM -file "*/peakrdl_rtl/*"',
                'lint_off -rule UNUSEDSIGNAL -file "*/peakrdl_rtl/*"',
                'lint_off -rule UNDRIVEN -file "*/peakrdl_rtl/*"',
                'lint_off -rule BLKSEQ -file "*/peakrdl_rtl/*"',
                'lint_off -rule UNUSEDSIGNAL -file "*/stubs.sv"',
                'lint_off -rule UNDRIVEN -file "*/stubs.sv"',
                'lint_off -rule PINMISSING -file "*/pinmux_top.sv"',
                'lint_off -rule PINCONNECTEMPTY -file "*/pinmux_top.sv"',
                'lint_off -rule UNUSEDSIGNAL -file "*/pinmux_top.sv"',
                'lint_off -rule UNDRIVEN -file "*/pinmux_top.sv"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    cmd = [
        "verilator",
        "--lint-only",
        "-Wall",
        "--top-module",
        "pinmux_top",
        "-Wno-DECLFILENAME",
        "-Wno-MULTITOP",
        str(vlt_cfg),
        str(stubs),
        *csr_pkgs,
        *csr_sv_files,
        *rtl_svs,
        str(top_sv),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, f"Verilator pinmux_top failed:\n{proc.stdout}\n{proc.stderr}"


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_layer2_tclsh_dry_run_sdc_upf_pnr(tmp_path: Path) -> None:
    spec = _build_golden_excel(tmp_path / "golden.xlsx")
    out = tmp_path / "out_tcl"
    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--reg-layout",
            str(REG_LAYOUT),
            "--out",
            str(out),
            "--targets",
            "all",
        ],
    )
    assert res.exit_code == 0, res.output

    # Collect real SV ports/instances/nets/designs with FULL hierarchy paths
    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    real_pins: set[str] = set()
    real_cells: set[str] = set()
    real_nets: set[str] = set()
    real_designs: set[str] = {d.core_module for d in ir.domains}

    for sv in (out / "rtl").glob("*.sv"):
        txt = sv.read_text(encoding="utf-8")
        mod_m = re.search(r"^\s*module\s+([A-Za-z0-9_]+)", txt, re.M)
        if not mod_m:
            continue
        mod_name = mod_m.group(1)
        real_designs.add(mod_name)
        inst_prefix = "u_pinmux_top/u_padring" if mod_name.startswith("padring_") else f"u_pinmux_top/u_{mod_name}"
        for m in re.finditer(r"\b(?:input|output|inout)\s+(?:logic|wire)(?:\s+\[\d+:\d+\])?\s+([A-Za-z0-9_]+)", txt):
            real_pins.add(f"{inst_prefix}/{m.group(1)}")
        for m in re.finditer(r"^\s+[A-Z0-9_]+\s+(u_[a-z0-9_]+)\s*\(", txt, re.M):
            real_cells.add(f"{inst_prefix}/{m.group(1)}")
    for p in ir.pads:
        if not p.is_phys_pad:
            real_nets.add(p.pad_name)
        if p.analog_sig:
            real_nets.add(p.analog_sig)

    # Check dialect purity (SNPS vs CDNS never mixed)
    snps_txt = (out / "pnr" / "pinmux_preserve_snps.tcl").read_text(encoding="utf-8")
    cdns_txt = (out / "pnr" / "pinmux_preserve_cdns.tcl").read_text(encoding="utf-8")
    assert "set_db" not in snps_txt and "get_db" not in snps_txt
    assert "set_dont_touch" not in cdns_txt and "set_size_only" not in cdns_txt
    assert "get_cells" not in cdns_txt and "get_nets" not in cdns_txt

    # Verify Innovus chip.io structure & orientations
    chip_io = (out / "pnr" / "chip.io").read_text(encoding="utf-8")
    assert chip_io.count("(") == chip_io.count(")")
    assert "version = 3" in chip_io
    for ori in re.findall(r"orientation=([A-Z0-9]+)", chip_io):
        assert ori in {"R0", "R90", "R180", "R270"}

    # Dry-run all SDC + SNPS preserve in tclsh with strict full-hierarchy matching
    pins_tcl = " ".join(sorted(real_pins))
    cells_tcl = " ".join(sorted(real_cells))
    nets_tcl = " ".join(sorted(real_nets))
    designs_tcl = " ".join(sorted(real_designs))

    driver_tcl = tmp_path / "dry_run.tcl"
    sdc_files = sorted(str(p) for p in (out / "sdc").glob("*.sdc"))
    driver_tcl.write_text(
        f"""
set PINMUX_HIER_PREFIX "u_pinmux_top/"
set PINMUX_PADRING_INST "u_padring"
set real_pins [list {pins_tcl}]
set real_cells [list {cells_tcl}]
set real_nets [list {nets_tcl}]
set real_designs [list {designs_tcl}]
set zero_hits 0
set ck_synth_dt 0
set ck_pnr_so 0
set ck_mid_synth_dt 0
set ck_mid_pnr_so 0

proc get_pins {{args}} {{
  global real_pins zero_hits
  set pat [lindex $args end]
  regsub {{\\[[^\\]]+\\]$}} $pat "" pat_norm
  set matched 0
  foreach p $real_pins {{
    if {{[string match $pat_norm $p]}} {{ incr matched }}
  }}
  if {{$matched == 0}} {{
    puts "ZERO_PIN: $pat"
    incr zero_hits
  }}
  return $pat
}}
proc get_cells {{args}} {{
  global real_cells zero_hits
  set pat [lindex $args end]
  set matched 0
  foreach c $real_cells {{
    if {{[string match $pat $c]}} {{ incr matched }}
  }}
  if {{$matched == 0}} {{
    puts "ZERO_CELL: $pat"
    incr zero_hits
  }}
  return $pat
}}
proc get_nets {{args}} {{
  global real_nets zero_hits
  set pat [lindex $args end]
  if {{[lsearch -exact $real_nets $pat] < 0}} {{
    puts "ZERO_NET: $pat"
    incr zero_hits
  }}
  return $pat
}}
proc get_designs {{args}} {{
  global real_designs zero_hits
  set pat [lindex $args end]
  if {{[lsearch -exact $real_designs $pat] < 0}} {{
    puts "ZERO_DESIGN: $pat"
    incr zero_hits
  }}
  return $pat
}}
proc set_case_analysis {{val obj}} {{}}
proc set_false_path {{args}} {{
  if {{[lsearch -exact $args "-from"] >= 0 || [lsearch -exact $args "-to"] >= 0}} {{
    puts "ILLEGAL_FALSE_PATH_FROM_TO: $args"
    exit 1
  }}
}}
proc set_dont_touch {{obj}} {{
  global ck_synth_dt ck_mid_synth_dt
  if {{[string match "*u_ckmux*" $obj]}} {{ incr ck_synth_dt }}
  if {{[string match "*u_ckmux_pad_qspi_clk_s0_0" $obj]}} {{ incr ck_mid_synth_dt }}
}}
proc set_size_only {{obj val}} {{
  global ck_pnr_so ck_mid_pnr_so
  if {{[string match "*u_ckmux*" $obj] && $val eq "true"}} {{ incr ck_pnr_so }}
  if {{[string match "*u_ckmux_pad_qspi_clk_s0_0" $obj] && $val eq "true"}} {{ incr ck_mid_pnr_so }}
}}
proc set_ungroup {{obj val}} {{
  global PINMUX_STAGE
  if {{$PINMUX_STAGE ne "synth"}} {{
    puts "ILLEGAL_UNGROUP_IN_PNR"
    exit 1
  }}
}}

foreach f [list {" ".join(sdc_files)}] {{
  source $f
}}
set PINMUX_STAGE "synth"
source "{out / "pnr" / "pinmux_preserve_snps.tcl"}"
set PINMUX_STAGE "pnr"
source "{out / "pnr" / "pinmux_preserve_snps.tcl"}"

if {{$zero_hits > 0}} {{ exit 1 }}
if {{$ck_synth_dt == 0 || $ck_pnr_so == 0 || $ck_mid_synth_dt == 0 || $ck_mid_pnr_so == 0}} {{
  puts "CKMUX_CHECK_FAIL synth=$ck_synth_dt pnr=$ck_pnr_so mid_s=$ck_mid_synth_dt mid_p=$ck_mid_pnr_so"
  exit 1
}}
puts "TCL_DRYRUN_PASS"
""",
        encoding="utf-8",
    )
    proc = subprocess.run(["tclsh", str(driver_tcl)], capture_output=True, text=True)
    assert proc.returncode == 0, f"tclsh dry-run failed:\n{proc.stdout}\n{proc.stderr}"
    assert "TCL_DRYRUN_PASS" in proc.stdout

    # Validate CDNS preserve in tclsh with strict Common UI mocks
    cdns_driver = tmp_path / "cdns_run.tcl"
    cdns_driver.write_text(
        f"""
set PINMUX_HIER_PREFIX "u_pinmux_top/"
set PINMUX_PADRING_INST "u_padring"
set ck_dt 0
set ck_so 0
set ck_mid_dt 0
set ck_mid_so 0
proc get_db {{args}} {{
  set s [join $args " "]
  if {{[string first {{${{PINMUX_HIER_PREFIX}}}} $s] >= 0 || [lsearch -exact $args "-if"] >= 0}} {{
    puts "ILLEGAL_CDNS_GET_DB: $s"
    exit 1
  }}
  return $s
}}
proc set_db {{obj attr val}} {{
  global ck_dt ck_so ck_mid_dt ck_mid_so PINMUX_STAGE
  if {{$attr eq ".ungroup_ok" && $PINMUX_STAGE ne "synth"}} {{
    puts "ILLEGAL_CDNS_UNGROUP_IN_PNR"
    exit 1
  }}
  if {{[string match "*u_ckmux*" $obj] && $attr eq ".dont_touch" && $val eq "true"}} {{ incr ck_dt }}
  if {{[string match "*u_ckmux*" $obj] && $attr eq ".dont_touch" && $val eq "size_ok"}} {{ incr ck_so }}
  if {{[string match "*u_ckmux_pad_qspi_clk_s0_0*" $obj] && $attr eq ".dont_touch" && $val eq "true"}} {{ incr ck_mid_dt }}
  if {{[string match "*u_ckmux_pad_qspi_clk_s0_0*" $obj] && $attr eq ".dont_touch" && $val eq "size_ok"}} {{ incr ck_mid_so }}
}}
set PINMUX_STAGE "synth"
source "{out / "pnr" / "pinmux_preserve_cdns.tcl"}"
set PINMUX_STAGE "pnr"
source "{out / "pnr" / "pinmux_preserve_cdns.tcl"}"
if {{$ck_dt == 0 || $ck_so == 0 || $ck_mid_dt == 0 || $ck_mid_so == 0}} {{ exit 1 }}
puts "CDNS_PASS"
""",
        encoding="utf-8",
    )
    proc2 = subprocess.run(["tclsh", str(cdns_driver)], capture_output=True, text=True)
    assert proc2.returncode == 0, f"CDNS dry-run failed:\n{proc2.stdout}\n{proc2.stderr}"

    # Verify UPF 2.1 syntax, hierarchy prefixes, supply pins & full control-plane isolation
    tech = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    upf_txt = (out / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert (
        "set_port_attributes -ports {PAD_UART0_TX} -driver_supply SS_BANK0_1V8 -receiver_supply SS_BANK0_1V8" in upf_txt
    )
    assert "PINMUX_PADRING_INST" in upf_txt
    assert "-location parent" in upf_txt
    padring_cells = {c.split("/")[-1] for c in real_cells if "/u_padring/" in c}
    for line in upf_txt.splitlines():
        m = re.match(
            r'connect_supply_net\s+\S+\s+-ports\s+\[list\s+"\$\{PINMUX_HIER_PREFIX\}\$\{PINMUX_PADRING_INST\}/(u_[a-z0-9_]+)/([A-Za-z0-9_]+)"\]',
            line,
        )
        if m:
            inst_name, pin_name = m.group(1), m.group(2)
            assert inst_name in padring_cells, f"UPF inst {inst_name} not in padring"
            pad_obj = next(p for p in ir.pads if f"u_{p.reg_lower}" == inst_name)
            cdict = tech["io_cells"].get(pad_obj.cell_type) or tech["phys_cells"].get(pad_obj.cell_type) or {}
            sp_raw = cdict.get("supply_pins") or {}
            sp_vals = set(sp_raw.values()) if isinstance(sp_raw, dict) else set(sp_raw)
            assert pin_name in sp_vals, f"UPF pin {pin_name} not in {pad_obj.cell_type} supply_pins {sp_vals}"
    upf_driver = tmp_path / "dry_run_upf.tcl"
    upf_cells_tcl = " ".join(sorted(padring_cells))
    upf_driver.write_text(
        f"""
set PINMUX_HIER_PREFIX "u_pinmux_top/"
set PINMUX_PADRING_INST "u_padring"
set valid_padring [list {upf_cells_tcl}]
set conn_cnt 0
set iso_cnt 0
proc _check_no_dollar {{val}} {{
  foreach tok $val {{
    if {{[string first "$" $tok] >= 0}} {{
      puts "UNEXPANDED_VAR: $tok"
      exit 1
    }}
  }}
}}
proc set_port_attributes {{args}} {{}}
proc set_related_supply_net {{args}} {{}}
proc connect_supply_net {{net args}} {{
  global valid_padring conn_cnt
  _check_no_dollar [concat [list $net] $args]
  set pidx [lsearch -exact $args "-ports"]
  if {{$pidx >= 0}} {{
    foreach tok [lindex $args [expr {{$pidx + 1}}]] {{
      if {{![string match "u_pinmux_top/u_padring/u_*/*" $tok]}} {{
        puts "BAD_UPF_PORT_PATH: $tok"
        exit 1
      }}
      set parts [split $tok "/"]
      set inst [lindex $parts 2]
      if {{[lsearch -exact $valid_padring $inst] < 0}} {{
        puts "MISSING_UPF_INST: $inst"
        exit 1
      }}
      incr conn_cnt
    }}
  }}
}}
proc set_isolation {{name args}} {{
  global iso_cnt
  _check_no_dollar [concat [list $name] $args]
  set eidx [lsearch -exact $args "-elements"]
  if {{$eidx >= 0}} {{
    foreach tok [lindex $args [expr {{$eidx + 1}}]] {{
      _check_no_dollar [list $tok]
    }}
  }}
  incr iso_cnt
}}
proc set_isolation_control {{args}} {{}}
source "{out / "upf" / "pinmux_upf_fragment.upf"}"
if {{$conn_cnt == 0 || $iso_cnt == 0}} {{
  puts "UPF_ZERO_HITS conn=$conn_cnt iso=$iso_cnt"
  exit 1
}}
puts "UPF_L2_TCLSH_PASS"
""",
        encoding="utf-8",
    )
    proc_upf = subprocess.run(["tclsh", str(upf_driver)], capture_output=True, text=True)
    assert proc_upf.returncode == 0 and "UPF_L2_TCLSH_PASS" in proc_upf.stdout, proc_upf.stdout + proc_upf.stderr
    assert "u_dft_pad_bypass_main/pad_uart0_tx_pad_oe" in upf_txt
    assert "u_dft_pad_bypass_main/pad_uart0_tx_pad_ie" in upf_txt
    assert "u_dft_pad_bypass_main/pad_i2c0_scl_pad_oe" in upf_txt
    assert "set_isolation iso_pad_gpio0_0_c1" in upf_txt
    assert "pad_gpio0_0_pad_hold_en" in upf_txt
    assert "-isolation_supply_set SS_AON" in upf_txt
    assert "set_isolation iso_pad_i2c0_sda_c1" in upf_txt
    assert "pad_i2c0_sda_soft_hold_en" in upf_txt


# =========================================================================
# LAYER 3: All 7 High-Risk Hardware Logic Traps Simulation
# =========================================================================


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_layer3_seven_hardware_traps_simulation(tmp_path: Path) -> None:
    spec = _build_golden_excel(tmp_path / "golden.xlsx")
    out = tmp_path / "out_l3"
    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--reg-layout",
            str(REG_LAYOUT),
            "--out",
            str(out),
            "--targets",
            "rtl",
        ],
    )
    assert res.exit_code == 0, res.output

    # Trap 6 (structural netlist checks): CKMUX instantiated on output & input clocks; zero-comb SCAN_CLK
    core_main_txt = (out / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "CKMUX2D2BWP30P140 u_ckmux_pad_qspi_clk" in core_main_txt
    assert "CKMUX2D2BWP30P140 u_ckmux_in_ext_clk_in" in core_main_txt
    dft_main_txt = (out / "rtl" / "dft_pad_bypass_main.sv").read_text(encoding="utf-8")
    assert "assign dft_scan_clk = pad_gpio0_0_pad_c;" in dft_main_txt

    # Trap 7 (structural netlist check): Bank POC nets strictly isolated per bank
    padring_txt = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    assert ".POC(bank0_1v8_poc_h)" in padring_txt
    assert ".POC(bank1_1v8_poc_h)" in padring_txt
    assert ".POC(bank_ana_poc_h)" in padring_txt
    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    for p in ir.pads:
        if p.is_signal_pad and p.io_bank in ir.bank_poc_nets:
            m = re.search(rf"u_{p.reg_lower}\s*\((.*?)\);", padring_txt, re.S)
            assert m, f"Missing u_{p.reg_lower}"
            expected_net = ir.bank_poc_nets[p.io_bank].net_name
            assert f".POC({expected_net})" in m.group(1), f"Wrong POC net on {p.pad_name}"

    # Behavioral simulation covering ALL 7 traps
    stubs = tmp_path / "stubs.sv"
    stubs.write_text(GOLDEN_CELL_STUBS, encoding="utf-8")

    tb = tmp_path / "tb_traps.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_traps;
  // Shared control signals
  logic [3:0] cfg_uart0_tx_fs = 4'd1;
  logic [3:0] cfg_uart0_rx_fs = 4'd0; // Start on GPIO (Func0)
  logic [3:0] cfg_gpio1_2_fs  = 4'd1; // UART0_RX
  logic [3:0] cfg_gpio1_3_fs  = 4'd1; // UART0_RX
  logic [1:0] cfg_in_mux_uart0_rx_sel = 2'd0;

  logic i2c1_o = 1'b0, i2c1_oe = 1'b1;
  logic i2c0_o = 1'b0, i2c0_oe = 1'b1;
  logic pin_uart0_rx_i;
  logic pin_ext_clk_in_i;

  logic adc_ie_ovr_en = 1'b0, adc_ie_ovr_val = 1'b0;
  logic adc_oe_ovr_en = 1'b0, adc_oe_ovr_val = 1'b0;
  logic adc_ana_en = 1'b0;
  logic [1:0] adc_pull = 2'd1; // PU

  logic dft_iddq_mode = 1'b0, dft_scan_mode = 1'b0, dft_atb_mode = 1'b0;
  logic main_pad_hold = 1'b0;
  logic dft_mode_entry;

  // Test wires for PAD_I2C1_SDA (virtual OD), PAD_I2C0_SDA (native OD), PAD_UART0_RX (qual gating), PAD_ADC_IN0 (6-lvl + analog), PAD_MODE_EN (MODE_ENTRY)
  logic tx_co, tx_cc, tx_coe, tx_cie, tx_cod, tx_cvod, tx_cana, tx_csmt, tx_csr, tx_ciso; logic [1:0] tx_cpull; logic [2:0] tx_cds, tx_csm;
  logic tx_po, tx_pc, tx_poe, tx_pie, tx_pod, tx_pvod, tx_pana, tx_psmt, tx_psr, tx_phold; logic [1:0] tx_ppull; logic [2:0] tx_pds;
  logic txb_co, txb_cc, txb_coe, txb_cie, txb_cod, txb_cvod, txb_cana, txb_csmt, txb_csr, txb_ciso; logic [1:0] txb_cpull; logic [2:0] txb_cds, txb_csm;
  logic txb_po, txb_pc, txb_poe, txb_pie, txb_pod, txb_pvod, txb_pana, txb_psmt, txb_psr, txb_phold; logic [1:0] txb_ppull; logic [2:0] txb_pds;
  logic rx_co, rx_cc, rx_coe, rx_cie, rx_cod, rx_cvod, rx_cana, rx_csmt, rx_csr, rx_ciso; logic [1:0] rx_cpull; logic [2:0] rx_cds, rx_csm;
  logic rx_po, rx_pc, rx_poe, rx_pie, rx_pod, rx_pvod, rx_pana, rx_psmt, rx_psr, rx_phold; logic [1:0] rx_ppull; logic [2:0] rx_pds;
  logic g12_co, g12_cc, g12_coe, g12_cie, g12_cod, g12_cvod, g12_cana, g12_csmt, g12_csr, g12_ciso; logic [1:0] g12_cpull; logic [2:0] g12_cds, g12_csm;
  logic g12_po, g12_pc, g12_poe, g12_pie, g12_pod, g12_pvod, g12_pana, g12_psmt, g12_psr, g12_phold; logic [1:0] g12_ppull; logic [2:0] g12_pds;
  logic g13_co, g13_cc, g13_coe, g13_cie, g13_cod, g13_cvod, g13_cana, g13_csmt, g13_csr, g13_ciso; logic [1:0] g13_cpull; logic [2:0] g13_cds, g13_csm;
  logic g13_po, g13_pc, g13_poe, g13_pie, g13_pod, g13_pvod, g13_pana, g13_psmt, g13_psr, g13_phold; logic [1:0] g13_ppull; logic [2:0] g13_pds;
  logic q_co, q_cc, q_coe, q_cie, q_cod, q_cvod, q_cana, q_csmt, q_csr, q_ciso; logic [1:0] q_cpull; logic [2:0] q_cds, q_csm;
  logic q_po, q_pc, q_poe, q_pie, q_pod, q_pvod, q_pana, q_psmt, q_psr, q_phold; logic [1:0] q_ppull; logic [2:0] q_pds;
  logic ci0_co, ci0_cc, ci0_coe, ci0_cie, ci0_cod, ci0_cvod, ci0_cana, ci0_csmt, ci0_csr, ci0_ciso; logic [1:0] ci0_cpull; logic [2:0] ci0_cds, ci0_csm;
  logic ci0_po, ci0_pc, ci0_poe, ci0_pie, ci0_pod, ci0_pvod, ci0_pana, ci0_psmt, ci0_psr; logic [1:0] ci0_ppull; logic [2:0] ci0_pds;
  logic ci1_co, ci1_cc, ci1_coe, ci1_cie, ci1_cod, ci1_cvod, ci1_cana, ci1_csmt, ci1_csr, ci1_ciso; logic [1:0] ci1_cpull; logic [2:0] ci1_cds, ci1_csm;
  logic ci1_po, ci1_pc, ci1_poe, ci1_pie, ci1_pod, ci1_pvod, ci1_pana, ci1_psmt, ci1_psr; logic [1:0] ci1_ppull; logic [2:0] ci1_pds;
  logic f1_co, f1_cc, f1_coe, f1_cie, f1_cod, f1_cvod, f1_cana, f1_csmt, f1_csr, f1_ciso; logic [1:0] f1_cpull; logic [2:0] f1_cds, f1_csm;
  logic f1_po, f1_pc, f1_poe, f1_pie, f1_pod, f1_pvod, f1_pana, f1_psmt, f1_psr, f1_phold; logic [1:0] f1_ppull; logic [2:0] f1_pds;
  logic g00_co, g00_cc, g00_coe, g00_cie, g00_cod, g00_cvod, g00_cana, g00_csmt, g00_csr, g00_ciso; logic [1:0] g00_cpull; logic [2:0] g00_cds, g00_csm;
  logic g00_po, g00_pc, g00_poe, g00_pie, g00_pod, g00_pvod, g00_pana, g00_psmt, g00_psr, g00_phold; logic [1:0] g00_ppull; logic [2:0] g00_pds;
  logic i0d_co, i0d_cc, i0d_coe, i0d_cie, i0d_cod, i0d_cvod, i0d_cana, i0d_csmt, i0d_csr, i0d_ciso; logic [1:0] i0d_cpull; logic [2:0] i0d_cds, i0d_csm;
  logic i0d_po, i0d_pc, i0d_poe, i0d_pie, i0d_pod, i0d_pvod, i0d_pana, i0d_psmt, i0d_psr; logic [1:0] i0d_ppull; logic [2:0] i0d_pds;
  logic i0c_co, i0c_cc, i0c_coe, i0c_cie, i0c_cod, i0c_cvod, i0c_cana, i0c_csmt, i0c_csr, i0c_ciso; logic [1:0] i0c_cpull; logic [2:0] i0c_cds, i0c_csm;
  logic i0c_po, i0c_pc, i0c_poe, i0c_pie, i0c_pod, i0c_pvod, i0c_pana, i0c_psmt, i0c_psr; logic [1:0] i0c_ppull; logic [2:0] i0c_pds;
  logic i1d_co, i1d_cc, i1d_coe, i1d_cie, i1d_cod, i1d_cvod, i1d_cana, i1d_csmt, i1d_csr, i1d_ciso; logic [1:0] i1d_cpull; logic [2:0] i1d_cds, i1d_csm;
  logic i1d_po, i1d_pc, i1d_poe, i1d_pie, i1d_pod, i1d_pvod, i1d_pana, i1d_psmt, i1d_psr, i1d_phold; logic [1:0] i1d_ppull; logic [2:0] i1d_pds;
  logic nc_co, nc_cc, nc_coe, nc_cie, nc_cod, nc_cvod, nc_cana, nc_csmt, nc_csr, nc_ciso; logic [1:0] nc_cpull; logic [2:0] nc_cds, nc_csm;
  logic nc_po, nc_pc, nc_poe, nc_pie, nc_pod, nc_pvod, nc_pana, nc_psmt, nc_psr, nc_phold; logic [1:0] nc_ppull; logic [2:0] nc_pds;

  logic wrx_co, wrx_cc, wrx_coe, wrx_cie, wrx_cod, wrx_cvod, wrx_cana, wrx_csmt, wrx_csr, wrx_ciso; logic [1:0] wrx_cpull; logic [2:0] wrx_cds, wrx_csm;
  logic wrx_po, wrx_pc, wrx_poe, wrx_pie, wrx_pod, wrx_pvod, wrx_pana, wrx_psmt, wrx_psr, wrx_phold; logic [1:0] wrx_ppull; logic [2:0] wrx_pds;
  logic wirq_co, wirq_cc, wirq_coe, wirq_cie, wirq_cod, wirq_cvod, wirq_cana, wirq_csmt, wirq_csr, wirq_ciso; logic [1:0] wirq_cpull; logic [2:0] wirq_cds, wirq_csm;
  logic wirq_po, wirq_pc, wirq_poe, wirq_pie, wirq_pod, wirq_pvod, wirq_pana, wirq_psmt, wirq_psr; logic [1:0] wirq_ppull; logic [2:0] wirq_pds;
  logic men_co, men_cc, men_coe, men_cie, men_cod, men_cvod, men_cana, men_csmt, men_csr, men_ciso; logic [1:0] men_cpull; logic [2:0] men_cds, men_csm;
  logic men_po, men_pc, men_poe, men_pie, men_pod, men_pvod, men_pana, men_psmt, men_psr; logic [1:0] men_ppull; logic [2:0] men_pds;
  logic adc_co, adc_cc, adc_coe, adc_cie, adc_cod, adc_cvod, adc_cana, adc_csmt, adc_csr, adc_ciso; logic [1:0] adc_cpull; logic [2:0] adc_cds, adc_csm;
  logic adc_po, adc_pc, adc_poe, adc_pie, adc_pod, adc_pvod, adc_pana, adc_psmt, adc_psr; logic [1:0] adc_ppull; logic [2:0] adc_pds;
  logic tap_co, tap_cc, tap_coe, tap_cie, tap_cod, tap_cvod, tap_cana, tap_csmt, tap_csr, tap_ciso; logic [1:0] tap_cpull; logic [2:0] tap_cds, tap_csm;
  logic tap_po, tap_pc, tap_poe, tap_pie, tap_pod, tap_pvod, tap_pana, tap_psmt, tap_psr; logic [1:0] tap_ppull; logic [2:0] tap_pds;

  // External pad drivers (use force/release or reg-driven wires for bidirectional analog test)
  logic rx_drv = 1'b0, g12_drv = 1'b1, g13_drv = 1'b0;
  wire PAD_UART0_RX = rx_drv;
  wire PAD_GPIO1_2  = g12_drv;
  wire PAD_GPIO1_3  = g13_drv;
  wire PAD_I2C1_SDA;
  wire PAD_I2C0_SDA;
  wire PAD_UART0_TX, PAD_UART0_TX_B, PAD_QSPI_CLK, PAD_CLK_IN0, PAD_CLK_IN1, PAD_FUNC1_ONLY, PAD_GPIO0_0, PAD_I2C0_SCL, PAD_NC_SPARE;
  wire PAD_WKUP_RX, PAD_WKUP_IRQ, PAD_MODE_EN, PAD_ADC_IN0, PAD_ADC_TAP;
  wire adc0_ch0, adc0_tap, vref_1v2, usb0_dp, usb0_dm;
  wire PAD_VREF_1V2;
  logic vref_drv_en = 1'b0, vref_drv_val = 1'b0;
  assign PAD_VREF_1V2 = vref_drv_en ? vref_drv_val : 1'bz;
  wire PAD_USB0_DP, PAD_USB0_DM;
  tran u_chip_top_usb_dp (PAD_USB0_DP, usb0_dp);
  tran u_chip_top_usb_dm (PAD_USB0_DM, usb0_dm);
  logic usb_drv_en = 1'b0, usb_drv_val = 1'b0;
  assign usb0_dp = usb_drv_en ? usb_drv_val : 1'bz;

  pinmux_core_main u_core_m (
    .cfg_pad_uart0_tx_func_sel(cfg_uart0_tx_fs), .cfg_pad_uart0_tx_pull(2'd1), .cfg_pad_uart0_tx_ds(2'd1), .cfg_pad_uart0_tx_smt(1'b0), .cfg_pad_uart0_tx_sr(1'b0),
    .cfg_pad_uart0_tx_ie_ovr_en(1'b0), .cfg_pad_uart0_tx_ie_ovr_val(1'b0), .cfg_pad_uart0_tx_oe_ovr_en(1'b0), .cfg_pad_uart0_tx_oe_ovr_val(1'b0), .cfg_pad_uart0_tx_sleep_mode(3'd3),
    .cfg_pad_uart0_tx_b_func_sel(4'd0), .cfg_pad_uart0_tx_b_pull(2'd2), .cfg_pad_uart0_tx_b_ds(2'd1), .cfg_pad_uart0_tx_b_smt(1'b0), .cfg_pad_uart0_tx_b_sr(1'b0),
    .cfg_pad_uart0_tx_b_ie_ovr_en(1'b0), .cfg_pad_uart0_tx_b_ie_ovr_val(1'b0), .cfg_pad_uart0_tx_b_oe_ovr_en(1'b0), .cfg_pad_uart0_tx_b_oe_ovr_val(1'b0), .cfg_pad_uart0_tx_b_sleep_mode(3'd2),
    .cfg_pad_uart0_rx_func_sel(cfg_uart0_rx_fs), .cfg_pad_uart0_rx_pull(2'd1), .cfg_pad_uart0_rx_ds(2'd1), .cfg_pad_uart0_rx_smt(1'b1), .cfg_pad_uart0_rx_sr(1'b0),
    .cfg_pad_uart0_rx_ie_ovr_en(1'b0), .cfg_pad_uart0_rx_ie_ovr_val(1'b0), .cfg_pad_uart0_rx_oe_ovr_en(1'b0), .cfg_pad_uart0_rx_oe_ovr_val(1'b0), .cfg_pad_uart0_rx_sleep_mode(3'd3),
    .cfg_pad_gpio1_2_func_sel(cfg_gpio1_2_fs), .cfg_pad_gpio1_2_pull(2'd2), .cfg_pad_gpio1_2_ds(2'd1), .cfg_pad_gpio1_2_smt(1'b0), .cfg_pad_gpio1_2_sr(1'b0),
    .cfg_pad_gpio1_2_ie_ovr_en(1'b0), .cfg_pad_gpio1_2_ie_ovr_val(1'b0), .cfg_pad_gpio1_2_oe_ovr_en(1'b0), .cfg_pad_gpio1_2_oe_ovr_val(1'b0), .cfg_pad_gpio1_2_sleep_mode(3'd1),
    .cfg_pad_gpio1_3_func_sel(cfg_gpio1_3_fs), .cfg_pad_gpio1_3_pull(2'd1), .cfg_pad_gpio1_3_ds(2'd1), .cfg_pad_gpio1_3_smt(1'b0), .cfg_pad_gpio1_3_sr(1'b0),
    .cfg_pad_gpio1_3_ie_ovr_en(1'b0), .cfg_pad_gpio1_3_ie_ovr_val(1'b0), .cfg_pad_gpio1_3_oe_ovr_en(1'b0), .cfg_pad_gpio1_3_oe_ovr_val(1'b0), .cfg_pad_gpio1_3_sleep_mode(3'd3),
    .cfg_pad_qspi_clk_func_sel(4'd0), .cfg_pad_qspi_clk_pull(2'd0), .cfg_pad_qspi_clk_ds(2'd2), .cfg_pad_qspi_clk_smt(1'b0), .cfg_pad_qspi_clk_sr(1'b1),
    .cfg_pad_qspi_clk_ie_ovr_en(1'b0), .cfg_pad_qspi_clk_ie_ovr_val(1'b0), .cfg_pad_qspi_clk_oe_ovr_en(1'b0), .cfg_pad_qspi_clk_oe_ovr_val(1'b0), .cfg_pad_qspi_clk_sleep_mode(3'd1),
    .cfg_pad_clk_in0_pull(2'd2), .cfg_pad_clk_in0_smt(1'b1), .cfg_pad_clk_in0_ie_ovr_en(1'b0), .cfg_pad_clk_in0_ie_ovr_val(1'b0), .cfg_pad_clk_in0_sleep_mode(3'd0),
    .cfg_pad_clk_in1_func_sel(4'd0), .cfg_pad_clk_in1_pull(2'd2), .cfg_pad_clk_in1_smt(1'b1), .cfg_pad_clk_in1_ie_ovr_en(1'b0), .cfg_pad_clk_in1_ie_ovr_val(1'b0), .cfg_pad_clk_in1_sleep_mode(3'd0),
    .cfg_pad_func1_only_func_sel(4'd1), .cfg_pad_func1_only_pull(2'd2), .cfg_pad_func1_only_ds(2'd1), .cfg_pad_func1_only_smt(1'b0), .cfg_pad_func1_only_sr(1'b0),
    .cfg_pad_func1_only_ie_ovr_en(1'b0), .cfg_pad_func1_only_ie_ovr_val(1'b0), .cfg_pad_func1_only_oe_ovr_en(1'b0), .cfg_pad_func1_only_oe_ovr_val(1'b0), .cfg_pad_func1_only_sleep_mode(3'd0),
    .cfg_pad_gpio0_0_pull(2'd2), .cfg_pad_gpio0_0_ds(2'd1), .cfg_pad_gpio0_0_smt(1'b1), .cfg_pad_gpio0_0_sr(1'b0),
    .cfg_pad_gpio0_0_ie_ovr_en(1'b1), .cfg_pad_gpio0_0_ie_ovr_val(1'b1), .cfg_pad_gpio0_0_oe_ovr_en(1'b1), .cfg_pad_gpio0_0_oe_ovr_val(1'b0), .cfg_pad_gpio0_0_sleep_mode(3'd4),
    .cfg_pad_i2c0_sda_pull(2'd0), .cfg_pad_i2c0_sda_ds(1'b0), .cfg_pad_i2c0_sda_ie_ovr_en(1'b0), .cfg_pad_i2c0_sda_ie_ovr_val(1'b0), .cfg_pad_i2c0_sda_oe_ovr_en(1'b0), .cfg_pad_i2c0_sda_oe_ovr_val(1'b0), .cfg_pad_i2c0_sda_sleep_mode(3'd4),
    .cfg_pad_i2c0_scl_pull(2'd0), .cfg_pad_i2c0_scl_ds(1'b0), .cfg_pad_i2c0_scl_ie_ovr_en(1'b0), .cfg_pad_i2c0_scl_ie_ovr_val(1'b0), .cfg_pad_i2c0_scl_oe_ovr_en(1'b0), .cfg_pad_i2c0_scl_oe_ovr_val(1'b0), .cfg_pad_i2c0_scl_sleep_mode(3'd3),
    .cfg_pad_i2c1_sda_pull(2'd1), .cfg_pad_i2c1_sda_ds(2'd1), .cfg_pad_i2c1_sda_smt(1'b0), .cfg_pad_i2c1_sda_sr(1'b0),
    .cfg_pad_i2c1_sda_ie_ovr_en(1'b0), .cfg_pad_i2c1_sda_ie_ovr_val(1'b0), .cfg_pad_i2c1_sda_oe_ovr_en(1'b0), .cfg_pad_i2c1_sda_oe_ovr_val(1'b0), .cfg_pad_i2c1_sda_sleep_mode(3'd3),
    .cfg_pad_nc_spare_pull(2'd2), .cfg_pad_nc_spare_ds(2'd0), .cfg_pad_nc_spare_smt(1'b0), .cfg_pad_nc_spare_sr(1'b0),
    .cfg_pad_nc_spare_ie_ovr_en(1'b1), .cfg_pad_nc_spare_ie_ovr_val(1'b0), .cfg_pad_nc_spare_oe_ovr_en(1'b1), .cfg_pad_nc_spare_oe_ovr_val(1'b0), .cfg_pad_nc_spare_sleep_mode(3'd3),
    .cfg_in_mux_ext_clk_in_sel(1'b0), .cfg_in_mux_uart0_rx_sel(cfg_in_mux_uart0_rx_sel),
    .pin_ext_clk_in_i(pin_ext_clk_in_i), .pin_ext_clk_out_o(1'b0), .pin_dbg_sig_o(1'b0), .pin_qspi0_clk_o(1'b1),
    .pin_uart0_rx_i(pin_uart0_rx_i), .pin_uart0_tx_o(1'b1),
    .pin_gpio0_0_o(1'b0), .pin_gpio0_0_i(), .pin_gpio0_0_oe(1'b0),
    .pin_gpio0_1_o(1'b0), .pin_gpio0_1_i(), .pin_gpio0_1_oe(1'b0),
    .pin_gpio0_2_o(1'b0), .pin_gpio0_2_i(), .pin_gpio0_2_oe(1'b0),
    .pin_gpio0_3_o(1'b0), .pin_gpio0_3_i(), .pin_gpio0_3_oe(1'b0),
    .pin_gpio0_4_o(1'b0), .pin_gpio0_4_i(), .pin_gpio0_4_oe(1'b0),
    .pin_gpio0_5_o(1'b0), .pin_gpio0_5_i(), .pin_gpio0_5_oe(1'b0),
    .pin_gpio0_6_o(1'b0), .pin_gpio0_6_i(), .pin_gpio0_6_oe(1'b0),
    .pin_gpio0_7_o(1'b0), .pin_gpio0_7_i(), .pin_gpio0_7_oe(1'b0),
    .pin_i2c0_scl_o(1'b0), .pin_i2c0_scl_i(), .pin_i2c0_scl_oe(1'b0),
    .pin_i2c0_sda_o(i2c0_o), .pin_i2c0_sda_i(), .pin_i2c0_sda_oe(i2c0_oe),
    .pin_i2c1_sda_o(i2c1_o), .pin_i2c1_sda_i(), .pin_i2c1_sda_oe(i2c1_oe),
    .strap_boot_mode_0(),
    .pad_uart0_tx_core_o(tx_co), .pad_uart0_tx_core_c(tx_cc), .pad_uart0_tx_core_oe(tx_coe), .pad_uart0_tx_core_ie(tx_cie), .pad_uart0_tx_core_od_en(tx_cod), .pad_uart0_tx_core_virt_od_en(tx_cvod), .pad_uart0_tx_core_ana_en(tx_cana), .pad_uart0_tx_core_pull(tx_cpull), .pad_uart0_tx_core_ds(tx_cds), .pad_uart0_tx_core_smt(tx_csmt), .pad_uart0_tx_core_sr(tx_csr), .pad_uart0_tx_core_sleep_mode(tx_csm), .pad_uart0_tx_core_in_iso(tx_ciso),
    .pad_uart0_tx_b_core_o(txb_co), .pad_uart0_tx_b_core_c(txb_cc), .pad_uart0_tx_b_core_oe(txb_coe), .pad_uart0_tx_b_core_ie(txb_cie), .pad_uart0_tx_b_core_od_en(txb_cod), .pad_uart0_tx_b_core_virt_od_en(txb_cvod), .pad_uart0_tx_b_core_ana_en(txb_cana), .pad_uart0_tx_b_core_pull(txb_cpull), .pad_uart0_tx_b_core_ds(txb_cds), .pad_uart0_tx_b_core_smt(txb_csmt), .pad_uart0_tx_b_core_sr(txb_csr), .pad_uart0_tx_b_core_sleep_mode(txb_csm), .pad_uart0_tx_b_core_in_iso(txb_ciso),
    .pad_uart0_rx_core_o(rx_co), .pad_uart0_rx_core_c(rx_cc), .pad_uart0_rx_core_oe(rx_coe), .pad_uart0_rx_core_ie(rx_cie), .pad_uart0_rx_core_od_en(rx_cod), .pad_uart0_rx_core_virt_od_en(rx_cvod), .pad_uart0_rx_core_ana_en(rx_cana), .pad_uart0_rx_core_pull(rx_cpull), .pad_uart0_rx_core_ds(rx_cds), .pad_uart0_rx_core_smt(rx_csmt), .pad_uart0_rx_core_sr(rx_csr), .pad_uart0_rx_core_sleep_mode(rx_csm), .pad_uart0_rx_core_in_iso(rx_ciso),
    .pad_gpio1_2_core_o(g12_co), .pad_gpio1_2_core_c(g12_cc), .pad_gpio1_2_core_oe(g12_coe), .pad_gpio1_2_core_ie(g12_cie), .pad_gpio1_2_core_od_en(g12_cod), .pad_gpio1_2_core_virt_od_en(g12_cvod), .pad_gpio1_2_core_ana_en(g12_cana), .pad_gpio1_2_core_pull(g12_cpull), .pad_gpio1_2_core_ds(g12_cds), .pad_gpio1_2_core_smt(g12_csmt), .pad_gpio1_2_core_sr(g12_csr), .pad_gpio1_2_core_sleep_mode(g12_csm), .pad_gpio1_2_core_in_iso(g12_ciso),
    .pad_gpio1_3_core_o(g13_co), .pad_gpio1_3_core_c(g13_cc), .pad_gpio1_3_core_oe(g13_coe), .pad_gpio1_3_core_ie(g13_cie), .pad_gpio1_3_core_od_en(g13_cod), .pad_gpio1_3_core_virt_od_en(g13_cvod), .pad_gpio1_3_core_ana_en(g13_cana), .pad_gpio1_3_core_pull(g13_cpull), .pad_gpio1_3_core_ds(g13_cds), .pad_gpio1_3_core_smt(g13_csmt), .pad_gpio1_3_core_sr(g13_csr), .pad_gpio1_3_core_sleep_mode(g13_csm), .pad_gpio1_3_core_in_iso(g13_ciso),
    .pad_qspi_clk_core_o(q_co), .pad_qspi_clk_core_c(q_cc), .pad_qspi_clk_core_oe(q_coe), .pad_qspi_clk_core_ie(q_cie), .pad_qspi_clk_core_od_en(q_cod), .pad_qspi_clk_core_virt_od_en(q_cvod), .pad_qspi_clk_core_ana_en(q_cana), .pad_qspi_clk_core_pull(q_cpull), .pad_qspi_clk_core_ds(q_cds), .pad_qspi_clk_core_smt(q_csmt), .pad_qspi_clk_core_sr(q_csr), .pad_qspi_clk_core_sleep_mode(q_csm), .pad_qspi_clk_core_in_iso(q_ciso),
    .pad_clk_in0_core_o(ci0_co), .pad_clk_in0_core_c(ci0_cc), .pad_clk_in0_core_oe(ci0_coe), .pad_clk_in0_core_ie(ci0_cie), .pad_clk_in0_core_od_en(ci0_cod), .pad_clk_in0_core_virt_od_en(ci0_cvod), .pad_clk_in0_core_ana_en(ci0_cana), .pad_clk_in0_core_pull(ci0_cpull), .pad_clk_in0_core_ds(ci0_cds), .pad_clk_in0_core_smt(ci0_csmt), .pad_clk_in0_core_sr(ci0_csr), .pad_clk_in0_core_sleep_mode(ci0_csm), .pad_clk_in0_core_in_iso(ci0_ciso),
    .pad_clk_in1_core_o(ci1_co), .pad_clk_in1_core_c(ci1_cc), .pad_clk_in1_core_oe(ci1_coe), .pad_clk_in1_core_ie(ci1_cie), .pad_clk_in1_core_od_en(ci1_cod), .pad_clk_in1_core_virt_od_en(ci1_cvod), .pad_clk_in1_core_ana_en(ci1_cana), .pad_clk_in1_core_pull(ci1_cpull), .pad_clk_in1_core_ds(ci1_cds), .pad_clk_in1_core_smt(ci1_csmt), .pad_clk_in1_core_sr(ci1_csr), .pad_clk_in1_core_sleep_mode(ci1_csm), .pad_clk_in1_core_in_iso(ci1_ciso),
    .pad_func1_only_core_o(f1_co), .pad_func1_only_core_c(f1_cc), .pad_func1_only_core_oe(f1_coe), .pad_func1_only_core_ie(f1_cie), .pad_func1_only_core_od_en(f1_cod), .pad_func1_only_core_virt_od_en(f1_cvod), .pad_func1_only_core_ana_en(f1_cana), .pad_func1_only_core_pull(f1_cpull), .pad_func1_only_core_ds(f1_cds), .pad_func1_only_core_smt(f1_csmt), .pad_func1_only_core_sr(f1_csr), .pad_func1_only_core_sleep_mode(f1_csm), .pad_func1_only_core_in_iso(f1_ciso),
    .pad_gpio0_0_core_o(g00_co), .pad_gpio0_0_core_c(g00_cc), .pad_gpio0_0_core_oe(g00_coe), .pad_gpio0_0_core_ie(g00_cie), .pad_gpio0_0_core_od_en(g00_cod), .pad_gpio0_0_core_virt_od_en(g00_cvod), .pad_gpio0_0_core_ana_en(g00_cana), .pad_gpio0_0_core_pull(g00_cpull), .pad_gpio0_0_core_ds(g00_cds), .pad_gpio0_0_core_smt(g00_csmt), .pad_gpio0_0_core_sr(g00_csr), .pad_gpio0_0_core_sleep_mode(g00_csm), .pad_gpio0_0_core_in_iso(g00_ciso),
    .pad_i2c0_sda_core_o(i0d_co), .pad_i2c0_sda_core_c(i0d_cc), .pad_i2c0_sda_core_oe(i0d_coe), .pad_i2c0_sda_core_ie(i0d_cie), .pad_i2c0_sda_core_od_en(i0d_cod), .pad_i2c0_sda_core_virt_od_en(i0d_cvod), .pad_i2c0_sda_core_ana_en(i0d_cana), .pad_i2c0_sda_core_pull(i0d_cpull), .pad_i2c0_sda_core_ds(i0d_cds), .pad_i2c0_sda_core_smt(i0d_csmt), .pad_i2c0_sda_core_sr(i0d_csr), .pad_i2c0_sda_core_sleep_mode(i0d_csm), .pad_i2c0_sda_core_in_iso(i0d_ciso),
    .pad_i2c0_scl_core_o(i0c_co), .pad_i2c0_scl_core_c(i0c_cc), .pad_i2c0_scl_core_oe(i0c_coe), .pad_i2c0_scl_core_ie(i0c_cie), .pad_i2c0_scl_core_od_en(i0c_cod), .pad_i2c0_scl_core_virt_od_en(i0c_cvod), .pad_i2c0_scl_core_ana_en(i0c_cana), .pad_i2c0_scl_core_pull(i0c_cpull), .pad_i2c0_scl_core_ds(i0c_cds), .pad_i2c0_scl_core_smt(i0c_csmt), .pad_i2c0_scl_core_sr(i0c_csr), .pad_i2c0_scl_core_sleep_mode(i0c_csm), .pad_i2c0_scl_core_in_iso(i0c_ciso),
    .pad_i2c1_sda_core_o(i1d_co), .pad_i2c1_sda_core_c(i1d_cc), .pad_i2c1_sda_core_oe(i1d_coe), .pad_i2c1_sda_core_ie(i1d_cie), .pad_i2c1_sda_core_od_en(i1d_cod), .pad_i2c1_sda_core_virt_od_en(i1d_cvod), .pad_i2c1_sda_core_ana_en(i1d_cana), .pad_i2c1_sda_core_pull(i1d_cpull), .pad_i2c1_sda_core_ds(i1d_cds), .pad_i2c1_sda_core_smt(i1d_csmt), .pad_i2c1_sda_core_sr(i1d_csr), .pad_i2c1_sda_core_sleep_mode(i1d_csm), .pad_i2c1_sda_core_in_iso(i1d_ciso),
    .pad_nc_spare_core_o(nc_co), .pad_nc_spare_core_c(nc_cc), .pad_nc_spare_core_oe(nc_coe), .pad_nc_spare_core_ie(nc_cie), .pad_nc_spare_core_od_en(nc_cod), .pad_nc_spare_core_virt_od_en(nc_cvod), .pad_nc_spare_core_ana_en(nc_cana), .pad_nc_spare_core_pull(nc_cpull), .pad_nc_spare_core_ds(nc_cds), .pad_nc_spare_core_smt(nc_csmt), .pad_nc_spare_core_sr(nc_csr), .pad_nc_spare_core_sleep_mode(nc_csm), .pad_nc_spare_core_in_iso(nc_ciso)
  );

  dft_pad_bypass_main u_dft_m (
    .dft_iddq_mode(dft_iddq_mode), .dft_scan_mode(dft_scan_mode), .dft_atb_mode(dft_atb_mode),
    .dft_scan_clk(), .dft_scan_rst_n(), .dft_scan_in0(), .dft_scan_out0(1'b0), .dft_scan_bi0_i(), .dft_scan_bi0_o(1'b0), .dft_scan_bi0_oe(1'b0),
    .main_pad_hold(main_pad_hold),
    .pad_uart0_tx_core_o(tx_co), .pad_uart0_tx_core_c(tx_cc), .pad_uart0_tx_core_oe(tx_coe), .pad_uart0_tx_core_ie(tx_cie), .pad_uart0_tx_core_od_en(tx_cod), .pad_uart0_tx_core_virt_od_en(tx_cvod), .pad_uart0_tx_core_ana_en(tx_cana), .pad_uart0_tx_core_pull(tx_cpull), .pad_uart0_tx_core_ds(tx_cds), .pad_uart0_tx_core_smt(tx_csmt), .pad_uart0_tx_core_sr(tx_csr), .pad_uart0_tx_core_sleep_mode(tx_csm), .pad_uart0_tx_core_in_iso(tx_ciso),
    .pad_uart0_tx_pad_o(tx_po), .pad_uart0_tx_pad_c(tx_pc), .pad_uart0_tx_pad_oe(tx_poe), .pad_uart0_tx_pad_ie(tx_pie), .pad_uart0_tx_pad_od_en(tx_pod), .pad_uart0_tx_pad_virt_od_en(tx_pvod), .pad_uart0_tx_pad_ana_en(tx_pana), .pad_uart0_tx_pad_pull(tx_ppull), .pad_uart0_tx_pad_ds(tx_pds), .pad_uart0_tx_pad_smt(tx_psmt), .pad_uart0_tx_pad_sr(tx_psr), .pad_uart0_tx_pad_hold_en(tx_phold),
    .pad_uart0_tx_b_core_o(txb_co), .pad_uart0_tx_b_core_c(txb_cc), .pad_uart0_tx_b_core_oe(txb_coe), .pad_uart0_tx_b_core_ie(txb_cie), .pad_uart0_tx_b_core_od_en(txb_cod), .pad_uart0_tx_b_core_virt_od_en(txb_cvod), .pad_uart0_tx_b_core_ana_en(txb_cana), .pad_uart0_tx_b_core_pull(txb_cpull), .pad_uart0_tx_b_core_ds(txb_cds), .pad_uart0_tx_b_core_smt(txb_csmt), .pad_uart0_tx_b_core_sr(txb_csr), .pad_uart0_tx_b_core_sleep_mode(txb_csm), .pad_uart0_tx_b_core_in_iso(txb_ciso),
    .pad_uart0_tx_b_pad_o(txb_po), .pad_uart0_tx_b_pad_c(txb_pc), .pad_uart0_tx_b_pad_oe(txb_poe), .pad_uart0_tx_b_pad_ie(txb_pie), .pad_uart0_tx_b_pad_od_en(txb_pod), .pad_uart0_tx_b_pad_virt_od_en(txb_pvod), .pad_uart0_tx_b_pad_ana_en(txb_pana), .pad_uart0_tx_b_pad_pull(txb_ppull), .pad_uart0_tx_b_pad_ds(txb_pds), .pad_uart0_tx_b_pad_smt(txb_psmt), .pad_uart0_tx_b_pad_sr(txb_psr), .pad_uart0_tx_b_pad_hold_en(txb_phold),
    .pad_uart0_rx_core_o(rx_co), .pad_uart0_rx_core_c(rx_cc), .pad_uart0_rx_core_oe(rx_coe), .pad_uart0_rx_core_ie(rx_cie), .pad_uart0_rx_core_od_en(rx_cod), .pad_uart0_rx_core_virt_od_en(rx_cvod), .pad_uart0_rx_core_ana_en(rx_cana), .pad_uart0_rx_core_pull(rx_cpull), .pad_uart0_rx_core_ds(rx_cds), .pad_uart0_rx_core_smt(rx_csmt), .pad_uart0_rx_core_sr(rx_csr), .pad_uart0_rx_core_sleep_mode(rx_csm), .pad_uart0_rx_core_in_iso(rx_ciso),
    .pad_uart0_rx_pad_o(rx_po), .pad_uart0_rx_pad_c(rx_pc), .pad_uart0_rx_pad_oe(rx_poe), .pad_uart0_rx_pad_ie(rx_pie), .pad_uart0_rx_pad_od_en(rx_pod), .pad_uart0_rx_pad_virt_od_en(rx_pvod), .pad_uart0_rx_pad_ana_en(rx_pana), .pad_uart0_rx_pad_pull(rx_ppull), .pad_uart0_rx_pad_ds(rx_pds), .pad_uart0_rx_pad_smt(rx_psmt), .pad_uart0_rx_pad_sr(rx_psr), .pad_uart0_rx_pad_hold_en(rx_phold),
    .pad_gpio1_2_core_o(g12_co), .pad_gpio1_2_core_c(g12_cc), .pad_gpio1_2_core_oe(g12_coe), .pad_gpio1_2_core_ie(g12_cie), .pad_gpio1_2_core_od_en(g12_cod), .pad_gpio1_2_core_virt_od_en(g12_cvod), .pad_gpio1_2_core_ana_en(g12_cana), .pad_gpio1_2_core_pull(g12_cpull), .pad_gpio1_2_core_ds(g12_cds), .pad_gpio1_2_core_smt(g12_csmt), .pad_gpio1_2_core_sr(g12_csr), .pad_gpio1_2_core_sleep_mode(g12_csm), .pad_gpio1_2_core_in_iso(g12_ciso),
    .pad_gpio1_2_pad_o(g12_po), .pad_gpio1_2_pad_c(g12_pc), .pad_gpio1_2_pad_oe(g12_poe), .pad_gpio1_2_pad_ie(g12_pie), .pad_gpio1_2_pad_od_en(g12_pod), .pad_gpio1_2_pad_virt_od_en(g12_pvod), .pad_gpio1_2_pad_ana_en(g12_pana), .pad_gpio1_2_pad_pull(g12_ppull), .pad_gpio1_2_pad_ds(g12_pds), .pad_gpio1_2_pad_smt(g12_psmt), .pad_gpio1_2_pad_sr(g12_psr), .pad_gpio1_2_pad_hold_en(g12_phold),
    .pad_gpio1_3_core_o(g13_co), .pad_gpio1_3_core_c(g13_cc), .pad_gpio1_3_core_oe(g13_coe), .pad_gpio1_3_core_ie(g13_cie), .pad_gpio1_3_core_od_en(g13_cod), .pad_gpio1_3_core_virt_od_en(g13_cvod), .pad_gpio1_3_core_ana_en(g13_cana), .pad_gpio1_3_core_pull(g13_cpull), .pad_gpio1_3_core_ds(g13_cds), .pad_gpio1_3_core_smt(g13_csmt), .pad_gpio1_3_core_sr(g13_csr), .pad_gpio1_3_core_sleep_mode(g13_csm), .pad_gpio1_3_core_in_iso(g13_ciso),
    .pad_gpio1_3_pad_o(g13_po), .pad_gpio1_3_pad_c(g13_pc), .pad_gpio1_3_pad_oe(g13_poe), .pad_gpio1_3_pad_ie(g13_pie), .pad_gpio1_3_pad_od_en(g13_pod), .pad_gpio1_3_pad_virt_od_en(g13_pvod), .pad_gpio1_3_pad_ana_en(g13_pana), .pad_gpio1_3_pad_pull(g13_ppull), .pad_gpio1_3_pad_ds(g13_pds), .pad_gpio1_3_pad_smt(g13_psmt), .pad_gpio1_3_pad_sr(g13_psr), .pad_gpio1_3_pad_hold_en(g13_phold),
    .pad_qspi_clk_core_o(q_co), .pad_qspi_clk_core_c(q_cc), .pad_qspi_clk_core_oe(q_coe), .pad_qspi_clk_core_ie(q_cie), .pad_qspi_clk_core_od_en(q_cod), .pad_qspi_clk_core_virt_od_en(q_cvod), .pad_qspi_clk_core_ana_en(q_cana), .pad_qspi_clk_core_pull(q_cpull), .pad_qspi_clk_core_ds(q_cds), .pad_qspi_clk_core_smt(q_csmt), .pad_qspi_clk_core_sr(q_csr), .pad_qspi_clk_core_sleep_mode(q_csm), .pad_qspi_clk_core_in_iso(q_ciso),
    .pad_qspi_clk_pad_o(q_po), .pad_qspi_clk_pad_c(q_pc), .pad_qspi_clk_pad_oe(q_poe), .pad_qspi_clk_pad_ie(q_pie), .pad_qspi_clk_pad_od_en(q_pod), .pad_qspi_clk_pad_virt_od_en(q_pvod), .pad_qspi_clk_pad_ana_en(q_pana), .pad_qspi_clk_pad_pull(q_ppull), .pad_qspi_clk_pad_ds(q_pds), .pad_qspi_clk_pad_smt(q_psmt), .pad_qspi_clk_pad_sr(q_psr), .pad_qspi_clk_pad_hold_en(q_phold),
    .pad_clk_in0_core_o(ci0_co), .pad_clk_in0_core_c(ci0_cc), .pad_clk_in0_core_oe(ci0_coe), .pad_clk_in0_core_ie(ci0_cie), .pad_clk_in0_core_od_en(ci0_cod), .pad_clk_in0_core_virt_od_en(ci0_cvod), .pad_clk_in0_core_ana_en(ci0_cana), .pad_clk_in0_core_pull(ci0_cpull), .pad_clk_in0_core_ds(ci0_cds), .pad_clk_in0_core_smt(ci0_csmt), .pad_clk_in0_core_sr(ci0_csr), .pad_clk_in0_core_sleep_mode(ci0_csm), .pad_clk_in0_core_in_iso(ci0_ciso),
    .pad_clk_in0_pad_o(ci0_po), .pad_clk_in0_pad_c(ci0_pc), .pad_clk_in0_pad_oe(ci0_poe), .pad_clk_in0_pad_ie(ci0_pie), .pad_clk_in0_pad_od_en(ci0_pod), .pad_clk_in0_pad_virt_od_en(ci0_pvod), .pad_clk_in0_pad_ana_en(ci0_pana), .pad_clk_in0_pad_pull(ci0_ppull), .pad_clk_in0_pad_ds(ci0_pds), .pad_clk_in0_pad_smt(ci0_psmt), .pad_clk_in0_pad_sr(ci0_psr),
    .pad_clk_in1_core_o(ci1_co), .pad_clk_in1_core_c(ci1_cc), .pad_clk_in1_core_oe(ci1_coe), .pad_clk_in1_core_ie(ci1_cie), .pad_clk_in1_core_od_en(ci1_cod), .pad_clk_in1_core_virt_od_en(ci1_cvod), .pad_clk_in1_core_ana_en(ci1_cana), .pad_clk_in1_core_pull(ci1_cpull), .pad_clk_in1_core_ds(ci1_cds), .pad_clk_in1_core_smt(ci1_csmt), .pad_clk_in1_core_sr(ci1_csr), .pad_clk_in1_core_sleep_mode(ci1_csm), .pad_clk_in1_core_in_iso(ci1_ciso),
    .pad_clk_in1_pad_o(ci1_po), .pad_clk_in1_pad_c(ci1_pc), .pad_clk_in1_pad_oe(ci1_poe), .pad_clk_in1_pad_ie(ci1_pie), .pad_clk_in1_pad_od_en(ci1_pod), .pad_clk_in1_pad_virt_od_en(ci1_pvod), .pad_clk_in1_pad_ana_en(ci1_pana), .pad_clk_in1_pad_pull(ci1_ppull), .pad_clk_in1_pad_ds(ci1_pds), .pad_clk_in1_pad_smt(ci1_psmt), .pad_clk_in1_pad_sr(ci1_psr),
    .pad_func1_only_core_o(f1_co), .pad_func1_only_core_c(f1_cc), .pad_func1_only_core_oe(f1_coe), .pad_func1_only_core_ie(f1_cie), .pad_func1_only_core_od_en(f1_cod), .pad_func1_only_core_virt_od_en(f1_cvod), .pad_func1_only_core_ana_en(f1_cana), .pad_func1_only_core_pull(f1_cpull), .pad_func1_only_core_ds(f1_cds), .pad_func1_only_core_smt(f1_csmt), .pad_func1_only_core_sr(f1_csr), .pad_func1_only_core_sleep_mode(f1_csm), .pad_func1_only_core_in_iso(f1_ciso),
    .pad_func1_only_pad_o(f1_po), .pad_func1_only_pad_c(f1_pc), .pad_func1_only_pad_oe(f1_poe), .pad_func1_only_pad_ie(f1_pie), .pad_func1_only_pad_od_en(f1_pod), .pad_func1_only_pad_virt_od_en(f1_pvod), .pad_func1_only_pad_ana_en(f1_pana), .pad_func1_only_pad_pull(f1_ppull), .pad_func1_only_pad_ds(f1_pds), .pad_func1_only_pad_smt(f1_psmt), .pad_func1_only_pad_sr(f1_psr), .pad_func1_only_pad_hold_en(f1_phold),
    .pad_gpio0_0_core_o(g00_co), .pad_gpio0_0_core_c(g00_cc), .pad_gpio0_0_core_oe(g00_coe), .pad_gpio0_0_core_ie(g00_cie), .pad_gpio0_0_core_od_en(g00_cod), .pad_gpio0_0_core_virt_od_en(g00_cvod), .pad_gpio0_0_core_ana_en(g00_cana), .pad_gpio0_0_core_pull(g00_cpull), .pad_gpio0_0_core_ds(g00_cds), .pad_gpio0_0_core_smt(g00_csmt), .pad_gpio0_0_core_sr(g00_csr), .pad_gpio0_0_core_sleep_mode(g00_csm), .pad_gpio0_0_core_in_iso(g00_ciso),
    .pad_gpio0_0_pad_o(g00_po), .pad_gpio0_0_pad_c(g00_pc), .pad_gpio0_0_pad_oe(g00_poe), .pad_gpio0_0_pad_ie(g00_pie), .pad_gpio0_0_pad_od_en(g00_pod), .pad_gpio0_0_pad_virt_od_en(g00_pvod), .pad_gpio0_0_pad_ana_en(g00_pana), .pad_gpio0_0_pad_pull(g00_ppull), .pad_gpio0_0_pad_ds(g00_pds), .pad_gpio0_0_pad_smt(g00_psmt), .pad_gpio0_0_pad_sr(g00_psr), .pad_gpio0_0_pad_hold_en(g00_phold),
    .pad_i2c0_sda_core_o(i0d_co), .pad_i2c0_sda_core_c(i0d_cc), .pad_i2c0_sda_core_oe(i0d_coe), .pad_i2c0_sda_core_ie(i0d_cie), .pad_i2c0_sda_core_od_en(i0d_cod), .pad_i2c0_sda_core_virt_od_en(i0d_cvod), .pad_i2c0_sda_core_ana_en(i0d_cana), .pad_i2c0_sda_core_pull(i0d_cpull), .pad_i2c0_sda_core_ds(i0d_cds), .pad_i2c0_sda_core_smt(i0d_csmt), .pad_i2c0_sda_core_sr(i0d_csr), .pad_i2c0_sda_core_sleep_mode(i0d_csm), .pad_i2c0_sda_core_in_iso(i0d_ciso),
    .pad_i2c0_sda_pad_o(i0d_po), .pad_i2c0_sda_pad_c(i0d_pc), .pad_i2c0_sda_pad_oe(i0d_poe), .pad_i2c0_sda_pad_ie(i0d_pie), .pad_i2c0_sda_pad_od_en(i0d_pod), .pad_i2c0_sda_pad_virt_od_en(i0d_pvod), .pad_i2c0_sda_pad_ana_en(i0d_pana), .pad_i2c0_sda_pad_pull(i0d_ppull), .pad_i2c0_sda_pad_ds(i0d_pds), .pad_i2c0_sda_pad_smt(i0d_psmt), .pad_i2c0_sda_pad_sr(i0d_psr), .pad_i2c0_sda_soft_hold_en(),
    .pad_i2c0_scl_core_o(i0c_co), .pad_i2c0_scl_core_c(i0c_cc), .pad_i2c0_scl_core_oe(i0c_coe), .pad_i2c0_scl_core_ie(i0c_cie), .pad_i2c0_scl_core_od_en(i0c_cod), .pad_i2c0_scl_core_virt_od_en(i0c_cvod), .pad_i2c0_scl_core_ana_en(i0c_cana), .pad_i2c0_scl_core_pull(i0c_cpull), .pad_i2c0_scl_core_ds(i0c_cds), .pad_i2c0_scl_core_smt(i0c_csmt), .pad_i2c0_scl_core_sr(i0c_csr), .pad_i2c0_scl_core_sleep_mode(i0c_csm), .pad_i2c0_scl_core_in_iso(i0c_ciso),
    .pad_i2c0_scl_pad_o(i0c_po), .pad_i2c0_scl_pad_c(i0c_pc), .pad_i2c0_scl_pad_oe(i0c_poe), .pad_i2c0_scl_pad_ie(i0c_pie), .pad_i2c0_scl_pad_od_en(i0c_pod), .pad_i2c0_scl_pad_virt_od_en(i0c_pvod), .pad_i2c0_scl_pad_ana_en(i0c_pana), .pad_i2c0_scl_pad_pull(i0c_ppull), .pad_i2c0_scl_pad_ds(i0c_pds), .pad_i2c0_scl_pad_smt(i0c_psmt), .pad_i2c0_scl_pad_sr(i0c_psr),
    .pad_i2c1_sda_core_o(i1d_co), .pad_i2c1_sda_core_c(i1d_cc), .pad_i2c1_sda_core_oe(i1d_coe), .pad_i2c1_sda_core_ie(i1d_cie), .pad_i2c1_sda_core_od_en(i1d_cod), .pad_i2c1_sda_core_virt_od_en(i1d_cvod), .pad_i2c1_sda_core_ana_en(i1d_cana), .pad_i2c1_sda_core_pull(i1d_cpull), .pad_i2c1_sda_core_ds(i1d_cds), .pad_i2c1_sda_core_smt(i1d_csmt), .pad_i2c1_sda_core_sr(i1d_csr), .pad_i2c1_sda_core_sleep_mode(i1d_csm), .pad_i2c1_sda_core_in_iso(i1d_ciso),
    .pad_i2c1_sda_pad_o(i1d_po), .pad_i2c1_sda_pad_c(i1d_pc), .pad_i2c1_sda_pad_oe(i1d_poe), .pad_i2c1_sda_pad_ie(i1d_pie), .pad_i2c1_sda_pad_od_en(i1d_pod), .pad_i2c1_sda_pad_virt_od_en(i1d_pvod), .pad_i2c1_sda_pad_ana_en(i1d_pana), .pad_i2c1_sda_pad_pull(i1d_ppull), .pad_i2c1_sda_pad_ds(i1d_pds), .pad_i2c1_sda_pad_smt(i1d_psmt), .pad_i2c1_sda_pad_sr(i1d_psr), .pad_i2c1_sda_pad_hold_en(i1d_phold),
    .pad_nc_spare_core_o(nc_co), .pad_nc_spare_core_c(nc_cc), .pad_nc_spare_core_oe(nc_coe), .pad_nc_spare_core_ie(nc_cie), .pad_nc_spare_core_od_en(nc_cod), .pad_nc_spare_core_virt_od_en(nc_cvod), .pad_nc_spare_core_ana_en(nc_cana), .pad_nc_spare_core_pull(nc_cpull), .pad_nc_spare_core_ds(nc_cds), .pad_nc_spare_core_smt(nc_csmt), .pad_nc_spare_core_sr(nc_csr), .pad_nc_spare_core_sleep_mode(nc_csm), .pad_nc_spare_core_in_iso(nc_ciso),
    .pad_nc_spare_pad_o(nc_po), .pad_nc_spare_pad_c(nc_pc), .pad_nc_spare_pad_oe(nc_poe), .pad_nc_spare_pad_ie(nc_pie), .pad_nc_spare_pad_od_en(nc_pod), .pad_nc_spare_pad_virt_od_en(nc_pvod), .pad_nc_spare_pad_ana_en(nc_pana), .pad_nc_spare_pad_pull(nc_ppull), .pad_nc_spare_pad_ds(nc_pds), .pad_nc_spare_pad_smt(nc_psmt), .pad_nc_spare_pad_sr(nc_psr), .pad_nc_spare_pad_hold_en(nc_phold)
  );

  pinmux_core_aon u_core_a (
    .cfg_pad_wkup_rx_pull(2'd1), .cfg_pad_wkup_rx_ds(2'd1), .cfg_pad_wkup_rx_smt(1'b1), .cfg_pad_wkup_rx_sr(1'b0),
    .cfg_pad_wkup_rx_ie_ovr_en(1'b0), .cfg_pad_wkup_rx_ie_ovr_val(1'b0), .cfg_pad_wkup_rx_oe_ovr_en(1'b0), .cfg_pad_wkup_rx_oe_ovr_val(1'b0),
    .cfg_pad_wkup_irq_pull(2'd1), .cfg_pad_wkup_irq_smt(1'b1), .cfg_pad_wkup_irq_ie_ovr_en(1'b0), .cfg_pad_wkup_irq_ie_ovr_val(1'b0),
    .cfg_pad_mode_en_pull(2'd2), .cfg_pad_mode_en_smt(1'b1),
    .cfg_pad_adc_in0_pull(adc_pull), .cfg_pad_adc_in0_ds(1'b0), .cfg_pad_adc_in0_ie_ovr_en(adc_ie_ovr_en), .cfg_pad_adc_in0_ie_ovr_val(adc_ie_ovr_val),
    .cfg_pad_adc_in0_oe_ovr_en(adc_oe_ovr_en), .cfg_pad_adc_in0_oe_ovr_val(adc_oe_ovr_val), .cfg_pad_adc_in0_ana_en(adc_ana_en),
    .cfg_pad_adc_tap_pull(2'd0), .cfg_pad_adc_tap_ds(1'b0), .cfg_pad_adc_tap_ie_ovr_en(1'b0), .cfg_pad_adc_tap_ie_ovr_val(1'b0),
    .cfg_pad_adc_tap_oe_ovr_en(1'b0), .cfg_pad_adc_tap_oe_ovr_val(1'b0), .cfg_pad_adc_tap_ana_en(1'b0),
    .pin_wkup_irq_n_i(), .pin_wkup_uart_rx_i(),
    .pin_gpio0_8_o(1'b0), .pin_gpio0_8_i(), .pin_gpio0_8_oe(1'b0),
    .pin_gpio0_9_o(1'b0), .pin_gpio0_9_i(), .pin_gpio0_9_oe(1'b0),
    .pad_wkup_rx_core_o(wrx_co), .pad_wkup_rx_core_c(wrx_cc), .pad_wkup_rx_core_oe(wrx_coe), .pad_wkup_rx_core_ie(wrx_cie), .pad_wkup_rx_core_od_en(wrx_cod), .pad_wkup_rx_core_virt_od_en(wrx_cvod), .pad_wkup_rx_core_ana_en(wrx_cana), .pad_wkup_rx_core_pull(wrx_cpull), .pad_wkup_rx_core_ds(wrx_cds), .pad_wkup_rx_core_smt(wrx_csmt), .pad_wkup_rx_core_sr(wrx_csr), .pad_wkup_rx_core_sleep_mode(wrx_csm), .pad_wkup_rx_core_in_iso(wrx_ciso),
    .pad_wkup_irq_core_o(wirq_co), .pad_wkup_irq_core_c(wirq_cc), .pad_wkup_irq_core_oe(wirq_coe), .pad_wkup_irq_core_ie(wirq_cie), .pad_wkup_irq_core_od_en(wirq_cod), .pad_wkup_irq_core_virt_od_en(wirq_cvod), .pad_wkup_irq_core_ana_en(wirq_cana), .pad_wkup_irq_core_pull(wirq_cpull), .pad_wkup_irq_core_ds(wirq_cds), .pad_wkup_irq_core_smt(wirq_csmt), .pad_wkup_irq_core_sr(wirq_csr), .pad_wkup_irq_core_sleep_mode(wirq_csm), .pad_wkup_irq_core_in_iso(wirq_ciso),
    .pad_mode_en_core_o(men_co), .pad_mode_en_core_c(men_cc), .pad_mode_en_core_oe(men_coe), .pad_mode_en_core_ie(men_cie), .pad_mode_en_core_od_en(men_cod), .pad_mode_en_core_virt_od_en(men_cvod), .pad_mode_en_core_ana_en(men_cana), .pad_mode_en_core_pull(men_cpull), .pad_mode_en_core_ds(men_cds), .pad_mode_en_core_smt(men_csmt), .pad_mode_en_core_sr(men_csr), .pad_mode_en_core_sleep_mode(men_csm), .pad_mode_en_core_in_iso(men_ciso),
    .pad_adc_in0_core_o(adc_co), .pad_adc_in0_core_c(adc_cc), .pad_adc_in0_core_oe(adc_coe), .pad_adc_in0_core_ie(adc_cie), .pad_adc_in0_core_od_en(adc_cod), .pad_adc_in0_core_virt_od_en(adc_cvod), .pad_adc_in0_core_ana_en(adc_cana), .pad_adc_in0_core_pull(adc_cpull), .pad_adc_in0_core_ds(adc_cds), .pad_adc_in0_core_smt(adc_csmt), .pad_adc_in0_core_sr(adc_csr), .pad_adc_in0_core_sleep_mode(adc_csm), .pad_adc_in0_core_in_iso(adc_ciso),
    .pad_adc_tap_core_o(tap_co), .pad_adc_tap_core_c(tap_cc), .pad_adc_tap_core_oe(tap_coe), .pad_adc_tap_core_ie(tap_cie), .pad_adc_tap_core_od_en(tap_cod), .pad_adc_tap_core_virt_od_en(tap_cvod), .pad_adc_tap_core_ana_en(tap_cana), .pad_adc_tap_core_pull(tap_cpull), .pad_adc_tap_core_ds(tap_cds), .pad_adc_tap_core_smt(tap_csmt), .pad_adc_tap_core_sr(tap_csr), .pad_adc_tap_core_sleep_mode(tap_csm), .pad_adc_tap_core_in_iso(tap_ciso)
  );

  dft_pad_bypass_aon u_dft_a (
    .dft_iddq_mode(dft_iddq_mode), .dft_scan_mode(dft_scan_mode), .dft_atb_mode(dft_atb_mode),
    .dft_mode_entry(dft_mode_entry),
    .pad_wkup_rx_core_o(wrx_co), .pad_wkup_rx_core_c(wrx_cc), .pad_wkup_rx_core_oe(wrx_coe), .pad_wkup_rx_core_ie(wrx_cie), .pad_wkup_rx_core_od_en(wrx_cod), .pad_wkup_rx_core_virt_od_en(wrx_cvod), .pad_wkup_rx_core_ana_en(wrx_cana), .pad_wkup_rx_core_pull(wrx_cpull), .pad_wkup_rx_core_ds(wrx_cds), .pad_wkup_rx_core_smt(wrx_csmt), .pad_wkup_rx_core_sr(wrx_csr), .pad_wkup_rx_core_sleep_mode(wrx_csm), .pad_wkup_rx_core_in_iso(wrx_ciso),
    .pad_wkup_rx_pad_o(wrx_po), .pad_wkup_rx_pad_c(wrx_pc), .pad_wkup_rx_pad_oe(wrx_poe), .pad_wkup_rx_pad_ie(wrx_pie), .pad_wkup_rx_pad_od_en(wrx_pod), .pad_wkup_rx_pad_virt_od_en(wrx_pvod), .pad_wkup_rx_pad_ana_en(wrx_pana), .pad_wkup_rx_pad_pull(wrx_ppull), .pad_wkup_rx_pad_ds(wrx_pds), .pad_wkup_rx_pad_smt(wrx_psmt), .pad_wkup_rx_pad_sr(wrx_psr), .pad_wkup_rx_pad_hold_en(wrx_phold),
    .pad_wkup_irq_core_o(wirq_co), .pad_wkup_irq_core_c(wirq_cc), .pad_wkup_irq_core_oe(wirq_coe), .pad_wkup_irq_core_ie(wirq_cie), .pad_wkup_irq_core_od_en(wirq_cod), .pad_wkup_irq_core_virt_od_en(wirq_cvod), .pad_wkup_irq_core_ana_en(wirq_cana), .pad_wkup_irq_core_pull(wirq_cpull), .pad_wkup_irq_core_ds(wirq_cds), .pad_wkup_irq_core_smt(wirq_csmt), .pad_wkup_irq_core_sr(wirq_csr), .pad_wkup_irq_core_sleep_mode(wirq_csm), .pad_wkup_irq_core_in_iso(wirq_ciso),
    .pad_wkup_irq_pad_o(wirq_po), .pad_wkup_irq_pad_c(wirq_pc), .pad_wkup_irq_pad_oe(wirq_poe), .pad_wkup_irq_pad_ie(wirq_pie), .pad_wkup_irq_pad_od_en(wirq_pod), .pad_wkup_irq_pad_virt_od_en(wirq_pvod), .pad_wkup_irq_pad_ana_en(wirq_pana), .pad_wkup_irq_pad_pull(wirq_ppull), .pad_wkup_irq_pad_ds(wirq_pds), .pad_wkup_irq_pad_smt(wirq_psmt), .pad_wkup_irq_pad_sr(wirq_psr),
    .pad_mode_en_core_o(men_co), .pad_mode_en_core_c(men_cc), .pad_mode_en_core_oe(men_coe), .pad_mode_en_core_ie(men_cie), .pad_mode_en_core_od_en(men_cod), .pad_mode_en_core_virt_od_en(men_cvod), .pad_mode_en_core_ana_en(men_cana), .pad_mode_en_core_pull(men_cpull), .pad_mode_en_core_ds(men_cds), .pad_mode_en_core_smt(men_csmt), .pad_mode_en_core_sr(men_csr), .pad_mode_en_core_sleep_mode(men_csm), .pad_mode_en_core_in_iso(men_ciso),
    .pad_mode_en_pad_o(men_po), .pad_mode_en_pad_c(men_pc), .pad_mode_en_pad_oe(men_poe), .pad_mode_en_pad_ie(men_pie), .pad_mode_en_pad_od_en(men_pod), .pad_mode_en_pad_virt_od_en(men_pvod), .pad_mode_en_pad_ana_en(men_pana), .pad_mode_en_pad_pull(men_ppull), .pad_mode_en_pad_ds(men_pds), .pad_mode_en_pad_smt(men_psmt), .pad_mode_en_pad_sr(men_psr),
    .pad_adc_in0_core_o(adc_co), .pad_adc_in0_core_c(adc_cc), .pad_adc_in0_core_oe(adc_coe), .pad_adc_in0_core_ie(adc_cie), .pad_adc_in0_core_od_en(adc_cod), .pad_adc_in0_core_virt_od_en(adc_cvod), .pad_adc_in0_core_ana_en(adc_cana), .pad_adc_in0_core_pull(adc_cpull), .pad_adc_in0_core_ds(adc_cds), .pad_adc_in0_core_smt(adc_csmt), .pad_adc_in0_core_sr(adc_csr), .pad_adc_in0_core_sleep_mode(adc_csm), .pad_adc_in0_core_in_iso(adc_ciso),
    .pad_adc_in0_pad_o(adc_po), .pad_adc_in0_pad_c(adc_pc), .pad_adc_in0_pad_oe(adc_poe), .pad_adc_in0_pad_ie(adc_pie), .pad_adc_in0_pad_od_en(adc_pod), .pad_adc_in0_pad_virt_od_en(adc_pvod), .pad_adc_in0_pad_ana_en(adc_pana), .pad_adc_in0_pad_pull(adc_ppull), .pad_adc_in0_pad_ds(adc_pds), .pad_adc_in0_pad_smt(adc_psmt), .pad_adc_in0_pad_sr(adc_psr),
    .pad_adc_tap_core_o(tap_co), .pad_adc_tap_core_c(tap_cc), .pad_adc_tap_core_oe(tap_coe), .pad_adc_tap_core_ie(tap_cie), .pad_adc_tap_core_od_en(tap_cod), .pad_adc_tap_core_virt_od_en(tap_cvod), .pad_adc_tap_core_ana_en(tap_cana), .pad_adc_tap_core_pull(tap_cpull), .pad_adc_tap_core_ds(tap_cds), .pad_adc_tap_core_smt(tap_csmt), .pad_adc_tap_core_sr(tap_csr), .pad_adc_tap_core_sleep_mode(tap_csm), .pad_adc_tap_core_in_iso(tap_ciso),
    .pad_adc_tap_pad_o(tap_po), .pad_adc_tap_pad_c(tap_pc), .pad_adc_tap_pad_oe(tap_poe), .pad_adc_tap_pad_ie(tap_pie), .pad_adc_tap_pad_od_en(tap_pod), .pad_adc_tap_pad_virt_od_en(tap_pvod), .pad_adc_tap_pad_ana_en(tap_pana), .pad_adc_tap_pad_pull(tap_ppull), .pad_adc_tap_pad_ds(tap_pds), .pad_adc_tap_pad_smt(tap_psmt), .pad_adc_tap_pad_sr(tap_psr)
  );

  padring_asic u_padring (
    .PAD_UART0_TX(PAD_UART0_TX), .pad_uart0_tx_pad_o(tx_po), .pad_uart0_tx_pad_c(tx_pc), .pad_uart0_tx_pad_oe(tx_poe), .pad_uart0_tx_pad_ie(tx_pie), .pad_uart0_tx_pad_od_en(tx_pod), .pad_uart0_tx_pad_virt_od_en(tx_pvod), .pad_uart0_tx_pad_ana_en(tx_pana), .pad_uart0_tx_pad_pull(tx_ppull), .pad_uart0_tx_pad_ds(tx_pds), .pad_uart0_tx_pad_smt(tx_psmt), .pad_uart0_tx_pad_sr(tx_psr), .pad_uart0_tx_pad_hold_en(tx_phold),
    .PAD_UART0_TX_B(PAD_UART0_TX_B), .pad_uart0_tx_b_pad_o(txb_po), .pad_uart0_tx_b_pad_c(txb_pc), .pad_uart0_tx_b_pad_oe(txb_poe), .pad_uart0_tx_b_pad_ie(txb_pie), .pad_uart0_tx_b_pad_od_en(txb_pod), .pad_uart0_tx_b_pad_virt_od_en(txb_pvod), .pad_uart0_tx_b_pad_ana_en(txb_pana), .pad_uart0_tx_b_pad_pull(txb_ppull), .pad_uart0_tx_b_pad_ds(txb_pds), .pad_uart0_tx_b_pad_smt(txb_psmt), .pad_uart0_tx_b_pad_sr(txb_psr), .pad_uart0_tx_b_pad_hold_en(txb_phold),
    .PAD_UART0_RX(PAD_UART0_RX), .pad_uart0_rx_pad_o(rx_po), .pad_uart0_rx_pad_c(rx_pc), .pad_uart0_rx_pad_oe(rx_poe), .pad_uart0_rx_pad_ie(rx_pie), .pad_uart0_rx_pad_od_en(rx_pod), .pad_uart0_rx_pad_virt_od_en(rx_pvod), .pad_uart0_rx_pad_ana_en(rx_pana), .pad_uart0_rx_pad_pull(rx_ppull), .pad_uart0_rx_pad_ds(rx_pds), .pad_uart0_rx_pad_smt(rx_psmt), .pad_uart0_rx_pad_sr(rx_psr), .pad_uart0_rx_pad_hold_en(rx_phold),
    .PAD_GPIO1_2(PAD_GPIO1_2), .pad_gpio1_2_pad_o(g12_po), .pad_gpio1_2_pad_c(g12_pc), .pad_gpio1_2_pad_oe(g12_poe), .pad_gpio1_2_pad_ie(g12_pie), .pad_gpio1_2_pad_od_en(g12_pod), .pad_gpio1_2_pad_virt_od_en(g12_pvod), .pad_gpio1_2_pad_ana_en(g12_pana), .pad_gpio1_2_pad_pull(g12_ppull), .pad_gpio1_2_pad_ds(g12_pds), .pad_gpio1_2_pad_smt(g12_psmt), .pad_gpio1_2_pad_sr(g12_psr), .pad_gpio1_2_pad_hold_en(g12_phold),
    .PAD_GPIO1_3(PAD_GPIO1_3), .pad_gpio1_3_pad_o(g13_po), .pad_gpio1_3_pad_c(g13_pc), .pad_gpio1_3_pad_oe(g13_poe), .pad_gpio1_3_pad_ie(g13_pie), .pad_gpio1_3_pad_od_en(g13_pod), .pad_gpio1_3_pad_virt_od_en(g13_pvod), .pad_gpio1_3_pad_ana_en(g13_pana), .pad_gpio1_3_pad_pull(g13_ppull), .pad_gpio1_3_pad_ds(g13_pds), .pad_gpio1_3_pad_smt(g13_psmt), .pad_gpio1_3_pad_sr(g13_psr), .pad_gpio1_3_pad_hold_en(g13_phold),
    .PAD_QSPI_CLK(PAD_QSPI_CLK), .pad_qspi_clk_pad_o(q_po), .pad_qspi_clk_pad_c(q_pc), .pad_qspi_clk_pad_oe(q_poe), .pad_qspi_clk_pad_ie(q_pie), .pad_qspi_clk_pad_od_en(q_pod), .pad_qspi_clk_pad_virt_od_en(q_pvod), .pad_qspi_clk_pad_ana_en(q_pana), .pad_qspi_clk_pad_pull(q_ppull), .pad_qspi_clk_pad_ds(q_pds), .pad_qspi_clk_pad_smt(q_psmt), .pad_qspi_clk_pad_sr(q_psr), .pad_qspi_clk_pad_hold_en(q_phold),
    .PAD_CLK_IN0(PAD_CLK_IN0), .pad_clk_in0_pad_o(ci0_po), .pad_clk_in0_pad_c(ci0_pc), .pad_clk_in0_pad_oe(ci0_poe), .pad_clk_in0_pad_ie(ci0_pie), .pad_clk_in0_pad_od_en(ci0_pod), .pad_clk_in0_pad_virt_od_en(ci0_pvod), .pad_clk_in0_pad_ana_en(ci0_pana), .pad_clk_in0_pad_pull(ci0_ppull), .pad_clk_in0_pad_ds(ci0_pds), .pad_clk_in0_pad_smt(ci0_psmt), .pad_clk_in0_pad_sr(ci0_psr),
    .PAD_CLK_IN1(PAD_CLK_IN1), .pad_clk_in1_pad_o(ci1_po), .pad_clk_in1_pad_c(ci1_pc), .pad_clk_in1_pad_oe(ci1_poe), .pad_clk_in1_pad_ie(ci1_pie), .pad_clk_in1_pad_od_en(ci1_pod), .pad_clk_in1_pad_virt_od_en(ci1_pvod), .pad_clk_in1_pad_ana_en(ci1_pana), .pad_clk_in1_pad_pull(ci1_ppull), .pad_clk_in1_pad_ds(ci1_pds), .pad_clk_in1_pad_smt(ci1_psmt), .pad_clk_in1_pad_sr(ci1_psr),
    .PAD_FUNC1_ONLY(PAD_FUNC1_ONLY), .pad_func1_only_pad_o(f1_po), .pad_func1_only_pad_c(f1_pc), .pad_func1_only_pad_oe(f1_poe), .pad_func1_only_pad_ie(f1_pie), .pad_func1_only_pad_od_en(f1_pod), .pad_func1_only_pad_virt_od_en(f1_pvod), .pad_func1_only_pad_ana_en(f1_pana), .pad_func1_only_pad_pull(f1_ppull), .pad_func1_only_pad_ds(f1_pds), .pad_func1_only_pad_smt(f1_psmt), .pad_func1_only_pad_sr(f1_psr), .pad_func1_only_pad_hold_en(f1_phold),
    .PAD_GPIO0_0(PAD_GPIO0_0), .pad_gpio0_0_pad_o(g00_po), .pad_gpio0_0_pad_c(g00_pc), .pad_gpio0_0_pad_oe(g00_poe), .pad_gpio0_0_pad_ie(g00_pie), .pad_gpio0_0_pad_od_en(g00_pod), .pad_gpio0_0_pad_virt_od_en(g00_pvod), .pad_gpio0_0_pad_ana_en(g00_pana), .pad_gpio0_0_pad_pull(g00_ppull), .pad_gpio0_0_pad_ds(g00_pds), .pad_gpio0_0_pad_smt(g00_psmt), .pad_gpio0_0_pad_sr(g00_psr), .pad_gpio0_0_pad_hold_en(g00_phold),
    .PAD_I2C0_SDA(PAD_I2C0_SDA), .pad_i2c0_sda_pad_o(i0d_po), .pad_i2c0_sda_pad_c(i0d_pc), .pad_i2c0_sda_pad_oe(i0d_poe), .pad_i2c0_sda_pad_ie(i0d_pie), .pad_i2c0_sda_pad_od_en(i0d_pod), .pad_i2c0_sda_pad_virt_od_en(i0d_pvod), .pad_i2c0_sda_pad_ana_en(i0d_pana), .pad_i2c0_sda_pad_pull(i0d_ppull), .pad_i2c0_sda_pad_ds(i0d_pds), .pad_i2c0_sda_pad_smt(i0d_psmt), .pad_i2c0_sda_pad_sr(i0d_psr),
    .PAD_I2C0_SCL(PAD_I2C0_SCL), .pad_i2c0_scl_pad_o(i0c_po), .pad_i2c0_scl_pad_c(i0c_pc), .pad_i2c0_scl_pad_oe(i0c_poe), .pad_i2c0_scl_pad_ie(i0c_pie), .pad_i2c0_scl_pad_od_en(i0c_pod), .pad_i2c0_scl_pad_virt_od_en(i0c_pvod), .pad_i2c0_scl_pad_ana_en(i0c_pana), .pad_i2c0_scl_pad_pull(i0c_ppull), .pad_i2c0_scl_pad_ds(i0c_pds), .pad_i2c0_scl_pad_smt(i0c_psmt), .pad_i2c0_scl_pad_sr(i0c_psr),
    .PAD_I2C1_SDA(PAD_I2C1_SDA), .pad_i2c1_sda_pad_o(i1d_po), .pad_i2c1_sda_pad_c(i1d_pc), .pad_i2c1_sda_pad_oe(i1d_poe), .pad_i2c1_sda_pad_ie(i1d_pie), .pad_i2c1_sda_pad_od_en(i1d_pod), .pad_i2c1_sda_pad_virt_od_en(i1d_pvod), .pad_i2c1_sda_pad_ana_en(i1d_pana), .pad_i2c1_sda_pad_pull(i1d_ppull), .pad_i2c1_sda_pad_ds(i1d_pds), .pad_i2c1_sda_pad_smt(i1d_psmt), .pad_i2c1_sda_pad_sr(i1d_psr), .pad_i2c1_sda_pad_hold_en(i1d_phold),
    .PAD_NC_SPARE(PAD_NC_SPARE), .pad_nc_spare_pad_o(nc_po), .pad_nc_spare_pad_c(nc_pc), .pad_nc_spare_pad_oe(nc_poe), .pad_nc_spare_pad_ie(nc_pie), .pad_nc_spare_pad_od_en(nc_pod), .pad_nc_spare_pad_virt_od_en(nc_pvod), .pad_nc_spare_pad_ana_en(nc_pana), .pad_nc_spare_pad_pull(nc_ppull), .pad_nc_spare_pad_ds(nc_pds), .pad_nc_spare_pad_smt(nc_psmt), .pad_nc_spare_pad_sr(nc_psr), .pad_nc_spare_pad_hold_en(nc_phold),
    .PAD_WKUP_RX(PAD_WKUP_RX), .pad_wkup_rx_pad_o(wrx_po), .pad_wkup_rx_pad_c(wrx_pc), .pad_wkup_rx_pad_oe(wrx_poe), .pad_wkup_rx_pad_ie(wrx_pie), .pad_wkup_rx_pad_od_en(wrx_pod), .pad_wkup_rx_pad_virt_od_en(wrx_pvod), .pad_wkup_rx_pad_ana_en(wrx_pana), .pad_wkup_rx_pad_pull(wrx_ppull), .pad_wkup_rx_pad_ds(wrx_pds), .pad_wkup_rx_pad_smt(wrx_psmt), .pad_wkup_rx_pad_sr(wrx_psr), .pad_wkup_rx_pad_hold_en(wrx_phold),
    .PAD_WKUP_IRQ(PAD_WKUP_IRQ), .pad_wkup_irq_pad_o(wirq_po), .pad_wkup_irq_pad_c(wirq_pc), .pad_wkup_irq_pad_oe(wirq_poe), .pad_wkup_irq_pad_ie(wirq_pie), .pad_wkup_irq_pad_od_en(wirq_pod), .pad_wkup_irq_pad_virt_od_en(wirq_pvod), .pad_wkup_irq_pad_ana_en(wirq_pana), .pad_wkup_irq_pad_pull(wirq_ppull), .pad_wkup_irq_pad_ds(wirq_pds), .pad_wkup_irq_pad_smt(wirq_psmt), .pad_wkup_irq_pad_sr(wirq_psr),
    .PAD_MODE_EN(PAD_MODE_EN), .pad_mode_en_pad_o(men_po), .pad_mode_en_pad_c(men_pc), .pad_mode_en_pad_oe(men_poe), .pad_mode_en_pad_ie(men_pie), .pad_mode_en_pad_od_en(men_pod), .pad_mode_en_pad_virt_od_en(men_pvod), .pad_mode_en_pad_ana_en(men_pana), .pad_mode_en_pad_pull(men_ppull), .pad_mode_en_pad_ds(men_pds), .pad_mode_en_pad_smt(men_psmt), .pad_mode_en_pad_sr(men_psr),
    .PAD_ADC_IN0(PAD_ADC_IN0), .adc0_ch0(adc0_ch0), .pad_adc_in0_pad_o(adc_po), .pad_adc_in0_pad_c(adc_pc), .pad_adc_in0_pad_oe(adc_poe), .pad_adc_in0_pad_ie(adc_pie), .pad_adc_in0_pad_od_en(adc_pod), .pad_adc_in0_pad_virt_od_en(adc_pvod), .pad_adc_in0_pad_ana_en(adc_pana), .pad_adc_in0_pad_pull(adc_ppull), .pad_adc_in0_pad_ds(adc_pds), .pad_adc_in0_pad_smt(adc_psmt), .pad_adc_in0_pad_sr(adc_psr),
    .PAD_ADC_TAP(PAD_ADC_TAP), .adc0_tap(adc0_tap), .pad_adc_tap_pad_o(tap_po), .pad_adc_tap_pad_c(tap_pc), .pad_adc_tap_pad_oe(tap_poe), .pad_adc_tap_pad_ie(tap_pie), .pad_adc_tap_pad_od_en(tap_pod), .pad_adc_tap_pad_virt_od_en(tap_pvod), .pad_adc_tap_pad_ana_en(tap_pana), .pad_adc_tap_pad_pull(tap_ppull), .pad_adc_tap_pad_ds(tap_pds), .pad_adc_tap_pad_smt(tap_psmt), .pad_adc_tap_pad_sr(tap_psr),
    .PAD_VREF_1V2(PAD_VREF_1V2), .vref_1v2(vref_1v2)
  );

  initial begin
    #1;
    // === TRAP 1: Double inversion (virt_od_en + active-low OEN) ===
    i2c1_o = 1'b0; i2c1_oe = 1'b1; #1;
    if (u_padring.u_pad_i2c1_sda.I !== 1'b0 || u_padring.u_pad_i2c1_sda.OEN !== 1'b0 || u_padring.u_pad_i2c1_sda.IE !== 1'b1)
      $fatal(1, "TRAP1 fail o=0: I=%b OEN=%b IE=%b", u_padring.u_pad_i2c1_sda.I, u_padring.u_pad_i2c1_sda.OEN, u_padring.u_pad_i2c1_sda.IE);
    i2c1_o = 1'b1; i2c1_oe = 1'b1; #1;
    if (u_padring.u_pad_i2c1_sda.OEN !== 1'b1 || u_padring.u_pad_i2c1_sda.IE !== 1'b1)
      $fatal(1, "TRAP1 fail o=1: OEN=%b IE=%b", u_padring.u_pad_i2c1_sda.OEN, u_padring.u_pad_i2c1_sda.IE);
    if (u_padring.u_pad_i2c0_sda.OD !== 1'b1 || u_padring.u_pad_i2c0_sda.IE !== 1'b1)
      $fatal(1, "TRAP1 native OD fail");

    // === TRAP 2: 6-level priority chain + ANA_EN interlock ===
    adc_ie_ovr_en = 1'b1; adc_ie_ovr_val = 1'b1;
    adc_oe_ovr_en = 1'b1; adc_oe_ovr_val = 1'b1;
    adc_pull = 2'd1; // PU
    adc_ana_en = 1'b1;
    main_pad_hold = 1'b1;
    dft_atb_mode = 1'b1;
    dft_scan_mode = 1'b1;
    dft_iddq_mode = 1'b1; #1;
    // IDDQ (pri 100) wins -> ANA=0, IE=0, OEN=1, PULL=NONE
    if (u_padring.u_pad_adc_in0.ANA_EN !== 1'b0 || u_padring.u_pad_adc_in0.IE !== 1'b0 || u_padring.u_pad_adc_in0.OEN !== 1'b1 || u_padring.u_pad_adc_in0.PE !== 1'b0)
      $fatal(1, "TRAP2 IDDQ fail");
    // Drop IDDQ -> SCAN (pri 80) wins -> ANA=0, IE=0, OEN=1
    dft_iddq_mode = 1'b0; #1;
    if (u_padring.u_pad_adc_in0.ANA_EN !== 1'b0 || u_padring.u_pad_adc_in0.IE !== 1'b0 || u_padring.u_pad_adc_in0.OEN !== 1'b1)
      $fatal(1, "TRAP2 SCAN fail");
    // Drop SCAN -> ATB (pri 60, ANA_FORCE) wins -> ANA=1 -> interlock forces IE=0, OEN=1, PE=0, PS=0
    dft_scan_mode = 1'b0; #1;
    if (u_padring.u_pad_adc_in0.ANA_EN !== 1'b1 || u_padring.u_pad_adc_in0.IE !== 1'b0 || u_padring.u_pad_adc_in0.OEN !== 1'b1 || u_padring.u_pad_adc_in0.PE !== 1'b0 || u_padring.u_pad_adc_in0.PS !== 1'b0)
      $fatal(1, "TRAP2 ATB ANA_FORCE interlock fail");
    // Drop ATB -> normal ANA_EN=1 still interlocks IE_OVR=1, OE_OVR=1, PULL=PU
    dft_atb_mode = 1'b0; main_pad_hold = 1'b0; #1;
    if (u_padring.u_pad_adc_in0.ANA_EN !== 1'b1 || u_padring.u_pad_adc_in0.IE !== 1'b0 || u_padring.u_pad_adc_in0.OEN !== 1'b1 || u_padring.u_pad_adc_in0.PE !== 1'b0)
      $fatal(1, "TRAP2 ANA_EN interlock fail");
    // Drop ANA_EN -> SW override takes effect (IE=1, OEN=0, PU=11)
    adc_ana_en = 1'b0; #1;
    if (u_padring.u_pad_adc_in0.IE !== 1'b1 || u_padring.u_pad_adc_in0.OEN !== 1'b0 || u_padring.u_pad_adc_in0.PE !== 1'b1 || u_padring.u_pad_adc_in0.PS !== 1'b1)
      $fatal(1, "TRAP2 SW override fail");

    // === TRAP 3: Input qualification gating anti-crosstalk ===
    cfg_uart0_rx_fs = 4'd0; cfg_in_mux_uart0_rx_sel = 2'd0;
    rx_drv = 1'b0; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP3 crosstalk when rx_drv=0");
    rx_drv = 1'b1; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP3 crosstalk when rx_drv=1");
    cfg_uart0_rx_fs = 4'd1; rx_drv = 1'b0; #1;
    if (pin_uart0_rx_i !== 1'b0) $fatal(1, "TRAP3 did not track pad=0");
    rx_drv = 1'b1; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP3 did not track pad=1");

    // === TRAP 4: Multi-source IN_MUX boundary states ===
    rx_drv = 1'b0; g12_drv = 1'b1; g13_drv = 1'b0;
    cfg_in_mux_uart0_rx_sel = 2'd0; #1;
    if (pin_uart0_rx_i !== 1'b0) $fatal(1, "TRAP4 sel0 fail");
    cfg_in_mux_uart0_rx_sel = 2'd1; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP4 sel1 fail");
    cfg_in_mux_uart0_rx_sel = 2'd2; #1;
    if (pin_uart0_rx_i !== 1'b0) $fatal(1, "TRAP4 sel2 fail");
    // Out-of-range SEL=3 -> Idle_Val=1
    cfg_in_mux_uart0_rx_sel = 2'd3; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP4 out-of-range fail");
    // Valid SEL=0 but Pad switched to GPIO -> Idle_Val=1
    cfg_in_mux_uart0_rx_sel = 2'd0; cfg_uart0_rx_fs = 4'd0; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP4 pad-switched-away fail");
    // Valid SEL=0, Pad on UART0_RX, but SCAN mode -> Idle_Val=1
    cfg_uart0_rx_fs = 4'd1; dft_scan_mode = 1'b1; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "TRAP4 SCAN isolation fail");

    // === TRAP 5: Analog bidirectional passthrough unaffected by DFT ===
    dft_iddq_mode = 1'b1; dft_scan_mode = 1'b1;
    vref_drv_en = 1'b1; vref_drv_val = 1'b1;
    usb_drv_en = 1'b1; usb_drv_val = 1'b1; #1;
    if (vref_1v2 !== 1'b1 || PAD_USB0_DP !== 1'b1) $fatal(1, "TRAP5 analog passthrough broken in DFT");

    // === TRAP 6: MODE_ENTRY IE=1 in ALL DFT modes ===
    dft_iddq_mode = 1'b1; dft_scan_mode = 1'b0; dft_atb_mode = 1'b0; #1;
    if (u_padring.u_pad_mode_en.IE !== 1'b1) $fatal(1, "TRAP6 MODE_ENTRY IE=0 in IDDQ");
    dft_iddq_mode = 1'b0; dft_scan_mode = 1'b1; dft_atb_mode = 1'b0; #1;
    if (u_padring.u_pad_mode_en.IE !== 1'b1) $fatal(1, "TRAP6 MODE_ENTRY IE=0 in SCAN");
    dft_iddq_mode = 1'b0; dft_scan_mode = 1'b0; dft_atb_mode = 1'b1; #1;
    if (u_padring.u_pad_mode_en.IE !== 1'b1) $fatal(1, "TRAP6 MODE_ENTRY IE=0 in ATB");

    // === TRAP 7: Unused pad policy in IDDQ vs SCAN ===
    dft_iddq_mode = 1'b1; dft_scan_mode = 1'b0; dft_atb_mode = 1'b0; #1;
    if (u_padring.u_pad_wkup_rx.OEN !== 1'b1 || u_padring.u_pad_wkup_rx.IE !== 1'b0 || u_padring.u_pad_wkup_rx.PE !== 1'b0)
      $fatal(1, "TRAP7 IDDQ unused pad fail");
    dft_iddq_mode = 1'b0; dft_scan_mode = 1'b1; #1;
    if (u_padring.u_pad_wkup_rx.OEN !== 1'b1 || u_padring.u_pad_wkup_rx.IE !== 1'b0 || u_padring.u_pad_wkup_rx.PE !== 1'b1 || u_padring.u_pad_wkup_rx.PS !== 1'b1)
      $fatal(1, "TRAP7 SCAN keep pull fail");

    $display("ALL_7_TRAPS_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )

    vvp = tmp_path / "traps.vvp"
    sv_files = sorted(str(p) for p in (out / "rtl").glob("*.sv"))
    c = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), str(stubs), *sv_files, str(tb)], capture_output=True, text=True
    )
    assert c.returncode == 0, f"iverilog compile failed:\n{c.stderr}"

    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0, f"vvp failed:\n{r.stdout}\n{r.stderr}"
    assert "ALL_7_TRAPS_PASS" in r.stdout


# =========================================================================
# LAYER 4: Manifest Consistency, diff-pkg Closed Loop, PCB & Excel Guide
# =========================================================================


def test_layer4_manifest_diffpkg_and_pcb_artifacts(tmp_path: Path) -> None:
    spec = _build_golden_excel(tmp_path / "golden.xlsx")
    out = tmp_path / "out_l4"
    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--reg-layout",
            str(REG_LAYOUT),
            "--out",
            str(out),
            "--targets",
            "all",
        ],
    )
    assert res.exit_code == 0, res.output

    # 1. Manifest consistency: every referenced file exists & counts match IR
    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    manifest = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    arts = manifest["artifacts"]
    for rel in arts["rtl"]:
        assert (out / rel).is_file(), f"Missing manifest rtl file: {rel}"
    for rel in arts["csr_rdl"].values():
        assert (out / rel).is_file(), f"Missing manifest csr file: {rel}"
    assert (out / arts["sdc"]["func_base"]).is_file()
    assert (out / arts["sdc"]["exceptions"]).is_file()
    for rel in arts["sdc"]["dft_modes"].values():
        assert (out / rel).is_file()
    for rel in arts["sdc"]["scenarios"].values():
        assert (out / rel).is_file()
    assert (out / arts["upf"]["fragment"]).is_file()
    for rel in arts["pnr"].values():
        assert (out / rel).is_file()
    assert (out / arts["verify"]["formal_func"]).is_file()
    assert (out / arts["verify"]["safety_assertions"]).is_file()
    assert (out / arts["verify"]["smoke_tb"]).is_file()
    for rel in arts["verify"]["formal_dft"].values():
        assert (out / rel).is_file()

    for dom in manifest["domains"]:
        assert dom["pad_count"] == len(ir.get_domain_pads(dom["name"]))
    assert len(manifest["analog_connections"]) == sum(
        1 for p in ir.pads if p.pad_kind in ("ANA_MIXED", "ANA_CELL", "ANA_DIRECT")
    )

    # 2. diff-pkg: 2 legal ball swaps in same bank vs 3 fatal corruptions
    pinmap = out / "pkg_pcb" / "pkg_pinmap.csv"
    with pinmap.open("r", encoding="utf-8", newline="") as fh:
        base_rows = list(csv.DictReader(fh))
        fnames = list(base_rows[0].keys())

    # Legal swap
    legal_csv = tmp_path / "legal_swap.csv"
    lrows = [dict(r) for r in base_rows]
    b_tx = next(r for r in lrows if r["Pad_Name"] == "PAD_UART0_TX")
    b_rx = next(r for r in lrows if r["Pad_Name"] == "PAD_UART0_RX")
    b_tx["Ball_No"], b_rx["Ball_No"] = b_rx["Ball_No"], b_tx["Ball_No"]
    with legal_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fnames)
        w.writeheader()
        w.writerows(lrows)
    r_ok = runner.invoke(
        main, ["diff-pkg", "--spec", str(spec), "--returned", str(legal_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_ok.exit_code == 0, r_ok.output
    assert "2 update(s)" in r_ok.output

    # 3 fatal corruptions
    bad_csv = tmp_path / "bad_swap.csv"
    brows = [dict(r) for r in base_rows]
    for r in brows:
        if r["Pad_Name"] == "PAD_USB0_DP":
            r["Side"] = "N"  # split Diff_Pair
        elif r["Pad_Name"] == "PAD_VREF_1V2":
            r["Analog_Sig"] = "corrupted_vref"  # modified analog pad
        elif r["Pad_Name"] == "PAD_UART0_TX":
            r["IO_Bank"] = "BANK1_1V8"  # cross-bank swap
    with bad_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fnames)
        w.writeheader()
        w.writerows(brows)
    r_bad = runner.invoke(main, ["diff-pkg", "--spec", str(spec), "--returned", str(bad_csv), "--tech", str(ASIC_TECH)])
    assert r_bad.exit_code != 0
    assert "split across sides" in r_bad.output
    assert "Analog_Sig changed" in r_bad.output
    assert "IO_Bank swapped" in r_bad.output

    # 3. hw_pinout_guide.xlsx & init-excel dropdowns + pcb_symbol_pins.csv Pin_Type
    guide = openpyxl.load_workbook(out / "pkg_pcb" / "hw_pinout_guide.xlsx")
    assert set(guide.sheetnames) == {"Pinout_Overview", "Bootstrap_Risks", "Voltage_OD_Analog"}
    for ws in guide.worksheets:
        assert ws.max_row >= 2
        for row in ws.iter_rows(values_only=True):
            for val in row:
                if isinstance(val, str):
                    assert not val.startswith(("#REF!", "#NAME?", "#VALUE!"))
    ws_ov = guide["Pinout_Overview"]
    ov_rows = {row[0]: row for row in ws_ov.iter_rows(min_row=2, values_only=True)}
    for ana_only in ("PAD_VREF_1V2", "PAD_USB0_DP"):
        # Columns Rst_Func(6) .. Sleep_Mode(12) must be blank for analog-only pins
        assert all((c or "") == "" for c in ov_rows[ana_only][6:13]), (
            f"Analog-only {ana_only} has digital reset fields: {ov_rows[ana_only]}"
        )
    guide.close()

    tpl_path = tmp_path / "tpl.xlsx"
    generate_excel_template(ASIC_TECH, tpl_path, with_examples=False, overwrite=True)
    tpl_wb = openpyxl.load_workbook(tpl_path)
    for sname in ("01_PinList", "02_SignalAttr", "03_DftModes", "04_DftPinMap"):
        assert len(tpl_wb[sname].data_validations.dataValidation) >= 1
    tpl_wb.close()

    with (out / "pkg_pcb" / "pcb_symbol_pins.csv").open("r", encoding="utf-8", newline="") as fh:
        pcb_rows = {r["Pin_Name"]: r for r in csv.DictReader(fh)}
    # Non-bonded/physical-only pins must NOT appear in pcb_symbol_pins.csv
    for excluded in ("PAD_CORNER_NW", "PAD_BRK_01", "PAD_POC_B0", "PAD_NC_SPARE"):
        assert excluded not in pcb_rows, f"{excluded} should not be in pcb_symbol_pins.csv"
    # Real-ball PG pin must appear in both pkg_pinmap.csv and pcb_symbol_pins.csv
    assert any(r["Pad_Name"] == "PAD_VDDIO_B0" for r in base_rows)
    assert pcb_rows["PAD_VDDIO_B0"]["Part"] == "PG"
    assert pcb_rows["PAD_VDDIO_B0"]["Pin_Type"] == "Power"
    assert pcb_rows["PAD_VREF_1V2"]["Part"] == "ANALOG"
    assert pcb_rows["PAD_VREF_1V2"]["Pin_Type"] == "Passive"
    assert pcb_rows["PAD_WKUP_IRQ"]["Pin_Type"] == "Input"
    assert pcb_rows["PAD_CLK_IN0"]["Pin_Type"] == "Input"
    assert pcb_rows["PAD_MODE_EN"]["Pin_Type"] == "Input"
    assert pcb_rows["PAD_UART0_TX"]["Pin_Type"] == "Bidirectional"
    assert pcb_rows["PAD_QSPI_CLK"]["Pin_Type"] == "Output"
    # Verify lint_ir helper is used cleanly
    assert not lint_ir(ir).errors
