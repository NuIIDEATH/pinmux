"""Comprehensive test suite for pinmux_gen v1.2."""

from __future__ import annotations

import csv
from pathlib import Path

import openpyxl
import yaml
from click.testing import CliRunner
from systemrdl import RDLCompiler

from pinmux_gen.cli import main
from pinmux_gen.csr_adapter import emit_csr_rdl
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.pkg_diff import diff_package
from pinmux_gen.template_gen import generate_excel_template

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"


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


def test_full_asic_gen_and_rdl_compile(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out_asic"
    runner = CliRunner()

    r_lint = runner.invoke(
        main, ["lint", "--spec", str(spec), "--tech", str(ASIC_TECH), "--reg-layout", str(REG_LAYOUT), "--strict"]
    )
    assert r_lint.exit_code == 0, r_lint.output

    r_gen = runner.invoke(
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
    assert r_gen.exit_code == 0, r_gen.output

    # Key artifacts exist
    assert (out / "rtl" / "pinmux_pkg.sv").is_file()
    assert (out / "rtl" / "pinmux_core_aon.sv").is_file()
    assert (out / "rtl" / "pinmux_core_main.sv").is_file()
    assert (out / "rtl" / "dft_pad_bypass_aon.sv").is_file()
    assert (out / "rtl" / "dft_pad_bypass_main.sv").is_file()
    assert (out / "rtl" / "padring_asic.sv").is_file()
    assert (out / "pnr" / "chip.io").is_file()
    assert (out / "pnr" / "innovus_check.tcl").is_file()
    assert (out / "pnr" / "icc2_io_place.tcl").is_file()
    assert (out / "pnr" / "pinmux_preserve_snps.tcl").is_file()
    assert (out / "pnr" / "pinmux_preserve_cdns.tcl").is_file()
    assert (out / "sdc" / "pinmux_case_func_base.sdc").is_file()
    assert (out / "sdc" / "pinmux_case_func_qspi_boot.sdc").is_file()
    assert (out / "sdc" / "pinmux_case_scan.sdc").is_file()
    assert (out / "sdc" / "pinmux_exceptions.sdc").is_file()
    assert (out / "upf" / "pinmux_upf_fragment.upf").is_file()
    assert (out / "verify" / "formal_conn_func.csv").is_file()
    assert (out / "verify" / "formal_conn_scan.csv").is_file()
    assert (out / "verify" / "tb_pinmux_smoke.sv").is_file()
    assert (out / "verify" / "pinmux_safety_assertions.sv").is_file()
    assert (out / "pkg_pcb" / "pkg_pinmap.csv").is_file()
    assert (out / "pkg_pcb" / "pcb_symbol_pins.csv").is_file()
    assert (out / "pkg_pcb" / "ibis_map.csv").is_file()
    assert (out / "pkg_pcb" / "hw_pinout_guide.xlsx").is_file()
    assert (out / "html" / "pinmux_viewer.html").is_file()
    assert (out / "manifest" / "pinmux_manifest.yaml").is_file()
    assert (out / "pinmux_spec.snapshot.yaml").is_file()

    # Check UPF 2.1 supply_set attributes, -isolation_supply_set SS_AON & soft_ret ISO
    upf_text = (out / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert (
        "set_port_attributes -ports {PAD_UART0_TX} -driver_supply SS_BANK0_1V8 -receiver_supply SS_BANK0_1V8"
        in upf_text
    )
    assert "iso_pad_uart0_tx_c0" in upf_text
    assert "-location parent -isolation_supply_set SS_AON" in upf_text
    assert "iso_pad_i2c0_sda_c1" in upf_text
    assert "pad_i2c0_sda_soft_hold_en" in upf_text
    assert "pad_gpio0_0_pad_hold_en" in upf_text
    assert "phys_clamp=1" in upf_text

    # Check padring uses inout wire for PAD and ANA_MIXED/ANA_CELL, and omits ANA_DIRECT ports
    padring_text = (out / "rtl" / "padring_asic.sv").read_text(encoding="utf-8")
    assert "inout  wire        PAD_UART0_TX" in padring_text
    assert "inout  wire        adc0_ch0" in padring_text
    assert "inout  wire        usb0_dp" not in padring_text
    assert "ANA_DIRECT PAD_USB0_DP" in padring_text

    # Check manifest v1.2 schema
    manifest = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1.2"
    assert manifest["meta"]["target"] == "asic"
    assert manifest["artifacts"]["verify"]["safety_assertions"] == "verify/pinmux_safety_assertions.sv"
    assert manifest["artifacts"]["verify"]["smoke_tb"] == "verify/tb_pinmux_smoke.sv"
    assert manifest["artifacts"]["html"]["viewer"] == "html/pinmux_viewer.html"
    assert "UART0_RX" in manifest["signal_to_pads"]
    assert manifest["signal_to_pads"]["UART0_RX"]["in_mux_reg"] == "IN_MUX_UART0_RX"

    # Compile every generated SystemRDL file with systemrdl-compiler
    for rdl_file in sorted((out / "csr").glob("*.rdl")):
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl_file))
        root = rdlc.elaborate()
        assert root.top is not None


def test_fpga_zero_spec_change_gen(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out_fpga"
    runner = CliRunner()
    res = runner.invoke(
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
            str(out),
            "--targets",
            "rtl,manifest",
        ],
    )
    assert res.exit_code == 0, res.output
    padring = (out / "rtl" / "padring_fpga.sv").read_text(encoding="utf-8")
    assert "IOBUF" in padring
    assert "IBUF" in padring


def test_split_by_side_and_port_hook_and_pkg_styles(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    _set_global(spec, "split_by_side", "true")
    _set_global(spec, "dft_bypass_gen", "port_hook")
    _set_global(spec, "pkg_style", "wire_bond_staggered")

    out = tmp_path / "out_variants"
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
            "rtl,pnr",
        ],
    )
    assert res.exit_code == 0, res.output
    assert (out / "rtl" / "padring_asic_n.sv").is_file()
    assert (out / "rtl" / "padring_asic_s.sv").is_file()
    dft_txt = (out / "rtl" / "dft_pad_bypass_main.sv").read_text(encoding="utf-8")
    assert "port_hook mode" in dft_txt
    assert "dont_touch" in dft_txt
    # Check chip.io staggered comments are on separate lines (not trailing on inst)
    chip_io = (out / "pnr" / "chip.io").read_text(encoding="utf-8")
    assert "# row=OUTER" in chip_io
    for line in chip_io.splitlines():
        if line.strip().startswith("(inst "):
            assert "#" not in line

    _set_global(spec, "pkg_style", "flip_chip")
    out_fc = tmp_path / "out_fc"
    res2 = runner.invoke(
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
            str(out_fc),
            "--targets",
            "pnr",
        ],
    )
    assert res2.exit_code == 0, res2.output
    assert (out_fc / "pnr" / "innovus_bump.tcl").is_file()


def test_determinism_byte_for_byte(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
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
                "--reg-layout",
                str(REG_LAYOUT),
                "--out",
                str(out1),
                "--targets",
                "rtl,csr,pnr,sdc,upf,verify,manifest",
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
                "rtl,csr,pnr,sdc,upf,verify,manifest",
            ],
        ).exit_code
        == 0
    )

    for f1 in sorted(out1.rglob("*")):
        if f1.is_file():
            f2 = out2 / f1.relative_to(out1)
            assert f1.read_bytes() == f2.read_bytes(), f"Mismatch in {f1.relative_to(out1)}"


def test_ro_zero_warl_policy(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    rl = tmp_path / "reg_ro_zero.yaml"
    data = yaml.safe_load(REG_LAYOUT.read_text(encoding="utf-8"))
    data["external_csr_tool"]["omitted_field_policy"] = "ro_zero"
    rl.write_text(yaml.safe_dump(data), encoding="utf-8")

    ir = parse_spec(spec, ASIC_TECH, rl)
    rdls = emit_csr_rdl(ir, tmp_path / "csr_ro")
    aon_txt = rdls["AON"].read_text(encoding="utf-8")
    assert "sw = r; hw = na; reset = 0x0;" in aon_txt
    for rdl_file in rdls.values():
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl_file))
        rdlc.elaborate()


def test_linter_error_rules(tmp_path: Path) -> None:
    # 1. Duplicate Ball_No
    s = _make_demo_spec(tmp_path, "dup_ball.xlsx")
    _modify_pin_row(s, "PAD_UART0_RX", "Ball_No", "A1")
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_DUP_BALL" in codes

    # 2. Voltage mismatch
    s = _make_demo_spec(tmp_path, "volt.xlsx")
    _modify_pin_row(s, "PAD_UART0_TX", "IO_Voltage", "3.3V")
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_VOLTAGE_MISMATCH" in codes

    # 3. Missing POC in bank
    s = _make_demo_spec(tmp_path, "nopoc.xlsx")
    wb = openpyxl.load_workbook(s)
    ws = wb["01_PinList"]
    for row_idx in range(2, ws.max_row + 1):
        if ws.cell(row=row_idx, column=2).value == "PAD_POC_B0":
            ws.delete_rows(row_idx)
            break
    wb.save(s)
    wb.close()
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_POC_MISSING" in codes

    # 4. DIGITAL with Analog_Sig
    s = _make_demo_spec(tmp_path, "dig_ana.xlsx")
    _modify_pin_row(s, "PAD_UART0_TX", "Analog_Sig", "bad_ana")
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_DIG_HAS_ANA_SIG" in codes

    # 5. NC floating
    s = _make_demo_spec(tmp_path, "nc_float.xlsx")
    _modify_pin_row(s, "PAD_NC_SPARE", "Rst_IE", "1")
    _modify_pin_row(s, "PAD_NC_SPARE", "Rst_Pull", "NONE")
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_NC_FLOATING" in codes

    # 6. CSR cross-domain
    s = _make_demo_spec(tmp_path, "csr_dom.xlsx")
    _modify_pin_row(s, "PAD_UART0_TX", "CSR_Group", "AON")
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_CSR_CROSS_DOMAIN" in codes

    # 7. Strap unsafe
    s = _make_demo_spec(tmp_path, "strap.xlsx")
    _modify_pin_row(s, "PAD_GPIO0_0", "Rst_IE", "0")
    codes = {e.code for e in lint_ir(parse_spec(s, ASIC_TECH)).errors}
    assert "E_STRAP_UNSAFE" in codes


def test_pkg_diff_pass_and_failures(tmp_path: Path) -> None:
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out"
    runner = CliRunner()
    assert (
        runner.invoke(
            main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "pkg_pcb"]
        ).exit_code
        == 0
    )
    pinmap = out / "pkg_pcb" / "pkg_pinmap.csv"

    # Identical passes
    res_ok = diff_package(spec, pinmap, ASIC_TECH)
    assert not res_ok.errors

    # Corrupt Analog_Sig, Diff_Pair split, and IO_Bank swap
    bad_csv = tmp_path / "bad_ballmap.csv"
    with pinmap.open("r", encoding="utf-8", newline="") as fin:
        rows = list(csv.DictReader(fin))
        fieldnames = list(rows[0].keys())
    for r in rows:
        if r["Pad_Name"] == "PAD_USB0_DP":
            r["Analog_Sig"] = "wrong_dp"
            r["Side"] = "N"
        if r["Pad_Name"] == "PAD_UART0_TX":
            r["IO_Bank"] = "BANK1_1V8"
    with bad_csv.open("w", encoding="utf-8", newline="") as fout:
        w = csv.DictWriter(fout, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    res_bad = diff_package(spec, bad_csv, ASIC_TECH)
    msgs = " | ".join(e.message for e in res_bad.errors)
    assert "Analog_Sig changed" in msgs
    assert "IO_Bank swapped" in msgs
    assert "split across sides" in msgs
