"""Hardware safety invariant 20,000-cycle random simulation & mutation-kill tests (Track A / Phase A2)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import openpyxl
import pytest
from click.testing import CliRunner

from pinmux_gen.cli import main
from pinmux_gen.template_gen import (
    DFT_MODES_COLS,
    DFT_PINMAP_COLS,
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
)
from tests._stubs import STUBS_SV

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"


def _pin_row(
    order: int,
    name: str,
    kind: str = "DIGITAL",
    ball: str = "",
    cell: str = "GPIO_1V8_BI",
    rst_func: str = "0",
    pull: str = "PD",
    ds: str = "4mA",
    sleep: str = "NONE",
    hold: str = "",
    ana_sig: str = "",
    rst_ie: str = "AUTO",
    rst_oe: str = "AUTO",
    funcs: list[str] | None = None,
) -> list[object]:
    f = (funcs or []) + [""] * 8
    return [
        order,
        name,
        kind,
        ball,
        "N",
        "OUTER",
        "",
        "BANK0",
        "" if kind == "PG" or kind == "POC" else "MAIN",
        "" if kind == "PG" or kind == "POC" else "MAIN",
        "1.8V",
        cell,
        "",
        rst_func,
        pull,
        ds,
        0,
        "SLOW",
        rst_ie,
        rst_oe,
        sleep,
        hold,
        ana_sig,
        0 if kind == "ANA_MIXED" else "",
        "",
        "",
        "GPIO",
        f[0],
        f[1],
        f[2],
        f[3],
        f[4],
        f[5],
        f[6],
        f[7],
    ]


def _build_hw_inv_spec(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    for k, v in [
        ("chip_name", "hw_inv_soc"),
        ("max_func_num", 8),
        ("split_by_domain", "true"),
        ("split_by_side", "false"),
        ("pkg_style", "wire_bond_single"),
        ("pg_in_rtl", "true"),
        ("dft_bypass_gen", "rtl_mux"),
        ("default_oe_pol", "high"),
        ("reg_addr_step", "0x4"),
    ]:
        ws_g.append([k, v, ""])

    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append(IO_BANKS_COLS)
    ws_b.append(["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16])

    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    for row in [
        ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
        ["I2C0_SDA", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
        ["I2C1_SDA", "i2c1", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
        ["CLK_OUT", "crg", "O", "", "high", "Y", "N", "REG_SEL", "expand"],
        ["CLK_IN", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"],
    ]:
        ws_s.append(row)

    ws_dm = wb.create_sheet("03_DftModes")
    ws_dm.append(DFT_MODES_COLS)
    ws_dm.append(["IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"])
    ws_dm.append(["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"])
    ws_dm.append(["ATB", 60, "dft_atb_mode", "FUNC_KEEP", "N"])

    ws_dp = wb.create_sheet("04_DftPinMap")
    ws_dp.append(DFT_PINMAP_COLS)
    ws_dp.append(["IDDQ", "PAD_ME", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["SCAN", "PAD_ME", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["ATB", "PAD_ME", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["ATB", "PAD_ANA", "ANA_FORCE", "", ""])

    wb.create_sheet("06_TimingModes")

    ws_p = wb.create_sheet("01_PinList")
    ws_p.append(PINLIST_COLS)
    for row in [
        _pin_row(1, "PAD_VDD", "PG", "P1", "VDDIO_1V8", "", "", ""),
        _pin_row(2, "PAD_VSS", "PG", "P2", "VSSIO_1V8", "", "", ""),
        _pin_row(3, "PAD_POC", "POC", "", "POC_1V8", "", "", ""),
        _pin_row(
            4,
            "PAD_UA",
            "DIGITAL",
            "A1",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["GPIO0[0]", "UART0_RX"],
        ),
        _pin_row(
            5,
            "PAD_UB",
            "DIGITAL",
            "A2",
            "GPIO_1V8_BI",
            "0",
            sleep="TIE0",
            hold="main_pad_hold",
            funcs=["UART0_RX", "GPIO0[1]"],
        ),
        _pin_row(
            6,
            "PAD_I2C0_SDA",
            "DIGITAL",
            "A3",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["I2C0_SDA"],
        ),
        _pin_row(
            7,
            "PAD_I2C1_SDA",
            "DIGITAL",
            "A4",
            "I2C_1V8_FS",
            "0",
            sleep="KEEP",
            hold="main_pad_hold",
            funcs=["I2C1_SDA"],
        ),
        _pin_row(
            8,
            "PAD_ANA",
            "ANA_MIXED",
            "A5",
            "GPIO_ANA_SW_1V8",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            ana_sig="adc_in0",
            funcs=["GPIO0[2]"],
        ),
        _pin_row(
            9,
            "PAD_ME",
            "DIGITAL",
            "A6",
            "GPIO_1V8_BI",
            "0",
            sleep="KEEP",
            hold="main_pad_hold",
            rst_ie="1",
            rst_oe="0",
            funcs=["GPIO0[3]"],
        ),
        _pin_row(
            10,
            "PAD_CLK_OUT",
            "DIGITAL",
            "A7",
            "GPIO_1V8_BI",
            "0",
            sleep="TIE0",
            hold="main_pad_hold",
            funcs=["GPIO0[4]", "CLK_OUT"],
        ),
        _pin_row(
            11,
            "PAD_CLK_IN0",
            "DIGITAL",
            "A8",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["CLK_IN", "GPIO0[5]"],
        ),
        _pin_row(
            12,
            "PAD_CLK_IN1",
            "DIGITAL",
            "A9",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["GPIO0[6]", "CLK_IN"],
        ),
        _pin_row(
            13,
            "PAD_CLK_IN2",
            "DIGITAL",
            "A10",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["GPIO0[7]", "CLK_IN"],
        ),
    ]:
        ws_p.append(row)

    wb.save(path)
    wb.close()
    return path


def _pad_tb_port_decls() -> str:
    pads = [
        ("pad_ua", True, True, False, True),
        ("pad_ub", True, True, False, True),
        ("pad_i2c0_sda", False, True, False, True),
        ("pad_i2c1_sda", False, False, True, False),
        ("pad_ana", True, True, False, False),
        ("pad_me", True, True, False, True),
        ("pad_clk_out", True, True, False, True),
        ("pad_clk_in0", True, True, False, True),
        ("pad_clk_in1", True, True, False, True),
        ("pad_clk_in2", True, True, False, True),
    ]
    lines: list[str] = []
    for pl, _has_mux, _has_smt_sr, is_soft, has_hw_hold in pads:
        lines.append(
            f"  logic {pl}_c_o, {pl}_c_c, {pl}_c_oe, {pl}_c_ie, {pl}_c_od, {pl}_c_vod, {pl}_c_ana, {pl}_c_smt, {pl}_c_sr, {pl}_c_iso;"
        )
        lines.append(f"  logic [1:0] {pl}_c_pull; logic [2:0] {pl}_c_ds, {pl}_c_slp;")
        lines.append(
            f"  logic {pl}_p_o, {pl}_p_c, {pl}_p_oe, {pl}_p_ie, {pl}_p_od, {pl}_p_vod, {pl}_p_ana, {pl}_p_smt, {pl}_p_sr;"
        )
        lines.append(f"  logic [1:0] {pl}_p_pull; logic [2:0] {pl}_p_ds;")
        lines.append(f"  logic [3:0] cfg_{pl}_fs;")
        lines.append(f"  logic [1:0] cfg_{pl}_pull, cfg_{pl}_ds;")
        lines.append(
            f"  logic cfg_{pl}_smt, cfg_{pl}_sr, cfg_{pl}_ie_en, cfg_{pl}_ie_val, cfg_{pl}_oe_en, cfg_{pl}_oe_val, cfg_{pl}_ana;"
        )
        lines.append(f"  logic [2:0] cfg_{pl}_slp;")
        if has_hw_hold:
            lines.append(f"  logic {pl}_hold_en;")
        if is_soft:
            lines.append(f"  logic {pl}_soft_hold;")
            lines.append(
                f"  logic {pl}_r_o, {pl}_r_oe, {pl}_r_ie, {pl}_r_od, {pl}_r_vod, {pl}_r_ana, {pl}_r_smt, {pl}_r_sr;"
            )
            lines.append(f"  logic [1:0] {pl}_r_pull; logic [2:0] {pl}_r_ds;")
    return "\n".join(lines)


def _write_random_tb(tb_path: Path) -> None:
    tb_path.write_text(
        f"""
`timescale 1ns/1ps
module tb_hw_inv;
  wire ana_hold;
  logic clk = 1'b0, rst_n = 1'b0;
  logic dft_iddq_mode, dft_scan_mode, dft_atb_mode, main_pad_hold, pmu_save_main;
  logic mode_en_pin;
  logic cfg_inmux_uart_sel;
  logic [1:0] cfg_inmux_clk_sel;

  logic [7:0] ext_drv, ext_en;
  wire PAD_UA, PAD_UB, PAD_I2C0_SDA, PAD_I2C1_SDA, PAD_ANA, PAD_ME, PAD_CLK_OUT, PAD_CLK_IN0, PAD_CLK_IN1, PAD_CLK_IN2;
  wire adc_in0;
  assign PAD_UA = ext_en[0] ? ext_drv[0] : 1'bz;
  assign PAD_UB = ext_en[1] ? ext_drv[1] : 1'bz;
  assign PAD_I2C0_SDA = ext_en[2] ? ext_drv[2] : 1'bz;
  assign PAD_I2C1_SDA = ext_en[3] ? ext_drv[3] : 1'bz;
  assign PAD_ME = ext_en[4] ? ext_drv[4] : 1'bz;
  assign PAD_CLK_IN0 = ext_en[5] ? ext_drv[5] : 1'bz;
  assign PAD_CLK_IN1 = ext_en[6] ? ext_drv[6] : 1'bz;
  assign PAD_CLK_IN2 = ext_en[7] ? ext_drv[7] : 1'bz;

  logic pin_gpio0_0_o, pin_gpio0_0_i, pin_gpio0_0_oe;
  logic pin_gpio0_1_o, pin_gpio0_1_i, pin_gpio0_1_oe;
  logic pin_gpio0_2_o, pin_gpio0_2_i, pin_gpio0_2_oe;
  logic pin_gpio0_3_o, pin_gpio0_3_i, pin_gpio0_3_oe;
  logic pin_gpio0_4_o, pin_gpio0_4_i, pin_gpio0_4_oe;
  logic pin_gpio0_5_o, pin_gpio0_5_i, pin_gpio0_5_oe;
  logic pin_gpio0_6_o, pin_gpio0_6_i, pin_gpio0_6_oe;
  logic pin_gpio0_7_o, pin_gpio0_7_i, pin_gpio0_7_oe;
  logic pin_uart0_rx_i, pin_clk_out_o, pin_clk_in_i;
  logic pin_i2c0_sda_o, pin_i2c0_sda_i, pin_i2c0_sda_oe;
  logic pin_i2c1_sda_o, pin_i2c1_sda_i, pin_i2c1_sda_oe;

{_pad_tb_port_decls()}

  pinmux_core_main u_core (
    .cfg_pad_ua_func_sel(cfg_pad_ua_fs), .cfg_pad_ua_pull(cfg_pad_ua_pull), .cfg_pad_ua_ds(cfg_pad_ua_ds),
    .cfg_pad_ua_smt(cfg_pad_ua_smt), .cfg_pad_ua_sr(cfg_pad_ua_sr),
    .cfg_pad_ua_ie_ovr_en(cfg_pad_ua_ie_en), .cfg_pad_ua_ie_ovr_val(cfg_pad_ua_ie_val),
    .cfg_pad_ua_oe_ovr_en(cfg_pad_ua_oe_en), .cfg_pad_ua_oe_ovr_val(cfg_pad_ua_oe_val),
    .cfg_pad_ua_sleep_mode(cfg_pad_ua_slp),
    .cfg_pad_ub_func_sel(cfg_pad_ub_fs), .cfg_pad_ub_pull(cfg_pad_ub_pull), .cfg_pad_ub_ds(cfg_pad_ub_ds),
    .cfg_pad_ub_smt(cfg_pad_ub_smt), .cfg_pad_ub_sr(cfg_pad_ub_sr),
    .cfg_pad_ub_ie_ovr_en(cfg_pad_ub_ie_en), .cfg_pad_ub_ie_ovr_val(cfg_pad_ub_ie_val),
    .cfg_pad_ub_oe_ovr_en(cfg_pad_ub_oe_en), .cfg_pad_ub_oe_ovr_val(cfg_pad_ub_oe_val),
    .cfg_pad_ub_sleep_mode(cfg_pad_ub_slp),
    .cfg_pad_i2c0_sda_pull(cfg_pad_i2c0_sda_pull), .cfg_pad_i2c0_sda_ds(cfg_pad_i2c0_sda_ds),
    .cfg_pad_i2c0_sda_smt(cfg_pad_i2c0_sda_smt), .cfg_pad_i2c0_sda_sr(cfg_pad_i2c0_sda_sr),
    .cfg_pad_i2c0_sda_ie_ovr_en(cfg_pad_i2c0_sda_ie_en), .cfg_pad_i2c0_sda_ie_ovr_val(cfg_pad_i2c0_sda_ie_val),
    .cfg_pad_i2c0_sda_oe_ovr_en(cfg_pad_i2c0_sda_oe_en), .cfg_pad_i2c0_sda_oe_ovr_val(cfg_pad_i2c0_sda_oe_val),
    .cfg_pad_i2c0_sda_sleep_mode(cfg_pad_i2c0_sda_slp),
    .cfg_pad_i2c1_sda_pull(cfg_pad_i2c1_sda_pull), .cfg_pad_i2c1_sda_ds(cfg_pad_i2c1_sda_ds[0]),
    .cfg_pad_i2c1_sda_ie_ovr_en(cfg_pad_i2c1_sda_ie_en), .cfg_pad_i2c1_sda_ie_ovr_val(cfg_pad_i2c1_sda_ie_val),
    .cfg_pad_i2c1_sda_oe_ovr_en(cfg_pad_i2c1_sda_oe_en), .cfg_pad_i2c1_sda_oe_ovr_val(cfg_pad_i2c1_sda_oe_val),
    .cfg_pad_i2c1_sda_sleep_mode(cfg_pad_i2c1_sda_slp),
    .cfg_pad_ana_pull(cfg_pad_ana_pull), .cfg_pad_ana_ds(cfg_pad_ana_ds[0]),
    .cfg_pad_ana_ie_ovr_en(cfg_pad_ana_ie_en), .cfg_pad_ana_ie_ovr_val(cfg_pad_ana_ie_val),
    .cfg_pad_ana_oe_ovr_en(cfg_pad_ana_oe_en), .cfg_pad_ana_oe_ovr_val(cfg_pad_ana_oe_val),
    .cfg_pad_ana_ana_en(cfg_pad_ana_ana), .cfg_pad_ana_sleep_mode(cfg_pad_ana_slp),
    .cfg_pad_me_pull(cfg_pad_me_pull), .cfg_pad_me_ds(cfg_pad_me_ds),
    .cfg_pad_me_smt(cfg_pad_me_smt), .cfg_pad_me_sr(cfg_pad_me_sr),
    .cfg_pad_me_ie_ovr_en(cfg_pad_me_ie_en), .cfg_pad_me_ie_ovr_val(cfg_pad_me_ie_val),
    .cfg_pad_me_oe_ovr_en(cfg_pad_me_oe_en), .cfg_pad_me_oe_ovr_val(cfg_pad_me_oe_val),
    .cfg_pad_me_sleep_mode(cfg_pad_me_slp),
    .cfg_pad_clk_out_func_sel(cfg_pad_clk_out_fs), .cfg_pad_clk_out_pull(cfg_pad_clk_out_pull), .cfg_pad_clk_out_ds(cfg_pad_clk_out_ds),
    .cfg_pad_clk_out_smt(cfg_pad_clk_out_smt), .cfg_pad_clk_out_sr(cfg_pad_clk_out_sr),
    .cfg_pad_clk_out_ie_ovr_en(cfg_pad_clk_out_ie_en), .cfg_pad_clk_out_ie_ovr_val(cfg_pad_clk_out_ie_val),
    .cfg_pad_clk_out_oe_ovr_en(cfg_pad_clk_out_oe_en), .cfg_pad_clk_out_oe_ovr_val(cfg_pad_clk_out_oe_val),
    .cfg_pad_clk_out_sleep_mode(cfg_pad_clk_out_slp),
    .cfg_pad_clk_in0_func_sel(cfg_pad_clk_in0_fs), .cfg_pad_clk_in0_pull(cfg_pad_clk_in0_pull), .cfg_pad_clk_in0_ds(cfg_pad_clk_in0_ds),
    .cfg_pad_clk_in0_smt(cfg_pad_clk_in0_smt), .cfg_pad_clk_in0_sr(cfg_pad_clk_in0_sr),
    .cfg_pad_clk_in0_ie_ovr_en(cfg_pad_clk_in0_ie_en), .cfg_pad_clk_in0_ie_ovr_val(cfg_pad_clk_in0_ie_val),
    .cfg_pad_clk_in0_oe_ovr_en(cfg_pad_clk_in0_oe_en), .cfg_pad_clk_in0_oe_ovr_val(cfg_pad_clk_in0_oe_val),
    .cfg_pad_clk_in0_sleep_mode(cfg_pad_clk_in0_slp),
    .cfg_pad_clk_in1_func_sel(cfg_pad_clk_in1_fs), .cfg_pad_clk_in1_pull(cfg_pad_clk_in1_pull), .cfg_pad_clk_in1_ds(cfg_pad_clk_in1_ds),
    .cfg_pad_clk_in1_smt(cfg_pad_clk_in1_smt), .cfg_pad_clk_in1_sr(cfg_pad_clk_in1_sr),
    .cfg_pad_clk_in1_ie_ovr_en(cfg_pad_clk_in1_ie_en), .cfg_pad_clk_in1_ie_ovr_val(cfg_pad_clk_in1_ie_val),
    .cfg_pad_clk_in1_oe_ovr_en(cfg_pad_clk_in1_oe_en), .cfg_pad_clk_in1_oe_ovr_val(cfg_pad_clk_in1_oe_val),
    .cfg_pad_clk_in1_sleep_mode(cfg_pad_clk_in1_slp),
    .cfg_pad_clk_in2_func_sel(cfg_pad_clk_in2_fs), .cfg_pad_clk_in2_pull(cfg_pad_clk_in2_pull), .cfg_pad_clk_in2_ds(cfg_pad_clk_in2_ds),
    .cfg_pad_clk_in2_smt(cfg_pad_clk_in2_smt), .cfg_pad_clk_in2_sr(cfg_pad_clk_in2_sr),
    .cfg_pad_clk_in2_ie_ovr_en(cfg_pad_clk_in2_ie_en), .cfg_pad_clk_in2_ie_ovr_val(cfg_pad_clk_in2_ie_val),
    .cfg_pad_clk_in2_oe_ovr_en(cfg_pad_clk_in2_oe_en), .cfg_pad_clk_in2_oe_ovr_val(cfg_pad_clk_in2_oe_val),
    .cfg_pad_clk_in2_sleep_mode(cfg_pad_clk_in2_slp),
    .cfg_in_mux_uart0_rx_sel(cfg_inmux_uart_sel),
    .cfg_in_mux_clk_in_sel(cfg_inmux_clk_sel),
    .pin_clk_in_i(pin_clk_in_i), .pin_clk_out_o(pin_clk_out_o),
    .pin_gpio0_0_o(pin_gpio0_0_o), .pin_gpio0_0_i(pin_gpio0_0_i), .pin_gpio0_0_oe(pin_gpio0_0_oe),
    .pin_gpio0_1_o(pin_gpio0_1_o), .pin_gpio0_1_i(pin_gpio0_1_i), .pin_gpio0_1_oe(pin_gpio0_1_oe),
    .pin_gpio0_2_o(pin_gpio0_2_o), .pin_gpio0_2_i(pin_gpio0_2_i), .pin_gpio0_2_oe(pin_gpio0_2_oe),
    .pin_gpio0_3_o(pin_gpio0_3_o), .pin_gpio0_3_i(pin_gpio0_3_i), .pin_gpio0_3_oe(pin_gpio0_3_oe),
    .pin_gpio0_4_o(pin_gpio0_4_o), .pin_gpio0_4_i(pin_gpio0_4_i), .pin_gpio0_4_oe(pin_gpio0_4_oe),
    .pin_gpio0_5_o(pin_gpio0_5_o), .pin_gpio0_5_i(pin_gpio0_5_i), .pin_gpio0_5_oe(pin_gpio0_5_oe),
    .pin_gpio0_6_o(pin_gpio0_6_o), .pin_gpio0_6_i(pin_gpio0_6_i), .pin_gpio0_6_oe(pin_gpio0_6_oe),
    .pin_gpio0_7_o(pin_gpio0_7_o), .pin_gpio0_7_i(pin_gpio0_7_i), .pin_gpio0_7_oe(pin_gpio0_7_oe),
    .pin_i2c0_sda_o(pin_i2c0_sda_o), .pin_i2c0_sda_i(pin_i2c0_sda_i), .pin_i2c0_sda_oe(pin_i2c0_sda_oe),
    .pin_i2c1_sda_o(pin_i2c1_sda_o), .pin_i2c1_sda_i(pin_i2c1_sda_i), .pin_i2c1_sda_oe(pin_i2c1_sda_oe),
    .pin_uart0_rx_i(pin_uart0_rx_i),
    .pad_ua_core_o(pad_ua_c_o), .pad_ua_core_c(pad_ua_c_c), .pad_ua_core_oe(pad_ua_c_oe), .pad_ua_core_ie(pad_ua_c_ie), .pad_ua_core_od_en(pad_ua_c_od), .pad_ua_core_virt_od_en(pad_ua_c_vod), .pad_ua_core_ana_en(pad_ua_c_ana), .pad_ua_core_pull(pad_ua_c_pull), .pad_ua_core_ds(pad_ua_c_ds), .pad_ua_core_smt(pad_ua_c_smt), .pad_ua_core_sr(pad_ua_c_sr), .pad_ua_core_sleep_mode(pad_ua_c_slp), .pad_ua_core_in_iso(pad_ua_c_iso),
    .pad_ub_core_o(pad_ub_c_o), .pad_ub_core_c(pad_ub_c_c), .pad_ub_core_oe(pad_ub_c_oe), .pad_ub_core_ie(pad_ub_c_ie), .pad_ub_core_od_en(pad_ub_c_od), .pad_ub_core_virt_od_en(pad_ub_c_vod), .pad_ub_core_ana_en(pad_ub_c_ana), .pad_ub_core_pull(pad_ub_c_pull), .pad_ub_core_ds(pad_ub_c_ds), .pad_ub_core_smt(pad_ub_c_smt), .pad_ub_core_sr(pad_ub_c_sr), .pad_ub_core_sleep_mode(pad_ub_c_slp), .pad_ub_core_in_iso(pad_ub_c_iso),
    .pad_i2c0_sda_core_o(pad_i2c0_sda_c_o), .pad_i2c0_sda_core_c(pad_i2c0_sda_c_c), .pad_i2c0_sda_core_oe(pad_i2c0_sda_c_oe), .pad_i2c0_sda_core_ie(pad_i2c0_sda_c_ie), .pad_i2c0_sda_core_od_en(pad_i2c0_sda_c_od), .pad_i2c0_sda_core_virt_od_en(pad_i2c0_sda_c_vod), .pad_i2c0_sda_core_ana_en(pad_i2c0_sda_c_ana), .pad_i2c0_sda_core_pull(pad_i2c0_sda_c_pull), .pad_i2c0_sda_core_ds(pad_i2c0_sda_c_ds), .pad_i2c0_sda_core_smt(pad_i2c0_sda_c_smt), .pad_i2c0_sda_core_sr(pad_i2c0_sda_c_sr), .pad_i2c0_sda_core_sleep_mode(pad_i2c0_sda_c_slp), .pad_i2c0_sda_core_in_iso(pad_i2c0_sda_c_iso),
    .pad_i2c1_sda_core_o(pad_i2c1_sda_c_o), .pad_i2c1_sda_core_c(pad_i2c1_sda_c_c), .pad_i2c1_sda_core_oe(pad_i2c1_sda_c_oe), .pad_i2c1_sda_core_ie(pad_i2c1_sda_c_ie), .pad_i2c1_sda_core_od_en(pad_i2c1_sda_c_od), .pad_i2c1_sda_core_virt_od_en(pad_i2c1_sda_c_vod), .pad_i2c1_sda_core_ana_en(pad_i2c1_sda_c_ana), .pad_i2c1_sda_core_pull(pad_i2c1_sda_c_pull), .pad_i2c1_sda_core_ds(pad_i2c1_sda_c_ds), .pad_i2c1_sda_core_smt(pad_i2c1_sda_c_smt), .pad_i2c1_sda_core_sr(pad_i2c1_sda_c_sr), .pad_i2c1_sda_core_sleep_mode(pad_i2c1_sda_c_slp), .pad_i2c1_sda_core_in_iso(pad_i2c1_sda_c_iso),
    .pad_ana_core_o(pad_ana_c_o), .pad_ana_core_c(pad_ana_c_c), .pad_ana_core_oe(pad_ana_c_oe), .pad_ana_core_ie(pad_ana_c_ie), .pad_ana_core_od_en(pad_ana_c_od), .pad_ana_core_virt_od_en(pad_ana_c_vod), .pad_ana_core_ana_en(pad_ana_c_ana), .pad_ana_core_pull(pad_ana_c_pull), .pad_ana_core_ds(pad_ana_c_ds), .pad_ana_core_smt(pad_ana_c_smt), .pad_ana_core_sr(pad_ana_c_sr), .pad_ana_core_sleep_mode(pad_ana_c_slp), .pad_ana_core_in_iso(pad_ana_c_iso),
    .pad_me_core_o(pad_me_c_o), .pad_me_core_c(pad_me_c_c), .pad_me_core_oe(pad_me_c_oe), .pad_me_core_ie(pad_me_c_ie), .pad_me_core_od_en(pad_me_c_od), .pad_me_core_virt_od_en(pad_me_c_vod), .pad_me_core_ana_en(pad_me_c_ana), .pad_me_core_pull(pad_me_c_pull), .pad_me_core_ds(pad_me_c_ds), .pad_me_core_smt(pad_me_c_smt), .pad_me_core_sr(pad_me_c_sr), .pad_me_core_sleep_mode(pad_me_c_slp), .pad_me_core_in_iso(pad_me_c_iso),
    .pad_clk_out_core_o(pad_clk_out_c_o), .pad_clk_out_core_c(pad_clk_out_c_c), .pad_clk_out_core_oe(pad_clk_out_c_oe), .pad_clk_out_core_ie(pad_clk_out_c_ie), .pad_clk_out_core_od_en(pad_clk_out_c_od), .pad_clk_out_core_virt_od_en(pad_clk_out_c_vod), .pad_clk_out_core_ana_en(pad_clk_out_c_ana), .pad_clk_out_core_pull(pad_clk_out_c_pull), .pad_clk_out_core_ds(pad_clk_out_c_ds), .pad_clk_out_core_smt(pad_clk_out_c_smt), .pad_clk_out_core_sr(pad_clk_out_c_sr), .pad_clk_out_core_sleep_mode(pad_clk_out_c_slp), .pad_clk_out_core_in_iso(pad_clk_out_c_iso),
    .pad_clk_in0_core_o(pad_clk_in0_c_o), .pad_clk_in0_core_c(pad_clk_in0_c_c), .pad_clk_in0_core_oe(pad_clk_in0_c_oe), .pad_clk_in0_core_ie(pad_clk_in0_c_ie), .pad_clk_in0_core_od_en(pad_clk_in0_c_od), .pad_clk_in0_core_virt_od_en(pad_clk_in0_c_vod), .pad_clk_in0_core_ana_en(pad_clk_in0_c_ana), .pad_clk_in0_core_pull(pad_clk_in0_c_pull), .pad_clk_in0_core_ds(pad_clk_in0_c_ds), .pad_clk_in0_core_smt(pad_clk_in0_c_smt), .pad_clk_in0_core_sr(pad_clk_in0_c_sr), .pad_clk_in0_core_sleep_mode(pad_clk_in0_c_slp), .pad_clk_in0_core_in_iso(pad_clk_in0_c_iso),
    .pad_clk_in1_core_o(pad_clk_in1_c_o), .pad_clk_in1_core_c(pad_clk_in1_c_c), .pad_clk_in1_core_oe(pad_clk_in1_c_oe), .pad_clk_in1_core_ie(pad_clk_in1_c_ie), .pad_clk_in1_core_od_en(pad_clk_in1_c_od), .pad_clk_in1_core_virt_od_en(pad_clk_in1_c_vod), .pad_clk_in1_core_ana_en(pad_clk_in1_c_ana), .pad_clk_in1_core_pull(pad_clk_in1_c_pull), .pad_clk_in1_core_ds(pad_clk_in1_c_ds), .pad_clk_in1_core_smt(pad_clk_in1_c_smt), .pad_clk_in1_core_sr(pad_clk_in1_c_sr), .pad_clk_in1_core_sleep_mode(pad_clk_in1_c_slp), .pad_clk_in1_core_in_iso(pad_clk_in1_c_iso),
    .pad_clk_in2_core_o(pad_clk_in2_c_o), .pad_clk_in2_core_c(pad_clk_in2_c_c), .pad_clk_in2_core_oe(pad_clk_in2_c_oe), .pad_clk_in2_core_ie(pad_clk_in2_c_ie), .pad_clk_in2_core_od_en(pad_clk_in2_c_od), .pad_clk_in2_core_virt_od_en(pad_clk_in2_c_vod), .pad_clk_in2_core_ana_en(pad_clk_in2_c_ana), .pad_clk_in2_core_pull(pad_clk_in2_c_pull), .pad_clk_in2_core_ds(pad_clk_in2_c_ds), .pad_clk_in2_core_smt(pad_clk_in2_c_smt), .pad_clk_in2_core_sr(pad_clk_in2_c_sr), .pad_clk_in2_core_sleep_mode(pad_clk_in2_c_slp), .pad_clk_in2_core_in_iso(pad_clk_in2_c_iso)
  );

  dft_pad_bypass_main u_dft (
    .dft_iddq_mode(dft_iddq_mode), .dft_scan_mode(dft_scan_mode), .dft_atb_mode(dft_atb_mode),
    .main_pad_hold(main_pad_hold), .mode_en_pin(mode_en_pin),
    .pad_ua_core_o(pad_ua_c_o), .pad_ua_core_c(pad_ua_c_c), .pad_ua_core_oe(pad_ua_c_oe), .pad_ua_core_ie(pad_ua_c_ie), .pad_ua_core_od_en(pad_ua_c_od), .pad_ua_core_virt_od_en(pad_ua_c_vod), .pad_ua_core_ana_en(pad_ua_c_ana), .pad_ua_core_pull(pad_ua_c_pull), .pad_ua_core_ds(pad_ua_c_ds), .pad_ua_core_smt(pad_ua_c_smt), .pad_ua_core_sr(pad_ua_c_sr), .pad_ua_core_sleep_mode(pad_ua_c_slp), .pad_ua_core_in_iso(pad_ua_c_iso),
    .pad_ua_pad_o(pad_ua_p_o), .pad_ua_pad_c(pad_ua_p_c), .pad_ua_pad_oe(pad_ua_p_oe), .pad_ua_pad_ie(pad_ua_p_ie), .pad_ua_pad_od_en(pad_ua_p_od), .pad_ua_pad_virt_od_en(pad_ua_p_vod), .pad_ua_pad_ana_en(pad_ua_p_ana), .pad_ua_pad_pull(pad_ua_p_pull), .pad_ua_pad_ds(pad_ua_p_ds), .pad_ua_pad_smt(pad_ua_p_smt), .pad_ua_pad_sr(pad_ua_p_sr), .pad_ua_pad_hold_en(pad_ua_hold_en),
    .pad_ub_core_o(pad_ub_c_o), .pad_ub_core_c(pad_ub_c_c), .pad_ub_core_oe(pad_ub_c_oe), .pad_ub_core_ie(pad_ub_c_ie), .pad_ub_core_od_en(pad_ub_c_od), .pad_ub_core_virt_od_en(pad_ub_c_vod), .pad_ub_core_ana_en(pad_ub_c_ana), .pad_ub_core_pull(pad_ub_c_pull), .pad_ub_core_ds(pad_ub_c_ds), .pad_ub_core_smt(pad_ub_c_smt), .pad_ub_core_sr(pad_ub_c_sr), .pad_ub_core_sleep_mode(pad_ub_c_slp), .pad_ub_core_in_iso(pad_ub_c_iso),
    .pad_ub_pad_o(pad_ub_p_o), .pad_ub_pad_c(pad_ub_p_c), .pad_ub_pad_oe(pad_ub_p_oe), .pad_ub_pad_ie(pad_ub_p_ie), .pad_ub_pad_od_en(pad_ub_p_od), .pad_ub_pad_virt_od_en(pad_ub_p_vod), .pad_ub_pad_ana_en(pad_ub_p_ana), .pad_ub_pad_pull(pad_ub_p_pull), .pad_ub_pad_ds(pad_ub_p_ds), .pad_ub_pad_smt(pad_ub_p_smt), .pad_ub_pad_sr(pad_ub_p_sr), .pad_ub_pad_hold_en(pad_ub_hold_en),
    .pad_i2c0_sda_core_o(pad_i2c0_sda_c_o), .pad_i2c0_sda_core_c(pad_i2c0_sda_c_c), .pad_i2c0_sda_core_oe(pad_i2c0_sda_c_oe), .pad_i2c0_sda_core_ie(pad_i2c0_sda_c_ie), .pad_i2c0_sda_core_od_en(pad_i2c0_sda_c_od), .pad_i2c0_sda_core_virt_od_en(pad_i2c0_sda_c_vod), .pad_i2c0_sda_core_ana_en(pad_i2c0_sda_c_ana), .pad_i2c0_sda_core_pull(pad_i2c0_sda_c_pull), .pad_i2c0_sda_core_ds(pad_i2c0_sda_c_ds), .pad_i2c0_sda_core_smt(pad_i2c0_sda_c_smt), .pad_i2c0_sda_core_sr(pad_i2c0_sda_c_sr), .pad_i2c0_sda_core_sleep_mode(pad_i2c0_sda_c_slp), .pad_i2c0_sda_core_in_iso(pad_i2c0_sda_c_iso),
    .pad_i2c0_sda_pad_o(pad_i2c0_sda_p_o), .pad_i2c0_sda_pad_c(pad_i2c0_sda_p_c), .pad_i2c0_sda_pad_oe(pad_i2c0_sda_p_oe), .pad_i2c0_sda_pad_ie(pad_i2c0_sda_p_ie), .pad_i2c0_sda_pad_od_en(pad_i2c0_sda_p_od), .pad_i2c0_sda_pad_virt_od_en(pad_i2c0_sda_p_vod), .pad_i2c0_sda_pad_ana_en(pad_i2c0_sda_p_ana), .pad_i2c0_sda_pad_pull(pad_i2c0_sda_p_pull), .pad_i2c0_sda_pad_ds(pad_i2c0_sda_p_ds), .pad_i2c0_sda_pad_smt(pad_i2c0_sda_p_smt), .pad_i2c0_sda_pad_sr(pad_i2c0_sda_p_sr), .pad_i2c0_sda_pad_hold_en(pad_i2c0_sda_hold_en),
    .pad_i2c1_sda_core_o(pad_i2c1_sda_c_o), .pad_i2c1_sda_core_c(pad_i2c1_sda_c_c), .pad_i2c1_sda_core_oe(pad_i2c1_sda_c_oe), .pad_i2c1_sda_core_ie(pad_i2c1_sda_c_ie), .pad_i2c1_sda_core_od_en(pad_i2c1_sda_c_od), .pad_i2c1_sda_core_virt_od_en(pad_i2c1_sda_c_vod), .pad_i2c1_sda_core_ana_en(pad_i2c1_sda_c_ana), .pad_i2c1_sda_core_pull(pad_i2c1_sda_c_pull), .pad_i2c1_sda_core_ds(pad_i2c1_sda_c_ds), .pad_i2c1_sda_core_smt(pad_i2c1_sda_c_smt), .pad_i2c1_sda_core_sr(pad_i2c1_sda_c_sr), .pad_i2c1_sda_core_sleep_mode(pad_i2c1_sda_c_slp), .pad_i2c1_sda_core_in_iso(pad_i2c1_sda_c_iso),
    .pad_i2c1_sda_pad_o(pad_i2c1_sda_p_o), .pad_i2c1_sda_pad_c(pad_i2c1_sda_p_c), .pad_i2c1_sda_pad_oe(pad_i2c1_sda_p_oe), .pad_i2c1_sda_pad_ie(pad_i2c1_sda_p_ie), .pad_i2c1_sda_pad_od_en(pad_i2c1_sda_p_od), .pad_i2c1_sda_pad_virt_od_en(pad_i2c1_sda_p_vod), .pad_i2c1_sda_pad_ana_en(pad_i2c1_sda_p_ana), .pad_i2c1_sda_pad_pull(pad_i2c1_sda_p_pull), .pad_i2c1_sda_pad_ds(pad_i2c1_sda_p_ds), .pad_i2c1_sda_pad_smt(pad_i2c1_sda_p_smt), .pad_i2c1_sda_pad_sr(pad_i2c1_sda_p_sr), .pad_i2c1_sda_soft_hold_en(pad_i2c1_sda_soft_hold),
    .pad_ana_core_o(pad_ana_c_o), .pad_ana_core_c(pad_ana_c_c), .pad_ana_core_oe(pad_ana_c_oe), .pad_ana_core_ie(pad_ana_c_ie), .pad_ana_core_od_en(pad_ana_c_od), .pad_ana_core_virt_od_en(pad_ana_c_vod), .pad_ana_core_ana_en(pad_ana_c_ana), .pad_ana_core_pull(pad_ana_c_pull), .pad_ana_core_ds(pad_ana_c_ds), .pad_ana_core_smt(pad_ana_c_smt), .pad_ana_core_sr(pad_ana_c_sr), .pad_ana_core_sleep_mode(pad_ana_c_slp), .pad_ana_core_in_iso(pad_ana_c_iso),
    .pad_ana_soft_hold_en(ana_hold), .pad_ana_pad_o(pad_ana_p_o), .pad_ana_pad_c(pad_ana_p_c), .pad_ana_pad_oe(pad_ana_p_oe), .pad_ana_pad_ie(pad_ana_p_ie), .pad_ana_pad_od_en(pad_ana_p_od), .pad_ana_pad_virt_od_en(pad_ana_p_vod), .pad_ana_pad_ana_en(pad_ana_p_ana), .pad_ana_pad_pull(pad_ana_p_pull), .pad_ana_pad_ds(pad_ana_p_ds), .pad_ana_pad_smt(pad_ana_p_smt), .pad_ana_pad_sr(pad_ana_p_sr),
    .pad_me_core_o(pad_me_c_o), .pad_me_core_c(pad_me_c_c), .pad_me_core_oe(pad_me_c_oe), .pad_me_core_ie(pad_me_c_ie), .pad_me_core_od_en(pad_me_c_od), .pad_me_core_virt_od_en(pad_me_c_vod), .pad_me_core_ana_en(pad_me_c_ana), .pad_me_core_pull(pad_me_c_pull), .pad_me_core_ds(pad_me_c_ds), .pad_me_core_smt(pad_me_c_smt), .pad_me_core_sr(pad_me_c_sr), .pad_me_core_sleep_mode(pad_me_c_slp), .pad_me_core_in_iso(pad_me_c_iso),
    .pad_me_pad_o(pad_me_p_o), .pad_me_pad_c(pad_me_p_c), .pad_me_pad_oe(pad_me_p_oe), .pad_me_pad_ie(pad_me_p_ie), .pad_me_pad_od_en(pad_me_p_od), .pad_me_pad_virt_od_en(pad_me_p_vod), .pad_me_pad_ana_en(pad_me_p_ana), .pad_me_pad_pull(pad_me_p_pull), .pad_me_pad_ds(pad_me_p_ds), .pad_me_pad_smt(pad_me_p_smt), .pad_me_pad_sr(pad_me_p_sr), .pad_me_pad_hold_en(pad_me_hold_en),
    .pad_clk_out_core_o(pad_clk_out_c_o), .pad_clk_out_core_c(pad_clk_out_c_c), .pad_clk_out_core_oe(pad_clk_out_c_oe), .pad_clk_out_core_ie(pad_clk_out_c_ie), .pad_clk_out_core_od_en(pad_clk_out_c_od), .pad_clk_out_core_virt_od_en(pad_clk_out_c_vod), .pad_clk_out_core_ana_en(pad_clk_out_c_ana), .pad_clk_out_core_pull(pad_clk_out_c_pull), .pad_clk_out_core_ds(pad_clk_out_c_ds), .pad_clk_out_core_smt(pad_clk_out_c_smt), .pad_clk_out_core_sr(pad_clk_out_c_sr), .pad_clk_out_core_sleep_mode(pad_clk_out_c_slp), .pad_clk_out_core_in_iso(pad_clk_out_c_iso),
    .pad_clk_out_pad_o(pad_clk_out_p_o), .pad_clk_out_pad_c(pad_clk_out_p_c), .pad_clk_out_pad_oe(pad_clk_out_p_oe), .pad_clk_out_pad_ie(pad_clk_out_p_ie), .pad_clk_out_pad_od_en(pad_clk_out_p_od), .pad_clk_out_pad_virt_od_en(pad_clk_out_p_vod), .pad_clk_out_pad_ana_en(pad_clk_out_p_ana), .pad_clk_out_pad_pull(pad_clk_out_p_pull), .pad_clk_out_pad_ds(pad_clk_out_p_ds), .pad_clk_out_pad_smt(pad_clk_out_p_smt), .pad_clk_out_pad_sr(pad_clk_out_p_sr), .pad_clk_out_pad_hold_en(pad_clk_out_hold_en),
    .pad_clk_in0_core_o(pad_clk_in0_c_o), .pad_clk_in0_core_c(pad_clk_in0_c_c), .pad_clk_in0_core_oe(pad_clk_in0_c_oe), .pad_clk_in0_core_ie(pad_clk_in0_c_ie), .pad_clk_in0_core_od_en(pad_clk_in0_c_od), .pad_clk_in0_core_virt_od_en(pad_clk_in0_c_vod), .pad_clk_in0_core_ana_en(pad_clk_in0_c_ana), .pad_clk_in0_core_pull(pad_clk_in0_c_pull), .pad_clk_in0_core_ds(pad_clk_in0_c_ds), .pad_clk_in0_core_smt(pad_clk_in0_c_smt), .pad_clk_in0_core_sr(pad_clk_in0_c_sr), .pad_clk_in0_core_sleep_mode(pad_clk_in0_c_slp), .pad_clk_in0_core_in_iso(pad_clk_in0_c_iso),
    .pad_clk_in0_pad_o(pad_clk_in0_p_o), .pad_clk_in0_pad_c(pad_clk_in0_p_c), .pad_clk_in0_pad_oe(pad_clk_in0_p_oe), .pad_clk_in0_pad_ie(pad_clk_in0_p_ie), .pad_clk_in0_pad_od_en(pad_clk_in0_p_od), .pad_clk_in0_pad_virt_od_en(pad_clk_in0_p_vod), .pad_clk_in0_pad_ana_en(pad_clk_in0_p_ana), .pad_clk_in0_pad_pull(pad_clk_in0_p_pull), .pad_clk_in0_pad_ds(pad_clk_in0_p_ds), .pad_clk_in0_pad_smt(pad_clk_in0_p_smt), .pad_clk_in0_pad_sr(pad_clk_in0_p_sr), .pad_clk_in0_pad_hold_en(pad_clk_in0_hold_en),
    .pad_clk_in1_core_o(pad_clk_in1_c_o), .pad_clk_in1_core_c(pad_clk_in1_c_c), .pad_clk_in1_core_oe(pad_clk_in1_c_oe), .pad_clk_in1_core_ie(pad_clk_in1_c_ie), .pad_clk_in1_core_od_en(pad_clk_in1_c_od), .pad_clk_in1_core_virt_od_en(pad_clk_in1_c_vod), .pad_clk_in1_core_ana_en(pad_clk_in1_c_ana), .pad_clk_in1_core_pull(pad_clk_in1_c_pull), .pad_clk_in1_core_ds(pad_clk_in1_c_ds), .pad_clk_in1_core_smt(pad_clk_in1_c_smt), .pad_clk_in1_core_sr(pad_clk_in1_c_sr), .pad_clk_in1_core_sleep_mode(pad_clk_in1_c_slp), .pad_clk_in1_core_in_iso(pad_clk_in1_c_iso),
    .pad_clk_in1_pad_o(pad_clk_in1_p_o), .pad_clk_in1_pad_c(pad_clk_in1_p_c), .pad_clk_in1_pad_oe(pad_clk_in1_p_oe), .pad_clk_in1_pad_ie(pad_clk_in1_p_ie), .pad_clk_in1_pad_od_en(pad_clk_in1_p_od), .pad_clk_in1_pad_virt_od_en(pad_clk_in1_p_vod), .pad_clk_in1_pad_ana_en(pad_clk_in1_p_ana), .pad_clk_in1_pad_pull(pad_clk_in1_p_pull), .pad_clk_in1_pad_ds(pad_clk_in1_p_ds), .pad_clk_in1_pad_smt(pad_clk_in1_p_smt), .pad_clk_in1_pad_sr(pad_clk_in1_p_sr), .pad_clk_in1_pad_hold_en(pad_clk_in1_hold_en),
    .pad_clk_in2_core_o(pad_clk_in2_c_o), .pad_clk_in2_core_c(pad_clk_in2_c_c), .pad_clk_in2_core_oe(pad_clk_in2_c_oe), .pad_clk_in2_core_ie(pad_clk_in2_c_ie), .pad_clk_in2_core_od_en(pad_clk_in2_c_od), .pad_clk_in2_core_virt_od_en(pad_clk_in2_c_vod), .pad_clk_in2_core_ana_en(pad_clk_in2_c_ana), .pad_clk_in2_core_pull(pad_clk_in2_c_pull), .pad_clk_in2_core_ds(pad_clk_in2_c_ds), .pad_clk_in2_core_smt(pad_clk_in2_c_smt), .pad_clk_in2_core_sr(pad_clk_in2_c_sr), .pad_clk_in2_core_sleep_mode(pad_clk_in2_c_slp), .pad_clk_in2_core_in_iso(pad_clk_in2_c_iso),
    .pad_clk_in2_pad_o(pad_clk_in2_p_o), .pad_clk_in2_pad_c(pad_clk_in2_p_c), .pad_clk_in2_pad_oe(pad_clk_in2_p_oe), .pad_clk_in2_pad_ie(pad_clk_in2_p_ie), .pad_clk_in2_pad_od_en(pad_clk_in2_p_od), .pad_clk_in2_pad_virt_od_en(pad_clk_in2_p_vod), .pad_clk_in2_pad_ana_en(pad_clk_in2_p_ana), .pad_clk_in2_pad_pull(pad_clk_in2_p_pull), .pad_clk_in2_pad_ds(pad_clk_in2_p_ds), .pad_clk_in2_pad_smt(pad_clk_in2_p_smt), .pad_clk_in2_pad_sr(pad_clk_in2_p_sr), .pad_clk_in2_pad_hold_en(pad_clk_in2_hold_en)
  );

  pinmux_ret_aon u_ret (
    .pmu_save_main(pmu_save_main),
    .clk(clk), .rst_n(rst_n),
    .pad_i2c1_sda_soft_hold_en(pad_i2c1_sda_soft_hold),
    .pad_i2c1_sda_in_o(pad_i2c1_sda_p_o), .pad_i2c1_sda_in_oe(pad_i2c1_sda_p_oe), .pad_i2c1_sda_in_ie(pad_i2c1_sda_p_ie),
    .pad_i2c1_sda_in_od_en(pad_i2c1_sda_p_od), .pad_i2c1_sda_in_virt_od_en(pad_i2c1_sda_p_vod), .pad_i2c1_sda_in_ana_en(pad_i2c1_sda_p_ana),
    .pad_i2c1_sda_in_pull(pad_i2c1_sda_p_pull), .pad_i2c1_sda_in_ds(pad_i2c1_sda_p_ds), .pad_i2c1_sda_in_smt(pad_i2c1_sda_p_smt), .pad_i2c1_sda_in_sr(pad_i2c1_sda_p_sr),
    .pad_i2c1_sda_out_o(pad_i2c1_sda_r_o), .pad_i2c1_sda_out_oe(pad_i2c1_sda_r_oe), .pad_i2c1_sda_out_ie(pad_i2c1_sda_r_ie),
    .pad_i2c1_sda_out_od_en(pad_i2c1_sda_r_od), .pad_i2c1_sda_out_virt_od_en(pad_i2c1_sda_r_vod), .pad_i2c1_sda_out_ana_en(pad_i2c1_sda_r_ana),
    .pad_i2c1_sda_out_pull(pad_i2c1_sda_r_pull), .pad_i2c1_sda_out_ds(pad_i2c1_sda_r_ds), .pad_i2c1_sda_out_smt(pad_i2c1_sda_r_smt), .pad_i2c1_sda_out_sr(pad_i2c1_sda_r_sr)
  );

  padring_asic u_padring (
    .PAD_UA(PAD_UA), .pad_ua_pad_o(pad_ua_p_o), .pad_ua_pad_c(pad_ua_p_c), .pad_ua_pad_oe(pad_ua_p_oe), .pad_ua_pad_ie(pad_ua_p_ie), .pad_ua_pad_od_en(pad_ua_p_od), .pad_ua_pad_virt_od_en(pad_ua_p_vod), .pad_ua_pad_ana_en(pad_ua_p_ana), .pad_ua_pad_pull(pad_ua_p_pull), .pad_ua_pad_ds(pad_ua_p_ds), .pad_ua_pad_smt(pad_ua_p_smt), .pad_ua_pad_sr(pad_ua_p_sr), .pad_ua_pad_hold_en(pad_ua_hold_en),
    .PAD_UB(PAD_UB), .pad_ub_pad_o(pad_ub_p_o), .pad_ub_pad_c(pad_ub_p_c), .pad_ub_pad_oe(pad_ub_p_oe), .pad_ub_pad_ie(pad_ub_p_ie), .pad_ub_pad_od_en(pad_ub_p_od), .pad_ub_pad_virt_od_en(pad_ub_p_vod), .pad_ub_pad_ana_en(pad_ub_p_ana), .pad_ub_pad_pull(pad_ub_p_pull), .pad_ub_pad_ds(pad_ub_p_ds), .pad_ub_pad_smt(pad_ub_p_smt), .pad_ub_pad_sr(pad_ub_p_sr), .pad_ub_pad_hold_en(pad_ub_hold_en),
    .PAD_I2C0_SDA(PAD_I2C0_SDA), .pad_i2c0_sda_pad_o(pad_i2c0_sda_p_o), .pad_i2c0_sda_pad_c(pad_i2c0_sda_p_c), .pad_i2c0_sda_pad_oe(pad_i2c0_sda_p_oe), .pad_i2c0_sda_pad_ie(pad_i2c0_sda_p_ie), .pad_i2c0_sda_pad_od_en(pad_i2c0_sda_p_od), .pad_i2c0_sda_pad_virt_od_en(pad_i2c0_sda_p_vod), .pad_i2c0_sda_pad_ana_en(pad_i2c0_sda_p_ana), .pad_i2c0_sda_pad_pull(pad_i2c0_sda_p_pull), .pad_i2c0_sda_pad_ds(pad_i2c0_sda_p_ds), .pad_i2c0_sda_pad_smt(pad_i2c0_sda_p_smt), .pad_i2c0_sda_pad_sr(pad_i2c0_sda_p_sr), .pad_i2c0_sda_pad_hold_en(pad_i2c0_sda_hold_en),
    .PAD_I2C1_SDA(PAD_I2C1_SDA), .pad_i2c1_sda_pad_o(pad_i2c1_sda_r_o), .pad_i2c1_sda_pad_c(pad_i2c1_sda_p_c), .pad_i2c1_sda_pad_oe(pad_i2c1_sda_r_oe), .pad_i2c1_sda_pad_ie(pad_i2c1_sda_r_ie), .pad_i2c1_sda_pad_od_en(pad_i2c1_sda_r_od), .pad_i2c1_sda_pad_virt_od_en(pad_i2c1_sda_r_vod), .pad_i2c1_sda_pad_ana_en(pad_i2c1_sda_r_ana), .pad_i2c1_sda_pad_pull(pad_i2c1_sda_r_pull), .pad_i2c1_sda_pad_ds(pad_i2c1_sda_r_ds), .pad_i2c1_sda_pad_smt(pad_i2c1_sda_r_smt), .pad_i2c1_sda_pad_sr(pad_i2c1_sda_r_sr),
    .PAD_ANA(PAD_ANA), .adc_in0(adc_in0), .pad_ana_pad_o(pad_ana_p_o), .pad_ana_pad_c(pad_ana_p_c), .pad_ana_pad_oe(pad_ana_p_oe), .pad_ana_pad_ie(pad_ana_p_ie), .pad_ana_pad_od_en(pad_ana_p_od), .pad_ana_pad_virt_od_en(pad_ana_p_vod), .pad_ana_pad_ana_en(pad_ana_p_ana), .pad_ana_pad_pull(pad_ana_p_pull), .pad_ana_pad_ds(pad_ana_p_ds), .pad_ana_pad_smt(pad_ana_p_smt), .pad_ana_pad_sr(pad_ana_p_sr),
    .PAD_ME(PAD_ME), .pad_me_pad_o(pad_me_p_o), .pad_me_pad_c(pad_me_p_c), .pad_me_pad_oe(pad_me_p_oe), .pad_me_pad_ie(pad_me_p_ie), .pad_me_pad_od_en(pad_me_p_od), .pad_me_pad_virt_od_en(pad_me_p_vod), .pad_me_pad_ana_en(pad_me_p_ana), .pad_me_pad_pull(pad_me_p_pull), .pad_me_pad_ds(pad_me_p_ds), .pad_me_pad_smt(pad_me_p_smt), .pad_me_pad_sr(pad_me_p_sr), .pad_me_pad_hold_en(pad_me_hold_en),
    .PAD_CLK_OUT(PAD_CLK_OUT), .pad_clk_out_pad_o(pad_clk_out_p_o), .pad_clk_out_pad_c(pad_clk_out_p_c), .pad_clk_out_pad_oe(pad_clk_out_p_oe), .pad_clk_out_pad_ie(pad_clk_out_p_ie), .pad_clk_out_pad_od_en(pad_clk_out_p_od), .pad_clk_out_pad_virt_od_en(pad_clk_out_p_vod), .pad_clk_out_pad_ana_en(pad_clk_out_p_ana), .pad_clk_out_pad_pull(pad_clk_out_p_pull), .pad_clk_out_pad_ds(pad_clk_out_p_ds), .pad_clk_out_pad_smt(pad_clk_out_p_smt), .pad_clk_out_pad_sr(pad_clk_out_p_sr), .pad_clk_out_pad_hold_en(pad_clk_out_hold_en),
    .PAD_CLK_IN0(PAD_CLK_IN0), .pad_clk_in0_pad_o(pad_clk_in0_p_o), .pad_clk_in0_pad_c(pad_clk_in0_p_c), .pad_clk_in0_pad_oe(pad_clk_in0_p_oe), .pad_clk_in0_pad_ie(pad_clk_in0_p_ie), .pad_clk_in0_pad_od_en(pad_clk_in0_p_od), .pad_clk_in0_pad_virt_od_en(pad_clk_in0_p_vod), .pad_clk_in0_pad_ana_en(pad_clk_in0_p_ana), .pad_clk_in0_pad_pull(pad_clk_in0_p_pull), .pad_clk_in0_pad_ds(pad_clk_in0_p_ds), .pad_clk_in0_pad_smt(pad_clk_in0_p_smt), .pad_clk_in0_pad_sr(pad_clk_in0_p_sr), .pad_clk_in0_pad_hold_en(pad_clk_in0_hold_en),
    .PAD_CLK_IN1(PAD_CLK_IN1), .pad_clk_in1_pad_o(pad_clk_in1_p_o), .pad_clk_in1_pad_c(pad_clk_in1_p_c), .pad_clk_in1_pad_oe(pad_clk_in1_p_oe), .pad_clk_in1_pad_ie(pad_clk_in1_p_ie), .pad_clk_in1_pad_od_en(pad_clk_in1_p_od), .pad_clk_in1_pad_virt_od_en(pad_clk_in1_p_vod), .pad_clk_in1_pad_ana_en(pad_clk_in1_p_ana), .pad_clk_in1_pad_pull(pad_clk_in1_p_pull), .pad_clk_in1_pad_ds(pad_clk_in1_p_ds), .pad_clk_in1_pad_smt(pad_clk_in1_p_smt), .pad_clk_in1_pad_sr(pad_clk_in1_p_sr), .pad_clk_in1_pad_hold_en(pad_clk_in1_hold_en),
    .PAD_CLK_IN2(PAD_CLK_IN2), .pad_clk_in2_pad_o(pad_clk_in2_p_o), .pad_clk_in2_pad_c(pad_clk_in2_p_c), .pad_clk_in2_pad_oe(pad_clk_in2_p_oe), .pad_clk_in2_pad_ie(pad_clk_in2_p_ie), .pad_clk_in2_pad_od_en(pad_clk_in2_p_od), .pad_clk_in2_pad_virt_od_en(pad_clk_in2_p_vod), .pad_clk_in2_pad_ana_en(pad_clk_in2_p_ana), .pad_clk_in2_pad_pull(pad_clk_in2_p_pull), .pad_clk_in2_pad_ds(pad_clk_in2_p_ds), .pad_clk_in2_pad_smt(pad_clk_in2_p_smt), .pad_clk_in2_pad_sr(pad_clk_in2_p_sr), .pad_clk_in2_pad_hold_en(pad_clk_in2_hold_en)
  );

  // Generated S1-S4 hardware safety invariants checker
  pinmux_safety_assertions u_chk (
    .dft_iddq_mode(dft_iddq_mode), .dft_scan_mode(dft_scan_mode), .dft_atb_mode(dft_atb_mode),
    .pad_ua_core_ie(pad_ua_c_ie), .pad_ua_pad_ie(pad_ua_p_ie), .pad_ua_pad_oe(pad_ua_p_oe), .pad_ua_pad_od_en(pad_ua_p_od), .pad_ua_pad_virt_od_en(pad_ua_p_vod), .pad_ua_pad_ana_en(pad_ua_p_ana), .pad_ua_pad_pull(pad_ua_p_pull), .pad_ua_core_in_iso(pad_ua_c_iso), .pad_ua_pad_hold_en(pad_ua_hold_en),
    .pad_ub_core_ie(pad_ub_c_ie), .pad_ub_pad_ie(pad_ub_p_ie), .pad_ub_pad_oe(pad_ub_p_oe), .pad_ub_pad_od_en(pad_ub_p_od), .pad_ub_pad_virt_od_en(pad_ub_p_vod), .pad_ub_pad_ana_en(pad_ub_p_ana), .pad_ub_pad_pull(pad_ub_p_pull), .pad_ub_core_in_iso(pad_ub_c_iso), .pad_ub_pad_hold_en(pad_ub_hold_en),
    .pad_i2c0_sda_core_ie(pad_i2c0_sda_c_ie), .pad_i2c0_sda_pad_ie(pad_i2c0_sda_p_ie), .pad_i2c0_sda_pad_oe(pad_i2c0_sda_p_oe), .pad_i2c0_sda_pad_od_en(pad_i2c0_sda_p_od), .pad_i2c0_sda_pad_virt_od_en(pad_i2c0_sda_p_vod), .pad_i2c0_sda_pad_ana_en(pad_i2c0_sda_p_ana), .pad_i2c0_sda_pad_pull(pad_i2c0_sda_p_pull), .pad_i2c0_sda_core_in_iso(pad_i2c0_sda_c_iso), .pad_i2c0_sda_pad_hold_en(pad_i2c0_sda_hold_en),
    .pad_i2c1_sda_core_ie(pad_i2c1_sda_c_ie), .pad_i2c1_sda_pad_ie(pad_i2c1_sda_p_ie), .pad_i2c1_sda_pad_oe(pad_i2c1_sda_p_oe), .pad_i2c1_sda_pad_od_en(pad_i2c1_sda_p_od), .pad_i2c1_sda_pad_virt_od_en(pad_i2c1_sda_p_vod), .pad_i2c1_sda_pad_ana_en(pad_i2c1_sda_p_ana), .pad_i2c1_sda_pad_pull(pad_i2c1_sda_p_pull), .pad_i2c1_sda_core_in_iso(pad_i2c1_sda_c_iso), .pad_i2c1_sda_soft_hold_en(pad_i2c1_sda_soft_hold),
    .pad_ana_soft_hold_en(ana_hold), .pad_ana_core_ie(pad_ana_c_ie), .pad_ana_pad_ie(pad_ana_p_ie), .pad_ana_pad_oe(pad_ana_p_oe), .pad_ana_pad_od_en(pad_ana_p_od), .pad_ana_pad_virt_od_en(pad_ana_p_vod), .pad_ana_pad_ana_en(pad_ana_p_ana), .pad_ana_pad_pull(pad_ana_p_pull), .pad_ana_core_in_iso(pad_ana_c_iso),
    .pad_me_core_ie(pad_me_c_ie), .pad_me_pad_ie(pad_me_p_ie), .pad_me_pad_oe(pad_me_p_oe), .pad_me_pad_od_en(pad_me_p_od), .pad_me_pad_virt_od_en(pad_me_p_vod), .pad_me_pad_ana_en(pad_me_p_ana), .pad_me_pad_pull(pad_me_p_pull), .pad_me_core_in_iso(pad_me_c_iso), .pad_me_pad_hold_en(pad_me_hold_en),
    .pad_clk_out_core_ie(pad_clk_out_c_ie), .pad_clk_out_pad_ie(pad_clk_out_p_ie), .pad_clk_out_pad_oe(pad_clk_out_p_oe), .pad_clk_out_pad_od_en(pad_clk_out_p_od), .pad_clk_out_pad_virt_od_en(pad_clk_out_p_vod), .pad_clk_out_pad_ana_en(pad_clk_out_p_ana), .pad_clk_out_pad_pull(pad_clk_out_p_pull), .pad_clk_out_core_in_iso(pad_clk_out_c_iso), .pad_clk_out_pad_hold_en(pad_clk_out_hold_en),
    .pad_clk_in0_core_ie(pad_clk_in0_c_ie), .pad_clk_in0_pad_ie(pad_clk_in0_p_ie), .pad_clk_in0_pad_oe(pad_clk_in0_p_oe), .pad_clk_in0_pad_od_en(pad_clk_in0_p_od), .pad_clk_in0_pad_virt_od_en(pad_clk_in0_p_vod), .pad_clk_in0_pad_ana_en(pad_clk_in0_p_ana), .pad_clk_in0_pad_pull(pad_clk_in0_p_pull), .pad_clk_in0_core_in_iso(pad_clk_in0_c_iso), .pad_clk_in0_pad_hold_en(pad_clk_in0_hold_en),
    .pad_clk_in1_core_ie(pad_clk_in1_c_ie), .pad_clk_in1_pad_ie(pad_clk_in1_p_ie), .pad_clk_in1_pad_oe(pad_clk_in1_p_oe), .pad_clk_in1_pad_od_en(pad_clk_in1_p_od), .pad_clk_in1_pad_virt_od_en(pad_clk_in1_p_vod), .pad_clk_in1_pad_ana_en(pad_clk_in1_p_ana), .pad_clk_in1_pad_pull(pad_clk_in1_p_pull), .pad_clk_in1_core_in_iso(pad_clk_in1_c_iso), .pad_clk_in1_pad_hold_en(pad_clk_in1_hold_en),
    .pad_clk_in2_core_ie(pad_clk_in2_c_ie), .pad_clk_in2_pad_ie(pad_clk_in2_p_ie), .pad_clk_in2_pad_oe(pad_clk_in2_p_oe), .pad_clk_in2_pad_od_en(pad_clk_in2_p_od), .pad_clk_in2_pad_virt_od_en(pad_clk_in2_p_vod), .pad_clk_in2_pad_ana_en(pad_clk_in2_p_ana), .pad_clk_in2_pad_pull(pad_clk_in2_p_pull), .pad_clk_in2_core_in_iso(pad_clk_in2_c_iso), .pad_clk_in2_pad_hold_en(pad_clk_in2_hold_en)
  );

  // Two-stage transparency and latch-retention check across soft_hold and pmu_save_main.
  logic prev_o = 1'b0, prev_oe = 1'b0, prev_ie = 1'b0;
  logic next_iddq, next_scan, next_atb, next_hold, next_save;

  int seed = 32'h20261225;
  int i;
  logic [31:0] r;
  int cnt_tie0 = 0, cnt_tie1 = 0, cnt_highz = 0, cnt_keep = 0;
  int cnt_iddq = 0, cnt_scan = 0, cnt_atb = 0;
  int cnt_ana = 0, cnt_vod = 0, cnt_soft_hold = 0, cnt_clk_oob = 0, cnt_pmu_save = 0;

  initial begin
    dft_iddq_mode = 0; dft_scan_mode = 0; dft_atb_mode = 0; main_pad_hold = 0; pmu_save_main = 0;
    cfg_inmux_uart_sel = 0; cfg_inmux_clk_sel = 2'd0;
    ext_drv = 0; ext_en = 0;
    #2; rst_n = 1'b1; #1;

    for (i = 0; i < 20000; i = i + 1) begin
      r = $random(seed);
      next_iddq = r[0];
      next_scan = r[1];
      next_atb  = r[2];
      next_hold = r[3];
      cfg_inmux_uart_sel = r[4];
      cfg_inmux_clk_sel  = r[6:5];
      ext_drv = r[14:7];
      ext_en  = r[22:15];
      pin_gpio0_0_o = r[23]; pin_gpio0_0_oe = r[24];
      pin_gpio0_1_o = r[25]; pin_gpio0_1_oe = r[26];
      pin_gpio0_2_o = r[27]; pin_gpio0_2_oe = r[28];
      pin_gpio0_3_o = r[29]; pin_gpio0_3_oe = r[30];
      pin_gpio0_4_o = r[31];

      r = $random(seed);
      pin_gpio0_4_oe = r[0];
      pin_gpio0_5_o = r[1]; pin_gpio0_5_oe = r[2];
      pin_gpio0_6_o = r[3]; pin_gpio0_6_oe = r[4];
      pin_gpio0_7_o = r[5]; pin_gpio0_7_oe = r[6];
      pin_i2c0_sda_o = r[7]; pin_i2c0_sda_oe = r[8];
      pin_i2c1_sda_o = r[9]; pin_i2c1_sda_oe = r[10];
      pin_clk_out_o = r[11];
      cfg_pad_ua_fs = r[15:12];
      cfg_pad_ub_fs = r[19:16];
      cfg_pad_clk_out_fs = r[23:20];
      cfg_pad_clk_in0_fs = r[27:24];
      cfg_pad_clk_in1_fs = r[31:28];

      r = $random(seed);
      cfg_pad_clk_in2_fs = r[3:0];
      cfg_pad_ana_ana = r[4];
      cfg_pad_ua_slp = r[7:5];
      cfg_pad_ub_slp = r[10:8];
      cfg_pad_i2c0_sda_slp = r[13:11];
      if (!main_pad_hold) cfg_pad_i2c1_sda_slp = r[16:14];
      cfg_pad_ana_slp = r[19:17];
      cfg_pad_me_slp = r[22:20];
      cfg_pad_clk_out_slp = r[25:23];
      cfg_pad_clk_in0_slp = r[28:26];
      cfg_pad_clk_in1_slp = r[31:29];

      r = $random(seed);
      cfg_pad_clk_in2_slp = r[2:0];
      cfg_pad_ua_ie_en = r[3]; cfg_pad_ua_ie_val = r[4];
      cfg_pad_ua_oe_en = r[5]; cfg_pad_ua_oe_val = r[6];
      cfg_pad_ub_ie_en = r[7]; cfg_pad_ub_ie_val = r[8];
      cfg_pad_ub_oe_en = r[9]; cfg_pad_ub_oe_val = r[10];
      cfg_pad_i2c0_sda_ie_en = r[11]; cfg_pad_i2c0_sda_ie_val = r[12];
      cfg_pad_i2c0_sda_oe_en = r[13]; cfg_pad_i2c0_sda_oe_val = r[14];
      cfg_pad_i2c1_sda_ie_en = r[15]; cfg_pad_i2c1_sda_ie_val = r[16];
      cfg_pad_i2c1_sda_oe_en = r[17]; cfg_pad_i2c1_sda_oe_val = r[18];
      cfg_pad_ana_ie_en = r[19]; cfg_pad_ana_ie_val = r[20];
      cfg_pad_ana_oe_en = r[21]; cfg_pad_ana_oe_val = r[22];
      cfg_pad_me_ie_en = r[23]; cfg_pad_me_ie_val = r[24];
      cfg_pad_me_oe_en = r[25]; cfg_pad_me_oe_val = r[26];
      cfg_pad_clk_out_ie_en = r[27]; cfg_pad_clk_out_ie_val = r[28];
      cfg_pad_clk_out_oe_en = r[29]; cfg_pad_clk_out_oe_val = r[30];
      cfg_pad_clk_in0_ie_en = r[31];

      r = $random(seed);
      cfg_pad_clk_in0_ie_val = r[0];
      cfg_pad_clk_in0_oe_en = r[1]; cfg_pad_clk_in0_oe_val = r[2];
      cfg_pad_clk_in1_ie_en = r[3]; cfg_pad_clk_in1_ie_val = r[4];
      cfg_pad_clk_in1_oe_en = r[5]; cfg_pad_clk_in1_oe_val = r[6];
      cfg_pad_clk_in2_ie_en = r[7]; cfg_pad_clk_in2_ie_val = r[8];
      cfg_pad_clk_in2_oe_en = r[9]; cfg_pad_clk_in2_oe_val = r[10];
      cfg_pad_ua_pull = r[12:11]; cfg_pad_ub_pull = r[14:13];
      cfg_pad_ua_ds = r[16:15]; cfg_pad_ub_ds = r[18:17];
      cfg_pad_i2c0_sda_pull = r[20:19]; cfg_pad_i2c0_sda_ds = r[22:21];
      cfg_pad_i2c1_sda_pull = r[24:23]; cfg_pad_i2c1_sda_ds = r[26:25];
      cfg_pad_ana_pull = r[28:27]; cfg_pad_ana_ds = r[30:29];
      next_save = r[31];

      r = $random(seed);
      cfg_pad_me_pull = r[1:0]; cfg_pad_me_ds = r[3:2];
      cfg_pad_clk_out_pull = r[5:4]; cfg_pad_clk_out_ds = r[7:6];
      cfg_pad_clk_in0_pull = r[9:8]; cfg_pad_clk_in0_ds = r[11:10];
      cfg_pad_clk_in1_pull = r[13:12]; cfg_pad_clk_in1_ds = r[15:14];
      cfg_pad_clk_in2_pull = r[17:16]; cfg_pad_clk_in2_ds = r[19:18];
      cfg_pad_ua_smt = r[20]; cfg_pad_ua_sr = r[21];
      cfg_pad_ub_smt = r[22]; cfg_pad_ub_sr = r[23];
      cfg_pad_i2c0_sda_smt = r[24]; cfg_pad_i2c0_sda_sr = r[25];
      cfg_pad_me_smt = r[26]; cfg_pad_me_sr = r[27];
      cfg_pad_clk_out_smt = r[28]; cfg_pad_clk_out_sr = r[29];
      cfg_pad_clk_in0_smt = r[30]; cfg_pad_clk_in0_sr = r[31];
      cfg_pad_clk_in1_smt = r[0]; cfg_pad_clk_in1_sr = r[1];
      cfg_pad_clk_in2_smt = r[2]; cfg_pad_clk_in2_sr = r[3];

      // Stage 1: settle core data & cfg; capture transparent state before gate changes
      #1;
      if (!(pmu_save_main || pad_i2c1_sda_soft_hold)) begin
        prev_o  = pad_i2c1_sda_p_o;
        prev_oe = pad_i2c1_sda_p_oe;
        prev_ie = pad_i2c1_sda_p_ie;
      end

      // Stage 2: update DFT and hold; capture transparent state before pmu_save_main
      dft_iddq_mode = next_iddq;
      dft_scan_mode = next_scan;
      dft_atb_mode  = next_atb;
      main_pad_hold = next_hold;
      #1;
      if (!(pmu_save_main || pad_i2c1_sda_soft_hold)) begin
        prev_o  = pad_i2c1_sda_p_o;
        prev_oe = pad_i2c1_sda_p_oe;
        prev_ie = pad_i2c1_sda_p_ie;
      end

      // Stage 3: update pmu_save_main and verify full retention/transparency invariant
      pmu_save_main = next_save;
      #1;
      clk = ~clk;
      #1;

      // S1-S4: generated safety invariant checker (sampled after combinational settle)
      u_chk.check_all();

      // pinmux_ret_aon behavioral invariant (checked against pre-gate cached state)
      if (pmu_save_main || pad_i2c1_sda_soft_hold) begin
        if (pad_i2c1_sda_r_o !== prev_o) $fatal(1, "[PINMUX_INV_FAIL] ret_aon O hold mismatch");
        if (pad_i2c1_sda_r_oe !== prev_oe) $fatal(1, "[PINMUX_INV_FAIL] ret_aon OE hold mismatch");
        if (pad_i2c1_sda_r_ie !== prev_ie) $fatal(1, "[PINMUX_INV_FAIL] ret_aon IE hold mismatch");
      end else begin
        if (pad_i2c1_sda_r_o !== pad_i2c1_sda_p_o) $fatal(1, "[PINMUX_INV_FAIL] ret_aon O transparent mismatch");
        if (pad_i2c1_sda_r_oe !== pad_i2c1_sda_p_oe) $fatal(1, "[PINMUX_INV_FAIL] ret_aon OE transparent mismatch");
        if (pad_i2c1_sda_r_ie !== pad_i2c1_sda_p_ie) $fatal(1, "[PINMUX_INV_FAIL] ret_aon IE transparent mismatch");
        prev_o  = pad_i2c1_sda_p_o;
        prev_oe = pad_i2c1_sda_p_oe;
        prev_ie = pad_i2c1_sda_p_ie;
      end

      // Coverage tracking
      if (main_pad_hold && !dft_iddq_mode && !dft_scan_mode && !dft_atb_mode && cfg_pad_ua_slp == 3'd1) cnt_tie0 = cnt_tie0 + 1;
      if (main_pad_hold && !dft_iddq_mode && !dft_scan_mode && !dft_atb_mode && cfg_pad_ua_slp == 3'd2) cnt_tie1 = cnt_tie1 + 1;
      if (main_pad_hold && !dft_iddq_mode && !dft_scan_mode && !dft_atb_mode && cfg_pad_ua_slp == 3'd3) cnt_highz = cnt_highz + 1;
      if (main_pad_hold && !dft_iddq_mode && !dft_scan_mode && !dft_atb_mode && cfg_pad_ua_slp == 3'd4) cnt_keep = cnt_keep + 1;
      if (dft_iddq_mode) cnt_iddq = cnt_iddq + 1;
      if (!dft_iddq_mode && dft_scan_mode) cnt_scan = cnt_scan + 1;
      if (!dft_iddq_mode && !dft_scan_mode && dft_atb_mode) cnt_atb = cnt_atb + 1;
      if (pad_ana_p_ana) cnt_ana = cnt_ana + 1;
      if (pad_i2c0_sda_p_vod) cnt_vod = cnt_vod + 1;
      if (pad_i2c1_sda_soft_hold) cnt_soft_hold = cnt_soft_hold + 1;
      if (cfg_inmux_clk_sel == 2'd3) cnt_clk_oob = cnt_clk_oob + 1;
      if (pmu_save_main) cnt_pmu_save = cnt_pmu_save + 1;

      // S5: IN_MUX input qualification gating (UART0_RX Idle_Val=1)
      if (!cfg_inmux_uart_sel && (cfg_pad_ua_fs != 4'd1 || pad_ua_c_iso || !pad_ua_p_ie)) begin
        if (pin_uart0_rx_i !== 1'b1) $fatal(1, "[PINMUX_INV_FAIL] S5 violation on UART0_RX src A");
      end
      if (cfg_inmux_uart_sel && (cfg_pad_ub_fs != 4'd0 || pad_ub_c_iso || !pad_ub_p_ie)) begin
        if (pin_uart0_rx_i !== 1'b1) $fatal(1, "[PINMUX_INV_FAIL] S5 violation on UART0_RX src B");
      end

      // S6: Virtual OD never strongly drives high
      if (pad_i2c0_sda_p_vod) begin
        if (u_padring.pad_i2c0_sda_cell_oe && u_padring.pad_i2c0_sda_cell_i)
          $fatal(1, "[PINMUX_INV_FAIL] S6 violation: virtual OD drove strong high");
        if (pad_i2c0_sda_p_o && u_padring.pad_i2c0_sda_cell_oe)
          $fatal(1, "[PINMUX_INV_FAIL] S6 violation: virtual OD OE active while pad_o=1");
      end

      // S7: Clock OOB zero leakage (3 sources -> sel=2'd3 is OOB!)
      if (cfg_pad_clk_out_fs > 4'd1) begin
        if (pad_clk_out_c_o !== 1'b0) $fatal(1, "[PINMUX_INV_FAIL] S7 violation on CLK_OUT OOB");
      end
      if (cfg_inmux_clk_sel == 2'd0 && (cfg_pad_clk_in0_fs != 4'd0 || pad_clk_in0_c_iso || !pad_clk_in0_p_ie)) begin
        if (pin_clk_in_i !== 1'b0) $fatal(1, "[PINMUX_INV_FAIL] S7 violation on CLK_IN src 0");
      end
      if (cfg_inmux_clk_sel == 2'd1 && (cfg_pad_clk_in1_fs != 4'd1 || pad_clk_in1_c_iso || !pad_clk_in1_p_ie)) begin
        if (pin_clk_in_i !== 1'b0) $fatal(1, "[PINMUX_INV_FAIL] S7 violation on CLK_IN src 1");
      end
      if (cfg_inmux_clk_sel == 2'd2 && (cfg_pad_clk_in2_fs != 4'd1 || pad_clk_in2_c_iso || !pad_clk_in2_p_ie)) begin
        if (pin_clk_in_i !== 1'b0) $fatal(1, "[PINMUX_INV_FAIL] S7 violation on CLK_IN src 2");
      end
      if (cfg_inmux_clk_sel == 2'd3) begin
        if (pin_clk_in_i !== 1'b0) $fatal(1, "[PINMUX_INV_FAIL] S7 violation on CLK_IN OOB sel=3");
      end
    end

    if (cnt_tie0 <= 100 || cnt_tie1 <= 100 || cnt_highz <= 100 || cnt_keep <= 100 ||
        cnt_iddq <= 100 || cnt_scan <= 100 || cnt_atb <= 100 ||
        cnt_ana <= 100 || cnt_vod <= 100 || cnt_soft_hold <= 100 || cnt_clk_oob <= 100 || cnt_pmu_save <= 100) begin
      $fatal(1, "[PINMUX_COV_FAIL] tie0=%0d tie1=%0d highz=%0d keep=%0d iddq=%0d scan=%0d atb=%0d ana=%0d vod=%0d sh=%0d clkoob=%0d save=%0d",
             cnt_tie0, cnt_tie1, cnt_highz, cnt_keep, cnt_iddq, cnt_scan, cnt_atb, cnt_ana, cnt_vod, cnt_soft_hold, cnt_clk_oob, cnt_pmu_save);
    end

    $display("HW_INVARIANTS_20K_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )


def _run_sim(tmp_path: Path, out: Path, dft_override: Path | None = None) -> subprocess.CompletedProcess[str]:
    stubs = tmp_path / "stubs.sv"
    stubs.write_text(STUBS_SV, encoding="utf-8")
    tb = tmp_path / "tb_hw_inv.sv"
    _write_random_tb(tb)
    vvp_bin = tmp_path / "tb_hw_inv.vvp"
    dft_sv = dft_override if dft_override is not None else (out / "rtl" / "dft_pad_bypass_main.sv")
    cmd_c = [
        "iverilog",
        "-g2012",
        "-o",
        str(vvp_bin),
        str(stubs),
        str(out / "rtl" / "pinmux_pkg.sv"),
        str(out / "rtl" / "pinmux_core_main.sv"),
        str(dft_sv),
        str(out / "rtl" / "pinmux_ret_aon.sv"),
        str(out / "rtl" / "padring_asic.sv"),
        str(out / "verify" / "pinmux_safety_assertions.sv"),
        str(tb),
    ]
    c_proc = subprocess.run(cmd_c, capture_output=True, text=True)
    assert c_proc.returncode == 0, f"iverilog compile failed:\n{c_proc.stderr}"
    return subprocess.run(["vvp", str(vvp_bin)], capture_output=True, text=True)


@pytest.mark.skipif(shutil.which("iverilog") is None or shutil.which("vvp") is None, reason="iverilog not installed")
def test_hardware_invariants_20k_random_sim(tmp_path: Path) -> None:
    """20,000-cycle fixed-seed random simulation verifying S1-S7 + strict Verilator lint."""
    spec = _build_hw_inv_spec(tmp_path / "hw_inv.xlsx")
    out = tmp_path / "out"
    runner = CliRunner()
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "all", "--strict"],
    )
    assert res.exit_code == 0, res.output

    if shutil.which("verilator"):
        stubs = tmp_path / "stubs_vlt.sv"
        stubs.write_text(STUBS_SV, encoding="utf-8")
        vlt = tmp_path / "strict.vlt"
        vlt.write_text(
            "`verilator_config\n"
            'lint_off -rule UNUSEDSIGNAL -file "*/stubs_vlt.sv"\n'
            'lint_off -rule UNDRIVEN -file "*/stubs_vlt.sv"\n',
            encoding="utf-8",
        )
        sv_files = [*sorted((out / "rtl").glob("*.sv")), out / "verify" / "pinmux_safety_assertions.sv"]
        v_proc = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-Wno-DECLFILENAME",
                "-Wno-MULTITOP",
                str(vlt),
                str(stubs),
                *[str(p) for p in sv_files],
            ],
            capture_output=True,
            text=True,
        )
        assert v_proc.returncode == 0, f"Verilator strict lint failed:\n{v_proc.stdout}\n{v_proc.stderr}"

        v_formal = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-DFORMAL",
                "-Wno-DECLFILENAME",
                "-Wno-MULTITOP",
                str(out / "verify" / "pinmux_safety_assertions.sv"),
            ],
            capture_output=True,
            text=True,
        )
        assert v_formal.returncode == 0, f"Verilator -DFORMAL lint failed:\n{v_formal.stdout}\n{v_formal.stderr}"

    r_proc = _run_sim(tmp_path, out)
    assert r_proc.returncode == 0 and "HW_INVARIANTS_20K_PASS" in r_proc.stdout, r_proc.stdout + r_proc.stderr


@pytest.mark.skipif(shutil.which("iverilog") is None or shutil.which("vvp") is None, reason="iverilog not installed")
def test_hardware_invariants_mutation_kill(tmp_path: Path) -> None:
    """Injecting a single-point S1 fault (dropping pre_in_iso=1 in HIGHZ) must be caught by S1 assertion."""
    spec = _build_hw_inv_spec(tmp_path / "hw_inv_mut.xlsx")
    out = tmp_path / "out_mut"
    runner = CliRunner()
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "all", "--strict"],
    )
    assert res.exit_code == 0, res.output

    orig_dft = (out / "rtl" / "dft_pad_bypass_main.sv").read_text(encoding="utf-8")
    mutated = orig_dft.replace("pad_ua_pre_in_iso = 1'b1; end // HIGHZ", "end // HIGHZ", 1)
    assert mutated != orig_dft, "Mutation target not found in dft_pad_bypass_main.sv"
    mut_path = tmp_path / "dft_pad_bypass_main_mut.sv"
    mut_path.write_text(mutated, encoding="utf-8")

    r_proc = _run_sim(tmp_path, out, dft_override=mut_path)
    assert r_proc.returncode != 0
    assert "PINMUX_INV_FAIL" in (r_proc.stdout + r_proc.stderr)
    assert "S1 violation" in (r_proc.stdout + r_proc.stderr)
