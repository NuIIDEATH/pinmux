"""Regression tests for all P0/P1/P2 audit remediation fixes (Phase 1-5)."""

from __future__ import annotations

import csv
import re
import shutil
import subprocess
from pathlib import Path

import openpyxl
import pytest
import yaml
from click.testing import CliRunner
from systemrdl import RDLCompiler
from systemrdl.node import RegNode

from pinmux_gen.cli import main
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import (
    DFT_MODES_COLS,
    DFT_PINMAP_COLS,
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
    TIMING_COLS,
)
from pinmux_gen.utils import extract_expr_identifiers, extract_expr_polarities
from tests._stubs import STUBS_SV

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"


def _make_workbook(
    out_path: Path,
    globals_list: list[tuple[str, object]],
    banks: list[list[object]],
    signals: list[list[object]],
    pins: list[list[object]],
    dft_modes: list[list[object]] | None = None,
    dft_pinmap: list[list[object]] | None = None,
    timing: list[list[object]] | None = None,
) -> Path:
    wb = openpyxl.Workbook()
    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    for k, v in globals_list:
        ws_g.append([k, v, ""])

    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append(IO_BANKS_COLS)
    for r in banks:
        ws_b.append(r)

    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    for r in signals:
        ws_s.append(r)

    ws_dm = wb.create_sheet("03_DftModes")
    ws_dm.append(DFT_MODES_COLS)
    for r in dft_modes or []:
        ws_dm.append(r)

    ws_dp = wb.create_sheet("04_DftPinMap")
    ws_dp.append(DFT_PINMAP_COLS)
    for r in dft_pinmap or []:
        ws_dp.append(r)

    ws_tm = wb.create_sheet("06_TimingModes")
    ws_tm.append(TIMING_COLS)
    for r in timing or []:
        ws_tm.append(r)

    ws_p = wb.create_sheet("01_PinList")
    ws_p.append(PINLIST_COLS)
    for r in pins:
        ws_p.append(r)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


def _base_globals(**overrides: object) -> list[tuple[str, object]]:
    g: dict[str, object] = {
        "chip_name": "audit_soc",
        "max_func_num": 8,
        "split_by_domain": "true",
        "split_by_side": "false",
        "pkg_style": "wire_bond_single",
        "pg_in_rtl": "true",
        "dft_bypass_gen": "rtl_mux",
        "default_oe_pol": "high",
        "reg_addr_step": "0x4",
    }
    g.update(overrides)
    return list(g.items())


def _pin_row(
    order: int,
    name: str,
    kind: str = "DIGITAL",
    ball: str = "",
    side: str = "N",
    bank: str = "BANK0",
    domain: str = "MAIN",
    csr_grp: str = "MAIN",
    cell: str = "GPIO_1V8_BI",
    rst_func: object = "0",
    pull: str = "PD",
    ds: str = "4mA",
    sleep: str = "NONE",
    hold: str = "",
    ana_sig: str = "",
    diff: str = "",
    funcs: list[str] | None = None,
    rst_ie: object = "AUTO",
    rst_oe: object = "AUTO",
    smt: int = 0,
    rst_ana: int | None = None,
) -> list[object]:
    f = (funcs or []) + [""] * 8
    ana_val: object = rst_ana if rst_ana is not None else (0 if kind == "ANA_MIXED" else "")
    return [
        order,
        name,
        kind,
        ball,
        side,
        "OUTER",
        "",
        bank,
        domain,
        csr_grp,
        "1.8V",
        cell,
        "",
        rst_func,
        pull,
        ds,
        smt,
        "SLOW",
        rst_ie,
        rst_oe,
        sleep,
        hold,
        ana_sig,
        ana_val,
        "",
        diff,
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


def _verilator_strict_lint(tmp_path: Path, sv_files: list[Path]) -> None:
    stubs = tmp_path / "stubs.sv"
    stubs.write_text(STUBS_SV, encoding="utf-8")
    vlt = tmp_path / "strict.vlt"
    vlt.write_text(
        "`verilator_config\n"
        'lint_off -rule UNUSEDSIGNAL -file "*/stubs.sv"\n'
        'lint_off -rule UNDRIVEN -file "*/stubs.sv"\n',
        encoding="utf-8",
    )
    cmd = [
        "verilator",
        "--lint-only",
        "-Wall",
        "-Wno-DECLFILENAME",
        "-Wno-MULTITOP",
        str(vlt),
        str(stubs),
        *[str(p) for p in sv_files],
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, f"Verilator strict lint failed:\n{proc.stdout}\n{proc.stderr}"


# =========================================================================
# 1. split_by_domain = false end-to-end + strict Verilator
# =========================================================================


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_split_by_domain_false_end_to_end(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "flat_dom.xlsx",
        _base_globals(split_by_domain="false"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "PRI_ORDER", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_A",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[0]", "UART0_RX"],
            ),
            _pin_row(
                5,
                "PAD_B",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "AON",
                "AON",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[1]", "UART0_RX"],
            ),
        ],
        [["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"]],
        [["SCAN", "PAD_A", "SCAN_IN", "dft_scan_in0", ""]],
    )
    out = tmp_path / "out_flat"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl,csr,manifest"]
    )
    assert res.exit_code == 0, res.output
    core_sv = out / "rtl" / "pinmux_core.sv"
    dft_sv = out / "rtl" / "dft_pad_bypass.sv"
    assert core_sv.is_file() and dft_sv.is_file()
    core_txt = core_sv.read_text(encoding="utf-8")
    assert "pad_a_core_o" in core_txt and "pad_b_core_o" in core_txt
    _verilator_strict_lint(tmp_path, sorted((out / "rtl").glob("*.sv")))


# =========================================================================
# 2. Omit --reg-layout on CLI lint & gen + PeakRDL compile
# =========================================================================


def test_cli_omit_reg_layout_defaults_and_rdl(tmp_path: Path) -> None:
    spec = tmp_path / "smoke.xlsx"
    out = tmp_path / "out_default_rl"
    runner = CliRunner()
    r0 = runner.invoke(main, ["init-excel", "--tech", str(ASIC_TECH), "--out", str(spec), "--with-examples", "--force"])
    assert r0.exit_code == 0, r0.output
    r1 = runner.invoke(main, ["lint", "--spec", str(spec), "--tech", str(ASIC_TECH), "--strict"])
    assert r1.exit_code == 0, r1.output
    r2 = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "all", "--strict"]
    )
    assert r2.exit_code == 0, r2.output
    rdls = sorted((out / "csr").glob("*.rdl"))
    assert rdls
    for rdl_file in rdls:
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl_file))
        root = rdlc.elaborate()
        regs = [n for n in root.top.descendants() if isinstance(n, RegNode)]
        assert regs
        for reg in regs:
            assert list(reg.fields()), f"Empty register {reg.inst_name}"


# =========================================================================
# 3. PRI_ORDER IN_MUX simulation
# =========================================================================


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_pri_order_in_mux_simulation(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "pri.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "PRI_ORDER", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_A",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "1",
                funcs=["GPIO0[0]", "UART0_RX"],
            ),
            _pin_row(
                5,
                "PAD_B",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[1]", "UART0_RX"],
            ),
        ],
    )
    out = tmp_path / "out_pri"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    tb = tmp_path / "tb_pri.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_pri;
  logic [3:0] fs_a = 4'd1, fs_b = 4'd1;
  logic c_a = 1'b1, c_b = 1'b0;
  logic rx_i;
  pinmux_core_main u_dut (
    .cfg_pad_a_func_sel(fs_a), .cfg_pad_a_pull(2'd0), .cfg_pad_a_ds(2'd0), .cfg_pad_a_smt(1'b0), .cfg_pad_a_sr(1'b0),
    .cfg_pad_a_ie_ovr_en(1'b0), .cfg_pad_a_ie_ovr_val(1'b0), .cfg_pad_a_oe_ovr_en(1'b0), .cfg_pad_a_oe_ovr_val(1'b0),
    .cfg_pad_b_func_sel(fs_b), .cfg_pad_b_pull(2'd0), .cfg_pad_b_ds(2'd0), .cfg_pad_b_smt(1'b0), .cfg_pad_b_sr(1'b0),
    .cfg_pad_b_ie_ovr_en(1'b0), .cfg_pad_b_ie_ovr_val(1'b0), .cfg_pad_b_oe_ovr_en(1'b0), .cfg_pad_b_oe_ovr_val(1'b0),
    .pin_uart0_rx_i(rx_i),
    .pin_gpio0_0_o(1'b0), .pin_gpio0_0_i(), .pin_gpio0_0_oe(1'b0),
    .pin_gpio0_1_o(1'b0), .pin_gpio0_1_i(), .pin_gpio0_1_oe(1'b0),
    .pad_a_core_o(), .pad_a_core_c(c_a), .pad_a_core_oe(), .pad_a_core_ie(), .pad_a_core_od_en(), .pad_a_core_virt_od_en(),
    .pad_a_core_ana_en(), .pad_a_core_pull(), .pad_a_core_ds(), .pad_a_core_smt(), .pad_a_core_sr(), .pad_a_core_sleep_mode(), .pad_a_core_in_iso(1'b0),
    .pad_b_core_o(), .pad_b_core_c(c_b), .pad_b_core_oe(), .pad_b_core_ie(), .pad_b_core_od_en(), .pad_b_core_virt_od_en(),
    .pad_b_core_ana_en(), .pad_b_core_pull(), .pad_b_core_ds(), .pad_b_core_smt(), .pad_b_core_sr(), .pad_b_core_sleep_mode(), .pad_b_core_in_iso(1'b0)
  );
  initial begin
    #1;
    // Both selected: high-priority Pad A (1) MUST win over Pad B (0)
    if (rx_i !== 1'b1) $fatal(1, "PRI_ORDER fail: Pad A=1 should win over Pad B=0, got %b", rx_i);
    // Switch Pad A away -> Pad B (0) takes over
    fs_a = 4'd0; #1;
    if (rx_i !== 1'b0) $fatal(1, "PRI_ORDER fail: Pad B=0 should win when Pad A inactive, got %b", rx_i);
    // Both inactive -> Idle_Val=1
    fs_b = 4'd0; #1;
    if (rx_i !== 1'b1) $fatal(1, "PRI_ORDER fail: Idle_Val=1 expected, got %b", rx_i);
    $display("PRI_ORDER_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "pri.vvp"
    c = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), str(out / "rtl" / "pinmux_core_main.sv"), str(tb)],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "PRI_ORDER_PASS" in r.stdout, r.stdout + r.stderr


# =========================================================================
# 4. CKMUX single-clk+data AND 3-source clock IN_MUX OOB simulation
# =========================================================================


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_ckmux_single_clk_data_and_3src_oob_simulation(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "ckmux.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["CLK_OUT0", "crg", "O", "", "high", "Y", "N", "REG_SEL", "expand"],
            ["CLK_IN", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            # 1 clock + 1 data on muxed pad -> MUST instantiate CKMUX2
            _pin_row(
                4,
                "PAD_CK1",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["CLK_OUT0", "GPIO0[0]"],
            ),
            # 3-source clock IN_MUX (SEL width 2 -> SEL=3 is out-of-range!)
            _pin_row(
                5, "PAD_CI0", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["CLK_IN"]
            ),
            _pin_row(
                6, "PAD_CI1", "DIGITAL", "A3", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["", "CLK_IN"]
            ),
            _pin_row(
                7, "PAD_CI2", "DIGITAL", "A4", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["", "CLK_IN"]
            ),
        ],
    )
    out = tmp_path / "out_ckmux"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output
    core_txt = (out / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "CKMUX2D2BWP30P140 u_ckmux_pad_ck1" in core_txt
    assert "CKMUX2D2BWP30P140 u_ckmux_in_clk_in" in core_txt

    stubs = tmp_path / "stubs.sv"
    stubs.write_text(STUBS_SV, encoding="utf-8")
    tb = tmp_path / "tb_ckmux.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_ckmux;
  logic [3:0] fs_ck1 = 4'd0;
  logic [1:0] in_sel = 2'd0;
  logic clk_out0 = 1'b1, gpio0_o = 1'b0;
  logic ci0 = 1'b1, ci1 = 1'b0, ci2 = 1'b1;
  logic ck1_o, clk_in_i;
  pinmux_core_main u_dut (
    .cfg_pad_ck1_func_sel(fs_ck1), .cfg_pad_ck1_pull(2'd0), .cfg_pad_ck1_ds(2'd0), .cfg_pad_ck1_smt(1'b0), .cfg_pad_ck1_sr(1'b0),
    .cfg_pad_ck1_ie_ovr_en(1'b0), .cfg_pad_ck1_ie_ovr_val(1'b0), .cfg_pad_ck1_oe_ovr_en(1'b0), .cfg_pad_ck1_oe_ovr_val(1'b0),
    .cfg_pad_ci0_pull(2'd0), .cfg_pad_ci0_smt(1'b0), .cfg_pad_ci0_ie_ovr_en(1'b0), .cfg_pad_ci0_ie_ovr_val(1'b0),
    .cfg_pad_ci1_func_sel(4'd1), .cfg_pad_ci1_pull(2'd0), .cfg_pad_ci1_smt(1'b0), .cfg_pad_ci1_ie_ovr_en(1'b0), .cfg_pad_ci1_ie_ovr_val(1'b0),
    .cfg_pad_ci2_func_sel(4'd1), .cfg_pad_ci2_pull(2'd0), .cfg_pad_ci2_smt(1'b0), .cfg_pad_ci2_ie_ovr_en(1'b0), .cfg_pad_ci2_ie_ovr_val(1'b0),
    .cfg_in_mux_clk_in_sel(in_sel),
    .pin_clk_in_i(clk_in_i), .pin_clk_out0_o(clk_out0),
    .pin_gpio0_0_o(gpio0_o), .pin_gpio0_0_i(), .pin_gpio0_0_oe(1'b1),
    .pad_ck1_core_o(ck1_o), .pad_ck1_core_c(1'b0), .pad_ck1_core_oe(), .pad_ck1_core_ie(), .pad_ck1_core_od_en(), .pad_ck1_core_virt_od_en(),
    .pad_ck1_core_ana_en(), .pad_ck1_core_pull(), .pad_ck1_core_ds(), .pad_ck1_core_smt(), .pad_ck1_core_sr(), .pad_ck1_core_sleep_mode(), .pad_ck1_core_in_iso(1'b0),
    .pad_ci0_core_o(), .pad_ci0_core_c(ci0), .pad_ci0_core_oe(), .pad_ci0_core_ie(), .pad_ci0_core_od_en(), .pad_ci0_core_virt_od_en(),
    .pad_ci0_core_ana_en(), .pad_ci0_core_pull(), .pad_ci0_core_ds(), .pad_ci0_core_smt(), .pad_ci0_core_sr(), .pad_ci0_core_sleep_mode(), .pad_ci0_core_in_iso(1'b0),
    .pad_ci1_core_o(), .pad_ci1_core_c(ci1), .pad_ci1_core_oe(), .pad_ci1_core_ie(), .pad_ci1_core_od_en(), .pad_ci1_core_virt_od_en(),
    .pad_ci1_core_ana_en(), .pad_ci1_core_pull(), .pad_ci1_core_ds(), .pad_ci1_core_smt(), .pad_ci1_core_sr(), .pad_ci1_core_sleep_mode(), .pad_ci1_core_in_iso(1'b0),
    .pad_ci2_core_o(), .pad_ci2_core_c(ci2), .pad_ci2_core_oe(), .pad_ci2_core_ie(), .pad_ci2_core_od_en(), .pad_ci2_core_virt_od_en(),
    .pad_ci2_core_ana_en(), .pad_ci2_core_pull(), .pad_ci2_core_ds(), .pad_ci2_core_smt(), .pad_ci2_core_sr(), .pad_ci2_core_sleep_mode(), .pad_ci2_core_in_iso(1'b0)
  );
  initial begin
    #1;
    if (ck1_o !== 1'b1) $fatal(1, "CK1 Func0 fail");
    // Out-of-range FUNC_SEL=7 must NOT leak clk_out0 (must be 0)
    fs_ck1 = 4'd7; #1;
    if (ck1_o !== 1'b0) $fatal(1, "CK1 OOB leak: got %b", ck1_o);
    // 3-source clock IN_MUX: SEL=0 -> ci0 (1); SEL=3 (OOB) -> Idle_Val (0), NOT ci0!
    in_sel = 2'd0; #1;
    if (clk_in_i !== 1'b1) $fatal(1, "CLK_IN SEL=0 fail");
    in_sel = 2'd3; #1;
    if (clk_in_i !== 1'b0) $fatal(1, "CLK_IN OOB SEL=3 leaked I0! got %b", clk_in_i);
    $display("CKMUX_OOB_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "ckmux.vvp"
    c = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), str(stubs), str(out / "rtl" / "pinmux_core_main.sv"), str(tb)],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "CKMUX_OOB_PASS" in r.stdout, r.stdout + r.stderr


# =========================================================================
# 5. split_by_side = true cross-side POC & pg_in_rtl = false strict Verilator
# =========================================================================


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
@pytest.mark.parametrize("pg_in_rtl", ["true", "false"])
def test_split_by_side_cross_side_poc_and_pg_in_rtl(tmp_path: Path, pg_in_rtl: str) -> None:
    spec = _make_workbook(
        tmp_path / f"poc_{pg_in_rtl}.xlsx",
        _base_globals(split_by_side="true", pg_in_rtl=pg_in_rtl),
        [["BANK0_1V8", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0_1V8", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0_1V8", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0_1V8", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4, "PAD_N0", "DIGITAL", "N1", "N", "BANK0_1V8", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
            _pin_row(
                5, "PAD_E0", "DIGITAL", "E1", "E", "BANK0_1V8", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
        ],
    )
    out = tmp_path / f"out_poc_{pg_in_rtl}"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    padring_txt = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    padring_n_txt = (out / "rtl" / "padring_asic_n.sv").read_text(encoding="utf-8")
    padring_e_txt = (out / "rtl" / "padring_asic_e.sv").read_text(encoding="utf-8")
    if pg_in_rtl == "true":
        assert "wire bank0_1v8_poc_h;" in padring_txt
        assert "output wire" in padring_n_txt and "bank0_1v8_poc_h" in padring_n_txt
        assert "input  wire" in padring_e_txt and "bank0_1v8_poc_h" in padring_e_txt
    else:
        assert "input  wire        bank0_1v8_poc_h" in padring_txt
    _verilator_strict_lint(tmp_path, sorted((out / "rtl").glob("*.sv")))


# =========================================================================
# 6. Compound Enable_Expr & multi-pad shared dft_sig simulation
# =========================================================================


@pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("verilator") is None, reason="iverilog/verilator not installed"
)
def test_compound_enable_expr_and_shared_dft_sig_simulation(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "dft_expr.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(4, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
            _pin_row(5, "PAD_B", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]),
        ],
        [
            ["SCAN_HI", 90, "dft_en & scan_sel", "OE0_IE0_KEEP_PULL", "Y"],
            ["SCAN_LO", 70, "dft_en & ~scan_sel", "OE0_IE0_KEEP_PULL", "Y"],
        ],
        [
            ["SCAN_HI", "PAD_A", "SCAN_IN", "dft_scan_in0", ""],
            ["SCAN_LO", "PAD_B", "SCAN_IN", "dft_scan_in0", ""],
        ],
    )
    out = tmp_path / "out_dft"
    runner = CliRunner()
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl,sdc", "--strict"],
    )
    assert res.exit_code == 0, res.output

    dft_txt = (out / "rtl" / "dft_pad_bypass_main.sv").read_text(encoding="utf-8")
    assert "input  logic       dft_en," in dft_txt
    assert "input  logic       scan_sel," in dft_txt
    assert "if (dft_en & scan_sel)" in dft_txt
    assert "else if (dft_en & ~scan_sel)" in dft_txt
    _verilator_strict_lint(tmp_path, sorted((out / "rtl").glob("*.sv")))

    tb = tmp_path / "tb_dft.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_dft;
  logic dft_en = 1'b0, scan_sel = 1'b0;
  logic dft_scan_in0;
  dft_pad_bypass_main u_dut (
    .dft_en(dft_en), .scan_sel(scan_sel),
    .dft_scan_in0(dft_scan_in0),
    .pad_a_core_o(1'b0), .pad_a_core_c(), .pad_a_core_oe(1'b0), .pad_a_core_ie(1'b0), .pad_a_core_od_en(1'b0), .pad_a_core_virt_od_en(1'b0),
    .pad_a_core_ana_en(1'b0), .pad_a_core_pull(2'd0), .pad_a_core_ds(3'd0), .pad_a_core_smt(1'b0), .pad_a_core_sr(1'b0), .pad_a_core_sleep_mode(3'd0), .pad_a_core_in_iso(),
    .pad_a_pad_o(), .pad_a_pad_c(1'b1), .pad_a_pad_oe(), .pad_a_pad_ie(), .pad_a_pad_od_en(), .pad_a_pad_virt_od_en(),
    .pad_a_pad_ana_en(), .pad_a_pad_pull(), .pad_a_pad_ds(), .pad_a_pad_smt(), .pad_a_pad_sr(), .pad_a_pad_hold_en(),
    .pad_b_core_o(1'b0), .pad_b_core_c(), .pad_b_core_oe(1'b0), .pad_b_core_ie(1'b0), .pad_b_core_od_en(1'b0), .pad_b_core_virt_od_en(1'b0),
    .pad_b_core_ana_en(1'b0), .pad_b_core_pull(2'd0), .pad_b_core_ds(3'd0), .pad_b_core_smt(1'b0), .pad_b_core_sr(1'b0), .pad_b_core_sleep_mode(3'd0), .pad_b_core_in_iso(),
    .pad_b_pad_o(), .pad_b_pad_c(1'b0), .pad_b_pad_oe(), .pad_b_pad_ie(), .pad_b_pad_od_en(), .pad_b_pad_virt_od_en(),
    .pad_b_pad_ana_en(), .pad_b_pad_pull(), .pad_b_pad_ds(), .pad_b_pad_smt(), .pad_b_pad_sr(), .pad_b_pad_hold_en()
  );
  initial begin
    dft_en = 1'b1; scan_sel = 1'b1; #1;
    if (dft_scan_in0 !== 1'b1) $fatal(1, "SCAN_HI should pick PAD_A (1)");
    scan_sel = 1'b0; #1;
    if (dft_scan_in0 !== 1'b0) $fatal(1, "SCAN_LO should pick PAD_B (0)");
    $display("DFT_SHARED_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "dft.vvp"
    c = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), str(out / "rtl" / "dft_pad_bypass_main.sv"), str(tb)],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "DFT_SHARED_PASS" in r.stdout, r.stdout + r.stderr


# =========================================================================
# 7. Dynamic SLEEP_MODE + RTE pad_hold_en + DFT penetration simulation
# =========================================================================


@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_dynamic_sleep_mode_rte_and_dft_penetration_simulation(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "sleep.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_S",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
        ],
        [
            ["IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"],
            ["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"],
        ],
    )
    out = tmp_path / "out_sleep"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    tb = tmp_path / "tb_sleep.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_sleep;
  logic [2:0] sleep_mode = 3'd1;
  logic hold = 1'b1, iddq = 1'b0, scan = 1'b0;
  logic po, poe, pie, phold;
  dft_pad_bypass_main u_dut (
    .dft_iddq_mode(iddq), .dft_scan_mode(scan),
    .main_pad_hold(hold),
    .pad_s_core_o(1'b0), .pad_s_core_c(), .pad_s_core_oe(1'b0), .pad_s_core_ie(1'b1),
    .pad_s_core_od_en(1'b0), .pad_s_core_virt_od_en(1'b0), .pad_s_core_ana_en(1'b0),
    .pad_s_core_pull(2'd1), .pad_s_core_ds(3'd1), .pad_s_core_smt(1'b0), .pad_s_core_sr(1'b0),
    .pad_s_core_sleep_mode(sleep_mode), .pad_s_core_in_iso(),
    .pad_s_pad_o(po), .pad_s_pad_c(1'b0), .pad_s_pad_oe(poe), .pad_s_pad_ie(pie),
    .pad_s_pad_od_en(), .pad_s_pad_virt_od_en(), .pad_s_pad_ana_en(),
    .pad_s_pad_pull(), .pad_s_pad_ds(), .pad_s_pad_smt(), .pad_s_pad_sr(),
    .pad_s_pad_hold_en(phold)
  );
  initial begin
    // TIE0 (1): o=0, oe=1, hold_en=0
    sleep_mode = 3'd1; #1;
    if (po !== 1'b0 || poe !== 1'b1 || phold !== 1'b0) $fatal(1, "TIE0 fail");
    // TIE1 (2): o=1, oe=1, hold_en=0
    sleep_mode = 3'd2; #1;
    if (po !== 1'b1 || poe !== 1'b1 || phold !== 1'b0) $fatal(1, "TIE1 fail");
    // HIGHZ (3): oe=0, ie=0, hold_en=0
    sleep_mode = 3'd3; #1;
    if (poe !== 1'b0 || pie !== 1'b0 || phold !== 1'b0) $fatal(1, "HIGHZ fail");
    // KEEP (4): hold_en=1
    sleep_mode = 3'd4; #1;
    if (phold !== 1'b1) $fatal(1, "KEEP hold_en should be 1");
    // SCAN penetrates KEEP -> hold_en=0
    scan = 1'b1; #1;
    if (phold !== 1'b0) $fatal(1, "SCAN must force hold_en=0");
    // IDDQ penetrates KEEP -> hold_en=0
    scan = 1'b0; iddq = 1'b1; #1;
    if (phold !== 1'b0) $fatal(1, "IDDQ must force hold_en=0");
    $display("SLEEP_RTE_DFT_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "sleep.vvp"
    c = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), str(out / "rtl" / "dft_pad_bypass_main.sv"), str(tb)],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "SLEEP_RTE_DFT_PASS" in r.stdout, r.stdout + r.stderr


# =========================================================================
# 8. Hardened diff-pkg checks
# =========================================================================


def test_pkg_diff_hardened_checks(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "pkg.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(4, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
            _pin_row(5, "PAD_B", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]),
            _pin_row(
                6,
                "PAD_DP",
                "ANA_DIRECT",
                "A3",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dp",
                diff="USB_D",
            ),
            _pin_row(
                7,
                "PAD_DM",
                "ANA_DIRECT",
                "A4",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dm",
                diff="USB_D",
            ),
        ],
    )
    out = tmp_path / "out_pkg"
    runner = CliRunner()
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(spec),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out),
                "--targets",
                "pkg_pcb",
                "--strict",
            ],
        ).exit_code
        == 0
    )

    pinmap = out / "pkg_pcb" / "pkg_pinmap.csv"
    with pinmap.open("r", encoding="utf-8", newline="") as fh:
        base_rows = list(csv.DictReader(fh))
        fnames = list(base_rows[0].keys())

    def _write_csv(name: str, rows: list[dict[str, str]], fields: list[str] = fnames) -> Path:
        p = tmp_path / name
        with p.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        return p

    # a) Minimal CSV (only Pad_Name, Ball_No) with legal swap -> PASS
    min_rows = [{"Pad_Name": r["Pad_Name"], "Ball_No": r["Ball_No"]} for r in base_rows]
    min_rows[2]["Ball_No"], min_rows[3]["Ball_No"] = min_rows[3]["Ball_No"], min_rows[2]["Ball_No"]
    r_min = runner.invoke(
        main,
        [
            "diff-pkg",
            "--spec",
            str(spec),
            "--returned",
            str(_write_csv("min.csv", min_rows, ["Pad_Name", "Ball_No"])),
            "--tech",
            str(ASIC_TECH),
        ],
    )
    assert r_min.exit_code == 0, r_min.output

    # b) Duplicate Ball_No -> FAIL
    dup_b = [dict(r) for r in base_rows]
    dup_b[3]["Ball_No"] = dup_b[2]["Ball_No"]
    r_db = runner.invoke(
        main,
        ["diff-pkg", "--spec", str(spec), "--returned", str(_write_csv("dup_b.csv", dup_b)), "--tech", str(ASIC_TECH)],
    )
    assert r_db.exit_code != 0 and "Duplicate Ball_No" in r_db.output

    # c) Duplicate Pad_Name -> FAIL
    dup_p = [dict(r) for r in base_rows] + [dict(base_rows[2])]
    r_dp = runner.invoke(
        main,
        ["diff-pkg", "--spec", str(spec), "--returned", str(_write_csv("dup_p.csv", dup_p)), "--tech", str(ASIC_TECH)],
    )
    assert r_dp.exit_code != 0 and "Duplicate Pad_Name" in r_dp.output

    # d) Cleared IO_Bank -> FAIL
    clr_b = [dict(r) for r in base_rows]
    clr_b[2]["IO_Bank"] = ""
    r_cb = runner.invoke(
        main,
        ["diff-pkg", "--spec", str(spec), "--returned", str(_write_csv("clr_b.csv", clr_b)), "--tech", str(ASIC_TECH)],
    )
    assert r_cb.exit_code != 0 and "IO_Bank" in r_cb.output

    # e) Non-adjacent Diff_Pair Ring_Order -> FAIL (insert PAD_B between PAD_DP and PAD_DM)
    non_adj = [dict(r) for r in base_rows]
    for r in non_adj:
        if r["Pad_Name"] == "PAD_B":
            r["Ring_Order"] = "8"
        elif r["Pad_Name"] == "PAD_DM":
            r["Ring_Order"] = "9"
    r_na = runner.invoke(
        main,
        [
            "diff-pkg",
            "--spec",
            str(spec),
            "--returned",
            str(_write_csv("non_adj.csv", non_adj)),
            "--tech",
            str(ASIC_TECH),
        ],
    )
    assert r_na.exit_code != 0 and "not adjacent" in r_na.output


# =========================================================================
# 9. All new Linter rules + Manifest no-ghosts + --csr-tech isomorphism
# =========================================================================


def test_new_linter_rules_manifest_and_csr_tech_isomorphism(tmp_path: Path) -> None:
    runner = CliRunner()

    # 9a. E_DOMAIN_MISSING
    s_dom = _make_workbook(
        tmp_path / "e_dom.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [_pin_row(1, "PAD_NODOM", "DIGITAL", "A1", "N", "BANK0", "", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"])],
    )
    assert any(i.code == "E_DOMAIN_MISSING" for i in lint_ir(parse_spec(s_dom, ASIC_TECH)).errors)

    # 9b. E_ENUM_INVALID (no Pydantic ValidationError crash, reports Sheet!rowN)
    s_enum = _make_workbook(
        tmp_path / "e_enum.xlsx",
        _base_globals(pkg_style="bad_pkg"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "BAD_DIR", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(
                1,
                "PAD_X",
                "BAD_KIND",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="BAD_SLEEP",
                funcs=["GPIO0[0]"],
            )
        ],
    )
    rep_enum = lint_ir(parse_spec(s_enum, ASIC_TECH))
    enum_errs = [i for i in rep_enum.errors if i.code == "E_ENUM_INVALID"]
    assert len(enum_errs) >= 3
    assert any("01_PinList!row2" in i.location for i in enum_errs)

    # 9c. E_DFT_SELF_LOCKOUT on pure-in passthrough pad (no longer exempted!)
    s_lock = _make_workbook(
        tmp_path / "e_lock.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["TEST_PIN", "sys", "I", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2, "PAD_TEST", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["TEST_PIN"]
            ),
        ],
        [["SCAN", 80, "PAD_TEST", "OE0_IE0_KEEP_PULL", "Y"]],
    )
    assert any(i.code == "E_DFT_SELF_LOCKOUT" for i in lint_ir(parse_spec(s_lock, ASIC_TECH)).errors)

    # 9d. E_CELL_DIR_UNSUPPORTED (DIN_1V8 with output func)
    s_dir = _make_workbook(
        tmp_path / "e_dir.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["UART0_TX", "uart0", "O", "", "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_BAD_DIN",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "DIN_1V8",
                "0",
                ds="",
                funcs=["UART0_TX"],
            ),
        ],
    )
    assert any(i.code == "E_CELL_DIR_UNSUPPORTED" for i in lint_ir(parse_spec(s_dir, ASIC_TECH)).errors)

    # 9e. E_FUNC_IDX_OVERFLOW (max_func_num=2, Func3 populated)
    s_fidx = _make_workbook(
        tmp_path / "e_fidx.xlsx",
        _base_globals(max_func_num=2),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_F",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[0]", "", "", "GPIO0[1]"],
            ),
        ],
    )
    assert any(i.code == "E_FUNC_IDX_OVERFLOW" for i in lint_ir(parse_spec(s_fidx, ASIC_TECH)).errors)

    # 9f. E_DS_WIDTH_OVERFLOW (custom tech with 4-bit DS port > 3-bit DS CSR field)
    wide_tech = tmp_path / "wide_ds.yaml"
    td = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    td["io_cells"]["GPIO_1V8_BI"]["ports"]["ds"]["width"] = 4
    wide_tech.write_text(yaml.safe_dump(td), encoding="utf-8")
    s_ds = _make_workbook(
        tmp_path / "e_ds.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_D", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
        ],
    )
    assert any(i.code == "E_DS_WIDTH_OVERFLOW" for i in lint_ir(parse_spec(s_ds, wide_tech)).errors)

    # 9g. E_POC_MULTI_DRIVER
    s_poc2 = _make_workbook(
        tmp_path / "e_poc2.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC1", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_POC2", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(3, "PAD_D", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
        ],
    )
    assert any(i.code == "E_POC_MULTI_DRIVER" for i in lint_ir(parse_spec(s_poc2, ASIC_TECH)).errors)

    # 9h. E_IDENT_COLLISION (GPIO0[0] vs GPIO0_0)
    s_coll = _make_workbook(
        tmp_path / "e_coll.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["GPIO0_0", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_1", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
            _pin_row(3, "PAD_2", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0_0"]),
        ],
    )
    assert any(i.code == "E_IDENT_COLLISION" for i in lint_ir(parse_spec(s_coll, ASIC_TECH)).errors)

    # 9i. E_CROSS_DOMAIN_IN (ERROR when split_by_domain=true)
    s_cd = _make_workbook(
        tmp_path / "e_cd.xlsx",
        _base_globals(split_by_domain="true"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_1", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["UART0_RX"]),
            _pin_row(
                3, "PAD_2", "DIGITAL", "A2", "N", "BANK0", "AON", "AON", "GPIO_1V8_BI", "0", funcs=["", "UART0_RX"]
            ),
        ],
    )
    assert any(i.code == "E_CROSS_DOMAIN_IN" for i in lint_ir(parse_spec(s_cd, ASIC_TECH)).errors)

    # 9j. W_SSO_RATIO (0 PG pairs) + W_MISSING_BREAKER (across CORNER and wrap-around) + Func0 empty & Rst_Func=0 allowed
    s_warn = _make_workbook(
        tmp_path / "w_checks.xlsx",
        _base_globals(),
        [
            ["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16],
            ["BANK1", "VDDIO_1V8", "VSSIO", "VDD_AON", "VSS", "1.8V", 16],
        ],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC0", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2, "PAD_0", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["", "GPIO0[0]"]
            ),
            _pin_row(3, "PAD_CNW", "CORNER", "", "NW", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(4, "PAD_POC1", "POC", "", "E", "BANK1", "", "", "POC_1V8", "", "", ""),
            _pin_row(5, "PAD_1", "DIGITAL", "A2", "E", "BANK1", "AON", "AON", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]),
        ],
    )
    rep_w = lint_ir(parse_spec(s_warn, ASIC_TECH))
    assert not rep_w.errors, [str(e) for e in rep_w.errors]
    w_codes = [w.code for w in rep_w.warnings]
    assert "W_SSO_RATIO" in w_codes
    assert w_codes.count("W_MISSING_BREAKER") == 2  # across CORNER AND wrap-around!

    # 9k. Manifest --targets rtl,manifest has NO ghost paths
    smoke = tmp_path / "smoke_m.xlsx"
    assert (
        runner.invoke(
            main, ["init-excel", "--tech", str(ASIC_TECH), "--out", str(smoke), "--with-examples", "--force"]
        ).exit_code
        == 0
    )
    out_m = tmp_path / "out_rtl_only"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(smoke),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_m),
                "--targets",
                "rtl,manifest",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    mf = yaml.safe_load((out_m / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert "rtl" in mf["artifacts"]
    assert "csr_rdl" not in mf["artifacts"]
    assert "sdc" not in mf["artifacts"]
    assert "upf" not in mf["artifacts"]
    assert "pnr" not in mf["artifacts"]
    for rel in mf["artifacts"]["rtl"]:
        assert (out_m / rel).is_file()

    # 9l. --csr-tech FPGA isomorphism: FPGA + --csr-tech ASIC produces byte-for-byte identical RDL as ASIC
    out_asic = tmp_path / "out_iso_asic"
    out_fpga = tmp_path / "out_iso_fpga"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(smoke),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_asic),
                "--targets",
                "rtl,csr,manifest",
                "--strict",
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
                str(smoke),
                "--tech",
                str(FPGA_TECH),
                "--csr-tech",
                str(ASIC_TECH),
                "--out",
                str(out_fpga),
                "--targets",
                "rtl,csr,manifest",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    asic_rdls = sorted((out_asic / "csr").glob("*.rdl"))
    fpga_rdls = sorted((out_fpga / "csr").glob("*.rdl"))
    assert [p.name for p in asic_rdls] == [p.name for p in fpga_rdls]
    for a_p, f_p in zip(asic_rdls, fpga_rdls, strict=True):
        assert a_p.read_bytes() == f_p.read_bytes(), f"RDL mismatch for {a_p.name}"


# =========================================================================
# ROUND 3 REGRESSION TESTS (T5.2)
# =========================================================================

FPGA_STUBS_SV = """
`timescale 1ns/1ps
module BUFGMUX (input logic I0, input logic I1, input logic S, output logic O);
  assign O = S ? I1 : I0;
endmodule
module IOBUF (inout wire IO, input logic I, output logic O, input logic T);
  assign IO = (!T) ? I : 1'bz;
  assign O = IO;
endmodule
module IBUF (input wire I, output logic O);
  assign O = I;
endmodule
"""


# R3.1: Strict Verilator lint on FPGA + --csr-tech ASIC AND Port_Style=pack single-bit bus (max_idx=0)
@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_round3_strict_verilator_fpga_and_single_bit_pack(tmp_path: Path) -> None:
    runner = CliRunner()

    # (a) FPGA + --csr-tech ASIC
    smoke = tmp_path / "fpga_iso.xlsx"
    assert (
        runner.invoke(
            main, ["init-excel", "--tech", str(ASIC_TECH), "--out", str(smoke), "--with-examples", "--force"]
        ).exit_code
        == 0
    )
    out_fpga = tmp_path / "out_fpga_vlt"
    res = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(smoke),
            "--tech",
            str(FPGA_TECH),
            "--csr-tech",
            str(ASIC_TECH),
            "--out",
            str(out_fpga),
            "--targets",
            "rtl,csr,manifest",
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output
    stubs_f = tmp_path / "fpga_stubs.sv"
    stubs_f.write_text(FPGA_STUBS_SV, encoding="utf-8")
    vlt = tmp_path / "fpga_strict.vlt"
    vlt.write_text(
        "`verilator_config\n"
        'lint_off -rule UNUSEDSIGNAL -file "*/fpga_stubs.sv"\n'
        'lint_off -rule UNDRIVEN -file "*/fpga_stubs.sv"\n',
        encoding="utf-8",
    )
    cmd = [
        "verilator",
        "--lint-only",
        "-Wall",
        "-Wno-DECLFILENAME",
        "-Wno-MULTITOP",
        str(vlt),
        str(stubs_f),
        *[str(p) for p in sorted((out_fpga / "rtl").glob("*.sv"))],
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, f"FPGA strict Verilator failed:\n{proc.stdout}\n{proc.stderr}"

    # (b) Port_Style=pack single-bit bus (max_idx=0 -> logic [0:0])
    spec_pack = _make_workbook(
        tmp_path / "pack1.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "pack"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4, "PAD_G0", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
        ],
    )
    out_pack = tmp_path / "out_pack1"
    r_p = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec_pack),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_pack),
            "--targets",
            "rtl",
            "--strict",
        ],
    )
    assert r_p.exit_code == 0, r_p.output
    core_txt = (out_pack / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "[0:0]  pin_gpio0_o" in core_txt
    _verilator_strict_lint(tmp_path, sorted((out_pack / "rtl").glob("*.sv")))


# R3.2: ATB (ANA_FORCE) & FUNC_KEEP borrowed pad per-pad input isolation simulation
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_round3_atb_and_func_keep_borrowed_pad_isolation_sim(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "iso_borrow.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_ADC",
                "ANA_MIXED",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_ANA_SW_1V8",
                "0",
                ana_sig="adc_ch0",
                funcs=["GPIO0[1]"],
            ),
            _pin_row(
                5, "PAD_RX", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["UART0_RX"]
            ),
            _pin_row(
                6, "PAD_FREE", "DIGITAL", "A3", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
        ],
        [
            ["JTAG_FORCE", 80, "dft_jtag_mode", "FUNC_KEEP", "N"],
            ["ATB", 60, "dft_atb_mode", "FUNC_HOLD", "N"],
        ],
        [
            ["JTAG_FORCE", "PAD_RX", "SCAN_IN", "dft_jtag_tdi", ""],
            ["ATB", "PAD_ADC", "ANA_FORCE", "", ""],
        ],
    )
    out = tmp_path / "out_iso_b"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    tb = tmp_path / "tb_iso_b.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_iso_b;
  logic jtag = 1'b0, atb = 1'b0;
  logic g0_i, g1_i, rx_i;
  logic adc_co, adc_cc, adc_coe, adc_cie, adc_cod, adc_cvod, adc_cana, adc_csmt, adc_csr, adc_ciso; logic [1:0] adc_cpull; logic [2:0] adc_cds, adc_csm;
  logic rx_co, rx_cc, rx_coe, rx_cie, rx_cod, rx_cvod, rx_cana, rx_csmt, rx_csr, rx_ciso; logic [1:0] rx_cpull; logic [2:0] rx_cds, rx_csm;
  logic fr_co, fr_cc, fr_coe, fr_cie, fr_cod, fr_cvod, fr_cana, fr_csmt, fr_csr, fr_ciso; logic [1:0] fr_cpull; logic [2:0] fr_cds, fr_csm;

  pinmux_core_main u_core (
    .cfg_pad_adc_pull(2'd0), .cfg_pad_adc_ds(1'b0), .cfg_pad_adc_ie_ovr_en(1'b0), .cfg_pad_adc_ie_ovr_val(1'b0),
    .cfg_pad_adc_oe_ovr_en(1'b0), .cfg_pad_adc_oe_ovr_val(1'b0), .cfg_pad_adc_ana_en(1'b0),
    .cfg_pad_rx_pull(2'd0), .cfg_pad_rx_ds(2'd0), .cfg_pad_rx_smt(1'b0), .cfg_pad_rx_sr(1'b0),
    .cfg_pad_rx_ie_ovr_en(1'b0), .cfg_pad_rx_ie_ovr_val(1'b0), .cfg_pad_rx_oe_ovr_en(1'b0), .cfg_pad_rx_oe_ovr_val(1'b0),
    .cfg_pad_free_pull(2'd0), .cfg_pad_free_ds(2'd0), .cfg_pad_free_smt(1'b0), .cfg_pad_free_sr(1'b0),
    .cfg_pad_free_ie_ovr_en(1'b0), .cfg_pad_free_ie_ovr_val(1'b0), .cfg_pad_free_oe_ovr_en(1'b0), .cfg_pad_free_oe_ovr_val(1'b0),
    .pin_gpio0_0_o(1'b0), .pin_gpio0_0_i(g0_i), .pin_gpio0_0_oe(1'b0),
    .pin_gpio0_1_o(1'b0), .pin_gpio0_1_i(g1_i), .pin_gpio0_1_oe(1'b0),
    .pin_uart0_rx_i(rx_i),
    .pad_adc_core_o(adc_co), .pad_adc_core_c(adc_cc), .pad_adc_core_oe(adc_coe), .pad_adc_core_ie(adc_cie), .pad_adc_core_od_en(adc_cod), .pad_adc_core_virt_od_en(adc_cvod), .pad_adc_core_ana_en(adc_cana), .pad_adc_core_pull(adc_cpull), .pad_adc_core_ds(adc_cds), .pad_adc_core_smt(adc_csmt), .pad_adc_core_sr(adc_csr), .pad_adc_core_sleep_mode(adc_csm), .pad_adc_core_in_iso(adc_ciso),
    .pad_rx_core_o(rx_co), .pad_rx_core_c(rx_cc), .pad_rx_core_oe(rx_coe), .pad_rx_core_ie(rx_cie), .pad_rx_core_od_en(rx_cod), .pad_rx_core_virt_od_en(rx_cvod), .pad_rx_core_ana_en(rx_cana), .pad_rx_core_pull(rx_cpull), .pad_rx_core_ds(rx_cds), .pad_rx_core_smt(rx_csmt), .pad_rx_core_sr(rx_csr), .pad_rx_core_sleep_mode(rx_csm), .pad_rx_core_in_iso(rx_ciso),
    .pad_free_core_o(fr_co), .pad_free_core_c(fr_cc), .pad_free_core_oe(fr_coe), .pad_free_core_ie(fr_cie), .pad_free_core_od_en(fr_cod), .pad_free_core_virt_od_en(fr_cvod), .pad_free_core_ana_en(fr_cana), .pad_free_core_pull(fr_cpull), .pad_free_core_ds(fr_cds), .pad_free_core_smt(fr_csmt), .pad_free_core_sr(fr_csr), .pad_free_core_sleep_mode(fr_csm), .pad_free_core_in_iso(fr_ciso)
  );

  dft_pad_bypass_main u_dft (
    .dft_jtag_mode(jtag), .dft_atb_mode(atb), .dft_jtag_tdi(),
    .pad_adc_core_o(adc_co), .pad_adc_core_c(adc_cc), .pad_adc_core_oe(adc_coe), .pad_adc_core_ie(adc_cie), .pad_adc_core_od_en(adc_cod), .pad_adc_core_virt_od_en(adc_cvod), .pad_adc_core_ana_en(adc_cana), .pad_adc_core_pull(adc_cpull), .pad_adc_core_ds(adc_cds), .pad_adc_core_smt(adc_csmt), .pad_adc_core_sr(adc_csr), .pad_adc_core_sleep_mode(adc_csm), .pad_adc_core_in_iso(adc_ciso),
    .pad_adc_pad_o(), .pad_adc_pad_c(1'b1), .pad_adc_pad_oe(), .pad_adc_pad_ie(), .pad_adc_pad_od_en(), .pad_adc_pad_virt_od_en(), .pad_adc_pad_ana_en(), .pad_adc_pad_pull(), .pad_adc_pad_ds(), .pad_adc_pad_smt(), .pad_adc_pad_sr(),
    .pad_rx_core_o(rx_co), .pad_rx_core_c(rx_cc), .pad_rx_core_oe(rx_coe), .pad_rx_core_ie(rx_cie), .pad_rx_core_od_en(rx_cod), .pad_rx_core_virt_od_en(rx_cvod), .pad_rx_core_ana_en(rx_cana), .pad_rx_core_pull(rx_cpull), .pad_rx_core_ds(rx_cds), .pad_rx_core_smt(rx_csmt), .pad_rx_core_sr(rx_csr), .pad_rx_core_sleep_mode(rx_csm), .pad_rx_core_in_iso(rx_ciso),
    .pad_rx_pad_o(), .pad_rx_pad_c(1'b0), .pad_rx_pad_oe(), .pad_rx_pad_ie(), .pad_rx_pad_od_en(), .pad_rx_pad_virt_od_en(), .pad_rx_pad_ana_en(), .pad_rx_pad_pull(), .pad_rx_pad_ds(), .pad_rx_pad_smt(), .pad_rx_pad_sr(), .pad_rx_pad_hold_en(),
    .pad_free_core_o(fr_co), .pad_free_core_c(fr_cc), .pad_free_core_oe(fr_coe), .pad_free_core_ie(fr_cie), .pad_free_core_od_en(fr_cod), .pad_free_core_virt_od_en(fr_cvod), .pad_free_core_ana_en(fr_cana), .pad_free_core_pull(fr_cpull), .pad_free_core_ds(fr_cds), .pad_free_core_smt(fr_csmt), .pad_free_core_sr(fr_csr), .pad_free_core_sleep_mode(fr_csm), .pad_free_core_in_iso(fr_ciso),
    .pad_free_pad_o(), .pad_free_pad_c(1'b1), .pad_free_pad_oe(), .pad_free_pad_ie(), .pad_free_pad_od_en(), .pad_free_pad_virt_od_en(), .pad_free_pad_ana_en(), .pad_free_pad_pull(), .pad_free_pad_ds(), .pad_free_pad_smt(), .pad_free_pad_sr(), .pad_free_pad_hold_en()
  );

  initial begin
    #1;
    // Normal: PAD_RX=0, PAD_ADC=1, PAD_FREE=1 all pass through
    if (rx_i !== 1'b0 || g1_i !== 1'b1 || g0_i !== 1'b1) $fatal(1, "Normal pass fail");
    // JTAG_FORCE (FUNC_KEEP): PAD_RX borrowed -> rx_i clamped to Idle_Val=1; PAD_FREE unborrowed -> stays 1
    jtag = 1'b1; #1;
    if (rx_i !== 1'b1 || g0_i !== 1'b1) $fatal(1, "JTAG_FORCE borrow iso fail: rx=%b free=%b", rx_i, g0_i);
    // ATB (FUNC_HOLD + ANA_FORCE): PAD_ADC forced analog -> g1_i clamped to Idle_Val=0; PAD_FREE unborrowed -> stays 1
    jtag = 1'b0; atb = 1'b1; #1;
    if (g1_i !== 1'b0 || g0_i !== 1'b1) $fatal(1, "ATB ANA_FORCE iso fail: g1=%b free=%b", g1_i, g0_i);
    $display("BORROW_ISO_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "iso_b.vvp"
    c = subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-o",
            str(vvp),
            str(out / "rtl" / "pinmux_core_main.sv"),
            str(out / "rtl" / "dft_pad_bypass_main.sv"),
            str(tb),
        ],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "BORROW_ISO_PASS" in r.stdout, r.stdout + r.stderr


# R3.3: Clock IN_MUX zero pre-comb gates structural check & simulation
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_round3_clock_inmux_zero_pre_comb_and_sim(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "clk_in_pure.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["CLK_IN", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4, "PAD_CI0", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["CLK_IN"]
            ),
            _pin_row(
                5, "PAD_CI1", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["", "CLK_IN"]
            ),
            _pin_row(
                6, "PAD_CI2", "DIGITAL", "A3", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["", "CLK_IN"]
            ),
        ],
    )
    out = tmp_path / "out_clk_pure"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    core_txt = (out / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    # Raw core_c connects directly to CKMUX2 data pin with zero pre-comb ternary mux
    assert ".I1(pad_ci0_core_c)" in core_txt
    assert ".I0(pad_ci1_core_c)" in core_txt
    assert "clk_in_from_pad_ci0" not in core_txt

    stubs = tmp_path / "stubs.sv"
    stubs.write_text(STUBS_SV, encoding="utf-8")
    tb = tmp_path / "tb_clk_pure.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_clk_pure;
  logic [3:0] fs1 = 4'd1, fs2 = 4'd1;
  logic [1:0] sel = 2'd0;
  logic clk_i;
  pinmux_core_main u_dut (
    .cfg_pad_ci0_pull(2'd0), .cfg_pad_ci0_smt(1'b0), .cfg_pad_ci0_ie_ovr_en(1'b0), .cfg_pad_ci0_ie_ovr_val(1'b0),
    .cfg_pad_ci1_func_sel(fs1), .cfg_pad_ci1_pull(2'd0), .cfg_pad_ci1_smt(1'b0), .cfg_pad_ci1_ie_ovr_en(1'b0), .cfg_pad_ci1_ie_ovr_val(1'b0),
    .cfg_pad_ci2_func_sel(fs2), .cfg_pad_ci2_pull(2'd0), .cfg_pad_ci2_smt(1'b0), .cfg_pad_ci2_ie_ovr_en(1'b0), .cfg_pad_ci2_ie_ovr_val(1'b0),
    .cfg_in_mux_clk_in_sel(sel),
    .pin_clk_in_i(clk_i),
    .pad_ci0_core_o(), .pad_ci0_core_c(1'b1), .pad_ci0_core_oe(), .pad_ci0_core_ie(), .pad_ci0_core_od_en(), .pad_ci0_core_virt_od_en(), .pad_ci0_core_ana_en(), .pad_ci0_core_pull(), .pad_ci0_core_ds(), .pad_ci0_core_smt(), .pad_ci0_core_sr(), .pad_ci0_core_sleep_mode(), .pad_ci0_core_in_iso(1'b0),
    .pad_ci1_core_o(), .pad_ci1_core_c(1'b1), .pad_ci1_core_oe(), .pad_ci1_core_ie(), .pad_ci1_core_od_en(), .pad_ci1_core_virt_od_en(), .pad_ci1_core_ana_en(), .pad_ci1_core_pull(), .pad_ci1_core_ds(), .pad_ci1_core_smt(), .pad_ci1_core_sr(), .pad_ci1_core_sleep_mode(), .pad_ci1_core_in_iso(1'b0),
    .pad_ci2_core_o(), .pad_ci2_core_c(1'b1), .pad_ci2_core_oe(), .pad_ci2_core_ie(), .pad_ci2_core_od_en(), .pad_ci2_core_virt_od_en(), .pad_ci2_core_ana_en(), .pad_ci2_core_pull(), .pad_ci2_core_ds(), .pad_ci2_core_smt(), .pad_ci2_core_sr(), .pad_ci2_core_sleep_mode(), .pad_ci2_core_in_iso(1'b0)
  );
  initial begin
    #1;
    if (clk_i !== 1'b1) $fatal(1, "SEL=0 fail");
    sel = 2'd1; #1;
    if (clk_i !== 1'b1) $fatal(1, "SEL=1 active fail");
    // Deselect PAD_CI1 (switch away from Func1) -> must fall back to Idle_Val=0
    fs1 = 4'd0; #1;
    if (clk_i !== 1'b0) $fatal(1, "SEL=1 deselected did not clamp to idle");
    // Out-of-range SEL=3 -> must clamp to Idle_Val=0
    sel = 2'd3; #1;
    if (clk_i !== 1'b0) $fatal(1, "SEL=3 OOB did not clamp to idle");
    $display("CLK_INMUX_PURE_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "clk_pure.vvp"
    c = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), str(stubs), str(out / "rtl" / "pinmux_core_main.sv"), str(tb)],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "CLK_INMUX_PURE_PASS" in r.stdout, r.stdout + r.stderr


# R3.4: Negated compound Enable_Expr SDC polarity & unsized SV literal stripping
def test_round3_negated_enable_expr_sdc_and_literal_strip(tmp_path: Path) -> None:
    assert extract_expr_identifiers("dft_en & 'b1 | 'h0") == ["dft_en"]

    spec = _make_workbook(
        tmp_path / "neg_expr.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(4, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
        ],
        [["SCAN", 80, "dft_en & ~scan_bypass", "OE0_IE0_KEEP_PULL", "Y"]],
    )
    out = tmp_path / "out_neg_expr"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "sdc", "--strict"]
    )
    assert res.exit_code == 0, res.output
    sdc_txt = (out / "sdc" / "pinmux_case_scan.sdc").read_text(encoding="utf-8")
    assert "set_case_analysis 1 [get_pins -quiet ${PINMUX_HIER_PREFIX}*/dft_en]" in sdc_txt
    assert "set_case_analysis 0 [get_pins -quiet ${PINMUX_HIER_PREFIX}*/scan_bypass]" in sdc_txt


# R3.5: Strict tclsh dry-run for icc2_io_place.tcl & flip_chip innovus_bump.tcl
@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_round3_icc2_and_innovus_bump_tclsh_dry_run(tmp_path: Path) -> None:
    runner = CliRunner()
    # (a) Wire-bond single-ring ICC2 with pg_in_rtl=true and false
    for pg_in_rtl in ("true", "false"):
        spec = _make_workbook(
            tmp_path / f"icc_{pg_in_rtl}.xlsx",
            _base_globals(pg_in_rtl=pg_in_rtl),
            [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
            [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
            [
                _pin_row(1, "PAD_CNW", "CORNER", "", "NW", "BANK0", "", "", "CORNER", "", "", ""),
                _pin_row(2, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
                _pin_row(3, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
                _pin_row(4, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
                _pin_row(
                    5, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
                ),
            ],
        )
        out = tmp_path / f"out_icc_{pg_in_rtl}"
        res = runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(spec),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out),
                "--targets",
                "rtl,pnr",
                "--strict",
            ],
        )
        assert res.exit_code == 0, res.output

        icc_txt = (out / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8")
        assert "set_signal_io_constraints -corner" not in icc_txt
        assert "create_io_filler_cells -io_guides [get_io_guides *]" in icc_txt

        # Build valid cell list with u_padring/ prefix (and top-level created cells when pg_in_rtl=false)
        valid_cells = ["u_top/u_padring/u_pad_a"]
        if pg_in_rtl == "true":
            valid_cells.extend(
                [
                    "u_top/u_padring/u_pad_cnw",
                    "u_top/u_padring/u_pad_vdd",
                    "u_top/u_padring/u_pad_vss",
                    "u_top/u_padring/u_pad_poc",
                ]
            )
        drv = tmp_path / f"drv_icc_{pg_in_rtl}.tcl"
        drv.write_text(
            f"""
set PINMUX_HIER_PREFIX "u_top/"
set PINMUX_PADRING_INST "u_padring"
set valid_cells [list {" ".join(valid_cells)}]
set miss 0
set side_hit 0
set corner_hit 0
set placed 0
proc create_cell {{args}} {{
  global valid_cells
  lappend valid_cells [lindex $args end]
}}
proc create_net {{name}} {{
  if {{![string match "u_top/*" $name]}} {{
    puts "MISSING_HIER_PREFIX_CREATE_NET: $name"
    exit 1
  }}
}}
proc get_nets {{args}} {{
  set n [lindex $args end]
  if {{[lsearch -exact $args "-quiet"] < 0 && ![string match "u_top/*" $n]}} {{
    puts "MISSING_HIER_PREFIX_GET_NETS: $n"
    exit 1
  }}
  return $n
}}
proc get_pins {{args}} {{ return [lindex $args end] }}
proc connect_net {{args}} {{}}
proc create_io_ring {{args}} {{}}
proc create_io_guide {{args}} {{
  puts "ILLEGAL_CREATE_IO_GUIDE: $args"
  exit 1
}}
proc get_io_guides {{args}} {{ return "all_guides" }}
proc create_io_filler_cells {{args}} {{
  global placed
  if {{$placed != 1}} {{
    puts "FILLER_BEFORE_PLACE_IO"
    exit 1
  }}
  if {{[lsearch -exact $args "-io_guides"] < 0}} {{ exit 1 }}
}}
proc get_cells {{cell_list}} {{
  global valid_cells miss
  foreach c $cell_list {{
    if {{[string first " " $c] >= 0}} {{
      puts "ILLEGAL_UNLISTED_CELLS: $c"
      exit 1
    }}
    if {{[lsearch -exact $valid_cells $c] < 0}} {{
      puts "MISSING_ICC2_CELL: $c"
      incr miss
    }}
  }}
  return $cell_list
}}
proc add_to_io_guide {{g cells}} {{
  global side_hit corner_hit
  if {{$g eq "chip_io_ring.top"}} {{ incr side_hit }}
  if {{$g eq "chip_io_ring.top_left"}} {{ incr corner_hit }}
}}
proc place_io {{}} {{
  global placed
  set placed 1
}}
source "{out / "pnr" / "icc2_io_place.tcl"}"
if {{$miss > 0 || $side_hit == 0 || $corner_hit == 0}} {{ exit 1 }}
puts "ICC2_DRYRUN_PASS"
""",
            encoding="utf-8",
        )
        p = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert p.returncode == 0 and "ICC2_DRYRUN_PASS" in p.stdout, p.stdout + p.stderr

    # (a2) Staggered dual-ring ICC2 check (chip_io_ring_outer.* / chip_io_ring_inner.*, zero create_io_guide)
    stag_spec = _make_workbook(
        tmp_path / "stag.xlsx",
        _base_globals(pkg_style="wire_bond_staggered", pg_in_rtl="true"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_CNW", "CORNER", "", "NW", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(2, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(3, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(4, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                5, "PAD_OUT", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
            _pin_row(
                6, "PAD_IN", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
        ],
    )
    wb_s = openpyxl.load_workbook(stag_spec)
    ws_s = wb_s["01_PinList"]
    hdr_s = [c.value for c in ws_s[1]]
    ws_s.cell(row=7, column=hdr_s.index("Ring_Row") + 1, value="INNER")
    wb_s.save(stag_spec)
    wb_s.close()
    out_stag = tmp_path / "out_stag"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(stag_spec),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_stag),
                "--targets",
                "pnr",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    icc_stag = (out_stag / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8")
    assert "create_io_guide" not in icc_stag
    assert "create_io_ring -name chip_io_ring_outer" in icc_stag
    assert "create_io_ring -name chip_io_ring_inner" in icc_stag
    assert "add_to_io_guide chip_io_ring_outer.top " in icc_stag
    assert "add_to_io_guide chip_io_ring_inner.top " in icc_stag
    assert "add_to_io_guide chip_io_ring_outer.top_left " in icc_stag

    # (b) Flip-chip: includes ANA_DIRECT bump, excludes POC bump
    fc_spec = _make_workbook(
        tmp_path / "fc.xlsx",
        _base_globals(pkg_style="flip_chip", pg_in_rtl="true"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(4, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
            _pin_row(
                5,
                "PAD_USB_DP",
                "ANA_DIRECT",
                "A2",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dp",
            ),
        ],
    )
    wb = openpyxl.load_workbook(fc_spec)
    ws = wb["01_PinList"]
    hdr = [c.value for c in ws[1]]
    bc_col = hdr.index("Bump_Coord") + 1
    for r in range(2, ws.max_row + 1):
        ws.cell(row=r, column=bc_col, value=f"{r * 10},{r * 10}")
    wb.save(fc_spec)
    wb.close()
    out_fc = tmp_path / "out_fc"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(fc_spec),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_fc),
                "--targets",
                "pnr",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    bump_txt = (out_fc / "pnr" / "innovus_bump.tcl").read_text(encoding="utf-8")
    icc_fc = (out_fc / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8")
    assert "bump_pad_usb_dp" in bump_txt and "bump_pad_poc" not in bump_txt
    assert "bump_pad_usb_dp" in icc_fc and "bump_pad_poc" not in icc_fc
    assert "create_bump -cell BUMP -name bump_pad_usb_dp" in icc_fc
    assert "assign_signal_to_bump -bumps bump_pad_vdd -net VDDIO_1V8" in bump_txt
    assert "connect_net [get_nets -quiet VDDIO_1V8] [get_pins -quiet bump_pad_vdd/*]" in icc_fc
    assert "connect_net [get_nets -quiet PAD_USB_DP]" in icc_fc


# R3.6: Round 3 new Linter rules & diff-pkg sparse Ring_Order / cleared Ball_No
def test_round3_new_linter_and_diffpkg_regressions(tmp_path: Path) -> None:
    runner = CliRunner()

    # E_SIDE_KIND_MISMATCH + E_PARSE_INT + E_IDENT_INVALID
    s1 = _make_workbook(
        tmp_path / "r3_lint1.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_CNW", "CORNER", "", "N", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(
                2, "PAD-1", "DIGITAL", "A1", "NW", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
            _pin_row(3, "reg", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]),
        ],
    )
    wb = openpyxl.load_workbook(s1)
    wb["01_PinList"].cell(row=3, column=1, value="not_an_int")
    wb.save(s1)
    wb.close()
    codes1 = {i.code for i in lint_ir(parse_spec(s1, ASIC_TECH)).errors}
    assert {"E_SIDE_KIND_MISMATCH", "E_PARSE_INT", "E_IDENT_INVALID"} <= codes1

    # E_IDENT_COLLISION (Analog_Sig vs Pad_Name, Strap_Sig sanitized collision) + E_REG_OFFSET_ALIGN
    s2 = _make_workbook(
        tmp_path / "r3_lint2.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
            _pin_row(3, "PAD_B", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]),
            _pin_row(
                4, "PAD_V", "ANA_CELL", "A3", "N", "BANK0", "", "", "PAD_ANA_ONLY_1V8", "", "", "", ana_sig="PAD_A"
            ),
        ],
    )
    wb = openpyxl.load_workbook(s2)
    ws = wb["01_PinList"]
    hdr = [c.value for c in ws[1]]
    ws.cell(row=3, column=hdr.index("Strap_Sig") + 1, value="boot_mode[0]")
    ws.cell(row=4, column=hdr.index("Strap_Sig") + 1, value="boot_mode_0")
    ws.cell(row=3, column=hdr.index("Reg_Offset") + 1, value="0x2")
    wb.save(s2)
    wb.close()
    errs2 = lint_ir(parse_spec(s2, ASIC_TECH)).errors
    codes2 = {i.code for i in errs2}
    assert "E_REG_OFFSET_ALIGN" in codes2
    coll_msgs = [i.message for i in errs2 if i.code == "E_IDENT_COLLISION"]
    assert any("Analog_Sig" in m for m in coll_msgs)
    assert any("Strap_Sig" in m for m in coll_msgs)

    # E_DFT_NON_SIGNAL_PAD, E_DFT_ANA_FORCE_INVALID, E_DFT_SIG_CONFLICT, E_DFT_ATTR_INVALID (empty DS dict on DIN_1V8)
    s3 = _make_workbook(
        tmp_path / "r3_lint3.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["IN0", "sys", "I", 0, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                3, "PAD_G0", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
            _pin_row(
                4, "PAD_G1", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
            _pin_row(5, "PAD_DIN", "DIGITAL", "A3", "N", "BANK0", "MAIN", "MAIN", "DIN_1V8", "0", ds="", funcs=["IN0"]),
        ],
        [["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"]],
        [
            ["SCAN", "PAD_VDD", "SCAN_IN", "s_pg", ""],
            ["SCAN", "PAD_G0", "ANA_FORCE", "", ""],
            ["SCAN", "PAD_G1", "SCAN_OUT", "shared_sig", ""],
            ["SCAN", "PAD_DIN", "SCAN_IN", "shared_sig", "DS=4mA"],
        ],
    )
    codes3 = {i.code for i in lint_ir(parse_spec(s3, ASIC_TECH)).errors}
    assert {"E_DFT_NON_SIGNAL_PAD", "E_DFT_ANA_FORCE_INVALID", "E_DFT_SIG_CONFLICT", "E_DFT_ATTR_INVALID"} <= codes3

    # E_CROSS_CSR_GROUP_IN & E_CLOCK_PRI_ORDER
    s4 = _make_workbook(
        tmp_path / "r3_lint4.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
            ["CLK_IN", "crg", "I", 0, "high", "Y", "N", "PRI_ORDER", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_1",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN_SEC",
                "GPIO_1V8_BI",
                "0",
                funcs=["UART0_RX", "CLK_IN"],
            ),
            _pin_row(
                3,
                "PAD_2",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN_NS",
                "GPIO_1V8_BI",
                "0",
                funcs=["", "UART0_RX", "CLK_IN"],
            ),
        ],
    )
    codes4 = {i.code for i in lint_ir(parse_spec(s4, ASIC_TECH)).errors}
    assert {"E_CROSS_CSR_GROUP_IN", "E_CLOCK_PRI_ORDER"} <= codes4

    # diff-pkg: sparse Ring_Order (10, 20, 30, 40) passes; cleared Ball_No fails
    s5 = _make_workbook(
        tmp_path / "r3_pkg.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(10, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(20, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(25, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                30,
                "PAD_DP",
                "ANA_DIRECT",
                "A1",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dp",
                diff="USB_D",
            ),
            _pin_row(
                40,
                "PAD_DM",
                "ANA_DIRECT",
                "A2",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dm",
                diff="USB_D",
            ),
            _pin_row(
                50, "PAD_G0", "DIGITAL", "A3", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
        ],
    )
    out5 = tmp_path / "out_r3_pkg"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s5),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out5),
                "--targets",
                "pkg_pcb",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    pinmap = out5 / "pkg_pcb" / "pkg_pinmap.csv"
    # Sparse Ring_Order (30, 40) is rank-adjacent -> PASS
    r_sparse = runner.invoke(main, ["diff-pkg", "--spec", str(s5), "--returned", str(pinmap), "--tech", str(ASIC_TECH)])
    assert r_sparse.exit_code == 0, r_sparse.output

    # Cleared Ball_No -> FAIL
    with pinmap.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
        fnames = list(rows[0].keys())
    rows[-1]["Ball_No"] = ""
    clr_csv = tmp_path / "clr_ball.csv"
    with clr_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fnames)
        w.writeheader()
        w.writerows(rows)
    r_clr = runner.invoke(main, ["diff-pkg", "--spec", str(s5), "--returned", str(clr_csv), "--tech", str(ASIC_TECH)])
    assert r_clr.exit_code != 0 and "unexpectedly cleared" in r_clr.output


# =========================================================================
# ROUND 4 RELEASE-CANDIDATE REGRESSION TESTS (T4.2)
# =========================================================================


# R4.1: pinmux_ret_aon full behavioral simulation (KEEP latch, dynamic TIE0/HIGHZ, FUNC_HOLD borrow, SCAN/IDDQ penetration)
@pytest.mark.skipif(shutil.which("iverilog") is None, reason="iverilog not installed")
def test_round4_ret_aon_full_behavioral_simulation(tmp_path: Path) -> None:
    spec = _make_workbook(
        tmp_path / "ret_aon_sim.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["I2C0_SDA", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
            ["I2C0_SCL", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_KEEP_A",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "I2C_1V8_FS",
                "0",
                pull="NONE",
                ds="4mA",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["I2C0_SDA"],
            ),
            _pin_row(
                5,
                "PAD_KEEP_B",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "I2C_1V8_FS",
                "0",
                pull="NONE",
                ds="4mA",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["I2C0_SCL"],
            ),
        ],
        [
            ["IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"],
            ["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"],
            ["ATB", 60, "dft_atb_mode", "FUNC_HOLD", "N"],
        ],
        [
            ["ATB", "PAD_KEEP_B", "SCAN_OUT", "dft_atb_out", ""],
        ],
    )
    out = tmp_path / "out_ret_sim"
    runner = CliRunner()
    res = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    tb = tmp_path / "tb_ret_aon.sv"
    tb.write_text(
        """
`timescale 1ns/1ps
module tb_ret_aon;
  logic clk = 1'b0, rst_n = 1'b0;
  always #5 clk = ~clk;

  logic iddq = 1'b0, scan = 1'b0, atb = 1'b0, hold = 1'b0;
  logic dft_atb_out = 1'b1;

  logic a_co = 1'b1, a_coe = 1'b1, a_cie = 1'b1, a_cod = 1'b1, a_cvod = 1'b0, a_cana = 1'b0, a_csmt = 1'b1, a_csr = 1'b1;
  logic [1:0] a_cpull = 2'd2;
  logic [2:0] a_cds = 3'd5, a_csm = 3'd4;
  logic b_co = 1'b0, b_coe = 1'b0, b_cie = 1'b1;
  logic [2:0] b_csm = 3'd4;

  logic a_po, a_poe, a_pie, a_pod, a_pvod, a_pana, a_psmt, a_psr, a_sh;
  logic [1:0] a_ppull; logic [2:0] a_pds;
  logic b_po, b_poe, b_pie, b_pod, b_pvod, b_pana, b_psmt, b_psr, b_sh;
  logic [1:0] b_ppull; logic [2:0] b_pds;

  logic a_ro, a_roe, a_rie, a_rod, a_rvod, a_rana, a_rsmt, a_rsr;
  logic [1:0] a_rpull; logic [2:0] a_rds;
  logic b_ro, b_roe, b_rie, b_rod, b_rvod, b_rana, b_rsmt, b_rsr;
  logic [1:0] b_rpull; logic [2:0] b_rds;

  dft_pad_bypass_main u_dft (
    .dft_iddq_mode(iddq), .dft_scan_mode(scan), .dft_atb_mode(atb), .dft_atb_out(dft_atb_out),
    .main_pad_hold(hold),
    .pad_keep_a_core_o(a_co), .pad_keep_a_core_c(), .pad_keep_a_core_oe(a_coe), .pad_keep_a_core_ie(a_cie),
    .pad_keep_a_core_od_en(a_cod), .pad_keep_a_core_virt_od_en(a_cvod), .pad_keep_a_core_ana_en(a_cana),
    .pad_keep_a_core_pull(a_cpull), .pad_keep_a_core_ds(a_cds), .pad_keep_a_core_smt(a_csmt), .pad_keep_a_core_sr(a_csr),
    .pad_keep_a_core_sleep_mode(a_csm), .pad_keep_a_core_in_iso(),
    .pad_keep_a_pad_o(a_po), .pad_keep_a_pad_c(1'b0), .pad_keep_a_pad_oe(a_poe), .pad_keep_a_pad_ie(a_pie),
    .pad_keep_a_pad_od_en(a_pod), .pad_keep_a_pad_virt_od_en(a_pvod), .pad_keep_a_pad_ana_en(a_pana),
    .pad_keep_a_pad_pull(a_ppull), .pad_keep_a_pad_ds(a_pds), .pad_keep_a_pad_smt(a_psmt), .pad_keep_a_pad_sr(a_psr),
    .pad_keep_a_soft_hold_en(a_sh),
    .pad_keep_b_core_o(b_co), .pad_keep_b_core_c(), .pad_keep_b_core_oe(b_coe), .pad_keep_b_core_ie(b_cie),
    .pad_keep_b_core_od_en(1'b0), .pad_keep_b_core_virt_od_en(1'b0), .pad_keep_b_core_ana_en(1'b0),
    .pad_keep_b_core_pull(2'd1), .pad_keep_b_core_ds(3'd2), .pad_keep_b_core_smt(1'b0), .pad_keep_b_core_sr(1'b0),
    .pad_keep_b_core_sleep_mode(b_csm), .pad_keep_b_core_in_iso(),
    .pad_keep_b_pad_o(b_po), .pad_keep_b_pad_c(1'b0), .pad_keep_b_pad_oe(b_poe), .pad_keep_b_pad_ie(b_pie),
    .pad_keep_b_pad_od_en(b_pod), .pad_keep_b_pad_virt_od_en(b_pvod), .pad_keep_b_pad_ana_en(b_pana),
    .pad_keep_b_pad_pull(b_ppull), .pad_keep_b_pad_ds(b_pds), .pad_keep_b_pad_smt(b_psmt), .pad_keep_b_pad_sr(b_psr),
    .pad_keep_b_soft_hold_en(b_sh)
  );

  pinmux_ret_aon u_ret (
    .pmu_save_main(1'b0),
    .clk(clk), .rst_n(rst_n),
    .pad_keep_a_soft_hold_en(a_sh),
    .pad_keep_a_in_o(a_po), .pad_keep_a_in_oe(a_poe), .pad_keep_a_in_ie(a_pie), .pad_keep_a_in_od_en(a_pod),
    .pad_keep_a_in_virt_od_en(a_pvod), .pad_keep_a_in_ana_en(a_pana), .pad_keep_a_in_pull(a_ppull),
    .pad_keep_a_in_ds(a_pds), .pad_keep_a_in_smt(a_psmt), .pad_keep_a_in_sr(a_psr),
    .pad_keep_a_out_o(a_ro), .pad_keep_a_out_oe(a_roe), .pad_keep_a_out_ie(a_rie), .pad_keep_a_out_od_en(a_rod),
    .pad_keep_a_out_virt_od_en(a_rvod), .pad_keep_a_out_ana_en(a_rana), .pad_keep_a_out_pull(a_rpull),
    .pad_keep_a_out_ds(a_rds), .pad_keep_a_out_smt(a_rsmt), .pad_keep_a_out_sr(a_rsr),
    .pad_keep_b_soft_hold_en(b_sh),
    .pad_keep_b_in_o(b_po), .pad_keep_b_in_oe(b_poe), .pad_keep_b_in_ie(b_pie), .pad_keep_b_in_od_en(b_pod),
    .pad_keep_b_in_virt_od_en(b_pvod), .pad_keep_b_in_ana_en(b_pana), .pad_keep_b_in_pull(b_ppull),
    .pad_keep_b_in_ds(b_pds), .pad_keep_b_in_smt(b_psmt), .pad_keep_b_in_sr(b_psr),
    .pad_keep_b_out_o(b_ro), .pad_keep_b_out_oe(b_roe), .pad_keep_b_out_ie(b_rie), .pad_keep_b_out_od_en(b_rod),
    .pad_keep_b_out_virt_od_en(b_rvod), .pad_keep_b_out_ana_en(b_rana), .pad_keep_b_out_pull(b_rpull),
    .pad_keep_b_out_ds(b_rds), .pad_keep_b_out_smt(b_rsmt), .pad_keep_b_out_sr(b_rsr)
  );

  initial begin
    #2 rst_n = 1'b1;
    @(posedge clk); #1;
    // 1. Assert hold with KEEP: soft_hold_en=1, all 10 signals latched even if core changes
    hold = 1'b1; #1;
    if (a_sh !== 1'b1) $fatal(1, "KEEP should assert soft_hold_en");
    a_co = 1'b0; a_coe = 1'b0; a_cds = 3'd0; a_csmt = 1'b0; a_csr = 1'b0; a_cpull = 2'd0;
    @(posedge clk); #1;
    if (a_ro !== 1'b1 || a_roe !== 1'b1 || a_rds !== 3'd5 || a_rsmt !== 1'b1 || a_rsr !== 1'b1 || a_rpull !== 2'd2)
      $fatal(1, "KEEP failed to latch all control signals");

    // 2. Dynamic switch to TIE0 / HIGHZ while hold=1 -> soft_hold_en drops to 0, output switches immediately
    a_csm = 3'd1; #1;
    if (a_sh !== 1'b0 || a_ro !== 1'b0 || a_roe !== 1'b1) $fatal(1, "Dynamic TIE0 failed");
    a_csm = 3'd3; #1;
    if (a_sh !== 1'b0 || a_roe !== 1'b0 || a_rie !== 1'b0) $fatal(1, "Dynamic HIGHZ failed");

    // 3. FUNC_HOLD (ATB): unborrowed PAD_KEEP_A held, borrowed PAD_KEEP_B released and outputs dft_atb_out=1
    hold = 1'b0; a_csm = 3'd4; a_co = 1'b1; a_coe = 1'b1;
    @(posedge clk); #1;
    atb = 1'b1; #1; a_co = 1'b0; #1;
    if (a_sh !== 1'b1 || a_ro !== 1'b1) $fatal(1, "FUNC_HOLD unborrowed A not latched");
    if (b_sh !== 1'b0 || b_ro !== 1'b1 || b_roe !== 1'b1) $fatal(1, "FUNC_HOLD borrowed B not released to test");

    // 4. SCAN & IDDQ penetration force soft_hold_en=0
    scan = 1'b1; #1;
    if (a_sh !== 1'b0 || a_roe !== 1'b0) $fatal(1, "SCAN did not penetrate soft_hold_en");
    scan = 1'b0; iddq = 1'b1; #1;
    if (a_sh !== 1'b0 || a_roe !== 1'b0 || a_rpull !== 2'd0) $fatal(1, "IDDQ did not penetrate soft_hold_en");

    $display("RET_AON_FULL_PASS");
    $finish;
  end
endmodule
""",
        encoding="utf-8",
    )
    vvp = tmp_path / "ret_aon.vvp"
    c = subprocess.run(
        [
            "iverilog",
            "-g2012",
            "-o",
            str(vvp),
            str(out / "rtl" / "dft_pad_bypass_main.sv"),
            str(out / "rtl" / "pinmux_ret_aon.sv"),
            str(tb),
        ],
        capture_output=True,
        text=True,
    )
    assert c.returncode == 0, c.stderr
    r = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    assert r.returncode == 0 and "RET_AON_FULL_PASS" in r.stdout, r.stdout + r.stderr


# R4.2: Active-low Enable_Expr SDC, nested paren negation, unsized fill literals & PRI_ORDER manifest/verify
def test_round4_active_low_enable_expr_paren_neg_and_pri_order_manifest(tmp_path: Path) -> None:
    assert extract_expr_polarities("dft_en & !(scan_bypass)") == {"dft_en": {1}, "scan_bypass": {0}}
    assert extract_expr_polarities("~(a | ~b)") == {"a": {0}, "b": {1}}
    assert extract_expr_identifiers("dft_en & 'z | '0 | 'x | '1") == ["dft_en"]

    spec = _make_workbook(
        tmp_path / "act_low_pri.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "PRI_ORDER", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_A",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "1",
                funcs=["GPIO0[0]", "UART0_RX"],
            ),
            _pin_row(
                5,
                "PAD_B",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[1]", "UART0_RX"],
            ),
        ],
        [["SCAN", 80, "~dft_scan_n", "OE0_IE0_KEEP_PULL", "Y"]],
    )
    out = tmp_path / "out_al_pri"
    runner = CliRunner()
    res = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out),
            "--targets",
            "sdc,verify,manifest",
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output

    base_sdc = (out / "sdc" / "pinmux_case_func_base.sdc").read_text(encoding="utf-8")
    scan_sdc = (out / "sdc" / "pinmux_case_scan.sdc").read_text(encoding="utf-8")
    assert "set_case_analysis 1 [get_pins -quiet ${PINMUX_HIER_PREFIX}*/dft_scan_n]" in base_sdc
    assert "set_case_analysis 0 [get_pins -quiet ${PINMUX_HIER_PREFIX}*/dft_scan_n]" in scan_sdc

    mf = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    urx = mf["signal_to_pads"]["UART0_RX"]
    assert "in_mux_reg" not in urx
    assert urx["in_mux_mode"] == "PRI_ORDER"

    with (out / "verify" / "formal_conn_func.csv").open("r", encoding="utf-8", newline="") as fh:
        f_rows = [r for r in csv.DictReader(fh) if r["Signal_Name"] == "UART0_RX"]
    assert f_rows and all(r["In_Mux_Reg"] == "" for r in f_rows)


# R4.3: Round 4 Linter & diff-pkg negative/warning regressions
def test_round4_linter_and_diffpkg_regressions(tmp_path: Path) -> None:
    runner = CliRunner()

    # (a) Dft_Sig collides with Enable_Expr, sanitized collision, MODE_ENTRY role/IE override, SV_KEYWORDS, invalid domain/bank, reg_addr_step align, case-insensitive E_DUP_BALL
    s1 = _make_workbook(
        tmp_path / "r4_l1.xlsx",
        _base_globals(reg_addr_step="2"),
        [["1.8V_BANK", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "1.8V_BANK", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2, "time", "DIGITAL", "a1", "N", "1.8V_BANK", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
            _pin_row(
                3, "buf", "DIGITAL", "A1", "N", "1.8V_BANK", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
            _pin_row(
                4, "PAD_ME", "DIGITAL", "A2", "N", "1.8V_BANK", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[2]"]
            ),
        ],
        [
            ["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"],
            ["ATB", 60, "dft_atb_mode", "FUNC_HOLD", "N"],
        ],
        [
            ["SCAN", "time", "SCAN_IN", "dft_scan_mode", ""],  # collides with Enable_Expr
            ["SCAN", "buf", "SCAN_OUT", "scan_in[0]", ""],
            ["ATB", "time", "SCAN_IN", "scan_in_0", ""],  # sanitized collision with scan_in[0] (IN vs OUT)
            ["SCAN", "PAD_ME", "MODE_ENTRY", "me_sig", "IE=0"],  # MODE_ENTRY IE=0 lockout
            ["ATB", "PAD_ME", "SCAN_IN", "me_other", ""],  # MODE_ENTRY reassigned role
        ],
    )
    rep1 = lint_ir(parse_spec(s1, ASIC_TECH))
    c1 = {i.code for i in rep1.errors}
    assert {"E_IDENT_INVALID", "E_REG_OFFSET_ALIGN", "E_DUP_BALL", "E_DFT_SIG_CONFLICT", "E_DFT_SELF_LOCKOUT"} <= c1

    # (b) Unified pack/expand port-base collision vs non-collision + W_RST_DS_MISSING + W_DOMAIN_PARTIAL_HOLD
    s2 = _make_workbook(
        tmp_path / "r4_l2.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "pack"],
            ["GPIO0", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                ds="",
                sleep="HIGHZ",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                5,
                "PAD_G1",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                ds="4mA",
                funcs=["GPIO0"],
            ),
        ],
    )
    rep2 = lint_ir(parse_spec(s2, ASIC_TECH))
    assert any(i.code == "E_IDENT_COLLISION" for i in rep2.errors)
    w2 = {w.code for w in rep2.warnings}
    assert {"W_RST_DS_MISSING", "W_DOMAIN_PARTIAL_HOLD"} <= w2

    # (c) diff-pkg: whole diff-pair side move -> INFO; bonded pad changed to NC with Rst_IE=1 & Rst_Pull=NONE -> ERROR
    s3 = _make_workbook(
        tmp_path / "r4_pkg.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_DP",
                "ANA_DIRECT",
                "A1",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dp",
                diff="USB_D",
            ),
            _pin_row(
                5,
                "PAD_DM",
                "ANA_DIRECT",
                "A2",
                "N",
                "BANK0",
                "",
                "",
                "HARD_MACRO_BYPASS",
                "",
                "",
                "",
                ana_sig="usb_dm",
                diff="USB_D",
            ),
            _pin_row(
                6,
                "PAD_FLT",
                "DIGITAL",
                "A3",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                pull="NONE",
                rst_ie="1",
                funcs=["GPIO0[0]"],
            ),
        ],
    )
    out3 = tmp_path / "out_r4_pkg"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s3),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out3),
                "--targets",
                "pkg_pcb",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    pinmap = out3 / "pkg_pcb" / "pkg_pinmap.csv"
    with pinmap.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
        fnames = list(rows[0].keys())

    # Whole diff-pair side move (N -> E) -> PASS with INFO
    dp_move = [dict(r) for r in rows]
    for r in dp_move:
        if r["Pad_Name"] in ("PAD_DP", "PAD_DM"):
            r["Side"] = "E"
    p_mv = tmp_path / "dp_move.csv"
    with p_mv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fnames)
        w.writeheader()
        w.writerows(dp_move)
    r_mv = runner.invoke(main, ["diff-pkg", "--spec", str(s3), "--returned", str(p_mv), "--tech", str(ASIC_TECH)])
    assert r_mv.exit_code == 0 and "Side updated" in r_mv.output

    # Bonded pad changed to NC with floating reset state -> FAIL
    nc_flt = [dict(r) for r in rows]
    for r in nc_flt:
        if r["Pad_Name"] == "PAD_FLT":
            r["Ball_No"] = "NC"
    p_nc = tmp_path / "nc_flt.csv"
    with p_nc.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fnames)
        w.writeheader()
        w.writerows(nc_flt)
    r_nc = runner.invoke(main, ["diff-pkg", "--spec", str(s3), "--returned", str(p_nc), "--tech", str(ASIC_TECH)])
    assert r_nc.exit_code != 0 and "floating leakage" in r_nc.output


# =========================================================================
# ROUND 5 FINAL RELEASE-CANDIDATE REGRESSION TESTS (T5.2)
# =========================================================================


def test_round5_final_rc_regressions(tmp_path: Path) -> None:
    from pinmux_gen.utils import eval_bool_expr

    runner = CliRunner()

    # 1. P0-1, P0-2, P1-4: UPF 2.1 decoupled iso_signal, PD_MAIN no double prefix, UPF 1.0 split syntax, ANA_MIXED + TIE0
    s_upf21 = _make_workbook(
        tmp_path / "r5_upf21.xlsx",
        _base_globals(upf_version="2.1"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "PD_MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                5,
                "PAD_ANA",
                "ANA_MIXED",
                "A2",
                "N",
                "BANK0",
                "PD_MAIN",
                "MAIN",
                "GPIO_ANA_SW_1V8",
                "0",
                ds="4mA",
                sleep="TIE0",
                hold="main_pad_hold",
                ana_sig="adc_in0",
                rst_ana=1,
                funcs=["GPIO0[1]"],
            ),
        ],
    )
    rep_upf = lint_ir(parse_spec(s_upf21, ASIC_TECH))
    assert not rep_upf.errors
    assert any(w.code == "W_ANA_SLEEP_CONFLICT" for w in rep_upf.warnings)

    out_u21 = tmp_path / "out_u21"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_upf21),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_u21),
                "--targets",
                "upf,manifest",
            ],
        ).exit_code
        == 0
    )
    upf21_txt = (out_u21 / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "-isolation_signal pd_main_iso_en" in upf21_txt
    assert "-isolation_signal main_pad_hold" not in upf21_txt
    assert "-domain PD_MAIN " in upf21_txt
    assert "PD_PD_MAIN" not in upf21_txt
    # ANA_MIXED with rst_ana_en=1 + TIE0 must NOT clamp pad_oe to 1
    ana_c1_lines = [ln for ln in upf21_txt.splitlines() if "iso_pad_ana_c1" in ln]
    assert ana_c1_lines and "pad_ana_soft_hold_en" in ana_c1_lines[0] and "pad_ana_pad_oe" not in ana_c1_lines[0]
    assert any("iso_pad_ana_c0" in ln and "pad_ana_pad_ana_en" in ln for ln in upf21_txt.splitlines())
    assert "save=pmu_save_main" in upf21_txt
    m21 = yaml.safe_load((out_u21 / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert m21["artifacts"]["upf"]["version"] == "2.1"
    assert m21["padring"]["inst_name"] == "u_padring"

    # UPF 1.0 split syntax
    s_upf10 = _make_workbook(
        tmp_path / "r5_upf10.xlsx",
        _base_globals(upf_version="1.0"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
        ],
    )
    out_u10 = tmp_path / "out_u10"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_upf10),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_u10),
                "--targets",
                "upf",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    upf10_txt = (out_u10 / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "set_related_supply_net" in upf10_txt
    assert "set_isolation_control iso_pad_g0_c0 -domain PD_MAIN -isolation_signal pd_main_iso_en" in upf10_txt
    assert "-isolation_supply_set" not in upf10_txt

    # 2. P0-4: Compound negated Enable_Expr SDC (~dft_scan_n & ~dft_bypass_n, ~a | b)
    assert eval_bool_expr("~a & ~b", {"a": 1, "b": 0}) is False
    assert eval_bool_expr("~a | b", {"a": 1, "b": 0}) is False
    assert eval_bool_expr("~(a | b)", {"a": 0, "b": 0}) is True
    assert eval_bool_expr("a == 1", {"a": 1}) is None  # unsupported syntax safely returns None

    s_sdc = _make_workbook(
        tmp_path / "r5_sdc.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4, "PAD_G0", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
        ],
        [
            ["SCAN", 80, "~dft_scan_n & ~dft_bypass_n", "OE0_IE0_KEEP_PULL", "Y"],
            ["ATB", 60, "~atb_en_n | atb_force", "FUNC_KEEP", "N"],
        ],
    )
    out_sdc = tmp_path / "out_r5_sdc"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_sdc),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_sdc),
                "--targets",
                "sdc,pnr",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    fb_txt = (out_sdc / "sdc" / "pinmux_case_func_base.sdc").read_text(encoding="utf-8")
    sc_txt = (out_sdc / "sdc" / "pinmux_case_scan.sdc").read_text(encoding="utf-8")
    fb_vals = {
        m.group(2): int(m.group(1))
        for m in re.finditer(
            r"set_case_analysis ([01]) \[get_pins -quiet \$\{PINMUX_HIER_PREFIX\}\*/([A-Za-z0-9_]+)\]", fb_txt
        )
    }
    sc_vals = {
        m.group(2): int(m.group(1))
        for m in re.finditer(
            r"set_case_analysis ([01]) \[get_pins -quiet \$\{PINMUX_HIER_PREFIX\}\*/([A-Za-z0-9_]+)\]", sc_txt
        )
    }
    assert eval_bool_expr("~dft_scan_n & ~dft_bypass_n", fb_vals) is False
    assert eval_bool_expr("~atb_en_n | atb_force", fb_vals) is False
    assert eval_bool_expr("~dft_scan_n & ~dft_bypass_n", sc_vals) is True
    assert "# WARNING:" not in fb_txt and "# WARNING:" not in sc_txt

    # 3. P1-6: PINMUX_HIER_PREFIX without trailing slash passes tclsh SDC & Preserve dry-run
    if shutil.which("tclsh"):
        drv = tmp_path / "drv_noslash.tcl"
        drv.write_text(
            f"""
set PINMUX_HIER_PREFIX "u_pinmux_top"
set PINMUX_STAGE "synth"
proc get_pins {{args}} {{
  set pat [lindex $args end]
  if {{![string match "u_pinmux_top/*" $pat]}} {{ puts "BAD_PREFIX: $pat"; exit 1 }}
  return $pat
}}
proc get_cells {{args}} {{ return [lindex $args end] }}
proc get_nets {{args}} {{ return [lindex $args end] }}
proc get_designs {{args}} {{ return [lindex $args end] }}
proc set_case_analysis {{v p}} {{}}
proc set_false_path {{args}} {{}}
proc set_dont_touch {{args}} {{}}
proc set_ungroup {{args}} {{}}
source "{out_sdc / "sdc" / "pinmux_case_func_base.sdc"}"
source "{out_sdc / "pnr" / "pinmux_preserve_snps.tcl"}"
puts "NOSLASH_PASS"
""",
            encoding="utf-8",
        )
        p_ns = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert p_ns.returncode == 0 and "NOSLASH_PASS" in p_ns.stdout, p_ns.stdout + p_ns.stderr

    # 4. P0-5 & P1-9: FPGA + pg_in_rtl=true + split_by_side=true + --csr-tech ASIC_TECH strict Verilator & port isomorphism
    s_fpga = _make_workbook(
        tmp_path / "r5_fpga.xlsx",
        _base_globals(pg_in_rtl="true", split_by_side="true"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["I2C0_SDA", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_CNW", "CORNER", "", "NW", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(2, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(3, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(4, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                5,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                6,
                "PAD_SDA",
                "DIGITAL",
                "A2",
                "S",
                "BANK0",
                "MAIN",
                "MAIN",
                "I2C_1V8_FS",
                "0",
                ds="4mA",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["I2C0_SDA"],
            ),
        ],
    )
    out_asic_iso = tmp_path / "out_asic_iso"
    out_fpga_iso = tmp_path / "out_fpga_iso"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_fpga),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_asic_iso),
                "--targets",
                "rtl,csr",
                "--strict",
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
                str(s_fpga),
                "--tech",
                str(FPGA_TECH),
                "--csr-tech",
                str(ASIC_TECH),
                "--out",
                str(out_fpga_iso),
                "--targets",
                "rtl,csr,manifest",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    # dft_pad_bypass_main.sv port declarations must match ASIC 100%
    asic_dft_hdr = (out_asic_iso / "rtl" / "dft_pad_bypass_main.sv").read_text(encoding="utf-8").split(");")[0]
    fpga_dft_hdr = (out_fpga_iso / "rtl" / "dft_pad_bypass_main.sv").read_text(encoding="utf-8").split(");")[0]
    assert asic_dft_hdr == fpga_dft_hdr
    assert (out_fpga_iso / "rtl" / "pinmux_ret_aon.sv").exists()
    m_fpga = yaml.safe_load((out_fpga_iso / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert m_fpga["padring"]["soft_ret_pads"] == ["PAD_SDA"]
    assert set(m_fpga["padring"]["active_sides"]) == {"N", "S"}
    if shutil.which("verilator"):
        _verilator_strict_lint(tmp_path, sorted((out_fpga_iso / "rtl").glob("*.sv")))

    # 5. P0-6 (MODE_ENTRY reset self-lockout), P0-7 (pack cross Owner_IP), P1-3 (Enable_Expr vs Hold_Ctrl & SV keyword)
    s_lint = _make_workbook(
        tmp_path / "r5_lint.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "pack"],
            ["GPIO0[1]", "misc", "IO", 0, "high", "N", "N", "REG_SEL", "pack"],
            ["OUT_ONLY", "sys", "O", "", "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                3,
                "PAD_G1",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                hold="main_pad_hold",
                funcs=["GPIO0[1]"],
            ),
            _pin_row(
                4,
                "PAD_ME_EMPTY",
                "DIGITAL",
                "A3",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "",
                rst_ie="AUTO",
                funcs=[],
            ),
            _pin_row(
                5, "PAD_ME_OUT", "DIGITAL", "A4", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["OUT_ONLY"]
            ),
            _pin_row(
                6,
                "PAD_ME_ANA",
                "ANA_MIXED",
                "A5",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_ANA_SW_1V8",
                "0",
                ds="4mA",
                ana_sig="a_me",
                rst_ana=1,
                funcs=["GPIO0[0]"],
            ),
        ],
        [
            ["M1", 90, "main_pad_hold", "OE0_IE0_KEEP_PULL", "Y"],
            ["M2", 80, "time", "OE0_IE0_KEEP_PULL", "Y"],
        ],
        [
            ["M1", "PAD_ME_EMPTY", "MODE_ENTRY", "me0", ""],
            ["M1", "PAD_ME_OUT", "MODE_ENTRY", "me1", ""],
            ["M1", "PAD_ME_ANA", "MODE_ENTRY", "me2", ""],
        ],
    )
    errs_l = lint_ir(parse_spec(s_lint, ASIC_TECH)).errors
    codes_l = {e.code for e in errs_l}
    assert {"E_PACK_OWNER_CONFLICT", "E_DFT_SIG_CONFLICT", "E_IDENT_INVALID", "E_DFT_SELF_LOCKOUT"} <= codes_l
    me_msgs = [e.message for e in errs_l if e.code == "E_DFT_SELF_LOCKOUT"]
    assert any("PAD_ME_EMPTY" in m for m in me_msgs)
    assert any("PAD_ME_OUT" in m for m in me_msgs)
    assert any("PAD_ME_ANA" in m for m in me_msgs)

    # 6. P1-1 (DS 4-bit layout invalid) & P1-2 (pruned PULL/SMT fallback to Excel reset values)
    bad_layout = tmp_path / "bad_layout.yaml"
    bad_layout.write_text(
        """
reg_width: 32
addr_step: 4
pad_reg_fields:
  - { name: "FUNC_SEL", bits: "3:0", sw: "rw", hw: "r", warl_require: "has_mux", rst_from: "Rst_Func", bind_enum: true }
  - { name: "DS", bits: "9:6", sw: "rw", hw: "r", warl_require: "ports.ds", rst_from: "Rst_DS" }
""",
        encoding="utf-8",
    )
    assert any(e.code == "E_REG_LAYOUT_INVALID" for e in lint_ir(parse_spec(s_upf10, ASIC_TECH, bad_layout)).errors)

    pruned_layout = tmp_path / "pruned_layout.yaml"
    pruned_layout.write_text(
        """
reg_width: 32
addr_step: 4
pad_reg_fields:
  - { name: "FUNC_SEL", bits: "3:0", sw: "rw", hw: "r", warl_require: "has_mux", rst_from: "Rst_Func", bind_enum: true }
  - { name: "DS", bits: "8:6", sw: "rw", hw: "r", warl_require: "ports.ds", rst_from: "Rst_DS" }
""",
        encoding="utf-8",
    )
    s_pruned = _make_workbook(
        tmp_path / "r5_pruned.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                pull="PU",
                smt=1,
                funcs=["GPIO0[0]"],
            ),
        ],
    )
    out_pr = tmp_path / "out_pruned"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_pruned),
                "--tech",
                str(ASIC_TECH),
                "--reg-layout",
                str(pruned_layout),
                "--out",
                str(out_pr),
                "--targets",
                "rtl",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    core_pr = (out_pr / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "assign pad_g0_core_pull       = 2'd1;" in core_pr
    assert "assign pad_g0_core_smt        = 1'b1;" in core_pr

    # 7. P1-7: Empty --targets exits with code 2
    r_empty = runner.invoke(
        main,
        ["gen", "--spec", str(s_upf10), "--tech", str(ASIC_TECH), "--out", str(tmp_path / "out_e"), "--targets", ""],
    )
    assert r_empty.exit_code == 2

    # 8. P1-8: pkg_diff rejects Side=NW and treats ball case-insensitively ("a1" vs "A1" -> 0 updates)
    out_p8 = tmp_path / "out_p8"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_upf10),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_p8),
                "--targets",
                "pkg_pcb",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    pm_csv = out_p8 / "pkg_pcb" / "pkg_pinmap.csv"
    with pm_csv.open("r", encoding="utf-8", newline="") as fh:
        p8_rows = list(csv.DictReader(fh))
        p8_fields = list(p8_rows[0].keys())

    # Lowercase ball "a1" vs "A1" -> 0 update(s)
    case_rows = [dict(r) for r in p8_rows]
    for r in case_rows:
        if r["Pad_Name"] == "PAD_G0":
            r["Ball_No"] = "a1"
    c_csv = tmp_path / "case_ball.csv"
    with c_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=p8_fields)
        w.writeheader()
        w.writerows(case_rows)
    r_case = runner.invoke(
        main, ["diff-pkg", "--spec", str(s_upf10), "--returned", str(c_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_case.exit_code == 0 and "0 update(s)" in r_case.output

    # Corner Side "NW" in returned ballmap -> ERROR
    nw_rows = [dict(r) for r in p8_rows]
    for r in nw_rows:
        if r["Pad_Name"] == "PAD_G0":
            r["Side"] = "NW"
    nw_csv = tmp_path / "nw_side.csv"
    with nw_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=p8_fields)
        w.writeheader()
        w.writerows(nw_rows)
    r_nw = runner.invoke(
        main, ["diff-pkg", "--spec", str(s_upf10), "--returned", str(nw_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_nw.exit_code != 0 and "Invalid or empty Side" in r_nw.output


# =========================================================================
# ROUND 6 ZERO-DEFECT SIGNOFF REGRESSION TESTS (T5.2)
# =========================================================================


def test_round6_zero_defect_signoff(tmp_path: Path) -> None:
    from pinmux_gen.utils import eval_bool_expr

    runner = CliRunner()

    # 1. P1-1: IEEE 1800 precedence & ? wildcard literal stripping
    assert eval_bool_expr("a | b && c", {"a": 1, "b": 0, "c": 0}) is False
    assert eval_bool_expr("a || b & c", {"a": 1, "b": 0, "c": 0}) is True
    assert extract_expr_identifiers("dft_en & 1'b?") == ["dft_en"]

    # 2. P0-1: reg_addr_step=0 must NOT hang parse_spec(), and linter reports E_ENUM_INVALID
    s_step0 = _make_workbook(
        tmp_path / "r6_step0.xlsx",
        _base_globals(reg_addr_step="0"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2, "PAD_G0", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]
            ),
            _pin_row(
                3, "PAD_G1", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
        ],
    )
    ir_step0 = parse_spec(s_step0, ASIC_TECH)
    assert any(e.code == "E_ENUM_INVALID" and "reg_addr_step" in e.location for e in lint_ir(ir_step0).errors)

    # 3. P0-2, P0-3, P1-3, P1-4, P2-1: Hold_Ctrl/Dft_Sig keywords, bad iso_ctrl_pattern, derived W_ISO_HOLD_SAME,
    #    E_BANK_SUPPLY_INVALID, E_DFT_CLK_MULTI_PAD, RDL reserved Pad_Name="arst_n"
    s_l6 = _make_workbook(
        tmp_path / "r6_lint.xlsx",
        _base_globals(iso_ctrl_pattern="pd_{bad}_iso"),
        [
            ["BANK0", "", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16],
        ],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "arst_n",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                hold="reg",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                3, "PAD_G1", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
        ],
        [
            ["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"],
            ["ATB", 60, "dft_atb_mode", "FUNC_KEEP", "N"],
        ],
        [
            ["SCAN", "arst_n", "SCAN_CLK", "shared_sclk", ""],
            ["ATB", "PAD_G1", "SCAN_CLK", "shared_sclk", ""],
            ["SCAN", "PAD_G1", "SCAN_IN", "time", ""],
        ],
    )
    rep_l6 = lint_ir(parse_spec(s_l6, ASIC_TECH))
    codes_l6 = {e.code for e in rep_l6.errors}
    assert {"E_ISO_PATTERN_INVALID", "E_BANK_SUPPLY_INVALID", "E_IDENT_INVALID", "E_DFT_CLK_MULTI_PAD"} <= codes_l6

    # Derived E_ISO_CONFLICT when Hold_Ctrl == default derived pd_main_iso_en
    s_iso_same = _make_workbook(
        tmp_path / "r6_iso_same.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="pd_main_iso_en",
                funcs=["GPIO0[0]"],
            ),
        ],
    )
    assert any(e.code == "E_ISO_CONFLICT" for e in lint_ir(parse_spec(s_iso_same, ASIC_TECH)).errors)

    # E_ANA_AIO_MISSING (ASIC ANA_MIXED missing aio_port) & E_REG_LAYOUT_INVALID (reg_width=24 + dup field)
    bad_tech = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    bad_tech["io_cells"]["GPIO_ANA_SW_1V8"]["analog"].pop("aio_port", None)
    bad_tech_p = tmp_path / "bad_tech.yaml"
    bad_tech_p.write_text(yaml.safe_dump(bad_tech), encoding="utf-8")
    s_aio = _make_workbook(
        tmp_path / "r6_aio.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_ANA",
                "ANA_MIXED",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_ANA_SW_1V8",
                "0",
                ds="4mA",
                ana_sig="adc0",
                funcs=["GPIO0[0]"],
            ),
        ],
    )
    assert any(e.code == "E_ANA_AIO_MISSING" for e in lint_ir(parse_spec(s_aio, bad_tech_p)).errors)

    bad_rl = tmp_path / "bad_rl_r6.yaml"
    bad_rl.write_text(
        "reg_width: 24\naddr_step: 4\npad_reg_fields:\n"
        '  - { name: "FUNC_SEL", bits: "3:0" }\n'
        '  - { name: "func_sel", bits: "7:4" }\n',
        encoding="utf-8",
    )
    rl_errs = [e for e in lint_ir(parse_spec(s_iso_same, ASIC_TECH, bad_rl)).errors if e.code == "E_REG_LAYOUT_INVALID"]
    assert any("reg_width" in e.message for e in rl_errs)
    assert any("Duplicate" in e.message for e in rl_errs)

    # 4. P0-4 & P0-5: 4-corner distinct orientations in chip.io + no empty side blocks + place_io before filler
    s_4c = _make_workbook(
        tmp_path / "r6_4c.xlsx",
        _base_globals(pg_in_rtl="true"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["CLK_REF", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"],
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_CNW", "CORNER", "", "NW", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(2, "PAD_CNE", "CORNER", "", "NE", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(3, "PAD_CSE", "CORNER", "", "SE", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(4, "PAD_CSW", "CORNER", "", "SW", "BANK0", "", "", "CORNER", "", "", ""),
            _pin_row(5, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(6, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(7, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                8,
                "PAD_CLK",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["CLK_REF"],
            ),
            _pin_row(
                9,
                "PAD_ANA",
                "ANA_MIXED",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_ANA_SW_1V8",
                "0",
                ds="4mA",
                sleep="HIGHZ",
                hold="main_pad_hold",
                ana_sig="adc_sig",
                funcs=["GPIO0[0]"],
            ),
        ],
        [
            ["IDDQ", 100, "dft_en & ~scan_sel", "OE0_IE0_PULL_NONE", "Y"],
            ["SCAN", 80, "dft_en", "OE0_IE0_KEEP_PULL", "Y"],
        ],
    )
    out_4c = tmp_path / "out_r6_4c"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_4c),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_4c),
                "--targets",
                "all",
                "--strict",
            ],
        ).exit_code
        == 0
    )

    chip_io = (out_4c / "pnr" / "chip.io").read_text(encoding="utf-8")
    assert 'name="u_padring/u_pad_cnw" orientation=R180' in chip_io
    assert 'name="u_padring/u_pad_cne" orientation=R90' in chip_io
    assert 'name="u_padring/u_pad_cse" orientation=R0' in chip_io
    assert 'name="u_padring/u_pad_csw" orientation=R270' in chip_io
    assert "(bottom\n" not in chip_io and "(east\n" not in chip_io and "(left\n" not in chip_io

    icc_4c = (out_4c / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8").splitlines()
    idx_place = next(i for i, ln in enumerate(icc_4c) if ln.strip() == "place_io")
    idx_filler = next(i for i, ln in enumerate(icc_4c) if ln.strip().startswith("create_io_filler_cells"))
    assert idx_place < idx_filler

    # 5. P1-6: Single-source Is_Clock=Y input uses protected CKMUX2 + zero comb gate + strict Verilator + Cadence _pm_set_db
    core_4c = (out_4c / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "CKMUX2D2BWP30P140 u_ckmux_in_clk_ref" in core_4c
    assert "clk_ref_from_pad_clk" not in core_4c
    snps_p = (out_4c / "pnr" / "pinmux_preserve_snps.tcl").read_text(encoding="utf-8")
    cdns_p = (out_4c / "pnr" / "pinmux_preserve_cdns.tcl").read_text(encoding="utf-8")
    assert "u_ckmux_in_clk_ref" in snps_p and "u_ckmux_in_clk_ref" in cdns_p
    assert "proc _pm_set_db" in cdns_p
    if shutil.which("verilator"):
        _verilator_strict_lint(tmp_path, sorted((out_4c / "rtl").glob("*.sv")))

    # Cadence _pm_set_db empty-collection tclsh dry-run
    if shutil.which("tclsh"):
        cdns_drv = tmp_path / "drv_cdns_empty.tcl"
        cdns_drv.write_text(
            f"""
set PINMUX_STAGE "synth"
proc get_db {{kind pat}} {{ return [list] }}
proc set_db {{objs attr val}} {{
  if {{[llength $objs] == 0}} {{ puts "EMPTY_SET_DB_ERROR"; exit 1 }}
}}
source "{out_4c / "pnr" / "pinmux_preserve_cdns.tcl"}"
puts "CDNS_EMPTY_GUARD_PASS"
""",
            encoding="utf-8",
        )
        p_cdns = subprocess.run(["tclsh", str(cdns_drv)], capture_output=True, text=True)
        assert p_cdns.returncode == 0 and "CDNS_EMPTY_GUARD_PASS" in p_cdns.stdout, p_cdns.stdout + p_cdns.stderr

    # 6. P0-7: Higher-priority DFT mode (IDDQ: dft_en & ~scan_sel) must NOT mask SCAN (dft_en)
    scan_sdc = (out_4c / "sdc" / "pinmux_case_scan.sdc").read_text(encoding="utf-8")
    scan_vals = {
        m.group(2): int(m.group(1))
        for m in re.finditer(
            r"set_case_analysis ([01]) \[get_pins -quiet \$\{PINMUX_HIER_PREFIX\}\*/([A-Za-z0-9_]+)\]", scan_sdc
        )
    }
    assert scan_vals.get("dft_en") == 1 and scan_vals.get("scan_sel") == 1
    assert eval_bool_expr("dft_en", scan_vals) is True
    assert eval_bool_expr("dft_en & ~scan_sel", scan_vals) is False
    assert "# WARNING:" not in scan_sdc

    # 7. P0-6 & P1-9: UPF 2.1 & UPF 1.0 tclsh dry-run
    s_4c_u10 = _make_workbook(
        tmp_path / "r6_4c_u10.xlsx",
        _base_globals(pg_in_rtl="true", upf_version="1.0"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_AON", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_G0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
        ],
    )
    out_u10_r6 = tmp_path / "out_r6_u10"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_4c_u10),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_u10_r6),
                "--targets",
                "upf",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    if shutil.which("tclsh"):
        upf_drv = tmp_path / "drv_upf.tcl"
        upf_drv.write_text(
            f"""
set PINMUX_HIER_PREFIX "u_top/"
set PINMUX_PADRING_INST "u_padring"
set iso21_cnt 0
set iso10_cnt 0
set isoctrl10_cnt 0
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
proc connect_supply_net {{args}} {{
  foreach a $args {{ _check_no_dollar $a }}
}}
proc set_isolation {{name args}} {{
  global mode iso21_cnt iso10_cnt
  _check_no_dollar [concat [list $name] $args]
  if {{$mode eq "2.1"}} {{
    if {{[lsearch -exact $args "-isolation_supply_set"] < 0}} {{ puts "MISSING_SS21"; exit 1 }}
    incr iso21_cnt
  }} else {{
    if {{[lsearch -exact $args "-isolation_power_net"] < 0 || [lsearch -exact $args "-isolation_ground_net"] < 0}} {{
      puts "MISSING_PWR10: $args"
      exit 1
    }}
    incr iso10_cnt
  }}
}}
proc set_isolation_control {{name args}} {{
  global isoctrl10_cnt
  if {{[lsearch -exact $args "-isolation_signal"] < 0}} {{ exit 1 }}
  incr isoctrl10_cnt
}}
set mode "2.1"
source "{out_4c / "upf" / "pinmux_upf_fragment.upf"}"
set mode "1.0"
source "{out_u10_r6 / "upf" / "pinmux_upf_fragment.upf"}"
if {{$iso21_cnt == 0 || $iso10_cnt == 0 || $isoctrl10_cnt != $iso10_cnt}} {{ exit 1 }}
puts "UPF_TCLSH_PASS"
""",
            encoding="utf-8",
        )
        p_upf = subprocess.run(["tclsh", str(upf_drv)], capture_output=True, text=True)
        assert p_upf.returncode == 0 and "UPF_TCLSH_PASS" in p_upf.stdout, p_upf.stdout + p_upf.stderr

    # 8. P1-8 & P2-3: formal_conn_func.csv has Pad_Kind column; pkg_diff blocks duplicate Ring_Order & PG->NC
    with (out_4c / "verify" / "formal_conn_func.csv").open("r", encoding="utf-8", newline="") as fh:
        f_rows = list(csv.DictReader(fh))
    assert "Pad_Kind" in f_rows[0]
    ana_row = next(r for r in f_rows if r["Pad_Name"] == "PAD_ANA")
    assert ana_row["Pad_Kind"] == "ANA_MIXED"

    pm_4c = out_4c / "pkg_pcb" / "pkg_pinmap.csv"
    with pm_4c.open("r", encoding="utf-8", newline="") as fh:
        pm_rows = list(csv.DictReader(fh))
        pm_fields = list(pm_rows[0].keys())

    # Duplicate Ring_Order + PG changed to NC -> ERROR
    bad_pm = [dict(r) for r in pm_rows]
    bad_pm[1]["Ring_Order"] = bad_pm[0]["Ring_Order"]
    for r in bad_pm:
        if r["Pad_Name"] == "PAD_VDD":
            r["Ball_No"] = "NC"
    bad_pm_csv = tmp_path / "bad_pm_r6.csv"
    with bad_pm_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=pm_fields)
        w.writeheader()
        w.writerows(bad_pm)
    r_bad_pm = runner.invoke(
        main, ["diff-pkg", "--spec", str(s_4c), "--returned", str(bad_pm_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_bad_pm.exit_code != 0
    assert "Duplicate Ring_Order" in r_bad_pm.output
    assert "Bonded PG pad" in r_bad_pm.output


# =========================================================================
# ROUND 7 FINAL LOCKDOWN REGRESSION TESTS (Phase 5)
# =========================================================================


def test_round7_final_lockdown_regressions(tmp_path: Path) -> None:
    runner = CliRunner()

    # 1. P0-1: Sleep TIE0/TIE1/HIGHZ input isolation simulation (iverilog)
    s_slp = _make_workbook(
        tmp_path / "r7_sleep_iso.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_RX",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="HIGHZ",
                hold="main_pad_hold",
                funcs=["UART0_RX"],
            ),
        ],
    )
    out_slp = tmp_path / "out_r7_slp"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_slp),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_slp),
                "--targets",
                "rtl",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    if shutil.which("iverilog") and shutil.which("vvp"):
        tb = tmp_path / "tb_r7_slp.sv"
        tb.write_text(
            """
`timescale 1ns/1ps
module tb_r7_slp;
  logic [2:0] cfg_sleep;
  logic main_pad_hold, pad_c, pin_uart0_rx_i;
  logic c_o, c_c, c_oe, c_ie, c_od, c_vod, c_ana, c_smt, c_sr, c_in_iso;
  logic [1:0] c_pull;
  logic [2:0] c_ds, c_sleep;
  logic p_o, p_oe, p_ie, p_od, p_vod, p_ana, p_smt, p_sr, p_hold;
  logic [1:0] p_pull;
  logic [2:0] p_ds;

  pinmux_core_main u_core (
    .cfg_pad_rx_pull(2'd0), .cfg_pad_rx_ds(2'd0), .cfg_pad_rx_smt(1'b0), .cfg_pad_rx_sr(1'b0),
    .cfg_pad_rx_ie_ovr_en(1'b0), .cfg_pad_rx_ie_ovr_val(1'b0),
    .cfg_pad_rx_oe_ovr_en(1'b0), .cfg_pad_rx_oe_ovr_val(1'b0),
    .cfg_pad_rx_sleep_mode(cfg_sleep),
    .pin_uart0_rx_i(pin_uart0_rx_i),
    .pad_rx_core_o(c_o), .pad_rx_core_c(c_c), .pad_rx_core_oe(c_oe), .pad_rx_core_ie(c_ie),
    .pad_rx_core_od_en(c_od), .pad_rx_core_virt_od_en(c_vod), .pad_rx_core_ana_en(c_ana),
    .pad_rx_core_pull(c_pull), .pad_rx_core_ds(c_ds), .pad_rx_core_smt(c_smt), .pad_rx_core_sr(c_sr),
    .pad_rx_core_sleep_mode(c_sleep), .pad_rx_core_in_iso(c_in_iso)
  );
  dft_pad_bypass_main u_dft (
    .main_pad_hold(main_pad_hold),
    .pad_rx_core_o(c_o), .pad_rx_core_c(c_c), .pad_rx_core_oe(c_oe), .pad_rx_core_ie(c_ie),
    .pad_rx_core_od_en(c_od), .pad_rx_core_virt_od_en(c_vod), .pad_rx_core_ana_en(c_ana),
    .pad_rx_core_pull(c_pull), .pad_rx_core_ds(c_ds), .pad_rx_core_smt(c_smt), .pad_rx_core_sr(c_sr),
    .pad_rx_core_sleep_mode(c_sleep), .pad_rx_core_in_iso(c_in_iso),
    .pad_rx_pad_o(p_o), .pad_rx_pad_c(pad_c), .pad_rx_pad_oe(p_oe), .pad_rx_pad_ie(p_ie),
    .pad_rx_pad_od_en(p_od), .pad_rx_pad_virt_od_en(p_vod), .pad_rx_pad_ana_en(p_ana),
    .pad_rx_pad_pull(p_pull), .pad_rx_pad_ds(p_ds), .pad_rx_pad_smt(p_smt), .pad_rx_pad_sr(p_sr),
    .pad_rx_pad_hold_en(p_hold)
  );
  initial begin
    pad_c = 1'b0;
    main_pad_hold = 1'b0;
    cfg_sleep = 3'd3; #1;
    if (pin_uart0_rx_i !== 1'b0 || c_in_iso !== 1'b0) $fatal(1, "active passthrough failed");

    main_pad_hold = 1'b1;
    cfg_sleep = 3'd1; #1; // TIE0
    if (c_in_iso !== 1'b1 || pin_uart0_rx_i !== 1'b1 || p_ie !== 1'b0) $fatal(1, "TIE0 iso failed");
    cfg_sleep = 3'd2; #1; // TIE1
    if (c_in_iso !== 1'b1 || pin_uart0_rx_i !== 1'b1 || p_ie !== 1'b0) $fatal(1, "TIE1 iso failed");
    cfg_sleep = 3'd3; #1; // HIGHZ
    if (c_in_iso !== 1'b1 || pin_uart0_rx_i !== 1'b1 || p_ie !== 1'b0) $fatal(1, "HIGHZ iso failed");

    main_pad_hold = 1'b0; #1;
    if (c_in_iso !== 1'b0 || pin_uart0_rx_i !== 1'b0) $fatal(1, "wakeup restore failed");
    $display("R7_SLEEP_ISO_SIM_PASS");
    $finish;
  end
endmodule
""",
            encoding="utf-8",
        )
        vvp_bin = tmp_path / "tb_r7_slp.vvp"
        c_proc = subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-o",
                str(vvp_bin),
                str(out_slp / "rtl" / "pinmux_pkg.sv"),
                str(out_slp / "rtl" / "pinmux_core_main.sv"),
                str(out_slp / "rtl" / "dft_pad_bypass_main.sv"),
                str(tb),
            ],
            capture_output=True,
            text=True,
        )
        assert c_proc.returncode == 0, c_proc.stderr
        r_proc = subprocess.run(["vvp", str(vvp_bin)], capture_output=True, text=True)
        assert r_proc.returncode == 0 and "R7_SLEEP_ISO_SIM_PASS" in r_proc.stdout, r_proc.stdout + r_proc.stderr

    # 2. P0-2, P0-3, P1-6, P1-7, P1-8, P1-9: case-insensitive collisions, reserved names, DIGITAL+analog cell,
    #    E_DUP_RING_ORDER, E_DIFF_PAIR_COUNT/SPLIT, "-" placeholders, PD_1V8 iso_ctrl_pattern, E_DFT_EXPR_SYNTAX
    s_ci = _make_workbook(
        tmp_path / "r7_lint.xlsx",
        _base_globals(iso_ctrl_pattern="{domain_lower}_iso"),
        [
            ["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16],
            ["bank0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16],
        ],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["IN_DASH", "sys", "I", "-", "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_D1",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "GRP",
                "GPIO_1V8_BI",
                "0",
                hold="-",
                diff="DP_SOLO",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                2,
                "PAD_D2",
                "DIGITAL",
                "A2",
                "S",
                "BANK0",
                "main",
                "grp",
                "GPIO_ANA_SW_1V8",
                "0",
                ds="4mA",
                rst_ana=1,
                diff="DP_SPLIT",
                funcs=["GPIO0[1]"],
            ),
            _pin_row(
                4,
                "PAD_D3",
                "DIGITAL",
                "A3",
                "N",
                "BANK0",
                "PD_1V8",
                "GRP1V8",
                "GPIO_1V8_BI",
                "0",
                sleep="HIGHZ",
                hold="h_1v8",
                diff="DP_SPLIT",
                funcs=["IN_DASH"],
            ),
        ],
        [
            ["func", 90, "dft_en & (scan_sel", "OE0_IE0_KEEP_PULL", "Y"],
        ],
        [
            ["func", "PAD_D1", "SCAN_IN", "-", ""],
        ],
        [
            ["base", "PAD_D1", "0", ""],
            ["qspi", "PAD_D1", "0", ""],
            ["func_qspi", "PAD_D1", "0", ""],
        ],
    )
    errs_ci = lint_ir(parse_spec(s_ci, ASIC_TECH)).errors
    codes_ci = {e.code for e in errs_ci}
    assert {
        "E_IDENT_COLLISION",
        "E_IDENT_INVALID",
        "E_CELL_CAT_MISMATCH",
        "E_DIG_RST_ANA_EN",
        "E_DUP_RING_ORDER",
        "E_DIFF_PAIR_COUNT",
        "E_DIFF_PAIR_SPLIT",
        "E_ENUM_INVALID",
        "E_ISO_PATTERN_INVALID",
        "E_DFT_EXPR_SYNTAX",
    } <= codes_ci
    assert any(e.code == "E_IDENT_COLLISION" and "bank0" in e.message.lower() for e in errs_ci)
    assert any(e.code == "E_IDENT_COLLISION" and "grp" in e.message.lower() for e in errs_ci)
    assert any(e.code == "E_IDENT_COLLISION" and "qspi" in e.message.lower() for e in errs_ci)
    assert any(e.code == "E_IDENT_INVALID" and "func" in e.message.lower() for e in errs_ci)
    assert any(e.code == "E_IDENT_INVALID" and "base" in e.message.lower() for e in errs_ci)
    assert any(e.code == "E_DUP_RING_ORDER" and "PAD_D2" in e.location for e in errs_ci)

    # 3. P0-4: Reversed / malformed reg_layout bits must not crash parse_spec()
    bad_bits_rl = tmp_path / "bad_bits_rl.yaml"
    bad_bits_rl.write_text(
        "reg_width: 32\naddr_step: 4\npad_reg_fields:\n"
        '  - { name: "FUNC_SEL", bits: "0:3", sw: "rw", hw: "r", warl_require: "has_mux", rst_from: "Rst_Func" }\n'
        '  - { name: "DS", bits: "bad", sw: "rw", hw: "r", warl_require: "ports.ds", rst_from: "Rst_DS" }\n',
        encoding="utf-8",
    )
    ir_bad_bits = parse_spec(s_slp, ASIC_TECH, bad_bits_rl)
    assert any(e.code == "E_REG_LAYOUT_INVALID" for e in lint_ir(ir_bad_bits).errors)

    # 4. P1-5: Lock_InMux_Pad auto-locks source pad func_sel in SDC + E_TIMING_CONFLICT detection
    s_tm = _make_workbook(
        tmp_path / "r7_tm.xlsx",
        _base_globals(),
        [
            ["BANK_AON", "VDDIO_1V8", "VSSIO", "VDD_AON", "VSS", "1.8V", 16],
            ["BANK_MAIN", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16],
        ],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
            ["QSPI_CLK", "qspi", "O", "", "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD0", "PG", "P1", "N", "BANK_AON", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS0", "PG", "P2", "N", "BANK_AON", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC0", "POC", "", "N", "BANK_AON", "", "", "POC_1V8", "", "", ""),
            _pin_row(4, "PAD_BRK", "BREAKER", "", "N", "BANK_MAIN", "", "", "BREAKER", "", "", ""),
            _pin_row(5, "PAD_VDD1", "PG", "P3", "N", "BANK_MAIN", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(6, "PAD_VSS1", "PG", "P4", "N", "BANK_MAIN", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(7, "PAD_POC1", "POC", "", "N", "BANK_MAIN", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                8,
                "PAD_AON_BAD",
                "DIGITAL",
                "A1",
                "N",
                "BANK_MAIN",
                "AON",
                "AON",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                9,
                "PAD_U0",
                "DIGITAL",
                "A2",
                "N",
                "BANK_MAIN",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["UART0_RX", "QSPI_CLK"],
            ),
            _pin_row(
                10,
                "PAD_U1",
                "DIGITAL",
                "A3",
                "N",
                "BANK_MAIN",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[1]", "UART0_RX"],
            ),
            _pin_row(
                11,
                "PAD_ME",
                "DIGITAL",
                "A4",
                "N",
                "BANK_AON",
                "AON",
                "AON",
                "GPIO_1V8_BI",
                "0",
                rst_ie="1",
                rst_oe="0",
                funcs=["GPIO0[2]"],
            ),
        ],
        [["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"]],
        [
            ["SCAN", "PAD_ME", "MODE_ENTRY", "dft_mode_pin", ""],
            ["SCAN", "PAD_U0", "SCAN_OUT", "scan_so0", ""],
        ],
        [
            ["qspi_boot", "PAD_U0", "UART0_RX", "PAD_U1"],
        ],
    )
    rep_tm = lint_ir(parse_spec(s_tm, ASIC_TECH))
    assert not rep_tm.errors
    assert any(w.code == "W_AON_SWITCHABLE_BANK" for w in rep_tm.warnings)

    out_tm = tmp_path / "out_r7_tm"
    assert (
        runner.invoke(
            main, ["gen", "--spec", str(s_tm), "--tech", str(ASIC_TECH), "--out", str(out_tm), "--targets", "all"]
        ).exit_code
        == 0
    )
    sdc_qspi = (out_tm / "sdc" / "pinmux_case_func_qspi_boot.sdc").read_text(encoding="utf-8")
    # PAD_U1 auto-locked to func_sel=1 (bit 0 = 1)
    assert "set_case_analysis 1 [get_pins -quiet ${PINMUX_HIER_PREFIX}*/cfg_pad_u1_func_sel\\[0\\]]" in sdc_qspi

    # Verify manifest smoke_tb, formal_conn_scan Pad_Kind, cdns rename _pm_set_db "", and PCB Bidirectional on Dir=I+SCAN_OUT
    m_tm = yaml.safe_load((out_tm / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert m_tm["artifacts"]["verify"]["smoke_tb"] == "verify/tb_pinmux_smoke.sv"
    with (out_tm / "verify" / "formal_conn_scan.csv").open("r", encoding="utf-8", newline="") as fh:
        dft_rows = list(csv.DictReader(fh))
    assert "Pad_Kind" in dft_rows[0] and dft_rows[0]["Pad_Kind"] == "DIGITAL"
    cdns_txt = (out_tm / "pnr" / "pinmux_preserve_cdns.tcl").read_text(encoding="utf-8")
    assert cdns_txt.rstrip().endswith('rename _pm_set_db ""')
    with (out_tm / "pkg_pcb" / "pcb_symbol_pins.csv").open("r", encoding="utf-8", newline="") as fh:
        pcb_rows = list(csv.DictReader(fh))
    # PAD_U0 has Func0=UART0_RX(I), Func1=QSPI_CLK(O), and SCAN_OUT(O) -> Bidirectional
    assert next(r for r in pcb_rows if r["Pin_Name"] == "PAD_U0")["Pin_Type"] == "Bidirectional"

    # Also verify pure Dir=I pad with SCAN_OUT -> Bidirectional (not Input!)
    s_scan_out = _make_workbook(
        tmp_path / "r7_scan_out.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4, "PAD_I_SO", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["UART0_RX"]
            ),
        ],
        [["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"]],
        [["SCAN", "PAD_I_SO", "SCAN_OUT", "so0", ""]],
    )
    out_so = tmp_path / "out_r7_so"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_scan_out),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_so),
                "--targets",
                "pkg_pcb",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    with (out_so / "pkg_pcb" / "pcb_symbol_pins.csv").open("r", encoding="utf-8", newline="") as fh:
        so_rows = list(csv.DictReader(fh))
    assert next(r for r in so_rows if r["Pin_Name"] == "PAD_I_SO")["Pin_Type"] == "Bidirectional"

    # E_TIMING_CONFLICT: explicitly locking PAD_U1 to Func0 while PAD_U0 locks IN_MUX to PAD_U1 (needs Func1)
    wb_c = openpyxl.load_workbook(s_tm)
    wb_c["06_TimingModes"].append(["qspi_boot", "PAD_U1", "0", ""])
    s_tm_conf = tmp_path / "r7_tm_conf.xlsx"
    wb_c.save(s_tm_conf)
    wb_c.close()
    assert any(e.code == "E_TIMING_CONFLICT" for e in lint_ir(parse_spec(s_tm_conf, ASIC_TECH)).errors)

    # 5. P1-10: pkg_diff blocks MODE_ENTRY->NC, tampered Pad_Kind, tampered IO_Voltage
    pm_tm = out_tm / "pkg_pcb" / "pkg_pinmap.csv"
    with pm_tm.open("r", encoding="utf-8", newline="") as fh:
        tm_rows = list(csv.DictReader(fh))
        tm_fields = list(tm_rows[0].keys())
    bad_tm = [dict(r) for r in tm_rows]
    for r in bad_tm:
        if r["Pad_Name"] == "PAD_ME":
            r["Ball_No"] = "NC"
        elif r["Pad_Name"] == "PAD_U0":
            r["Pad_Kind"] = "ANA_MIXED"
        elif r["Pad_Name"] == "PAD_U1":
            r["IO_Voltage"] = "3.3V"
    bad_tm_csv = tmp_path / "bad_tm.csv"
    with bad_tm_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=tm_fields)
        w.writeheader()
        w.writerows(bad_tm)
    r_btm = runner.invoke(
        main, ["diff-pkg", "--spec", str(s_tm), "--returned", str(bad_tm_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_btm.exit_code != 0
    assert "MODE_ENTRY pad" in r_btm.output
    assert "Pad_Kind changed" in r_btm.output
    assert "IO_Voltage changed" in r_btm.output

    # 6. P1-11: Empty workbook missing 01_PinList reports E_SPEC_EMPTY
    wb_empty = openpyxl.Workbook()
    wb_empty.active.title = "00_Global"
    empty_xlsx = tmp_path / "empty_spec.xlsx"
    wb_empty.save(empty_xlsx)
    wb_empty.close()
    assert any(e.code == "E_SPEC_EMPTY" for e in lint_ir(parse_spec(empty_xlsx, ASIC_TECH)).errors)


# =========================================================================
# ROUND 8 FINAL CLOSURE REGRESSION TESTS (T4.6)
# =========================================================================


def test_round8_final_closure(tmp_path: Path) -> None:
    from pinmux_gen.elaborator import ArtifactRegistry
    from pinmux_gen.ir import IoCellDef
    from pinmux_gen.parser import load_tech_config

    runner = CliRunner()

    # P0-1: ArtifactRegistry rejects case-insensitive path collision across distinct keys
    reg = ArtifactRegistry()
    reg.register("k_a", "sdc/pinmux_case_Scan.sdc")
    with pytest.raises(ValueError, match="Artifact path collision"):
        reg.register("k_b", "sdc/pinmux_case_scan.sdc")
    assert reg.register("k_a", "sdc/pinmux_case_Scan.sdc") == "sdc/pinmux_case_Scan.sdc"

    # P0-2: Global sanitized signal identifier collision (GPIO[0] vs GPIO_0)
    s_sig_col = _make_workbook(
        tmp_path / "r8_sig_col.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO[0]", "gpio", "IO", 0, "high", "N", "N", "REG_SEL", "pack"],
            ["GPIO_0", "gpio", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO[0]"]),
            _pin_row(3, "PAD_B", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO_0"]),
        ],
    )
    errs_col = lint_ir(parse_spec(s_sig_col, ASIC_TECH)).errors
    assert any(e.code == "E_IDENT_COLLISION" and "gpio_0" in e.message.lower() for e in errs_col)

    # P1-1: IE_OVR=0 clamps Idle_Val=1 input to 1 in simulation
    s_ie = _make_workbook(
        tmp_path / "r8_ie_gate.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_RX",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "1",
                funcs=["GPIO0[0]", "UART0_RX"],
            ),
        ],
    )
    out_ie = tmp_path / "out_r8_ie"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_ie),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_ie),
                "--targets",
                "rtl",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    if shutil.which("iverilog") and shutil.which("vvp"):
        tb_ie = tmp_path / "tb_r8_ie.sv"
        tb_ie.write_text(
            """
`timescale 1ns/1ps
module tb_r8_ie;
  logic ie_ovr_en, ie_ovr_val, pad_c, rx_i, core_ie;
  pinmux_core_main u_dut (
    .cfg_pad_rx_func_sel(4'd1), .cfg_pad_rx_pull(2'd0), .cfg_pad_rx_ds(2'd0),
    .cfg_pad_rx_smt(1'b0), .cfg_pad_rx_sr(1'b0),
    .cfg_pad_rx_ie_ovr_en(ie_ovr_en), .cfg_pad_rx_ie_ovr_val(ie_ovr_val),
    .cfg_pad_rx_oe_ovr_en(1'b0), .cfg_pad_rx_oe_ovr_val(1'b0),
    .pin_uart0_rx_i(rx_i),
    .pin_gpio0_0_o(1'b0), .pin_gpio0_0_i(), .pin_gpio0_0_oe(1'b0),
    .pad_rx_core_o(), .pad_rx_core_c(pad_c), .pad_rx_core_oe(), .pad_rx_core_ie(core_ie),
    .pad_rx_core_od_en(), .pad_rx_core_virt_od_en(), .pad_rx_core_ana_en(),
    .pad_rx_core_pull(), .pad_rx_core_ds(), .pad_rx_core_smt(), .pad_rx_core_sr(),
    .pad_rx_core_sleep_mode(), .pad_rx_core_in_iso(1'b0)
  );
  initial begin
    pad_c = 1'b0;
    ie_ovr_en = 1'b0; ie_ovr_val = 1'b0; #1;
    if (core_ie !== 1'b1 || rx_i !== 1'b0) $fatal(1, "normal rx failed");
    ie_ovr_en = 1'b1; ie_ovr_val = 1'b0; #1;
    if (core_ie !== 1'b0 || rx_i !== 1'b1) $fatal(1, "IE_OVR=0 did not clamp Idle_Val=1");
    $display("R8_IE_GATE_PASS");
    $finish;
  end
endmodule
""",
            encoding="utf-8",
        )
        vvp_ie = tmp_path / "tb_r8_ie.vvp"
        c_ie = subprocess.run(
            ["iverilog", "-g2012", "-o", str(vvp_ie), str(out_ie / "rtl" / "pinmux_core_main.sv"), str(tb_ie)],
            capture_output=True,
            text=True,
        )
        assert c_ie.returncode == 0, c_ie.stderr
        r_ie = subprocess.run(["vvp", str(vvp_ie)], capture_output=True, text=True)
        assert r_ie.returncode == 0 and "R8_IE_GATE_PASS" in r_ie.stdout, r_ie.stdout + r_ie.stderr

    # P1-2, P1-3, P1-6: E_NON_SIGNAL_SLEEP, E_PARSE_BOOL, malformed Attr_Override, E_DFT_EXPR_SYNTAX
    s_bad_r8 = _make_workbook(
        tmp_path / "r8_bad.xlsx",
        _base_globals(pg_in_rtl="ture"),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "CLK", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(
                1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", "", sleep="HIGHZ", hold="main_hold"
            ),
            _pin_row(2, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(3, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
        ],
        [
            ["M1", 100, "dft_a dft_b", "OE0_IE0_PULL_NONE", "Y"],
            ["M2", 90, "dft_a & | dft_b", "OE0_IE0_PULL_NONE", "Y"],
            ["M3", 80, "dft_a; bad", "OE0_IE0_PULL_NONE", "Y"],
            ["M4", 70, "()", "OE0_IE0_PULL_NONE", "Y"],
        ],
        [
            ["M1", "PAD_A", "SCAN_IN", "si0", "DS:8mA"],
        ],
    )
    errs_r8 = lint_ir(parse_spec(s_bad_r8, ASIC_TECH)).errors
    codes_r8 = {e.code for e in errs_r8}
    assert {
        "E_NON_SIGNAL_SLEEP",
        "E_PARSE_BOOL",
        "E_DFT_ATTR_INVALID",
        "E_DFT_EXPR_SYNTAX",
        "E_DFT_EMPTY_EXPR",
    } <= codes_r8
    assert sum(1 for e in errs_r8 if e.code == "E_DFT_EXPR_SYNTAX") >= 3

    # P1-4: E_TIMING_INVALID (RSVD) & E_TIMING_CONFLICT (conflicting Lock_InMux_Pad & implicit src_pad)
    s_tm_r8 = _make_workbook(
        tmp_path / "r8_tm.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
            ["RX_A", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
            ["RX_B", "uart1", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_0",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                funcs=["RX_A", "RX_B", "RSVD"],
            ),
            _pin_row(
                3, "PAD_1", "DIGITAL", "A2", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["RX_A", "RX_B"]
            ),
            _pin_row(
                4, "PAD_2", "DIGITAL", "A3", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["RX_B", "RX_A"]
            ),
        ],
        timing=[
            ["s1", "PAD_0", "RX_A", "PAD_1"],
            ["s1", "PAD_1", "RX_A", "PAD_2"],
            ["s2", "PAD_0", "RSVD", ""],
            ["s3", "PAD_1", "RX_A", "PAD_0"],
            ["s3", "PAD_2", "RX_B", "PAD_0"],
        ],
    )
    errs_tm = lint_ir(parse_spec(s_tm_r8, ASIC_TECH)).errors
    assert any(e.code == "E_TIMING_INVALID" and "cannot target 'RSVD'" in e.message for e in errs_tm)
    assert sum(1 for e in errs_tm if e.code == "E_TIMING_CONFLICT") >= 2

    # P1-5: pkg_diff blocks Strap_Sig->NC and empty-ball signal pad->NC when floating
    s_nc_r8 = _make_workbook(
        tmp_path / "r8_nc.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [
            ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                2,
                "PAD_STRAP",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                rst_ie="1",
                rst_oe="0",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                3,
                "PAD_EMPTY",
                "DIGITAL",
                "",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                pull="NONE",
                rst_ie="1",
                funcs=["GPIO0[1]"],
            ),
        ],
    )
    wb_st = openpyxl.load_workbook(s_nc_r8)
    headers = [c.value for c in wb_st["01_PinList"][1]]
    strap_col = headers.index("Strap_Sig") + 1
    wb_st["01_PinList"].cell(row=3, column=strap_col, value="boot_sel")
    wb_st.save(s_nc_r8)
    wb_st.close()

    nc_csv = tmp_path / "r8_nc.csv"
    with nc_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Pad_Name", "Ball_No"])
        w.writerow(["PAD_STRAP", "NC"])
        w.writerow(["PAD_EMPTY", "NC"])
    r_nc = runner.invoke(
        main, ["diff-pkg", "--spec", str(s_nc_r8), "--returned", str(nc_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_nc.exit_code != 0
    assert "Strap pad 'PAD_STRAP'" in r_nc.output
    assert "PAD_EMPTY" in r_nc.output and "NC" in r_nc.output

    # P1-7: hold: {name: null} -> has_port_path("ports.hold") is False and port_name is None
    cdef = IoCellDef(category="digital_bi", module="M", ports={"hold": {"name": None, "width": 1}})
    assert not cdef.has_port_path("ports.hold")
    assert cdef.port_name("hold") is None
    cdef_ok = IoCellDef(category="digital_bi", module="M", ports={"hold": {"name": "RTE"}})
    assert cdef_ok.has_port_path("ports.hold") is True

    # P2-1: list-root YAML, corrupt xlsx, and failed elaboration leaves no snapshot file
    list_yaml = tmp_path / "list.yaml"
    list_yaml.write_text("- item1\n- item2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Expected YAML mapping"):
        load_tech_config(list_yaml)

    bad_xlsx = tmp_path / "corrupt.xlsx"
    bad_xlsx.write_bytes(b"not a valid zip or xlsx")
    r_bad_x = runner.invoke(main, ["lint", "--spec", str(bad_xlsx), "--tech", str(ASIC_TECH)])
    assert r_bad_x.exit_code != 0 and "ERROR:" in r_bad_x.output

    # Failed elaboration leaves no pinmux_spec.snapshot.yaml
    out_fail = tmp_path / "out_elab_fail"
    s_ok = _make_workbook(
        tmp_path / "r8_ok.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_A", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
        ],
    )
    from unittest.mock import patch

    with patch("pinmux_gen.cli.elaborate_design", side_effect=ValueError("boom")):
        r_ef = runner.invoke(
            main, ["gen", "--spec", str(s_ok), "--tech", str(ASIC_TECH), "--out", str(out_fail), "--targets", "rtl"]
        )
    assert r_ef.exit_code != 0
    assert not (out_fail / "pinmux_spec.snapshot.yaml").exists()


# =========================================================================
# ROUND 9 FINAL CLOSURE REGRESSION TESTS
# =========================================================================


def test_round9_final_closure(tmp_path: Path) -> None:
    from pinmux_gen.template_gen import generate_excel_template

    runner = CliRunner()

    # 1. Empty original Ball_No on Strap / MODE_ENTRY / PG pads changed to NC -> blocked by diff-pkg
    s_empty_nc = _make_workbook(
        tmp_path / "r9_empty_nc.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_PG", "PG", "", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                3,
                "PAD_ST",
                "DIGITAL",
                "",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                rst_ie="1",
                rst_oe="0",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                4,
                "PAD_ME",
                "DIGITAL",
                "",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                rst_ie="1",
                rst_oe="0",
                funcs=["GPIO0[1]"],
            ),
        ],
        [["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"]],
        [["SCAN", "PAD_ME", "MODE_ENTRY", "mode_en_pin", ""]],
    )
    wb_st = openpyxl.load_workbook(s_empty_nc)
    headers = [c.value for c in wb_st["01_PinList"][1]]
    strap_col = headers.index("Strap_Sig") + 1
    wb_st["01_PinList"].cell(row=4, column=strap_col, value="boot_sel")
    wb_st.save(s_empty_nc)
    wb_st.close()

    nc_csv = tmp_path / "r9_empty_nc.csv"
    with nc_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Pad_Name", "Ball_No"])
        w.writerow(["PAD_PG", "NC"])
        w.writerow(["PAD_ST", "NC"])
        w.writerow(["PAD_ME", "NC"])
    r_nc = runner.invoke(
        main, ["diff-pkg", "--spec", str(s_empty_nc), "--returned", str(nc_csv), "--tech", str(ASIC_TECH)]
    )
    assert r_nc.exit_code != 0
    assert "Bonded PG pad 'PAD_PG'" in r_nc.output
    assert "Strap pad 'PAD_ST'" in r_nc.output
    assert "MODE_ENTRY pad 'PAD_ME'" in r_nc.output

    # 2. generate_excel_template rejects list-root YAML
    list_yaml = tmp_path / "r9_list.yaml"
    list_yaml.write_text("- bad\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Expected YAML mapping"):
        generate_excel_template(list_yaml, tmp_path / "out.xlsx", overwrite=True)

    # 3. Signal_Name containing quote triggers E_IDENT_INVALID
    s_bad_sig = _make_workbook(
        tmp_path / "r9_bad_sig.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [['BAD"SIG', "ip", "I", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_G", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=['BAD"SIG']),
        ],
    )
    assert any(
        e.code == "E_IDENT_INVALID" and 'BAD"SIG' in e.location
        for e in lint_ir(parse_spec(s_bad_sig, ASIC_TECH)).errors
    )

    # 4. AON pad in VDD_MAIN bank while another bank has VDD_AON still binds VDD_AON in UPF 1.0
    s_aon = _make_workbook(
        tmp_path / "r9_aon_upf10.xlsx",
        _base_globals(upf_version="1.0"),
        [
            ["BANK_MAIN", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16],
            ["BANK_AON", "VDDIO_AON", "VSSIO_AON", "VDD_AON", "VSS_AON", "1.8V", 16],
        ],
        [["GPIO0[*]", "gpio0", "IO", 1, "high", "N", "N", "REG_SEL", "pack"]],
        [
            _pin_row(1, "PAD_VDD0", "PG", "P1", "N", "BANK_MAIN", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS0", "PG", "P2", "N", "BANK_MAIN", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC0", "POC", "", "N", "BANK_MAIN", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_AON_IN_MAIN",
                "DIGITAL",
                "A1",
                "N",
                "BANK_MAIN",
                "AON",
                "AON",
                "GPIO_1V8_BI",
                "0",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                5,
                "PAD_MAIN_G",
                "DIGITAL",
                "A2",
                "N",
                "BANK_MAIN",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                sleep="HIGHZ",
                hold="main_pad_hold",
                funcs=["GPIO0[2]"],
            ),
        ],
    )
    out_r9 = tmp_path / "out_r9"
    assert (
        runner.invoke(
            main, ["gen", "--spec", str(s_aon), "--tech", str(ASIC_TECH), "--out", str(out_r9), "--targets", "rtl,upf"]
        ).exit_code
        == 0
    )
    upf_txt = (out_r9 / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "-isolation_power_net VDD_AON -isolation_ground_net VSS_AON" in upf_txt

    # 5. pack input bus with Idle_Val=1 drives unmapped hole bit [1] to 1'b1
    core_main = (out_r9 / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "assign pin_gpio0_i[1] = 1'b1;" in core_main


# =========================================================================
# ROUND 10 FINAL CLOSURE REGRESSION TESTS (v1.2.1)
# =========================================================================


def test_round10_final_closure(tmp_path: Path) -> None:
    from pinmux_gen.elaborator import elaborate_design
    from pinmux_gen.emitters.manifest import emit_manifest
    from pinmux_gen.emitters.rtl import emit_rtl

    runner = CliRunner()

    # 1. Power_Domain stem collision (MAIN vs PD_MAIN) & empty stem (PD_)
    s_stem = _make_workbook(
        tmp_path / "r10_stem.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_M1", "DIGITAL", "A1", "N", "BANK0", "MAIN", "G1", "GPIO_1V8_BI", "0", funcs=["GPIO0[0]"]),
            _pin_row(
                3, "PAD_M2", "DIGITAL", "A2", "N", "BANK0", "PD_MAIN", "G2", "GPIO_1V8_BI", "0", funcs=["GPIO0[1]"]
            ),
            _pin_row(4, "PAD_E", "DIGITAL", "A3", "N", "BANK0", "PD_", "G3", "GPIO_1V8_BI", "0", funcs=["GPIO0[2]"]),
        ],
    )
    errs_stem = lint_ir(parse_spec(s_stem, ASIC_TECH)).errors
    assert any(e.code == "E_IDENT_COLLISION" and "main" in e.message.lower() for e in errs_stem)
    assert any(e.code == "E_IDENT_INVALID" and "PD_" in e.message for e in errs_stem)

    # 2. Single-source passthrough (has_mux=False) Is_Clock=Y input pad without ckmux2 -> E_CKMUX_MISSING
    no_ck_tech = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    no_ck_tech.pop("std_cells", None)
    no_ck_path = tmp_path / "r10_no_ck.yaml"
    no_ck_path.write_text(yaml.safe_dump(no_ck_tech), encoding="utf-8")
    s_ck_pt = _make_workbook(
        tmp_path / "r10_ck_pt.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["CLK_IN", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(2, "PAD_CK", "DIGITAL", "A1", "N", "BANK0", "MAIN", "MAIN", "GPIO_1V8_BI", "0", funcs=["CLK_IN"]),
        ],
    )
    assert any(e.code == "E_CKMUX_MISSING" for e in lint_ir(parse_spec(s_ck_pt, no_ck_path)).errors)

    # 3. iverilog sim of pinmux_ret_aon during !rst_n: NC->PD, wake->PU/SMT=1, Strap->IE=1/SMT=1, Rst_Ana_En=1->ANA=1/IE=OE=PULL=0
    s_por = _make_workbook(
        tmp_path / "r10_por.xlsx",
        _base_globals(),
        [["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16]],
        [["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"]],
        [
            _pin_row(1, "PAD_VDD", "PG", "P1", "N", "BANK0", "", "", "VDDIO_1V8", "", "", ""),
            _pin_row(2, "PAD_VSS", "PG", "P2", "N", "BANK0", "", "", "VSSIO_1V8", "", "", ""),
            _pin_row(3, "PAD_POC", "POC", "", "N", "BANK0", "", "", "POC_1V8", "", "", ""),
            _pin_row(
                4,
                "PAD_NC",
                "DIGITAL",
                "NC",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                pull="PD",
                rst_ie="0",
                sleep="HIGHZ",
                hold="main_pad_hold",
                funcs=["GPIO0[0]"],
            ),
            _pin_row(
                5,
                "PAD_WAKE",
                "DIGITAL",
                "A1",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                pull="PU",
                smt=1,
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[1]"],
            ),
            _pin_row(
                6,
                "PAD_ST",
                "DIGITAL",
                "A2",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_1V8_BI",
                "0",
                pull="PD",
                smt=1,
                rst_ie="1",
                rst_oe="0",
                sleep="KEEP",
                hold="main_pad_hold",
                funcs=["GPIO0[2]"],
            ),
            _pin_row(
                7,
                "PAD_ANA1",
                "ANA_MIXED",
                "A3",
                "N",
                "BANK0",
                "MAIN",
                "MAIN",
                "GPIO_ANA_SW_1V8",
                "0",
                pull="PU",
                ds="4mA",
                sleep="HIGHZ",
                hold="main_pad_hold",
                ana_sig="adc_por",
                rst_ana=1,
                funcs=["GPIO0[3]"],
            ),
        ],
    )
    wb_por = openpyxl.load_workbook(s_por)
    hdrs = [c.value for c in wb_por["01_PinList"][1]]
    wb_por["01_PinList"].cell(row=7, column=hdrs.index("Strap_Sig") + 1, value="boot_por")
    wb_por.save(s_por)
    wb_por.close()

    out_por = tmp_path / "out_r10_por"
    assert (
        runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(s_por),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_por),
                "--targets",
                "rtl",
                "--strict",
            ],
        ).exit_code
        == 0
    )
    if shutil.which("iverilog") and shutil.which("vvp"):
        tb_por = tmp_path / "tb_r10_por.sv"
        tb_por.write_text(
            """
`timescale 1ns/1ps
module tb_r10_por;
  wire [1:0] nc_pull, wake_pull, st_pull, ana_pull;
  wire nc_oe, nc_ie, wake_smt, wake_oe, st_ie, st_smt, st_oe, ana_en, ana_ie, ana_oe;
  pinmux_ret_aon u_ret (
    .clk(1'b0), .rst_n(1'b0), .pmu_save_main(1'b0),
    .pad_nc_out_pull(nc_pull), .pad_nc_out_oe(nc_oe), .pad_nc_out_ie(nc_ie),
    .pad_wake_out_pull(wake_pull), .pad_wake_out_smt(wake_smt), .pad_wake_out_oe(wake_oe),
    .pad_st_out_pull(st_pull), .pad_st_out_ie(st_ie), .pad_st_out_smt(st_smt), .pad_st_out_oe(st_oe),
    .pad_ana1_out_ana_en(ana_en), .pad_ana1_out_ie(ana_ie), .pad_ana1_out_oe(ana_oe), .pad_ana1_out_pull(ana_pull)
  );
  initial begin
    #1;
    if (nc_pull !== 2'd2 || nc_oe !== 1'b0 || nc_ie !== 1'b0) $fatal(1, "POR NC fail");
    if (wake_pull !== 2'd1 || wake_smt !== 1'b1 || wake_oe !== 1'b0) $fatal(1, "POR WAKE fail");
    if (st_pull !== 2'd2 || st_ie !== 1'b1 || st_smt !== 1'b1 || st_oe !== 1'b0) $fatal(1, "POR STRAP fail");
    if (ana_en !== 1'b1 || ana_ie !== 1'b0 || ana_oe !== 1'b0 || ana_pull !== 2'd0) $fatal(1, "POR ANA fail");
    $display("R10_POR_PASS");
    $finish;
  end
endmodule
""",
            encoding="utf-8",
        )
        vvp_por = tmp_path / "tb_r10_por.vvp"
        c_p = subprocess.run(
            ["iverilog", "-g2012", "-o", str(vvp_por), str(out_por / "rtl" / "pinmux_ret_aon.sv"), str(tb_por)],
            capture_output=True,
            text=True,
        )
        assert c_p.returncode == 0, c_p.stderr
        r_p = subprocess.run(["vvp", str(vvp_por)], capture_output=True, text=True)
        assert r_p.returncode == 0 and "R10_POR_PASS" in r_p.stdout, r_p.stdout + r_p.stderr

    # 4. FPGA target must NOT register pnr:innovus_check
    d_fpga = elaborate_design(parse_spec(s_por, FPGA_TECH, None, ASIC_TECH))
    assert "pnr:innovus_check" not in d_fpga.symbols.artifact_paths

    # 5. emit_manifest provenance.artifacts excludes unmanaged files in out_root
    out_m = tmp_path / "out_r10_manifest"
    out_m.mkdir()
    (out_m / "stray_notes.txt").write_text("unmanaged", encoding="utf-8")
    d_asic = elaborate_design(parse_spec(s_por, ASIC_TECH))
    rtls = emit_rtl(d_asic, out_m)
    m_path = emit_manifest(d_asic, out_m, rtl_files=rtls)
    m_data = yaml.safe_load(m_path.read_text(encoding="utf-8"))
    assert "stray_notes.txt" not in m_data["provenance"]["artifacts"]
    assert "rtl/pinmux_pkg.sv" in m_data["provenance"]["artifacts"]
    assert m_data["padring"]["has_aon_stage"] is True
    assert m_data["padring"]["aon_stage"]["required"] is True

    # 6. Physical cell supply_pins=["REF"] is NOT rejected by RDL_KEYWORDS
    ref_tech = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    ref_tech["phys_cells"]["VDDIO_1V8"]["supply_pins"] = ["REF"]
    ref_tech["phys_cells"]["VDDIO_1V8"]["supply_roles"] = {"REF": "io_vdd"}
    ref_tech_p = tmp_path / "r10_ref_tech.yaml"
    ref_tech_p.write_text(yaml.safe_dump(ref_tech), encoding="utf-8")
    ref_errs = lint_ir(parse_spec(s_por, ref_tech_p)).errors
    assert not ref_errs, f"Unexpected errors for REF supply pin: {[e.format_line() for e in ref_errs]}"
