"""Tests for v1.4.0 Foundry IO extensions and JasperGold sign-off scripts."""

from __future__ import annotations

import csv
import json
import re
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
from pinmux_gen.utils import sha256_file

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"


def _load_asic_tech_dict() -> dict:
    return yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))


def _write_tech(tmp_path: Path, name: str, data: dict) -> Path:
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p


def _make_demo_spec(tmp_path: Path, name: str = "spec.xlsx") -> Path:
    spec = tmp_path / name
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    return spec


def _append_pin_row(wb: openpyxl.Workbook, row_dict: dict[str, object]) -> None:
    ws = wb["01_PinList"]
    hdrs = [str(c.value) if c.value is not None else "" for c in ws[1]]
    row = [row_dict.get(h, "") for h in hdrs]
    ws.append(row)


def _add_col(ws: openpyxl.worksheet.worksheet.Worksheet, header: str) -> int:
    col = ws.max_column + 1
    ws.cell(1, col, header)
    return col


def test_directional_modules_hv_across_outputs(tmp_path: Path) -> None:
    """_H/_V module_ns/module_ew resolve correctly in padring, Innovus, ICC2, innovus_check, and HTML."""
    tech_data = _load_asic_tech_dict()
    tech_data["io_cells"]["GPIO_1V8_BI"]["module_ns"] = "PAD_GPIO_H"
    tech_data["io_cells"]["GPIO_1V8_BI"]["module_ew"] = "PAD_GPIO_V"
    tech_path = _write_tech(tmp_path, "tech_hv.yaml", tech_data)

    spec = _make_demo_spec(tmp_path, "hv.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws = wb["01_PinList"]
    hdrs = [str(c.value) for c in ws[1]]
    side_col = hdrs.index("Side") + 1
    cell_col = hdrs.index("Cell_Type") + 1
    for r in range(2, ws.max_row + 1):
        nm = ws.cell(r, 2).value
        if nm == "PAD_UART0_TX":
            ws.cell(r, side_col, "N")
            ws.cell(r, cell_col, "GPIO_1V8_BI")
        elif nm == "PAD_GPIO0_0":
            ws.cell(r, side_col, "E")
            ws.cell(r, cell_col, "GPIO_1V8_BI")
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_hv"
    res = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(tech_path), "--out", str(out), "--targets", "rtl,pnr,html"],
    )
    assert res.exit_code == 0, res.output

    padring = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    assert "PAD_GPIO_H u_pad_uart0_tx" in padring
    assert "PAD_GPIO_V u_pad_gpio0_0" in padring

    inv_chk = (out / "pnr" / "innovus_check.tcl").read_text(encoding="utf-8")
    assert "PAD_GPIO_H" in inv_chk and "PAD_GPIO_V" in inv_chk

    html_txt = (out / "html" / "pinmux_viewer.html").read_text(encoding="utf-8")
    m = re.search(r'<script\s+id="pinmux-data"\s+type="application/json">(.*?)</script>', html_txt, re.S)
    assert m is not None
    data = json.loads(m.group(1))
    pmap = {p["pad_name"]: p for p in data["pads"]}
    assert pmap["PAD_UART0_TX"]["cell_module"] == "PAD_GPIO_H"
    assert pmap["PAD_GPIO0_0"]["cell_module"] == "PAD_GPIO_V"

    # Also ensure chip.io and icc2_io_place.tcl were generated cleanly
    assert (out / "pnr" / "chip.io").is_file()
    assert (out / "pnr" / "icc2_io_place.tcl").is_file()


def test_ds_ports_and_vsel_controls(tmp_path: Path) -> None:
    """Validate ds_ports bit-split wiring, ds/ds_ports mutual exclusion, and VSEL connectivity."""
    # 1. Mutual exclusion: defining both ports.ds and ports.ds_ports triggers E_CELL_PORT
    tech_bad_ds = _load_asic_tech_dict()
    tech_bad_ds["io_cells"]["GPIO_1V8_BI"]["ports"]["ds_ports"] = ["DS1", "DS0"]
    tech_bad_ds_p = _write_tech(tmp_path, "tech_bad_ds.yaml", tech_bad_ds)
    spec = _make_demo_spec(tmp_path, "ds.xlsx")
    codes = {e.code for e in lint_ir(parse_spec(spec, tech_bad_ds_p)).errors}
    assert "E_CELL_PORT" in codes

    # 2. Valid ds_ports + ports.vsel
    tech_ok = _load_asic_tech_dict()
    gpio = tech_ok["io_cells"]["GPIO_1V8_BI"]
    gpio["ports"].pop("ds", None)
    gpio["ports"]["ds_ports"] = ["DS1", "DS0"]
    gpio["ports"]["vsel"] = {"name": "MS", "active": "high"}
    gpio["encode"]["ds"] = {"2mA": "2'b00", "4mA": "2'b01", "8mA": "2'b10", "12mA": "2'b11"}
    tech_ok_p = _write_tech(tmp_path, "tech_ds_vsel.yaml", tech_ok)

    # Without Vsel_Ctrl -> E_VSEL_UNCONNECTED
    codes_unconn = {e.code for e in lint_ir(parse_spec(spec, tech_ok_p)).errors}
    assert "E_VSEL_UNCONNECTED" in codes_unconn

    # Add Vsel_Ctrl in 05_IoBanks for BANK0_1V8
    wb = openpyxl.load_workbook(spec)
    ws_b = wb["05_IoBanks"]
    vsel_col = _add_col(ws_b, "Vsel_Ctrl")
    for r in range(2, ws_b.max_row + 1):
        if ws_b.cell(r, 1).value in ("BANK0_1V8", "BANK1_1V8"):
            ws_b.cell(r, vsel_col, "pmu_bank_vsel_1v8")
    wb.save(spec)
    wb.close()

    res_ok = lint_ir(parse_spec(spec, tech_ok_p))
    assert not [e for e in res_ok.errors if e.code in ("E_VSEL_UNCONNECTED", "E_CELL_PORT", "E_TECH_DS")]

    out = tmp_path / "out_ds_vsel"
    cr = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(tech_ok_p), "--out", str(out), "--targets", "rtl,verify"],
    )
    assert cr.exit_code == 0, cr.output
    padring = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    assert "input  logic       pmu_bank_vsel_1v8," in padring
    assert ".DS1(pad_uart0_tx_pad_ds[1])" in padring
    assert ".DS0(pad_uart0_tx_pad_ds[0])" in padring
    assert ".MS(pmu_bank_vsel_1v8)" in padring


def test_dual_pad_plvds_single_instance_and_lint(tmp_path: Path) -> None:
    """Dual-pad cell instantiates once with PADP/PADN on P pad; N pad has no redundant logic/PnR/UPF."""
    tech_data = _load_asic_tech_dict()
    tech_data["io_cells"]["LVDS_1V8"] = {
        "module": "PLVDS_1V8_CELL",
        "category": "digital_bi",
        "voltages": ["1.8V"],
        "dual_pad": True,
        "bank_net_sinks": {"POC": "poc_h"},
        "supply_pins": {"io_vdd": "VDDPST", "io_vss": "VSSPST", "core_vdd": "VDD", "core_vss": "VSS"},
        "ports": {
            "pad_p": {"name": "PADP"},
            "pad_n": {"name": "PADN"},
            "i": {"name": "I"},
            "c": {"name": "C"},
            "oe": {"name": "OEN", "active": "low"},
            "ie": {"name": "IE"},
        },
    }
    tech_path = _write_tech(tmp_path, "tech_lvds.yaml", tech_data)

    spec = _make_demo_spec(tmp_path, "lvds.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws_s = wb["02_SignalAttr"]
    ws_s.append(["LVDS0_TX", "lvds0", "O", 0, "high", "N", "N", "REG_SEL", "expand"])
    ws_p = wb["01_PinList"]
    role_col = _add_col(ws_p, "Pad_Role")
    hdrs = [str(c.value) for c in ws_p[1]]
    dp_col = hdrs.index("Diff_Pair") + 1

    _append_pin_row(
        wb,
        {
            "Ring_Order": 90,
            "Pad_Name": "PAD_LVDS0_P",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "L1",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0_1V8",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN_NS",
            "IO_Voltage": "1.8V",
            "Cell_Type": "LVDS_1V8",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Diff_Pair": "LVDS0",
            "Pad_Role": "P",
            "Signal_Class": "HighSpeed",
            "Func0": "LVDS0_TX",
        },
    )
    _append_pin_row(
        wb,
        {
            "Ring_Order": 91,
            "Pad_Name": "PAD_LVDS0_N",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "L2",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0_1V8",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN_NS",
            "IO_Voltage": "1.8V",
            "Cell_Type": "LVDS_1V8",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Diff_Pair": "LVDS0",
            "Pad_Role": "N",
            "Signal_Class": "HighSpeed",
        },
    )
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_lvds"
    res = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(tech_path), "--out", str(out), "--targets", "all"],
    )
    assert res.exit_code == 0, res.output

    padring = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    assert padring.count("PLVDS_1V8_CELL u_") == 1
    assert ".PADP(PAD_LVDS0_P)" in padring
    assert ".PADN(PAD_LVDS0_N)" in padring
    assert "inout  wire        PAD_LVDS0_P," in padring
    assert "inout  wire        PAD_LVDS0_N" in padring
    assert "pad_lvds0_n_pad_o" not in padring

    core = (out / "rtl" / "pinmux_core_main.sv").read_text(encoding="utf-8")
    assert "pad_lvds0_p_core_o" in core
    assert "pad_lvds0_n_core_o" not in core

    chip_io = (out / "pnr" / "chip.io").read_text(encoding="utf-8")
    assert "u_pad_lvds0_p" in chip_io
    assert "u_pad_lvds0_n" not in chip_io

    upf = (out / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "u_pad_lvds0_p/VDDPST" in upf
    assert "u_pad_lvds0_n/VDDPST" not in upf

    # BankPocNet.sink_count must count the dual_pad pair only once (not twice)
    ir_base = parse_spec(_make_demo_spec(tmp_path, "base_poc.xlsx"), ASIC_TECH)
    ir_lvds = parse_spec(spec, tech_path)
    assert ir_lvds.bank_poc_nets["BANK0_1V8"].sink_count == ir_base.bank_poc_nets["BANK0_1V8"].sink_count + 1

    # Negative 1: duplicate role P/P or missing Diff_Pair triggers E_DUAL_PAD_INVALID
    spec_bad = tmp_path / "lvds_bad.xlsx"
    shutil.copy2(spec, spec_bad)
    wb_b = openpyxl.load_workbook(spec_bad)
    ws_b = wb_b["01_PinList"]
    for r in range(2, ws_b.max_row + 1):
        if ws_b.cell(r, 2).value == "PAD_LVDS0_N":
            ws_b.cell(r, role_col, "P")
            ws_b.cell(r, dp_col, "")
    wb_b.save(spec_bad)
    wb_b.close()
    bad_codes = {e.code for e in lint_ir(parse_spec(spec_bad, tech_path)).errors}
    assert "E_DUAL_PAD_INVALID" in bad_codes

    # Negative 2: secondary pad (Pad_Role=N) with Hold_Ctrl triggers E_DUAL_PAD_INVALID
    spec_bad_hold = tmp_path / "lvds_bad_hold.xlsx"
    shutil.copy2(spec, spec_bad_hold)
    wb_bh = openpyxl.load_workbook(spec_bad_hold)
    ws_bh = wb_bh["01_PinList"]
    hold_col = hdrs.index("Hold_Ctrl") + 1
    for r in range(2, ws_bh.max_row + 1):
        if ws_bh.cell(r, 2).value == "PAD_LVDS0_N":
            ws_bh.cell(r, hold_col, "main_pad_hold")
    wb_bh.save(spec_bad_hold)
    wb_bh.close()
    bad_hold_codes = {e.code for e in lint_ir(parse_spec(spec_bad_hold, tech_path)).errors}
    assert "E_DUAL_PAD_INVALID" in bad_hold_codes


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_foundry_features_verilator_strict_lint(tmp_path: Path) -> None:
    """Real Verilator --lint-only -Wall across _H/_V, ds_ports, VSEL, and dual_pad PLVDS."""
    from pinmux_gen.template_gen import IO_BANKS_COLS, PINLIST_COLS, SIGNAL_ATTR_COLS

    tech_data = {
        "meta": {"target": "asic", "foundry": "mock", "process": "28nm", "version": "1.4"},
        "side_orient": {"N": "R180", "S": "R0", "E": "R90", "W": "R270"},
        "phys_cells": {
            "VDDIO": {
                "module": "PVDD_CELL",
                "kind": "PG",
                "supply_pins": ["VDDIO"],
                "supply_roles": {"VDDIO": "io_vdd"},
            },
            "VSSIO": {
                "module": "PVSS_CELL",
                "kind": "PG",
                "supply_pins": ["VSSIO"],
                "supply_roles": {"VSSIO": "io_vss"},
            },
        },
        "io_cells": {
            "GPIO_HV": {
                "module": "GPIO_H",
                "module_ns": "GPIO_H",
                "module_ew": "GPIO_V",
                "category": "digital_bi",
                "voltages": ["1.8V"],
                "supply_pins": {"io_vdd": "VDDIO", "io_vss": "VSSIO", "core_vdd": "VDD", "core_vss": "VSS"},
                "ports": {
                    "pad": {"name": "PAD"},
                    "i": {"name": "I"},
                    "c": {"name": "C"},
                    "oe": {"name": "OEN", "active": "low"},
                    "ie": {"name": "IE"},
                    "ds_ports": ["DS1", "DS0"],
                    "vsel": {"name": "MS", "active": "high"},
                },
                "encode": {"ds": {"4mA": "2'b00", "8mA": "2'b01"}},
            },
            "PLVDS": {
                "module": "PLVDS_CELL",
                "category": "digital_bi",
                "voltages": ["1.8V"],
                "dual_pad": True,
                "supply_pins": {"io_vdd": "VDDIO", "io_vss": "VSSIO", "core_vdd": "VDD", "core_vss": "VSS"},
                "ports": {
                    "pad_p": {"name": "PADP"},
                    "pad_n": {"name": "PADN"},
                    "i": {"name": "I"},
                    "c": {"name": "C"},
                    "oe": {"name": "OEN", "active": "low"},
                    "ie": {"name": "IE"},
                },
            },
        },
    }
    tech_path = _write_tech(tmp_path, "tech_min.yaml", tech_data)

    wb = openpyxl.Workbook()
    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    for k, v in [
        ("chip_name", "mini_foundry"),
        ("max_func_num", 8),
        ("split_by_domain", "true"),
        ("split_by_side", "false"),
        ("pkg_style", "wire_bond_single"),
        ("pg_in_rtl", "false"),
        ("dft_bypass_gen", "rtl_mux"),
        ("default_oe_pol", "high"),
        ("reg_addr_step", "0x4"),
    ]:
        ws_g.append([k, v, ""])

    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append([*IO_BANKS_COLS, "Vsel_Ctrl"])
    ws_b.append(["BANK0", "VDDIO", "VSSIO", "VDD", "VSS", "1.8V", 16, "pmu_vsel_1v8"])

    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    ws_s.append(["SIG_N", "ip0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"])
    ws_s.append(["SIG_E", "ip0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"])
    ws_s.append(["SIG_LVDS", "ip0", "O", 0, "high", "N", "N", "REG_SEL", "expand"])

    wb.create_sheet("03_DftModes")
    wb.create_sheet("04_DftPinMap")
    wb.create_sheet("06_TimingModes")

    ws_p = wb.create_sheet("01_PinList")
    ws_p.append([*PINLIST_COLS, "Pad_Role"])
    for row_d in [
        {
            "Ring_Order": 1,
            "Pad_Name": "PAD_VDD",
            "Pad_Kind": "PG",
            "Ball_No": "P1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "IO_Voltage": "1.8V",
            "Cell_Type": "VDDIO",
            "Sleep_Mode": "NONE",
            "Signal_Class": "PG",
        },
        {
            "Ring_Order": 2,
            "Pad_Name": "PAD_VSS",
            "Pad_Kind": "PG",
            "Ball_No": "P2",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "IO_Voltage": "1.8V",
            "Cell_Type": "VSSIO",
            "Sleep_Mode": "NONE",
            "Signal_Class": "PG",
        },
        {
            "Ring_Order": 3,
            "Pad_Name": "PAD_N0",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "A1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "GPIO_HV",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_DS": "4mA",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Func0": "SIG_N",
        },
        {
            "Ring_Order": 4,
            "Pad_Name": "PAD_E0",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "A2",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "GPIO_HV",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_DS": "8mA",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Func0": "SIG_E",
        },
        {
            "Ring_Order": 5,
            "Pad_Name": "PAD_LP",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "B1",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "PLVDS",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Diff_Pair": "LP0",
            "Pad_Role": "P",
            "Func0": "SIG_LVDS",
        },
        {
            "Ring_Order": 6,
            "Pad_Name": "PAD_LN",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "B2",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "PLVDS",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Diff_Pair": "LP0",
            "Pad_Role": "N",
        },
    ]:
        _append_pin_row(wb, row_d)

    spec = tmp_path / "mini_foundry.xlsx"
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_vl"
    res = CliRunner().invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(tech_path), "--out", str(out), "--targets", "rtl", "--strict"]
    )
    assert res.exit_code == 0, res.output

    stub = tmp_path / "stubs.sv"
    stub.write_text(
        """/* verilator lint_off DECLFILENAME */
/* verilator lint_off UNUSEDSIGNAL */
module GPIO_H (
  inout wire PAD, input logic I, output logic C, input logic OEN, input logic IE,
  input logic DS1, input logic DS0, input logic MS
);
  assign C = PAD;
  logic _unused_ok; assign _unused_ok = &{1'b0, I, OEN, IE, DS1, DS0, MS};
endmodule
module GPIO_V (
  inout wire PAD, input logic I, output logic C, input logic OEN, input logic IE,
  input logic DS1, input logic DS0, input logic MS
);
  assign C = PAD;
  logic _unused_ok; assign _unused_ok = &{1'b0, I, OEN, IE, DS1, DS0, MS};
endmodule
module PLVDS_CELL (
  inout wire PADP, inout wire PADN, input logic I, output logic C, input logic OEN, input logic IE
);
  assign C = PADP ^ PADN;
  logic _unused_ok; assign _unused_ok = &{1'b0, I, OEN, IE};
endmodule
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on DECLFILENAME */
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            "verilator",
            "--lint-only",
            "-Wall",
            "-Wno-TIMESCALEMOD",
            "--top-module",
            "padring_asic",
            str(stub),
            str(out / "rtl" / "padring_asic.sv"),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Verilator lint failed:\n{proc.stdout}\n{proc.stderr}"


def test_multi_package_bondout_variants(tmp_path: Path) -> None:
    """--pkg switches Ball_No_<pkg>, keeps RTL/CSR byte-identical, and flags missing columns."""
    spec = _make_demo_spec(tmp_path, "multipkg.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws = wb["01_PinList"]
    c_qfn = _add_col(ws, "Ball_No_QFN64")
    c_bga = _add_col(ws, "Ball_No_BGA144")
    for r in range(2, ws.max_row + 1):
        base_ball = str(ws.cell(r, 4).value or "")
        if not base_ball:
            continue
        if ws.cell(r, 2).value == "PAD_UART0_TX":
            ws.cell(r, c_qfn, "Q10")
            ws.cell(r, c_bga, "B10")
        else:
            ws.cell(r, c_qfn, f"Q{r + 100}" if base_ball.upper() != "NC" else "NC")
            ws.cell(r, c_bga, f"B{r + 100}" if base_ball.upper() != "NC" else "NC")
    wb.save(spec)
    wb.close()

    runner = CliRunner()
    out_qfn = tmp_path / "out_qfn64"
    out_bga = tmp_path / "out_bga144"
    r1 = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_qfn),
            "--pkg",
            "QFN64",
            "--targets",
            "all",
        ],
    )
    r2 = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_bga),
            "--pkg",
            "BGA144",
            "--targets",
            "all",
        ],
    )
    assert r1.exit_code == 0, r1.output
    assert r2.exit_code == 0, r2.output

    # RTL & CSR must be byte-identical across package bond-outs
    for sub in ("rtl", "csr"):
        f1 = sorted((out_qfn / sub).glob("*"))
        f2 = sorted((out_bga / sub).glob("*"))
        assert [f.name for f in f1] == [f.name for f in f2]
        for a, b in zip(f1, f2, strict=True):
            assert sha256_file(a) == sha256_file(b), f"{sub}/{a.name} differed across packages"

    # pkg_pinmap.csv reflects selected variant
    with (out_qfn / "pkg_pcb" / "pkg_pinmap.csv").open("r", encoding="utf-8", newline="") as fh:
        qfn_map = {r["Pad_Name"]: r["Ball_No"] for r in csv.DictReader(fh)}
    with (out_bga / "pkg_pcb" / "pkg_pinmap.csv").open("r", encoding="utf-8", newline="") as fh:
        bga_map = {r["Pad_Name"]: r["Ball_No"] for r in csv.DictReader(fh)}
    assert qfn_map["PAD_UART0_TX"] == "Q10"
    assert bga_map["PAD_UART0_TX"] == "B10"

    # Manifest & HTML carry pkg_variant
    mf_qfn = yaml.safe_load((out_qfn / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert mf_qfn["meta"]["pkg_variant"] == "QFN64"
    html_txt = (out_qfn / "html" / "pinmux_viewer.html").read_text(encoding="utf-8")
    m = re.search(r'<script\s+id="pinmux-data"\s+type="application/json">(.*?)</script>', html_txt, re.S)
    assert m is not None
    assert json.loads(m.group(1))["meta"]["pkg_variant"] == "QFN64"

    # Missing package column triggers E_PKG_COL_MISSING
    bad_codes = {e.code for e in lint_ir(parse_spec(spec, ASIC_TECH, pkg_variant="NO_SUCH_PKG")).errors}
    assert "E_PKG_COL_MISSING" in bad_codes


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_jaspergold_suite_and_tclsh_dry_run(tmp_path: Path) -> None:
    """Verify jg_conn.tcl, jg_fpv.tcl, jg_superlint.tcl domain prefixes, SCAN_BI split, and tclsh dry-run."""
    spec = _make_demo_spec(tmp_path, "jg.xlsx")
    # Add a SCAN_BI mapping on PAD_I2C0_SDA in SCAN mode to test bidirectional split
    wb = openpyxl.load_workbook(spec)
    ws_dm = wb["04_DftPinMap"]
    ws_dm.append(["SCAN", "PAD_I2C0_SDA", "SCAN_BI", "scan_bi0", ""])
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_jg"
    res = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl,verify,manifest"],
    )
    assert res.exit_code == 0, res.output

    mf = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    v_art = mf["artifacts"]["verify"]
    for key, rel in (
        ("jg_conn", "verify/jg_conn.tcl"),
        ("jg_conn_map", "verify/jg_conn_map.csv"),
        ("jg_fpv", "verify/jg_fpv.tcl"),
        ("jg_superlint", "verify/jg_superlint.tcl"),
    ):
        assert v_art[key] == rel
        assert (out / rel).is_file()
        assert mf["provenance"]["artifacts"][rel] == sha256_file(out / rel)

    jg_conn_txt = (out / "verify" / "jg_conn.tcl").read_text(encoding="utf-8")
    assert "check_conn -init" in jg_conn_txt
    assert 'check_conn -load "${_pmx_verify_dir}/jg_conn_map.csv"' in jg_conn_txt
    assert "check_conn -prove" in jg_conn_txt
    assert "check_conn -add" not in jg_conn_txt

    jg_map_txt = (out / "verify" / "jg_conn_map.csv").read_text(encoding="utf-8")
    # Per-domain dft_pad_bypass instances with dot hierarchy (never bare u_dft_pad_bypass.)
    assert "u_dft_pad_bypass_main." in jg_map_txt
    assert "u_dft_pad_bypass_aon." in jg_map_txt
    assert "u_dft_pad_bypass." not in jg_map_txt
    # Functional path includes AON pass-through, ana_en == 0 (ANA_MIXED), and hold_ctrl == 0
    assert "u_pinmux_ret_aon.rst_n == 1" in jg_map_txt
    assert "u_pinmux_ret_aon.pmu_save_main == 0" in jg_map_txt
    assert "cfg_pad_adc_in0_ana_en == 0" in jg_map_txt
    assert "main_pad_hold == 0" in jg_map_txt
    # DFT rules include higher-priority mode suppression (SCAN suppresses IDDQ)
    assert "u_dft_pad_bypass_main.dft_iddq_mode == 0" in jg_map_txt
    # SCAN_BI split into _i and _o (gated by _oe == 1)
    assert "dft_scan_pad_i2c0_sda_scan_bi_in" in jg_map_txt
    assert "scan_bi0_i" in jg_map_txt
    assert "dft_scan_pad_i2c0_sda_scan_bi_out" in jg_map_txt
    assert "scan_bi0_o" in jg_map_txt
    assert "scan_bi0_oe == 1" in jg_map_txt

    jg_sl_txt = (out / "verify" / "jg_superlint.tcl").read_text(encoding="utf-8")
    assert "check_superlint -init" in jg_sl_txt
    assert "check_superlint -extract" in jg_sl_txt
    assert "check_superlint -report -summary" in jg_sl_txt
    assert "-add -name" not in jg_sl_txt
    assert "padring_asic.sv" in jg_sl_txt
    assert "PINMUX_SUPERLINT_TOP" in jg_sl_txt

    jg_fpv_txt = (out / "verify" / "jg_fpv.tcl").read_text(encoding="utf-8")
    assert "PINMUX_FPV_TOP" in jg_fpv_txt

    driver = tmp_path / "jg_dry_run.tcl"
    driver.write_text(
        f"""
proc _check_no_dollar {{cmd args}} {{
  foreach a $args {{
    if {{[string first "$" $a] >= 0}} {{
      puts "UNEXPANDED_VAR in $cmd: $a"
      exit 1
    }}
  }}
}}
set conn_cnt 0
proc check_conn {{args}} {{
  global conn_cnt
  _check_no_dollar check_conn {{*}}$args
  incr conn_cnt
}}
proc analyze {{args}} {{ _check_no_dollar analyze {{*}}$args }}
proc elaborate {{args}} {{ _check_no_dollar elaborate {{*}}$args }}
proc clock {{args}} {{ _check_no_dollar clock {{*}}$args }}
proc reset {{args}} {{ _check_no_dollar reset {{*}}$args }}
proc prove {{args}} {{ _check_no_dollar prove {{*}}$args }}
proc report {{args}} {{ _check_no_dollar report {{*}}$args }}
proc config_rtlds {{args}} {{ _check_no_dollar config_rtlds {{*}}$args }}
proc check_superlint {{args}} {{ _check_no_dollar check_superlint {{*}}$args }}

set PINMUX_HIER_PREFIX "u_pinmux_top"
set PINMUX_PADRING_INST "u_padring"
set PINMUX_RTL_DIR "{out / "rtl"}"
set PINMUX_VERIFY_DIR "{out / "verify"}"
set PINMUX_FPV_TOP "soc_pinmux_top"
set PINMUX_SUPERLINT_TOP "soc_pinmux_top"

source "{out / "verify" / "jg_conn.tcl"}"
if {{$PINMUX_HIER_PREFIX ne "u_pinmux_top"}} {{
  puts "PREFIX_MUTATED: $PINMUX_HIER_PREFIX"
  exit 1
}}
if {{$conn_cnt == 0}} {{
  puts "NO_CONN_RULES"
  exit 1
}}
if {{[info exists _pmx_hp] || [info exists _pmx_padring]}} {{
  puts "LEAKED_JG_CONN_VARS"
  exit 1
}}

source "{out / "verify" / "jg_fpv.tcl"}"
if {{[info exists _pmx_fpv_top]}} {{
  puts "LEAKED_FPV_VARS"
  exit 1
}}
source "{out / "verify" / "jg_superlint.tcl"}"
if {{[info exists _pmx_sl_top]}} {{
  puts "LEAKED_SL_VARS"
  exit 1
}}
puts "JG_OK $conn_cnt"
""",
        encoding="utf-8",
    )
    proc = subprocess.run(["tclsh", str(driver)], capture_output=True, text=True)
    assert proc.returncode == 0, f"JasperGold tclsh dry-run failed:\n{proc.stdout}\n{proc.stderr}"
    assert "JG_OK" in proc.stdout
