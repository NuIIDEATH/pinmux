"""Comprehensive RTL lint (Verilator strict), simulation (Icarus Verilog), SDC/UPF/Linter tests."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import openpyxl
import pytest
import yaml
from click.testing import CliRunner

from pinmux_gen.cli import main
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import generate_excel_template
from tests._sim import detect_sim, run_sv_sim
from tests._stubs import STUBS_SV

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"

BEHAVIORAL_CELL_STUBS = STUBS_SV


def _make_demo_spec(tmp_path: Path, name: str = "pinmux_spec.xlsx") -> Path:
    spec = tmp_path / name
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    return spec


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


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_verilator_lint_all_rtl_variants(tmp_path: Path) -> None:
    """Strict Verilator -Wall lint with ZERO UNDRIVEN/UNUSEDSIGNAL waivers on generated RTL."""
    stubs = tmp_path / "cell_stubs.sv"
    stubs.write_text(BEHAVIORAL_CELL_STUBS, encoding="utf-8")
    vlt_cfg = tmp_path / "stub_waivers.vlt"
    vlt_cfg.write_text(
        "\n".join(
            [
                "`verilator_config",
                'lint_off -rule DECLFILENAME -file "*/cell_stubs.sv"',
                'lint_off -rule UNUSEDSIGNAL -file "*/cell_stubs.sv"',
                'lint_off -rule UNDRIVEN -file "*/cell_stubs.sv"',
                'lint_off -rule PINCONNECTEMPTY -file "*/cell_stubs.sv"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Only MULTITOP/DECLFILENAME (multiple generated modules linted in one command) — NO UNDRIVEN or UNUSEDSIGNAL waivers!
    base_flags = ["verilator", "--lint-only", "-Wall", "-Wno-MULTITOP", "-Wno-DECLFILENAME", str(vlt_cfg), str(stubs)]

    # 1. Default ASIC
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out_asic"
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
            "rtl,sdc,upf,pnr,csr,manifest",
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output

    sv_files = sorted(str(p) for p in (out / "rtl").glob("*.sv"))
    p = subprocess.run([*base_flags, *sv_files], capture_output=True, text=True)
    assert p.returncode == 0, f"Verilator ASIC strict failed:\n{p.stdout}\n{p.stderr}"

    # 2. pg_in_rtl=true + split_by_side=true + port_hook
    spec2 = _make_demo_spec(tmp_path, "spec_split.xlsx")
    _set_global(spec2, "pg_in_rtl", "true")
    _set_global(spec2, "split_by_side", "true")
    _set_global(spec2, "dft_bypass_gen", "port_hook")
    out2 = tmp_path / "out_split"
    res2 = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec2),
            "--tech",
            str(ASIC_TECH),
            "--reg-layout",
            str(REG_LAYOUT),
            "--out",
            str(out2),
            "--targets",
            "rtl",
        ],
    )
    assert res2.exit_code == 0, res2.output
    sv2 = sorted(str(p) for p in (out2 / "rtl").glob("*.sv"))
    p3 = subprocess.run([*base_flags, *sv2], capture_output=True, text=True)
    assert p3.returncode == 0, f"Verilator split/pg_in_rtl/port_hook strict failed:\n{p3.stdout}\n{p3.stderr}"

    # 3. FPGA target
    out_fpga = tmp_path / "out_fpga"
    res3 = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(FPGA_TECH),
            "--reg-layout",
            str(REG_LAYOUT),
            "--out",
            str(out_fpga),
            "--targets",
            "rtl",
        ],
    )
    assert res3.exit_code == 0, res3.output
    sv_fpga = sorted(str(p) for p in (out_fpga / "rtl").glob("*.sv"))
    p4 = subprocess.run([*base_flags, *sv_fpga], capture_output=True, text=True)
    assert p4.returncode == 0, f"Verilator FPGA strict failed:\n{p4.stdout}\n{p4.stderr}"


@pytest.mark.skipif(detect_sim() is None, reason="No SV simulator installed")
def test_iverilog_functional_simulation(tmp_path: Path) -> None:
    """Simulate generated core + dft_pad_bypass with Icarus Verilog."""
    spec = _make_demo_spec(tmp_path)
    # Use GPIO_1V8_BI on PAD_I2C1_SDA to exercise virtual OD (native_od=false) in simulation
    import openpyxl as _openpyxl

    wb_sim = _openpyxl.load_workbook(spec)
    ws_sim = wb_sim["01_PinList"]
    hdrs_sim = [ws_sim.cell(1, c).value for c in range(1, ws_sim.max_column + 1)]
    for r_i in range(2, ws_sim.max_row + 1):
        if ws_sim.cell(r_i, 2).value == "PAD_I2C1_SDA":
            ws_sim.cell(r_i, hdrs_sim.index("Cell_Type") + 1, "GPIO_1V8_BI")
    wb_sim.save(spec)
    wb_sim.close()
    out = tmp_path / "out_sim"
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

    tb_code = """
`timescale 1ns/1ps
module tb_sim;
  logic [3:0] cfg_uart0_tx_fs = 4'd0;
  logic [3:0] cfg_uart0_rx_fs = 4'd1;
  logic [3:0] cfg_gpio1_2_fs  = 4'd0;
  logic [3:0] cfg_qspi_clk_fs = 4'd0;
  logic       cfg_in_mux_uart0_rx_sel = 1'b0;

  logic       ie_ovr_en_tx = 1'b0, ie_ovr_val_tx = 1'b0;
  logic       oe_ovr_en_tx = 1'b0, oe_ovr_val_tx = 1'b0;
  logic [1:0] cfg_tx_pull = 2'd1;
  logic [1:0] cfg_tx_ds   = 2'd1;
  logic       cfg_tx_sr   = 1'b0;

  logic pin_ext_clk_out_o = 1'b0;
  logic pin_qspi0_clk_o   = 1'b1;
  logic pin_uart0_tx_o    = 1'b1;
  logic pin_uart0_rx_i;
  logic pin_gpio0_0_o = 1'b0, pin_gpio0_0_i, pin_gpio0_0_oe = 1'b0;
  logic pin_gpio0_1_o = 1'b0, pin_gpio0_1_i, pin_gpio0_1_oe = 1'b0;
  logic pin_gpio0_2_o = 1'b0, pin_gpio0_2_i, pin_gpio0_2_oe = 1'b0;
  logic pin_gpio0_3_o = 1'b0, pin_gpio0_3_i, pin_gpio0_3_oe = 1'b0;
  logic pin_gpio0_4_o = 1'b0, pin_gpio0_4_i, pin_gpio0_4_oe = 1'b0;
  logic pin_i2c0_sda_o = 1'b0, pin_i2c0_sda_i, pin_i2c0_sda_oe = 1'b1;
  logic pin_i2c0_scl_o = 1'b0, pin_i2c0_scl_i, pin_i2c0_scl_oe = 1'b0;
  logic pin_i2c1_sda_o = 1'b0, pin_i2c1_sda_i, pin_i2c1_sda_oe = 1'b1;

  logic dft_iddq_mode = 1'b0, dft_scan_mode = 1'b0, dft_atb_mode = 1'b0;
  logic dft_scan_out0 = 1'b1, dft_scan_in0, dft_scan_clk;
  logic main_pad_hold = 1'b0;
  logic strap_boot_mode_0;

  logic tx_co, tx_cc, tx_coe, tx_cie, tx_cod, tx_cvod, tx_cana, tx_csmt, tx_csr, tx_ciso; logic [1:0] tx_cpull; logic [2:0] tx_cds, tx_csm;
  logic rx_co, rx_cc, rx_coe, rx_cie, rx_cod, rx_cvod, rx_cana, rx_csmt, rx_csr, rx_ciso; logic [1:0] rx_cpull; logic [2:0] rx_cds, rx_csm;
  logic g12_co, g12_cc, g12_coe, g12_cie, g12_cod, g12_cvod, g12_cana, g12_csmt, g12_csr, g12_ciso; logic [1:0] g12_cpull; logic [2:0] g12_cds, g12_csm;
  logic q_co, q_cc, q_coe, q_cie, q_cod, q_cvod, q_cana, q_csmt, q_csr, q_ciso; logic [1:0] q_cpull; logic [2:0] q_cds, q_csm;
  logic g00_co, g00_cc, g00_coe, g00_cie, g00_cod, g00_cvod, g00_cana, g00_csmt, g00_csr, g00_ciso; logic [1:0] g00_cpull; logic [2:0] g00_cds, g00_csm;
  logic i0d_co, i0d_cc, i0d_coe, i0d_cie, i0d_cod, i0d_cvod, i0d_cana, i0d_csmt, i0d_csr, i0d_ciso; logic [1:0] i0d_cpull; logic [2:0] i0d_cds, i0d_csm;
  logic i0c_co, i0c_cc, i0c_coe, i0c_cie, i0c_cod, i0c_cvod, i0c_cana, i0c_csmt, i0c_csr, i0c_ciso; logic [1:0] i0c_cpull; logic [2:0] i0c_cds, i0c_csm;
  logic i1d_co, i1d_cc, i1d_coe, i1d_cie, i1d_cod, i1d_cvod, i1d_cana, i1d_csmt, i1d_csr, i1d_ciso; logic [1:0] i1d_cpull; logic [2:0] i1d_cds, i1d_csm;
  logic nc_co, nc_cc, nc_coe, nc_cie, nc_cod, nc_cvod, nc_cana, nc_csmt, nc_csr, nc_ciso; logic [1:0] nc_cpull; logic [2:0] nc_cds, nc_csm;

  logic tx_po, tx_pc, tx_poe, tx_pie, tx_pod, tx_pvod, tx_pana, tx_psmt, tx_psr, tx_phold; logic [1:0] tx_ppull; logic [2:0] tx_pds;
  logic rx_po, rx_pc, rx_poe, rx_pie, rx_pod, rx_pvod, rx_pana, rx_psmt, rx_psr, rx_phold; logic [1:0] rx_ppull; logic [2:0] rx_pds;
  logic g12_po, g12_pc, g12_poe, g12_pie, g12_pod, g12_pvod, g12_pana, g12_psmt, g12_psr, g12_phold; logic [1:0] g12_ppull; logic [2:0] g12_pds;
  logic q_po, q_pc, q_poe, q_pie, q_pod, q_pvod, q_pana, q_psmt, q_psr, q_phold; logic [1:0] q_ppull; logic [2:0] q_pds;
  logic g00_po, g00_pc, g00_poe, g00_pie, g00_pod, g00_pvod, g00_pana, g00_psmt, g00_psr, g00_phold; logic [1:0] g00_ppull; logic [2:0] g00_pds;
  logic i0d_po, i0d_pc, i0d_poe, i0d_pie, i0d_pod, i0d_pvod, i0d_pana, i0d_psmt, i0d_psr; logic [1:0] i0d_ppull; logic [2:0] i0d_pds;
  logic i0c_po, i0c_pc, i0c_poe, i0c_pie, i0c_pod, i0c_pvod, i0c_pana, i0c_psmt, i0c_psr; logic [1:0] i0c_ppull; logic [2:0] i0c_pds;
  logic i1d_po, i1d_pc, i1d_poe, i1d_pie, i1d_pod, i1d_pvod, i1d_pana, i1d_psmt, i1d_psr, i1d_phold; logic [1:0] i1d_ppull; logic [2:0] i1d_pds;
  logic nc_po, nc_pc, nc_poe, nc_pie, nc_pod, nc_pvod, nc_pana, nc_psmt, nc_psr, nc_phold; logic [1:0] nc_ppull; logic [2:0] nc_pds;

  assign rx_pc = 1'b0;
  assign g12_pc = 1'b0;
  assign g00_pc = 1'b1;
  assign q_pc = 1'b0;
  assign tx_pc = 1'b0;
  assign i0d_pc = 1'b1;
  assign i0c_pc = 1'b1;
  assign i1d_pc = 1'b1;
  assign nc_pc = 1'b0;

  pinmux_core_main u_core (
    .cfg_pad_uart0_tx_func_sel(cfg_uart0_tx_fs), .cfg_pad_uart0_tx_pull(cfg_tx_pull), .cfg_pad_uart0_tx_ds(cfg_tx_ds),
    .cfg_pad_uart0_tx_smt(1'b0), .cfg_pad_uart0_tx_sr(cfg_tx_sr),
    .cfg_pad_uart0_tx_ie_ovr_en(ie_ovr_en_tx), .cfg_pad_uart0_tx_ie_ovr_val(ie_ovr_val_tx),
    .cfg_pad_uart0_tx_oe_ovr_en(oe_ovr_en_tx), .cfg_pad_uart0_tx_oe_ovr_val(oe_ovr_val_tx),
    .cfg_pad_uart0_tx_sleep_mode(3'd3),
    .cfg_pad_uart0_rx_func_sel(cfg_uart0_rx_fs), .cfg_pad_uart0_rx_pull(2'd1), .cfg_pad_uart0_rx_ds(2'd1),
    .cfg_pad_uart0_rx_smt(1'b1), .cfg_pad_uart0_rx_sr(1'b0),
    .cfg_pad_uart0_rx_ie_ovr_en(1'b0), .cfg_pad_uart0_rx_ie_ovr_val(1'b0),
    .cfg_pad_uart0_rx_oe_ovr_en(1'b0), .cfg_pad_uart0_rx_oe_ovr_val(1'b0), .cfg_pad_uart0_rx_sleep_mode(3'd3),
    .cfg_pad_gpio1_2_func_sel(cfg_gpio1_2_fs), .cfg_pad_gpio1_2_pull(2'd2), .cfg_pad_gpio1_2_ds(2'd1),
    .cfg_pad_gpio1_2_smt(1'b0), .cfg_pad_gpio1_2_sr(1'b0),
    .cfg_pad_gpio1_2_ie_ovr_en(1'b0), .cfg_pad_gpio1_2_ie_ovr_val(1'b0),
    .cfg_pad_gpio1_2_oe_ovr_en(1'b0), .cfg_pad_gpio1_2_oe_ovr_val(1'b0), .cfg_pad_gpio1_2_sleep_mode(3'd1),
    .cfg_pad_qspi_clk_func_sel(cfg_qspi_clk_fs), .cfg_pad_qspi_clk_pull(2'd0), .cfg_pad_qspi_clk_ds(2'd2),
    .cfg_pad_qspi_clk_smt(1'b0), .cfg_pad_qspi_clk_sr(1'b1),
    .cfg_pad_qspi_clk_ie_ovr_en(1'b0), .cfg_pad_qspi_clk_ie_ovr_val(1'b0),
    .cfg_pad_qspi_clk_oe_ovr_en(1'b0), .cfg_pad_qspi_clk_oe_ovr_val(1'b0), .cfg_pad_qspi_clk_sleep_mode(3'd1),
    .cfg_pad_gpio0_0_pull(2'd2), .cfg_pad_gpio0_0_ds(2'd1), .cfg_pad_gpio0_0_smt(1'b0), .cfg_pad_gpio0_0_sr(1'b0),
    .cfg_pad_gpio0_0_ie_ovr_en(1'b0), .cfg_pad_gpio0_0_ie_ovr_val(1'b0),
    .cfg_pad_gpio0_0_oe_ovr_en(1'b0), .cfg_pad_gpio0_0_oe_ovr_val(1'b0), .cfg_pad_gpio0_0_sleep_mode(3'd4),
    .cfg_pad_i2c0_sda_pull(2'd0), .cfg_pad_i2c0_sda_ds(1'b0),
    .cfg_pad_i2c0_sda_ie_ovr_en(1'b0), .cfg_pad_i2c0_sda_ie_ovr_val(1'b0),
    .cfg_pad_i2c0_sda_oe_ovr_en(1'b0), .cfg_pad_i2c0_sda_oe_ovr_val(1'b0), .cfg_pad_i2c0_sda_sleep_mode(3'd4),
    .cfg_pad_i2c0_scl_pull(2'd0), .cfg_pad_i2c0_scl_ds(1'b0),
    .cfg_pad_i2c0_scl_ie_ovr_en(1'b0), .cfg_pad_i2c0_scl_ie_ovr_val(1'b0),
    .cfg_pad_i2c0_scl_oe_ovr_en(1'b0), .cfg_pad_i2c0_scl_oe_ovr_val(1'b0), .cfg_pad_i2c0_scl_sleep_mode(3'd3),
    .cfg_pad_i2c1_sda_pull(2'd1), .cfg_pad_i2c1_sda_ds(2'd1), .cfg_pad_i2c1_sda_smt(1'b0), .cfg_pad_i2c1_sda_sr(1'b0),
    .cfg_pad_i2c1_sda_ie_ovr_en(1'b0), .cfg_pad_i2c1_sda_ie_ovr_val(1'b0),
    .cfg_pad_i2c1_sda_oe_ovr_en(1'b0), .cfg_pad_i2c1_sda_oe_ovr_val(1'b0), .cfg_pad_i2c1_sda_sleep_mode(3'd3),
    .cfg_pad_nc_spare_pull(2'd2), .cfg_pad_nc_spare_ds(2'd0), .cfg_pad_nc_spare_smt(1'b0), .cfg_pad_nc_spare_sr(1'b0),
    .cfg_pad_nc_spare_ie_ovr_en(1'b1), .cfg_pad_nc_spare_ie_ovr_val(1'b0),
    .cfg_pad_nc_spare_oe_ovr_en(1'b1), .cfg_pad_nc_spare_oe_ovr_val(1'b0), .cfg_pad_nc_spare_sleep_mode(3'd3),
    .cfg_in_mux_uart0_rx_sel(cfg_in_mux_uart0_rx_sel),
    .pin_ext_clk_out_o(pin_ext_clk_out_o),
    .pin_gpio0_0_o(pin_gpio0_0_o), .pin_gpio0_0_i(pin_gpio0_0_i), .pin_gpio0_0_oe(pin_gpio0_0_oe),
    .pin_gpio0_1_o(pin_gpio0_1_o), .pin_gpio0_1_i(pin_gpio0_1_i), .pin_gpio0_1_oe(pin_gpio0_1_oe),
    .pin_gpio0_2_o(pin_gpio0_2_o), .pin_gpio0_2_i(pin_gpio0_2_i), .pin_gpio0_2_oe(pin_gpio0_2_oe),
    .pin_gpio0_3_o(pin_gpio0_3_o), .pin_gpio0_3_i(pin_gpio0_3_i), .pin_gpio0_3_oe(pin_gpio0_3_oe),
    .pin_gpio0_4_o(pin_gpio0_4_o), .pin_gpio0_4_i(pin_gpio0_4_i), .pin_gpio0_4_oe(pin_gpio0_4_oe),
    .pin_i2c0_scl_o(pin_i2c0_scl_o), .pin_i2c0_scl_i(pin_i2c0_scl_i), .pin_i2c0_scl_oe(pin_i2c0_scl_oe),
    .pin_i2c0_sda_o(pin_i2c0_sda_o), .pin_i2c0_sda_i(pin_i2c0_sda_i), .pin_i2c0_sda_oe(pin_i2c0_sda_oe),
    .pin_i2c1_sda_o(pin_i2c1_sda_o), .pin_i2c1_sda_i(pin_i2c1_sda_i), .pin_i2c1_sda_oe(pin_i2c1_sda_oe),
    .pin_qspi0_clk_o(pin_qspi0_clk_o),
    .pin_uart0_rx_i(pin_uart0_rx_i), .pin_uart0_tx_o(pin_uart0_tx_o),
    .strap_boot_mode_0(strap_boot_mode_0),
    .pad_uart0_tx_core_o(tx_co), .pad_uart0_tx_core_c(tx_cc), .pad_uart0_tx_core_oe(tx_coe), .pad_uart0_tx_core_ie(tx_cie),
    .pad_uart0_tx_core_od_en(tx_cod), .pad_uart0_tx_core_virt_od_en(tx_cvod), .pad_uart0_tx_core_ana_en(tx_cana),
    .pad_uart0_tx_core_pull(tx_cpull), .pad_uart0_tx_core_ds(tx_cds), .pad_uart0_tx_core_smt(tx_csmt), .pad_uart0_tx_core_sr(tx_csr), .pad_uart0_tx_core_sleep_mode(tx_csm), .pad_uart0_tx_core_in_iso(tx_ciso),
    .pad_uart0_rx_core_o(rx_co), .pad_uart0_rx_core_c(rx_cc), .pad_uart0_rx_core_oe(rx_coe), .pad_uart0_rx_core_ie(rx_cie),
    .pad_uart0_rx_core_od_en(rx_cod), .pad_uart0_rx_core_virt_od_en(rx_cvod), .pad_uart0_rx_core_ana_en(rx_cana),
    .pad_uart0_rx_core_pull(rx_cpull), .pad_uart0_rx_core_ds(rx_cds), .pad_uart0_rx_core_smt(rx_csmt), .pad_uart0_rx_core_sr(rx_csr), .pad_uart0_rx_core_sleep_mode(rx_csm), .pad_uart0_rx_core_in_iso(rx_ciso),
    .pad_gpio1_2_core_o(g12_co), .pad_gpio1_2_core_c(g12_cc), .pad_gpio1_2_core_oe(g12_coe), .pad_gpio1_2_core_ie(g12_cie),
    .pad_gpio1_2_core_od_en(g12_cod), .pad_gpio1_2_core_virt_od_en(g12_cvod), .pad_gpio1_2_core_ana_en(g12_cana),
    .pad_gpio1_2_core_pull(g12_cpull), .pad_gpio1_2_core_ds(g12_cds), .pad_gpio1_2_core_smt(g12_csmt), .pad_gpio1_2_core_sr(g12_csr), .pad_gpio1_2_core_sleep_mode(g12_csm), .pad_gpio1_2_core_in_iso(g12_ciso),
    .pad_qspi_clk_core_o(q_co), .pad_qspi_clk_core_c(q_cc), .pad_qspi_clk_core_oe(q_coe), .pad_qspi_clk_core_ie(q_cie),
    .pad_qspi_clk_core_od_en(q_cod), .pad_qspi_clk_core_virt_od_en(q_cvod), .pad_qspi_clk_core_ana_en(q_cana),
    .pad_qspi_clk_core_pull(q_cpull), .pad_qspi_clk_core_ds(q_cds), .pad_qspi_clk_core_smt(q_csmt), .pad_qspi_clk_core_sr(q_csr), .pad_qspi_clk_core_sleep_mode(q_csm), .pad_qspi_clk_core_in_iso(q_ciso),
    .pad_gpio0_0_core_o(g00_co), .pad_gpio0_0_core_c(g00_cc), .pad_gpio0_0_core_oe(g00_coe), .pad_gpio0_0_core_ie(g00_cie),
    .pad_gpio0_0_core_od_en(g00_cod), .pad_gpio0_0_core_virt_od_en(g00_cvod), .pad_gpio0_0_core_ana_en(g00_cana),
    .pad_gpio0_0_core_pull(g00_cpull), .pad_gpio0_0_core_ds(g00_cds), .pad_gpio0_0_core_smt(g00_csmt), .pad_gpio0_0_core_sr(g00_csr), .pad_gpio0_0_core_sleep_mode(g00_csm), .pad_gpio0_0_core_in_iso(g00_ciso),
    .pad_i2c0_sda_core_o(i0d_co), .pad_i2c0_sda_core_c(i0d_cc), .pad_i2c0_sda_core_oe(i0d_coe), .pad_i2c0_sda_core_ie(i0d_cie),
    .pad_i2c0_sda_core_od_en(i0d_cod), .pad_i2c0_sda_core_virt_od_en(i0d_cvod), .pad_i2c0_sda_core_ana_en(i0d_cana),
    .pad_i2c0_sda_core_pull(i0d_cpull), .pad_i2c0_sda_core_ds(i0d_cds), .pad_i2c0_sda_core_smt(i0d_csmt), .pad_i2c0_sda_core_sr(i0d_csr), .pad_i2c0_sda_core_sleep_mode(i0d_csm), .pad_i2c0_sda_core_in_iso(i0d_ciso),
    .pad_i2c0_scl_core_o(i0c_co), .pad_i2c0_scl_core_c(i0c_cc), .pad_i2c0_scl_core_oe(i0c_coe), .pad_i2c0_scl_core_ie(i0c_cie),
    .pad_i2c0_scl_core_od_en(i0c_cod), .pad_i2c0_scl_core_virt_od_en(i0c_cvod), .pad_i2c0_scl_core_ana_en(i0c_cana),
    .pad_i2c0_scl_core_pull(i0c_cpull), .pad_i2c0_scl_core_ds(i0c_cds), .pad_i2c0_scl_core_smt(i0c_csmt), .pad_i2c0_scl_core_sr(i0c_csr), .pad_i2c0_scl_core_sleep_mode(i0c_csm), .pad_i2c0_scl_core_in_iso(i0c_ciso),
    .pad_i2c1_sda_core_o(i1d_co), .pad_i2c1_sda_core_c(i1d_cc), .pad_i2c1_sda_core_oe(i1d_coe), .pad_i2c1_sda_core_ie(i1d_cie),
    .pad_i2c1_sda_core_od_en(i1d_cod), .pad_i2c1_sda_core_virt_od_en(i1d_cvod), .pad_i2c1_sda_core_ana_en(i1d_cana),
    .pad_i2c1_sda_core_pull(i1d_cpull), .pad_i2c1_sda_core_ds(i1d_cds), .pad_i2c1_sda_core_smt(i1d_csmt), .pad_i2c1_sda_core_sr(i1d_csr), .pad_i2c1_sda_core_sleep_mode(i1d_csm), .pad_i2c1_sda_core_in_iso(i1d_ciso),
    .pad_nc_spare_core_o(nc_co), .pad_nc_spare_core_c(nc_cc), .pad_nc_spare_core_oe(nc_coe), .pad_nc_spare_core_ie(nc_cie),
    .pad_nc_spare_core_od_en(nc_cod), .pad_nc_spare_core_virt_od_en(nc_cvod), .pad_nc_spare_core_ana_en(nc_cana),
    .pad_nc_spare_core_pull(nc_cpull), .pad_nc_spare_core_ds(nc_cds), .pad_nc_spare_core_smt(nc_csmt), .pad_nc_spare_core_sr(nc_csr), .pad_nc_spare_core_sleep_mode(nc_csm), .pad_nc_spare_core_in_iso(nc_ciso)
  );

  dft_pad_bypass_main u_dft (
    .dft_iddq_mode(dft_iddq_mode), .dft_scan_mode(dft_scan_mode), .dft_atb_mode(dft_atb_mode),
    .dft_scan_out0(dft_scan_out0), .dft_scan_in0(dft_scan_in0), .dft_scan_clk(dft_scan_clk),
    .main_pad_hold(main_pad_hold),
    .pad_uart0_tx_core_o(tx_co), .pad_uart0_tx_core_c(tx_cc), .pad_uart0_tx_core_oe(tx_coe), .pad_uart0_tx_core_ie(tx_cie),
    .pad_uart0_tx_core_od_en(tx_cod), .pad_uart0_tx_core_virt_od_en(tx_cvod), .pad_uart0_tx_core_ana_en(tx_cana),
    .pad_uart0_tx_core_pull(tx_cpull), .pad_uart0_tx_core_ds(tx_cds), .pad_uart0_tx_core_smt(tx_csmt), .pad_uart0_tx_core_sr(tx_csr), .pad_uart0_tx_core_sleep_mode(tx_csm), .pad_uart0_tx_core_in_iso(tx_ciso),
    .pad_uart0_tx_pad_o(tx_po), .pad_uart0_tx_pad_c(tx_pc), .pad_uart0_tx_pad_oe(tx_poe), .pad_uart0_tx_pad_ie(tx_pie),
    .pad_uart0_tx_pad_od_en(tx_pod), .pad_uart0_tx_pad_virt_od_en(tx_pvod), .pad_uart0_tx_pad_ana_en(tx_pana),
    .pad_uart0_tx_pad_pull(tx_ppull), .pad_uart0_tx_pad_ds(tx_pds), .pad_uart0_tx_pad_smt(tx_psmt), .pad_uart0_tx_pad_sr(tx_psr), .pad_uart0_tx_pad_hold_en(tx_phold),
    .pad_uart0_rx_core_o(rx_co), .pad_uart0_rx_core_c(rx_cc), .pad_uart0_rx_core_oe(rx_coe), .pad_uart0_rx_core_ie(rx_cie),
    .pad_uart0_rx_core_od_en(rx_cod), .pad_uart0_rx_core_virt_od_en(rx_cvod), .pad_uart0_rx_core_ana_en(rx_cana),
    .pad_uart0_rx_core_pull(rx_cpull), .pad_uart0_rx_core_ds(rx_cds), .pad_uart0_rx_core_smt(rx_csmt), .pad_uart0_rx_core_sr(rx_csr), .pad_uart0_rx_core_sleep_mode(rx_csm), .pad_uart0_rx_core_in_iso(rx_ciso),
    .pad_uart0_rx_pad_o(rx_po), .pad_uart0_rx_pad_c(rx_pc), .pad_uart0_rx_pad_oe(rx_poe), .pad_uart0_rx_pad_ie(rx_pie),
    .pad_uart0_rx_pad_od_en(rx_pod), .pad_uart0_rx_pad_virt_od_en(rx_pvod), .pad_uart0_rx_pad_ana_en(rx_pana),
    .pad_uart0_rx_pad_pull(rx_ppull), .pad_uart0_rx_pad_ds(rx_pds), .pad_uart0_rx_pad_smt(rx_psmt), .pad_uart0_rx_pad_sr(rx_psr), .pad_uart0_rx_pad_hold_en(rx_phold),
    .pad_gpio1_2_core_o(g12_co), .pad_gpio1_2_core_c(g12_cc), .pad_gpio1_2_core_oe(g12_coe), .pad_gpio1_2_core_ie(g12_cie),
    .pad_gpio1_2_core_od_en(g12_cod), .pad_gpio1_2_core_virt_od_en(g12_cvod), .pad_gpio1_2_core_ana_en(g12_cana),
    .pad_gpio1_2_core_pull(g12_cpull), .pad_gpio1_2_core_ds(g12_cds), .pad_gpio1_2_core_smt(g12_csmt), .pad_gpio1_2_core_sr(g12_csr), .pad_gpio1_2_core_sleep_mode(g12_csm), .pad_gpio1_2_core_in_iso(g12_ciso),
    .pad_gpio1_2_pad_o(g12_po), .pad_gpio1_2_pad_c(g12_pc), .pad_gpio1_2_pad_oe(g12_poe), .pad_gpio1_2_pad_ie(g12_pie),
    .pad_gpio1_2_pad_od_en(g12_pod), .pad_gpio1_2_pad_virt_od_en(g12_pvod), .pad_gpio1_2_pad_ana_en(g12_pana),
    .pad_gpio1_2_pad_pull(g12_ppull), .pad_gpio1_2_pad_ds(g12_pds), .pad_gpio1_2_pad_smt(g12_psmt), .pad_gpio1_2_pad_sr(g12_psr), .pad_gpio1_2_pad_hold_en(g12_phold),
    .pad_qspi_clk_core_o(q_co), .pad_qspi_clk_core_c(q_cc), .pad_qspi_clk_core_oe(q_coe), .pad_qspi_clk_core_ie(q_cie),
    .pad_qspi_clk_core_od_en(q_cod), .pad_qspi_clk_core_virt_od_en(q_cvod), .pad_qspi_clk_core_ana_en(q_cana),
    .pad_qspi_clk_core_pull(q_cpull), .pad_qspi_clk_core_ds(q_cds), .pad_qspi_clk_core_smt(q_csmt), .pad_qspi_clk_core_sr(q_csr), .pad_qspi_clk_core_sleep_mode(q_csm), .pad_qspi_clk_core_in_iso(q_ciso),
    .pad_qspi_clk_pad_o(q_po), .pad_qspi_clk_pad_c(q_pc), .pad_qspi_clk_pad_oe(q_poe), .pad_qspi_clk_pad_ie(q_pie),
    .pad_qspi_clk_pad_od_en(q_pod), .pad_qspi_clk_pad_virt_od_en(q_pvod), .pad_qspi_clk_pad_ana_en(q_pana),
    .pad_qspi_clk_pad_pull(q_ppull), .pad_qspi_clk_pad_ds(q_pds), .pad_qspi_clk_pad_smt(q_psmt), .pad_qspi_clk_pad_sr(q_psr), .pad_qspi_clk_pad_hold_en(q_phold),
    .pad_gpio0_0_core_o(g00_co), .pad_gpio0_0_core_c(g00_cc), .pad_gpio0_0_core_oe(g00_coe), .pad_gpio0_0_core_ie(g00_cie),
    .pad_gpio0_0_core_od_en(g00_cod), .pad_gpio0_0_core_virt_od_en(g00_cvod), .pad_gpio0_0_core_ana_en(g00_cana),
    .pad_gpio0_0_core_pull(g00_cpull), .pad_gpio0_0_core_ds(g00_cds), .pad_gpio0_0_core_smt(g00_csmt), .pad_gpio0_0_core_sr(g00_csr), .pad_gpio0_0_core_sleep_mode(g00_csm), .pad_gpio0_0_core_in_iso(g00_ciso),
    .pad_gpio0_0_pad_o(g00_po), .pad_gpio0_0_pad_c(g00_pc), .pad_gpio0_0_pad_oe(g00_poe), .pad_gpio0_0_pad_ie(g00_pie),
    .pad_gpio0_0_pad_od_en(g00_pod), .pad_gpio0_0_pad_virt_od_en(g00_pvod), .pad_gpio0_0_pad_ana_en(g00_pana),
    .pad_gpio0_0_pad_pull(g00_ppull), .pad_gpio0_0_pad_ds(g00_pds), .pad_gpio0_0_pad_smt(g00_psmt), .pad_gpio0_0_pad_sr(g00_psr), .pad_gpio0_0_pad_hold_en(g00_phold),
    .pad_i2c0_sda_core_o(i0d_co), .pad_i2c0_sda_core_c(i0d_cc), .pad_i2c0_sda_core_oe(i0d_coe), .pad_i2c0_sda_core_ie(i0d_cie),
    .pad_i2c0_sda_core_od_en(i0d_cod), .pad_i2c0_sda_core_virt_od_en(i0d_cvod), .pad_i2c0_sda_core_ana_en(i0d_cana),
    .pad_i2c0_sda_core_pull(i0d_cpull), .pad_i2c0_sda_core_ds(i0d_cds), .pad_i2c0_sda_core_smt(i0d_csmt), .pad_i2c0_sda_core_sr(i0d_csr), .pad_i2c0_sda_core_sleep_mode(i0d_csm), .pad_i2c0_sda_core_in_iso(i0d_ciso),
    .pad_i2c0_sda_pad_o(i0d_po), .pad_i2c0_sda_pad_c(i0d_pc), .pad_i2c0_sda_pad_oe(i0d_poe), .pad_i2c0_sda_pad_ie(i0d_pie),
    .pad_i2c0_sda_pad_od_en(i0d_pod), .pad_i2c0_sda_pad_virt_od_en(i0d_pvod), .pad_i2c0_sda_pad_ana_en(i0d_pana),
    .pad_i2c0_sda_pad_pull(i0d_ppull), .pad_i2c0_sda_pad_ds(i0d_pds), .pad_i2c0_sda_pad_smt(i0d_psmt), .pad_i2c0_sda_pad_sr(i0d_psr), .pad_i2c0_sda_soft_hold_en(),
    .pad_i2c0_scl_core_o(i0c_co), .pad_i2c0_scl_core_c(i0c_cc), .pad_i2c0_scl_core_oe(i0c_coe), .pad_i2c0_scl_core_ie(i0c_cie),
    .pad_i2c0_scl_core_od_en(i0c_cod), .pad_i2c0_scl_core_virt_od_en(i0c_cvod), .pad_i2c0_scl_core_ana_en(i0c_cana),
    .pad_i2c0_scl_core_pull(i0c_cpull), .pad_i2c0_scl_core_ds(i0c_cds), .pad_i2c0_scl_core_smt(i0c_csmt), .pad_i2c0_scl_core_sr(i0c_csr), .pad_i2c0_scl_core_sleep_mode(i0c_csm), .pad_i2c0_scl_core_in_iso(i0c_ciso),
    .pad_i2c0_scl_pad_o(i0c_po), .pad_i2c0_scl_pad_c(i0c_pc), .pad_i2c0_scl_pad_oe(i0c_poe), .pad_i2c0_scl_pad_ie(i0c_pie),
    .pad_i2c0_scl_pad_od_en(i0c_pod), .pad_i2c0_scl_pad_virt_od_en(i0c_pvod), .pad_i2c0_scl_pad_ana_en(i0c_pana),
    .pad_i2c0_scl_pad_pull(i0c_ppull), .pad_i2c0_scl_pad_ds(i0c_pds), .pad_i2c0_scl_pad_smt(i0c_psmt), .pad_i2c0_scl_pad_sr(i0c_psr),
    .pad_i2c1_sda_core_o(i1d_co), .pad_i2c1_sda_core_c(i1d_cc), .pad_i2c1_sda_core_oe(i1d_coe), .pad_i2c1_sda_core_ie(i1d_cie),
    .pad_i2c1_sda_core_od_en(i1d_cod), .pad_i2c1_sda_core_virt_od_en(i1d_cvod), .pad_i2c1_sda_core_ana_en(i1d_cana),
    .pad_i2c1_sda_core_pull(i1d_cpull), .pad_i2c1_sda_core_ds(i1d_cds), .pad_i2c1_sda_core_smt(i1d_csmt), .pad_i2c1_sda_core_sr(i1d_csr), .pad_i2c1_sda_core_sleep_mode(i1d_csm), .pad_i2c1_sda_core_in_iso(i1d_ciso),
    .pad_i2c1_sda_pad_o(i1d_po), .pad_i2c1_sda_pad_c(i1d_pc), .pad_i2c1_sda_pad_oe(i1d_poe), .pad_i2c1_sda_pad_ie(i1d_pie),
    .pad_i2c1_sda_pad_od_en(i1d_pod), .pad_i2c1_sda_pad_virt_od_en(i1d_pvod), .pad_i2c1_sda_pad_ana_en(i1d_pana),
    .pad_i2c1_sda_pad_pull(i1d_ppull), .pad_i2c1_sda_pad_ds(i1d_pds), .pad_i2c1_sda_pad_smt(i1d_psmt), .pad_i2c1_sda_pad_sr(i1d_psr), .pad_i2c1_sda_pad_hold_en(i1d_phold),
    .pad_nc_spare_core_o(nc_co), .pad_nc_spare_core_c(nc_cc), .pad_nc_spare_core_oe(nc_coe), .pad_nc_spare_core_ie(nc_cie),
    .pad_nc_spare_core_od_en(nc_cod), .pad_nc_spare_core_virt_od_en(nc_cvod), .pad_nc_spare_core_ana_en(nc_cana),
    .pad_nc_spare_core_pull(nc_cpull), .pad_nc_spare_core_ds(nc_cds), .pad_nc_spare_core_smt(nc_csmt), .pad_nc_spare_core_sr(nc_csr), .pad_nc_spare_core_sleep_mode(nc_csm), .pad_nc_spare_core_in_iso(nc_ciso),
    .pad_nc_spare_pad_o(nc_po), .pad_nc_spare_pad_c(nc_pc), .pad_nc_spare_pad_oe(nc_poe), .pad_nc_spare_pad_ie(nc_pie),
    .pad_nc_spare_pad_od_en(nc_pod), .pad_nc_spare_pad_virt_od_en(nc_pvod), .pad_nc_spare_pad_ana_en(nc_pana),
    .pad_nc_spare_pad_pull(nc_ppull), .pad_nc_spare_pad_ds(nc_pds), .pad_nc_spare_pad_smt(nc_psmt), .pad_nc_spare_pad_sr(nc_psr), .pad_nc_spare_pad_hold_en(nc_phold)
  );

  initial begin
    #1;
    if (pin_uart0_rx_i !== 1'b0) $fatal(1, "Expected uart0_rx_i=0 when selected pad is 0");
    cfg_uart0_rx_fs = 4'd0; #1;
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "Expected uart0_rx_i=1 (Idle_Val) when deselected");

    cfg_in_mux_uart0_rx_sel = 1'b1; cfg_gpio1_2_fs = 4'd1; #1;
    if (pin_uart0_rx_i !== 1'b0) $fatal(1, "Expected uart0_rx_i=0 from PAD_GPIO1_2");

    cfg_qspi_clk_fs = 4'd0; #1;
    if (q_po !== 1'b1) $fatal(1, "Expected qspi clk=1");
    cfg_qspi_clk_fs = 4'd1; #1;
    if (q_po !== 1'b0) $fatal(1, "Expected ext clk=0");
    cfg_qspi_clk_fs = 4'd9; #1; // Out-of-range must output 0 (no clock leak!)
    if (q_po !== 1'b0) $fatal(1, "Expected 0 on out-of-range CKMUX func_sel");

    if (strap_boot_mode_0 !== 1'b1) $fatal(1, "Expected strap_boot_mode_0=1");
    if (i0d_pod !== 1'b1 || i0d_pvod !== 1'b0) $fatal(1, "Expected I2C0 native OD");
    if (i1d_pod !== 1'b0 || i1d_pvod !== 1'b1) $fatal(1, "Expected I2C1 virtual OD");

    oe_ovr_en_tx = 1'b1; oe_ovr_val_tx = 1'b1; ie_ovr_en_tx = 1'b1; ie_ovr_val_tx = 1'b1; #1;
    if (tx_poe !== 1'b1 || tx_pie !== 1'b1) $fatal(1, "Expected tx ovr ie=1 oe=1");
    oe_ovr_en_tx = 1'b0; ie_ovr_en_tx = 1'b0;

    dft_scan_mode = 1'b1; #1;
    if (tx_po !== 1'b1 || tx_poe !== 1'b1 || tx_pie !== 1'b0) $fatal(1, "SCAN_OUT failed");
    if (tx_pds !== 3'd2 || tx_ppull !== 2'd0) $fatal(1, "SCAN_OUT Attr_Override failed");
    if (g00_psmt !== 1'b1 || dft_scan_clk !== 1'b1) $fatal(1, "SCAN_CLK SMT=1 or passthrough failed");
    if (pin_uart0_rx_i !== 1'b1) $fatal(1, "DFT isolation did not clamp uart0_rx_i to Idle_Val");

    dft_iddq_mode = 1'b1; #1;
    if (tx_poe !== 1'b0 || tx_pie !== 1'b0 || tx_ppull !== 2'd0) $fatal(1, "IDDQ priority override failed");

    $display("SIM_PASS");
    $finish;
  end
endmodule
"""
    stubs = tmp_path / "stubs.sv"
    stubs.write_text(BEHAVIORAL_CELL_STUBS, encoding="utf-8")
    tb = tmp_path / "tb_sim.sv"
    tb.write_text(tb_code, encoding="utf-8")
    r = run_sv_sim(
        [
            stubs,
            out / "rtl" / "pinmux_pkg.sv",
            out / "rtl" / "pinmux_core_main.sv",
            out / "rtl" / "dft_pad_bypass_main.sv",
            tb,
        ],
        "tb_sim",
        tmp_path / "sim_audit",
    )
    assert r.returncode == 0, f"sim failed:\n{r.stdout}\n{r.stderr}"
    assert "SIM_PASS" in r.stdout


def test_sdc_upf_csr_deep_checks(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out_deep"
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
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output

    # SDC: no double func_ prefix
    assert (out / "sdc" / "pinmux_case_func_qspi_boot.sdc").is_file()
    assert not (out / "sdc" / "pinmux_case_func_func_qspi_boot.sdc").exists()

    # SDC exceptions: uses -through (not -from/-to), WARL-pruned fields absent
    exc = (out / "sdc" / "pinmux_exceptions.sdc").read_text(encoding="utf-8")
    assert "set_false_path -from " not in exc
    assert "set_false_path -to " not in exc
    assert "set_false_path -through " in exc
    assert "cfg_pad_i2c0_sda_smt" not in exc
    assert "cfg_pad_wkup_irq_oe_ovr" not in exc
    assert "pin_uart0_tx_o" not in exc
    assert "pin_uart0_rx_i" not in exc
    assert "cfg_pad_uart0_tx_sleep_mode" in exc

    # UPF 2.1: set_port_attributes + full control-plane domain-exit ISO + -location parent
    upf = (out / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "set_port_attributes -ports {PAD_UART0_TX} -driver_supply SS_BANK0_1V8 -receiver_supply SS_BANK0_1V8" in upf
    assert "iso_pad_uart0_tx_c0" in upf
    assert "iso_pad_gpio1_2_c1" in upf
    assert "iso_pad_gpio0_0_c1" in upf
    assert "pad_gpio0_0_pad_hold_en" in upf
    assert "-location parent" in upf
    assert "${PINMUX_HIER_PREFIX}${PINMUX_PADRING_INST}/u_pad_uart0_tx/VDDPST" in upf

    # CSR: tech-independent pull_e, slew_e, sleep_mode_e enums & 1-bit narrowed DS on I2C_1V8_FS
    rdl_ns = (out / "csr" / "pinmux_csr_main_ns.rdl").read_text(encoding="utf-8")
    assert "enum pull_e" in rdl_ns
    assert "enum sleep_mode_e" in rdl_ns
    assert "encode = pull_e; reset = 0x1;" in rdl_ns
    assert "encode = slew_e; reset = 0x0;" in rdl_ns
    assert "ds[6:6];" in rdl_ns  # 1-bit DS narrowed on I2C_1V8_FS


def test_linter_all_remaining_rules(tmp_path: Path) -> None:
    s = _make_demo_spec(tmp_path, "no_hold.xlsx")
    _modify_pin_row(s, "PAD_UART0_TX", "Hold_Ctrl", "")
    assert "E_HOLD_CTRL_MISSING" in {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}

    s = _make_demo_spec(tmp_path, "bad_tm.xlsx")
    wb = openpyxl.load_workbook(s)
    wb["06_TimingModes"].append(["func_bad", "PAD_UART0_TX", "NO_SUCH_FUNC", ""])
    wb.save(s)
    wb.close()
    assert "E_TIMING_INVALID" in {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}

    s = _make_demo_spec(tmp_path, "dup_pri.xlsx")
    wb = openpyxl.load_workbook(s)
    wb["03_DftModes"].append(["MBIST", 80, "dft_mbist_mode", "FUNC_HOLD", "Y"])
    wb.save(s)
    wb.close()
    assert "E_DUP_DFT_PRI" in {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}

    s = _make_demo_spec(tmp_path, "no_idle.xlsx")
    wb = openpyxl.load_workbook(s)
    ws = wb["02_SignalAttr"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == "UART0_RX":
            row[3].value = ""
            break
    wb.save(s)
    wb.close()
    assert "E_IDLE_VAL_MISSING" in {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}

    s = _make_demo_spec(tmp_path, "pt_rst.xlsx")
    _modify_pin_row(s, "PAD_GPIO0_0", "Rst_Func", "1")
    assert "E_PASSTHROUGH_RST_FUNC" in {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}

    s = _make_demo_spec(tmp_path, "no_ckmux.xlsx")
    bad_tech = tmp_path / "no_ck.yaml"
    td = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    td.pop("std_cells", None)
    bad_tech.write_text(yaml.safe_dump(td), encoding="utf-8")
    assert "E_CKMUX_MISSING" in {e.code for e in lint_ir(parse_spec(s, bad_tech)).errors}

    s = _make_demo_spec(tmp_path, "lockout.xlsx")
    wb = openpyxl.load_workbook(s)
    wb["03_DftModes"].append(["LOCK", 10, "UART0_TX", "FUNC_HOLD", "Y"])
    wb.save(s)
    wb.close()
    assert "E_DFT_SELF_LOCKOUT" in {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}

    s = _make_demo_spec(tmp_path, "no_brk.xlsx")
    wb = openpyxl.load_workbook(s)
    ws = wb["01_PinList"]
    for row_idx in range(2, ws.max_row + 1):
        if ws.cell(row=row_idx, column=2).value == "PAD_BRK_01":
            ws.delete_rows(row_idx)
            break
    wb.save(s)
    wb.close()
    assert "W_MISSING_BREAKER" in {w.code for w in lint_ir(parse_spec(s, ASIC_TECH)).warnings}


def test_pack_port_style_and_soft_ret_aon(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path, "pack_ret.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws_s = wb["02_SignalAttr"]
    for row in ws_s.iter_rows(min_row=2):
        if row[0].value == "GPIO0[*]":
            row[8].value = "pack"
            break
    # Keep GPIO0[*] within MAIN so Port_Style=pack does not span AON + MAIN under split_by_domain=true
    ws_p = wb["01_PinList"]
    p_hdrs = [ws_p.cell(1, c).value for c in range(1, ws_p.max_column + 1)]
    dom_col = p_hdrs.index("Power_Domain") + 1
    func_cols = [p_hdrs.index(f"Func{i}") + 1 for i in range(8) if f"Func{i}" in p_hdrs]
    for r in range(2, ws_p.max_row + 1):
        if str(ws_p.cell(r, dom_col).value or "").upper() == "AON":
            for fc in func_cols:
                if str(ws_p.cell(r, fc).value or "").startswith("GPIO0["):
                    ws_p.cell(r, fc, "")
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_pack"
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
            "rtl,manifest",
        ],
    )
    assert res.exit_code == 0, res.output
    core_main = (out / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "pin_gpio0_o" in core_main
    assert "pin_gpio0_o[0]" in core_main
    assert (out / "rtl" / "pinmux_ret_aon.sv").is_file()
    manifest = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["padring"]["has_soft_ret_aon"] is True
    assert manifest["signal_to_pads"]["GPIO0[0]"]["ip_ports"] == ["pin_gpio0_o[0]", "pin_gpio0_i[0]", "pin_gpio0_oe[0]"]
