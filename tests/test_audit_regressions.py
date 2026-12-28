"""Regression tests covering full-codebase audit findings."""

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
from pinmux_gen.pkg_diff import diff_package
from pinmux_gen.template_gen import generate_excel_template

REPO_ROOT = Path(__file__).resolve().parent.parent
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"


def _add_col(ws, header: str) -> int:
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    if header in headers:
        return headers.index(header) + 1
    col = ws.max_column + 1
    ws.cell(1, col, header)
    return col


def _set_pin_field(ws, pad_name: str, header: str, value) -> None:
    col = _add_col(ws, header)
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 2).value == pad_name:
            ws.cell(r, col, value)
            return
    raise AssertionError(f"Pad {pad_name} not found")


def _append_pin_row(wb, data: dict) -> None:
    ws = wb["01_PinList"]
    hdrs = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    for k in data:
        if k not in hdrs:
            ws.cell(1, len(hdrs) + 1, k)
            hdrs.append(k)
    ws.append([data.get(h, "") for h in hdrs])


def _make_minimal_wb() -> openpyxl.Workbook:
    wb = openpyxl.Workbook()
    ws0 = wb.active
    ws0.title = "00_Global"
    ws0.append(["Key", "Value", "Description"])
    for k, v in [
        ("chip_name", "audit_soc"),
        ("reg_width", 32),
        ("reg_addr_step", 4),
        ("max_func_num", 4),
        ("split_by_domain", "true"),
        ("split_by_side", "false"),
        ("pkg_style", "wire_bond_single"),
        ("pg_in_rtl", "false"),
        ("dft_bypass_gen", "rtl_mux"),
        ("default_oe_pol", "high"),
        ("upf_version", "2.1"),
        ("padring_inst", "u_padring"),
    ]:
        ws0.append([k, v, ""])

    ws1 = wb.create_sheet("01_PinList")
    ws1.append(
        [
            "Ring_Order",
            "Pad_Name",
            "Pad_Kind",
            "Ball_No",
            "Side",
            "Ring_Row",
            "IO_Bank",
            "Power_Domain",
            "CSR_Group",
            "IO_Voltage",
            "Cell_Type",
            "Rst_Func",
            "Rst_Pull",
            "Rst_DS",
            "Rst_SMT",
            "Rst_SR",
            "Rst_IE",
            "Rst_OE",
            "Sleep_Mode",
            "Hold_Ctrl",
            "Strap_Sig",
            "Analog_Sig",
            "Rst_Ana_En",
            "Diff_Pair",
            "Pad_Role",
            "Signal_Class",
            "Func0",
            "Func1",
            "Func2",
            "Func3",
        ]
    )

    ws2 = wb.create_sheet("02_SignalAttr")
    ws2.append(["Signal_Name", "Dir", "Is_Clock", "Is_OD", "Idle_Val", "Multi_Src_Mode", "Owner_IP", "Port_Style"])

    ws3 = wb.create_sheet("03_DftModes")
    ws3.append(["Mode_Name", "Priority", "Enable_Expr", "Force_Ana_Off", "Default_Unused_Policy"])

    ws4 = wb.create_sheet("04_DftPinMap")
    ws4.append(["Mode_Name", "Pad_Name", "Dft_Role", "Dft_Sig", "Attr_Override"])

    ws5 = wb.create_sheet("05_IoBanks")
    ws5.append(
        [
            "IO_Bank",
            "Nominal_Voltage",
            "IO_Supply_Net",
            "IO_Ground_Net",
            "Core_Supply_Net",
            "Core_Ground_Net",
            "Max_SSO_Ratio",
            "Vsel_Ctrl",
        ]
    )

    ws6 = wb.create_sheet("06_TimingScenarios")
    ws6.append(["Scenario_Name", "Pad_Name", "Force_Func", "Comment"])
    return wb


def _write_custom_tech(tmp_path: Path, name: str = "audit_tech.yaml", overrides: dict | None = None) -> Path:
    data: dict = {
        "meta": {"target": "asic"},
        "bump_cell": "BUMP",
        "side_orient": {
            "N": "R180",
            "S": "R0",
            "E": "R90",
            "W": "R270",
            "NW": "R180",
            "NE": "R90",
            "SE": "R0",
            "SW": "R270",
        },
        "io_cells": {
            "GPIO_HV_ONLY": {
                "module": None,
                "module_ns": "PAD_IO_H",
                "module_ew": "PAD_IO_V",
                "voltages": ["1.8V"],
                "category": "digital_bi",
                "native_od": False,
                "ports": {
                    "pad": {"name": "PAD"},
                    "i": {"name": "I"},
                    "c": {"name": "C"},
                    "oe": {"name": "OEN", "active": "low"},
                    "ie": {"name": "IE", "active": "high"},
                    "pull_ports": ["PU", "PD"],
                    "ds": {"name": "DS", "width": 2},
                },
                "encode": {"ds": {"2mA": "2'b00", "4mA": "2'b01", "8mA": "2'b10", "12mA": "2'b11"}},
            },
            "GPIO_VSEL": {
                "module": "PAD_VSEL",
                "voltages": ["1.8V"],
                "category": "digital_bi",
                "native_od": False,
                "bank_net_sinks": {"VDET": "vdet"},
                "ports": {
                    "pad": {"name": "PAD"},
                    "i": {"name": "I"},
                    "c": {"name": "C"},
                    "oe": {"name": "OEN", "active": "low"},
                    "ie": {"name": "IE", "active": "high"},
                    "vsel": {"name": "MS", "active": "high"},
                },
            },
            "PLVDS": {
                "module": "PLVDS_MACRO",
                "voltages": ["1.8V"],
                "category": "digital_bi",
                "native_od": False,
                "dual_pad": True,
                "ports": {
                    "pad_p": {"name": "PADP"},
                    "pad_n": {"name": "PADN"},
                    "i": {"name": "I"},
                    "c": {"name": "C"},
                    "oe": {"name": "OEN", "active": "low"},
                    "ie": {"name": "IE", "active": "high"},
                },
            },
            "PXO_ANA": {
                "module": "PXO_MACRO",
                "voltages": ["1.8V"],
                "category": "ana_cell",
                "native_od": False,
                "dual_pad": True,
                "analog": {"aio_port": "XOUT"},
                "ports": {
                    "pad_p": {"name": "XI"},
                    "pad_n": {"name": "XO"},
                },
            },
            "DIN_NOPULL": {
                "module": "DIN_CELL",
                "voltages": ["1.8V"],
                "category": "digital_in",
                "native_od": False,
                "ports": {
                    "pad": {"name": "PAD"},
                    "c": {"name": "C"},
                    "ie": {"name": "IE", "active": "high"},
                },
            },
        },
        "phys_cells": {
            "VDDIO": {
                "module": "PVDDIO",
                "kind": "PG",
                "supply_roles": {"VDDIO": "io_vdd"},
                "supply_pins": ["VDDIO"],
            },
            "VSSIO": {
                "module": "PVSSIO",
                "kind": "PG",
                "supply_roles": {"VSSIO": "io_vss"},
                "supply_pins": ["VSSIO"],
            },
            "POC_VDET": {
                "module": "PVDET",
                "kind": "POC",
                "bank_net_drivers": {"VDET_OUT": "vdet"},
            },
        },
    }
    if overrides:
        data.update(overrides)
    p = tmp_path / name
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return p


def test_orientation_only_foundry_cell_and_side_resolution(tmp_path: Path) -> None:
    """Cells with module: null + module_ns/module_ew pass lint; missing side module fails E_CELL_MODULE."""
    tech_path = _write_custom_tech(tmp_path)
    wb = _make_minimal_wb()
    wb["05_IoBanks"].append(["BANK0", "1.8V", "VDDIO", "VSSIO", "VDD", "VSS", 8, ""])
    wb["02_SignalAttr"].append(["SIG_N", "O", "N", "N", 0, "", "ip0", "expand"])
    wb["02_SignalAttr"].append(["SIG_E", "O", "N", "N", 0, "", "ip0", "expand"])
    for r in [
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
            "Pad_Name": "PAD_N",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "A1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "GPIO_HV_ONLY",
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
            "Pad_Name": "PAD_E",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "A2",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "GPIO_HV_ONLY",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_DS": "4mA",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Func0": "SIG_E",
        },
    ]:
        _append_pin_row(wb, r)

    spec_ok = tmp_path / "orient_ok.xlsx"
    wb.save(spec_ok)
    out = tmp_path / "out_orient"
    res = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec_ok), "--tech", str(tech_path), "--out", str(out), "--targets", "rtl", "--strict"],
    )
    assert res.exit_code == 0, res.output
    pr_txt = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    assert "PAD_IO_H u_pad_n" in pr_txt
    assert "PAD_IO_V u_pad_e" in pr_txt

    # Placing GPIO_H_ONLY (no module_ew) on Side=E must fail E_CELL_MODULE
    tech_data = yaml.safe_load(tech_path.read_text(encoding="utf-8"))
    tech_data["io_cells"]["GPIO_H_ONLY"] = {
        "module": None,
        "module_ns": "PAD_IO_H",
        "voltages": ["1.8V"],
        "category": "digital_bi",
        "native_od": False,
        "ports": {
            "pad": {"name": "PAD"},
            "i": {"name": "I"},
            "c": {"name": "C"},
            "oe": {"name": "OEN", "active": "low"},
            "ie": {"name": "IE", "active": "high"},
        },
    }
    bad_tech_path = tmp_path / "audit_tech_bad.yaml"
    bad_tech_path.write_text(yaml.safe_dump(tech_data, sort_keys=False), encoding="utf-8")
    _set_pin_field(wb["01_PinList"], "PAD_E", "Cell_Type", "GPIO_H_ONLY")
    spec_bad = tmp_path / "orient_bad.xlsx"
    wb.save(spec_bad)
    wb.close()
    codes = {e.code for e in lint_ir(parse_spec(spec_bad, bad_tech_path)).errors}
    assert "E_CELL_MODULE" in codes


def test_vsel_requires_explicit_vsel_ctrl_and_manifest_exports_vsel_signals(tmp_path: Path) -> None:
    """ports.vsel requires explicit Vsel_Ctrl even with bank_net_sinks vdet, and manifest exports vsel_signals."""
    tech_path = _write_custom_tech(tmp_path)
    wb = _make_minimal_wb()
    wb["05_IoBanks"].append(["BANK0", "1.8V", "VDDIO", "VSSIO", "VDD", "VSS", 8, ""])
    wb["02_SignalAttr"].append(["SIG_V", "O", "N", "N", 0, "", "ip0", "expand"])
    for r in [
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
            "Pad_Name": "PAD_VDET",
            "Pad_Kind": "POC",
            "Ball_No": "",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "IO_Voltage": "1.8V",
            "Cell_Type": "POC_VDET",
            "Sleep_Mode": "NONE",
            "Signal_Class": "PG",
        },
        {
            "Ring_Order": 4,
            "Pad_Name": "PAD_V",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "A1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "GPIO_VSEL",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Func0": "SIG_V",
        },
    ]:
        _append_pin_row(wb, r)

    spec_missing = tmp_path / "vsel_missing.xlsx"
    wb.save(spec_missing)
    codes = {e.code for e in lint_ir(parse_spec(spec_missing, tech_path)).errors}
    assert "E_VSEL_UNCONNECTED" in codes

    # Setting Vsel_Ctrl resolves the error and exports vsel_signals in manifest
    wb["05_IoBanks"].cell(2, 8, "pmu_b0_vsel")
    spec_ok = tmp_path / "vsel_ok.xlsx"
    wb.save(spec_ok)
    wb.close()
    out = tmp_path / "out_vsel"
    res = CliRunner().invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec_ok),
            "--tech",
            str(tech_path),
            "--out",
            str(out),
            "--targets",
            "rtl,manifest",
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output
    mf = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert mf["padring"]["vsel_signals"] == ["pmu_b0_vsel"]


def test_dual_pad_closure_across_strict_lint_outputs_diff_pkg_and_csr_tech(tmp_path: Path) -> None:
    """Verify dual_pad secondary closure across --strict, PCB/HTML/SDC/manifest, ANA_CELL, NC, diff-pkg, --csr-tech."""
    tech_path = _write_custom_tech(tmp_path)
    wb = _make_minimal_wb()
    wb["05_IoBanks"].append(["BANK0", "1.8V", "VDDIO", "VSSIO", "VDD", "VSS", 8, ""])
    wb["02_SignalAttr"].append(["LVDS_TX", "O", "N", "N", 0, "", "lvds0", "expand"])
    for r in [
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
            "Sleep_Mode": "HIGHZ",
            "Hold_Ctrl": "main_hold",
            "Diff_Pair": "LVDS0",
            "Pad_Role": "P",
            "Func0": "LVDS_TX",
        },
        {
            "Ring_Order": 4,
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
            "Diff_Pair": "LVDS0",
            "Pad_Role": "N",
        },
        {
            "Ring_Order": 5,
            "Pad_Name": "PAD_XP",
            "Pad_Kind": "ANA_CELL",
            "Ball_No": "C1",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "PXO_ANA",
            "Sleep_Mode": "NONE",
            "Analog_Sig": "xo_clk",
            "Diff_Pair": "XO0",
            "Pad_Role": "P",
        },
        {
            "Ring_Order": 6,
            "Pad_Name": "PAD_XN",
            "Pad_Kind": "ANA_CELL",
            "Ball_No": "C2",
            "Side": "E",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "PXO_ANA",
            "Sleep_Mode": "NONE",
            "Diff_Pair": "XO0",
            "Pad_Role": "N",
        },
    ]:
        _append_pin_row(wb, r)

    spec = tmp_path / "dual_ok.xlsx"
    wb.save(spec)

    out = tmp_path / "out_dual"
    res = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(tech_path), "--out", str(out), "--targets", "all", "--strict"],
    )
    assert res.exit_code == 0, res.output

    # PCB symbol & HW guide give N the shared macro's real direction and annotation
    with (out / "pkg_pcb" / "pcb_symbol_pins.csv").open("r", encoding="utf-8", newline="") as fh:
        pcb_rows = {r["Pin_Name"]: r for r in csv.DictReader(fh)}
    assert pcb_rows["PAD_LP"]["Pin_Type"] == "Output"
    assert pcb_rows["PAD_LN"]["Pin_Type"] == "Output"

    wb_guide = openpyxl.load_workbook(out / "pkg_pcb" / "hw_pinout_guide.xlsx")
    ws_ov = wb_guide["Pinout_Overview"]
    ov_hdrs = [ws_ov.cell(1, c).value for c in range(1, ws_ov.max_column + 1)]
    pn_col = ov_hdrs.index("Pad_Name") + 1
    guide_rows = {
        ws_ov.cell(r, pn_col).value: {ov_hdrs[c - 1]: ws_ov.cell(r, c).value for c in range(1, len(ov_hdrs) + 1)}
        for r in range(2, ws_ov.max_row + 1)
    }
    wb_guide.close()
    assert "(via PAD_LP)" in str(guide_rows["PAD_LN"]["Funcs"])

    # Manifest excludes secondary from analog_connections and links partner on primary
    mf = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    ana_pads = {a["pad_name"]: a for a in mf["analog_connections"]}
    assert "PAD_XP" in ana_pads and "PAD_XN" not in ana_pads
    assert ana_pads["PAD_XP"]["dual_pad_partner"] == "PAD_XN"

    # SDC exceptions does not mention nonexistent u_pad_ln
    exc_txt = (out / "sdc" / "pinmux_exceptions.sdc").read_text(encoding="utf-8")
    assert "u_pad_ln" not in exc_txt

    # HTML viewer JSON mirrors primary state on N and does not double-count N in domain pad_count
    html_txt = (out / "html" / "pinmux_viewer.html").read_text(encoding="utf-8")
    m = re.search(r'<script\s+id="pinmux-data"\s+type="application/json">(.*?)</script>', html_txt, re.S)
    assert m is not None
    payload = json.loads(m.group(1))
    dom_main = next(d for d in payload["domains"] if d["name"] == "MAIN")
    assert dom_main["pad_count"] == 1  # only primary PAD_LP
    pad_ln = next(p for p in payload["pads"] if p["pad_name"] == "PAD_LN")
    assert pad_ln["states"]["func"]["oe"] == 1
    assert "(via PAD_LP)" in pad_ln["states"]["func"]["note"]

    # diff-pkg rejects half-unbonded dual_pad (PAD_LP bonded, PAD_LN -> NC)
    pkg_csv = out / "pkg_pcb" / "pkg_pinmap.csv"
    half_nc_csv = tmp_path / "half_nc.csv"
    with pkg_csv.open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
        fieldnames = list(rows[0].keys())
    for row in rows:
        if row["Pad_Name"] == "PAD_LN":
            row["Ball_No"] = "NC"
    with half_nc_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    diff_res = diff_package(spec, half_nc_csv, tech_path)
    assert any("half-unbonded" in iss.message for iss in diff_res.errors), diff_res.errors

    # Linter rejects Analog_Sig on secondary N
    wb_bad_ana = openpyxl.load_workbook(spec)
    _set_pin_field(wb_bad_ana["01_PinList"], "PAD_XN", "Analog_Sig", "bad_extra")
    spec_bad_ana = tmp_path / "dual_bad_ana.xlsx"
    wb_bad_ana.save(spec_bad_ana)
    wb_bad_ana.close()
    assert "E_DUAL_PAD_INVALID" in {e.code for e in lint_ir(parse_spec(spec_bad_ana, tech_path)).errors}

    # Linter rejects half-unbonded dual_pad (P bonded, N=NC)
    wb_half = openpyxl.load_workbook(spec)
    _set_pin_field(wb_half["01_PinList"], "PAD_LN", "Ball_No", "NC")
    spec_half = tmp_path / "dual_half_nc.xlsx"
    wb_half.save(spec_half)
    wb_half.close()
    assert "E_DUAL_PAD_INVALID" in {e.code for e in lint_ir(parse_spec(spec_half, tech_path)).errors}

    # Fully unbonded dual_pad (P=NC, N=NC with P.Rst_IE=0) passes both linter and diff-pkg
    wb_both_nc = openpyxl.load_workbook(spec)
    _set_pin_field(wb_both_nc["01_PinList"], "PAD_LP", "Ball_No", "NC")
    _set_pin_field(wb_both_nc["01_PinList"], "PAD_LP", "Rst_IE", "0")
    _set_pin_field(wb_both_nc["01_PinList"], "PAD_LN", "Ball_No", "NC")
    spec_both_nc = tmp_path / "dual_both_nc.xlsx"
    wb_both_nc.save(spec_both_nc)
    wb_both_nc.close()
    both_lint = lint_ir(parse_spec(spec_both_nc, tech_path))
    assert not both_lint.errors, both_lint.errors
    both_nc_csv = tmp_path / "both_nc.csv"
    with pkg_csv.open("r", encoding="utf-8", newline="") as fh:
        rows_b = list(csv.DictReader(fh))
    for row in rows_b:
        if row["Pad_Name"] in ("PAD_LP", "PAD_LN"):
            row["Ball_No"] = "NC"
    with both_nc_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows_b)
    diff_both = diff_package(spec_both_nc, both_nc_csv, tech_path)
    assert not diff_both.errors, diff_both.errors

    # --csr-tech dual_pad mismatch rejected
    csr_mismatch_data = yaml.safe_load(tech_path.read_text(encoding="utf-8"))
    csr_mismatch_data["io_cells"]["PLVDS"]["dual_pad"] = False
    csr_mismatch_data["io_cells"]["PLVDS"]["ports"] = {
        "pad": {"name": "PAD"},
        "i": {"name": "I"},
        "c": {"name": "C"},
        "oe": {"name": "OEN", "active": "low"},
        "ie": {"name": "IE", "active": "high"},
    }
    csr_tech = tmp_path / "csr_mismatch.yaml"
    csr_tech.write_text(yaml.safe_dump(csr_mismatch_data, sort_keys=False), encoding="utf-8")
    assert "E_DUAL_PAD_INVALID" in {e.code for e in lint_ir(parse_spec(spec, tech_path, csr_tech_path=csr_tech)).errors}


def test_inmux_cross_domain_enum_pull_sr_and_nc_no_pull_cell(tmp_path: Path) -> None:
    """Catch IN_MUX CSR_Group crossing Power_Domains, invalid Rst_Pull/Rst_SR, and NC on pull-less cell."""
    tech_path = _write_custom_tech(tmp_path)
    wb = _make_minimal_wb()
    wb["05_IoBanks"].append(["BANK0", "1.8V", "VDDIO", "VSSIO", "VDD", "VSS", 8, ""])
    wb["02_SignalAttr"].append(["UART_RX", "I", "N", "N", 1, "REG_SEL", "uart0", "expand"])
    for r in [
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
        # Single-func pads in different Power_Domains sharing same REG_SEL IN_MUX -> CSR_Group spans domains
        {
            "Ring_Order": 3,
            "Pad_Name": "PAD_RX0",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "A1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "AON",
            "CSR_Group": "SHARED_GRP",
            "IO_Voltage": "1.8V",
            "Cell_Type": "DIN_NOPULL",
            "Rst_Func": "0",
            "Rst_Pull": "BADPULL",
            "Rst_SMT": 0,
            "Rst_SR": "TURBO",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Func0": "UART_RX",
        },
        {
            "Ring_Order": 4,
            "Pad_Name": "PAD_RX1",
            "Pad_Kind": "DIGITAL",
            "Ball_No": "NC",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN_GRP",
            "IO_Voltage": "1.8V",
            "Cell_Type": "DIN_NOPULL",
            "Rst_Func": "0",
            "Rst_Pull": "PD",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Func0": "UART_RX",
        },
    ]:
        _append_pin_row(wb, r)

    spec = tmp_path / "lint_edge.xlsx"
    wb.save(spec)
    wb.close()
    res = lint_ir(parse_spec(spec, tech_path))
    codes = {e.code for e in res.errors}
    assert "E_CSR_CROSS_DOMAIN" in codes
    assert "E_ENUM_INVALID" in codes
    assert "E_NC_FLOATING" in codes


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_jg_conn_packed_bus_overrides_pri_order_and_analyze_args(tmp_path: Path) -> None:
    """Verify jg_conn packed-bus escaping, override/OE/PRI_ORDER gating, MODE_ENTRY skip, and analyze args."""
    spec = tmp_path / "jg_edge.xlsx"
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    wb = openpyxl.load_workbook(spec)
    ws_sa = wb["02_SignalAttr"]
    # Add a packed IO bus and a PRI_ORDER dual-source input
    # Columns: Signal_Name, Owner_IP, Dir, Idle_Val, OE_Pol, Is_Clock, Is_OD, Multi_Src_Mode, Port_Style
    ws_sa.append(["PK_GPIO[0]", "gpio_pk", "IO", 0, "high", "N", "N", "", "pack"])
    ws_sa.append(["PK_GPIO[1]", "gpio_pk", "IO", 0, "high", "N", "N", "", "pack"])
    ws_sa.append(["PRI_IRQ", "irq0", "I", 0, "", "N", "N", "PRI_ORDER", "expand"])
    # Attach PK_GPIO[0]/PK_GPIO[1] and PRI_IRQ onto existing MAIN pads
    ws_p = wb["01_PinList"]
    hdrs = [ws_p.cell(1, c).value for c in range(1, ws_p.max_column + 1)]
    f2_col = hdrs.index("Func2") + 1
    f3_col = hdrs.index("Func3") + 1
    for r in range(2, ws_p.max_row + 1):
        name = ws_p.cell(r, 2).value
        if name == "PAD_UART0_TX":
            ws_p.cell(r, f2_col, "PK_GPIO[0]")
            ws_p.cell(r, f3_col, "PRI_IRQ")
        elif name == "PAD_UART0_RX":
            ws_p.cell(r, f2_col, "PK_GPIO[1]")
            ws_p.cell(r, f3_col, "PRI_IRQ")
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_jg_edge"
    res = CliRunner().invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "rtl,verify"]
    )
    assert res.exit_code == 0, res.output

    jg_conn = (out / "verify" / "jg_conn.tcl").read_text(encoding="utf-8")
    assert "check_conn -init" in jg_conn
    assert "check_conn -load" in jg_conn
    assert "check_conn -prove" in jg_conn
    jg_map = (out / "verify" / "jg_conn_map.csv").read_text(encoding="utf-8")
    # Packed bus ports emitted cleanly in CSV
    assert ",pin_pk_gpio_o[0]," in jg_map
    assert ",pin_pk_gpio_i[0]\n" in jg_map
    assert "pin_pk_gpio_oe[0] == 1" in jg_map
    # IO override guards present on functional rules
    assert "cfg_pad_uart0_tx_oe_ovr_en == 0" in jg_map
    assert "cfg_pad_uart0_tx_ie_ovr_en == 0" in jg_map
    # PRI_ORDER non-first source suppresses higher-priority source
    assert "cfg_pad_uart0_tx_func_sel != 3" in jg_map
    # MODE_ENTRY pad (PAD_MODE_EN) must not emit functional _o -> PAD rule
    assert "conn_pad_mode_en_f0_pin_test_mode_in_o" not in jg_map

    # jg_fpv.tcl and jg_superlint.tcl must NOT wrap files in [list ...]
    jg_fpv = (out / "verify" / "jg_fpv.tcl").read_text(encoding="utf-8")
    jg_sl = (out / "verify" / "jg_superlint.tcl").read_text(encoding="utf-8")
    assert "[list " not in jg_fpv
    assert "[list " not in jg_sl
    assert "check_superlint -init" in jg_sl
    assert "check_superlint -report -summary" in jg_sl

    # Verify via tclsh that analyze receives >=3 separate args and check_conn succeeds on escaped brackets
    driver = tmp_path / "check_jg.tcl"
    driver.write_text(
        f"""
set analyze_arg_counts [list]
proc analyze {{args}} {{
  global analyze_arg_counts
  lappend analyze_arg_counts [llength $args]
}}
proc check_conn {{args}} {{}}
proc elaborate {{args}} {{}}
proc clock {{args}} {{}}
proc reset {{args}} {{}}
proc prove {{args}} {{}}
proc report {{args}} {{}}
proc config_rtlds {{args}} {{}}
proc check_superlint {{args}} {{}}

set PINMUX_HIER_PREFIX "u_top"
set PINMUX_PADRING_INST "u_padring"
set PINMUX_RTL_DIR "{out / "rtl"}"
set PINMUX_VERIFY_DIR "{out / "verify"}"
source "{out / "verify" / "jg_conn.tcl"}"
source "{out / "verify" / "jg_fpv.tcl"}"
source "{out / "verify" / "jg_superlint.tcl"}"
foreach cnt $analyze_arg_counts {{
  if {{$cnt < 3}} {{
    puts "BAD_ANALYZE_ARGC $cnt"
    exit 1
  }}
}}
puts "OK $analyze_arg_counts"
""",
        encoding="utf-8",
    )
    proc = subprocess.run(["tclsh", str(driver)], capture_output=True, text=True)
    assert proc.returncode == 0, f"tclsh failed:\n{proc.stdout}\n{proc.stderr}"
    assert "OK " in proc.stdout


def test_cli_unknown_target_with_all_and_html_mode_entry_por(tmp_path: Path) -> None:
    """--targets all,typo exits 2; HTML POR state forces ie=1/oe=0 on MODE_ENTRY without AON stage."""
    spec = tmp_path / "cli_html.xlsx"
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    runner = CliRunner()
    bad = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(tmp_path / "o1"), "--targets", "all,typo"],
    )
    assert bad.exit_code == 2
    assert "typo" in bad.output

    # Remove Hold_Ctrl from PAD_MODE_EN (still MODE_ENTRY, no AON stage) and verify HTML POR state
    wb = openpyxl.load_workbook(spec)
    _set_pin_field(wb["01_PinList"], "PAD_MODE_EN", "Hold_Ctrl", "")
    _set_pin_field(wb["01_PinList"], "PAD_MODE_EN", "Sleep_Mode", "NONE")
    spec2 = tmp_path / "mode_entry_no_aon.xlsx"
    wb.save(spec2)
    wb.close()

    out2 = tmp_path / "out_html_me"
    ok = runner.invoke(
        main,
        ["gen", "--spec", str(spec2), "--tech", str(ASIC_TECH), "--out", str(out2), "--targets", "html"],
    )
    assert ok.exit_code == 0, ok.output
    html_txt = (out2 / "html" / "pinmux_viewer.html").read_text(encoding="utf-8")
    m = re.search(r'<script\s+id="pinmux-data"\s+type="application/json">(.*?)</script>', html_txt, re.S)
    assert m is not None
    payload = json.loads(m.group(1))
    me_pad = next(p for p in payload["pads"] if p["pad_name"] == "PAD_MODE_EN")
    assert me_pad["states"]["por"]["ie"] == 1
    assert me_pad["states"]["por"]["oe"] == 0
    assert me_pad["states"]["por"]["ana_en"] == 0


@pytest.mark.skipif(shutil.which("verilator") is None, reason="verilator not installed")
def test_fpga_ana_mixed_omit_and_dual_pad_ana_cell_stub_verilator(tmp_path: Path) -> None:
    """FPGA fpga_analog_mode=omit skips aio port connection and dual-pad ANA_CELL stub passes Verilator."""
    fpga_tech_data = {
        "meta": {"target": "fpga", "fpga_analog_mode": "omit"},
        "bump_cell": "BUMP",
        "side_orient": {s: "R0" for s in ("N", "S", "E", "W", "NW", "NE", "SE", "SW")},
        "io_cells": {
            "FPGA_MIXED": {
                "module": "FPGA_IOBUF",
                "voltages": ["1.8V"],
                "category": "mixed_ana",
                "native_od": False,
                "analog": {"aio_port": "AIO"},
                "ports": {
                    "pad": {"name": "IO"},
                    "i": {"name": "I"},
                    "c": {"name": "O"},
                    "oe": {"name": "T", "active": "low"},
                },
            },
            "FPGA_PXO": {
                "module": None,
                "voltages": ["1.8V"],
                "category": "ana_cell",
                "native_od": False,
                "dual_pad": True,
                "analog": {"aio_port": "XOUT"},
                "ports": {
                    "pad_p": {"name": "PADP"},
                    "pad_n": {"name": "PADN"},
                },
            },
        },
        "phys_cells": {
            "VDDIO": {"module": None, "kind": "PG", "supply_roles": {"VDDIO": "io_vdd"}, "supply_pins": ["VDDIO"]},
            "VSSIO": {"module": None, "kind": "PG", "supply_roles": {"VSSIO": "io_vss"}, "supply_pins": ["VSSIO"]},
        },
    }
    fpga_tech = tmp_path / "fpga_omit.yaml"
    fpga_tech.write_text(yaml.safe_dump(fpga_tech_data, sort_keys=False), encoding="utf-8")

    wb = _make_minimal_wb()
    wb["05_IoBanks"].append(["BANK0", "1.8V", "VDDIO", "VSSIO", "VDD", "VSS", 8, ""])
    wb["02_SignalAttr"].append(["SIG_M", "IO", "N", "N", 0, "", "ip0", "expand"])
    for r in [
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
            "Pad_Name": "PAD_MIX",
            "Pad_Kind": "ANA_MIXED",
            "Ball_No": "A1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "CSR_Group": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "FPGA_MIXED",
            "Rst_Func": "0",
            "Rst_Pull": "NONE",
            "Rst_SMT": 0,
            "Rst_SR": "SLOW",
            "Rst_IE": "AUTO",
            "Rst_OE": "AUTO",
            "Sleep_Mode": "NONE",
            "Analog_Sig": "adc_in0",
            "Rst_Ana_En": 0,
            "Func0": "SIG_M",
        },
        {
            "Ring_Order": 4,
            "Pad_Name": "PAD_XP",
            "Pad_Kind": "ANA_CELL",
            "Ball_No": "B1",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "FPGA_PXO",
            "Sleep_Mode": "NONE",
            "Analog_Sig": "xo_clk",
            "Diff_Pair": "XO0",
            "Pad_Role": "P",
        },
        {
            "Ring_Order": 5,
            "Pad_Name": "PAD_XN",
            "Pad_Kind": "ANA_CELL",
            "Ball_No": "B2",
            "Side": "N",
            "Ring_Row": "OUTER",
            "IO_Bank": "BANK0",
            "Power_Domain": "MAIN",
            "IO_Voltage": "1.8V",
            "Cell_Type": "FPGA_PXO",
            "Sleep_Mode": "NONE",
            "Diff_Pair": "XO0",
            "Pad_Role": "N",
        },
    ]:
        _append_pin_row(wb, r)

    spec = tmp_path / "fpga_omit.xlsx"
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_fpga_omit"
    res = CliRunner().invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(fpga_tech), "--out", str(out), "--targets", "rtl"]
    )
    assert res.exit_code == 0, res.output

    pr_txt = (out / "rtl" / "padring_fpga.sv").read_text(encoding="utf-8")
    assert ".AIO" not in pr_txt

    stub = tmp_path / "fpga_stub.sv"
    stub.write_text(
        """/* verilator lint_off DECLFILENAME */
/* verilator lint_off UNUSEDSIGNAL */
module FPGA_IOBUF (inout wire IO, input logic I, output logic O, input logic T);
  assign O = IO;
  logic _u; assign _u = &{1'b0, I, T};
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
            "padring_fpga",
            str(stub),
            str(out / "rtl" / "padring_fpga.sv"),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Verilator lint failed:\n{proc.stdout}\n{proc.stderr}"


def test_commercial_eda_audit_fixes(tmp_path: Path) -> None:
    """Lock down all 9 commercial EDA audit fixes (P0-1..3, P1-1..3, P2-1..3)."""
    spec = tmp_path / "eda_audit.xlsx"
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    out = tmp_path / "out_eda"
    runner = CliRunner()
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "all", "--strict"],
    )
    assert res.exit_code == 0, res.output

    # P0-1: chip.io uses Innovus v3 syntax header
    chip_io = (out / "pnr" / "chip.io").read_text(encoding="utf-8")
    assert "version = 3" in chip_io
    assert "version = 2" not in chip_io

    # P0-2: jg_conn.tcl + native jg_conn_map.csv with AON pass-through conditions
    jg_conn = (out / "verify" / "jg_conn.tcl").read_text(encoding="utf-8")
    assert "check_conn -init" in jg_conn
    assert "check_conn -load" in jg_conn
    assert "check_conn -prove" in jg_conn
    assert "check_conn -add" not in jg_conn
    jg_map = (out / "verify" / "jg_conn_map.csv").read_text(encoding="utf-8")
    assert "CONNECTION," in jg_map
    assert "u_pinmux_ret_aon.rst_n == 1 && u_pinmux_ret_aon.pmu_save_main == 0" in jg_map

    # P0-3: jg_superlint.tcl valid init / extract / report -summary
    jg_sl = (out / "verify" / "jg_superlint.tcl").read_text(encoding="utf-8")
    assert "check_superlint -init" in jg_sl
    assert "check_superlint -extract" in jg_sl
    assert "check_superlint -report -summary" in jg_sl
    assert "-add -name" not in jg_sl

    # P1-1: synth ungroup protection covers core, dft_pad_bypass, pinmux_ret_aon, padring
    cdns_tcl = (out / "pnr" / "pinmux_preserve_cdns.tcl").read_text(encoding="utf-8")
    snps_tcl = (out / "pnr" / "pinmux_preserve_snps.tcl").read_text(encoding="utf-8")
    for mod in ("pinmux_core_main", "dft_pad_bypass_main", "pinmux_ret_aon", "padring_asic"):
        assert f'_pm_set_db [get_db modules "{mod}"] .ungroup_ok false' in cdns_tcl
        assert f"set_ungroup [get_designs -quiet {mod}] false" in snps_tcl

    # P1-2: MODE_ENTRY hardwires core_ie = 1'b1 and prunes IE_OVR_EN / IE_OVR_VAL from CSR
    core_aon = (out / "rtl" / "pinmux_core_aon.sv").read_text(encoding="utf-8")
    assert "assign pad_mode_en_core_ie = 1'b1;" in core_aon
    assert "cfg_pad_mode_en_ie_ovr_en" not in core_aon
    rdl_aon = (out / "csr" / "pinmux_csr_aon.rdl").read_text(encoding="utf-8")
    m_me = re.search(r"reg\s*\{((?:[^{}]|\{[^{}]*\})*)\}\s*pad_mode_en\b", rdl_aon, re.S | re.I)
    assert m_me is not None
    assert "ie_ovr_en" not in m_me.group(1).lower()
    assert "ie_ovr_val" not in m_me.group(1).lower()

    # P1-3: `timescale 1ns/1ps present in all generated .sv files and tests/csr_sleep_tb.sv
    for sv in [*sorted((out / "rtl").glob("*.sv")), out / "verify" / "pinmux_safety_assertions.sv"]:
        assert "`timescale 1ns/1ps" in sv.read_text(encoding="utf-8"), f"Missing timescale in {sv.name}"
    assert "`timescale 1ns/1ps" in (REPO_ROOT / "tests" / "csr_sleep_tb.sv").read_text(encoding="utf-8")

    # P2-1: pinmux_ret_aon uses non-blocking <= inside always_latch
    ret_aon = (out / "rtl" / "pinmux_ret_aon.sv").read_text(encoding="utf-8")
    assert "always_latch begin" in ret_aon
    assert "<=" in ret_aon

    # P2-2: UPF guards ANA_DIRECT PHY ports behind PINMUX_SKIP_PHY_PORTS
    upf_txt = (out / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "PINMUX_SKIP_PHY_PORTS" in upf_txt
    if shutil.which("tclsh"):
        drv = tmp_path / "upf_phy_guard.tcl"
        drv.write_text(
            f"""
set seen_ports [list]
proc set_port_attributes {{args}} {{
  global seen_ports
  set idx [lsearch -exact $args "-ports"]
  if {{$idx >= 0}} {{ lappend seen_ports [lindex $args [expr {{$idx + 1}}]] }}
}}
proc connect_supply_net {{args}} {{}}
proc set_isolation {{args}} {{}}
set PINMUX_SKIP_PHY_PORTS 1
source "{out / "upf" / "pinmux_upf_fragment.upf"}"
if {{[lsearch -exact $seen_ports "PAD_USB0_DP"] >= 0}} {{
  puts "PHY_PORT_NOT_SKIPPED"
  exit 1
}}
if {{[lsearch -exact $seen_ports "PAD_UART0_TX"] < 0}} {{
  puts "PADRING_PORT_MISSING"
  exit 1
}}
puts "UPF_GUARD_OK"
""",
            encoding="utf-8",
        )
        p_tcl = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert p_tcl.returncode == 0, p_tcl.stdout + p_tcl.stderr
        assert "UPF_GUARD_OK" in p_tcl.stdout

    # P2-3: YAML spec accepts global.dft_bypass_mode alias and rejects duplicate with dft_bypass_gen
    y_alias = tmp_path / "alias.yaml"
    y_alias.write_text("global:\n  dft_bypass_mode: port_hook\npads: []\n", encoding="utf-8")
    assert runner.invoke(main, ["yaml2excel", "--yaml", str(y_alias), "--out", str(tmp_path / "a.xlsx")]).exit_code == 0
    y_dup = tmp_path / "dup_alias.yaml"
    y_dup.write_text("global:\n  dft_bypass_gen: rtl_mux\n  dft_bypass_mode: port_hook\npads: []\n", encoding="utf-8")
    r_dup = runner.invoke(main, ["yaml2excel", "--yaml", str(y_dup), "--out", str(tmp_path / "d.xlsx")])
    assert r_dup.exit_code == 1
    assert "Duplicate key" in r_dup.output
