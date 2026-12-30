"""Comprehensive test suite for pinmux_gen v1.2."""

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

    # Check manifest v1.4 schema
    manifest = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1.4"
    assert manifest["meta"]["target"] == "asic"
    assert manifest["artifacts"]["sdc"]["hier_prefix_var"] == "PINMUX_HIER_PREFIX"
    assert manifest["artifacts"]["sdc"]["padring_inst_var"] == "PINMUX_PADRING_INST"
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


def test_soc_sdc_manifest_contract_and_empty_scenarios(tmp_path: Path) -> None:
    """Verify manifest v1.4 scenario_selections parity with SDC and empty-scenario handling."""
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out_contract"
    runner = CliRunner()
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "sdc,manifest"],
    )
    assert res.exit_code == 0, res.output

    manifest = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1.4"
    assert manifest["artifacts"]["sdc"]["hier_prefix_var"] == "PINMUX_HIER_PREFIX"
    assert manifest["artifacts"]["sdc"]["padring_inst_var"] == "PINMUX_PADRING_INST"
    assert manifest["artifacts"]["sdc"]["dialects"] == ["synopsys", "cadence", "vivado"]
    assert manifest["artifacts"]["sdc"]["subst_vars"] == {
        "hier_prefix": "_pmx_hp",
        "padring_inst": "_pmx_padring",
    }
    assert manifest["artifacts"]["sdc"]["strip_markers"] == {
        "preamble_begin": "# @pinmux_preamble_begin",
        "preamble_end": "# @pinmux_preamble_end",
        "epilogue_begin": "# @pinmux_epilogue_begin",
        "epilogue_end": "# @pinmux_epilogue_end",
    }

    sc_sel = manifest["scenario_selections"]["func_qspi_boot"]
    assert sc_sel["pads"]["PAD_QSPI_CLK"] == {
        "signal": "QSPI0_CLK",
        "func_idx": 0,
        "dir": "O",
        "is_clock": True,
        "owner_ip": "qspi0",
    }
    assert sc_sel["pads"]["PAD_UART0_RX"] == {
        "signal": "UART0_RX",
        "func_idx": 1,
        "dir": "I",
        "is_clock": False,
        "owner_ip": "uart0",
    }
    assert sc_sel["in_muxes"] == {"UART0_RX": "PAD_UART0_RX"}

    # Cross-check scenario_selections bit values against emitted SDC set_case_analysis
    sdc_txt = (out / "sdc" / "pinmux_case_func_qspi_boot.sdc").read_text(encoding="utf-8")
    bit_re = re.compile(
        r'set_case_analysis\s+([01])\s+\[get_pins\s+-quiet\s+"\$\{_pmx_hp\}\*/([a-z0-9_]+)\\\[(\d+)\\\]"\]'
    )
    bits_by_port: dict[str, dict[int, int]] = {}
    for m in bit_re.finditer(sdc_txt):
        bits_by_port.setdefault(m.group(2), {})[int(m.group(3))] = int(m.group(1))
    for pname, psel in sc_sel["pads"].items():
        port = f"cfg_{pname.lower()}_func_sel"
        if port in bits_by_port:
            val = sum((bval << bidx) for bidx, bval in bits_by_port[port].items())
            assert val == psel["func_idx"], f"SDC func_sel mismatch for {pname}: {val} != {psel['func_idx']}"

    # Empty scenarios spec -> scenario_selections == {}
    spec_no_sc = _make_demo_spec(tmp_path, "no_scen.xlsx")
    wb = openpyxl.load_workbook(spec_no_sc)
    ws = wb["06_TimingModes"]
    if ws.max_row > 1:
        ws.delete_rows(2, ws.max_row - 1)
    wb.save(spec_no_sc)
    wb.close()

    out_empty = tmp_path / "out_no_scen"
    res2 = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec_no_sc),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_empty),
            "--targets",
            "sdc,manifest",
        ],
    )
    assert res2.exit_code == 0, res2.output
    manifest2 = yaml.safe_load((out_empty / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest2["scenario_selections"] == {}


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_sdc_side_effect_free_tcl_session(tmp_path: Path) -> None:
    """Sourcing SDC files must not mutate PINMUX_HIER_PREFIX or leak _pmx_hp/_pmx_padring."""
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out_tcl"
    runner = CliRunner()
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "sdc"],
    )
    assert res.exit_code == 0, res.output

    case_sdc = out / "sdc" / "pinmux_case_func_qspi_boot.sdc"
    exc_sdc = out / "sdc" / "pinmux_exceptions.sdc"

    driver = tmp_path / "check_sdc.tcl"
    driver.write_text(
        f"""
set captured_pins {{}}
proc get_pins {{args}} {{
  global captured_pins
  set pat [lindex $args end]
  lappend captured_pins $pat
  return [list $pat]
}}
proc set_case_analysis {{val pins}} {{}}
proc set_false_path {{args}} {{}}

set PINMUX_HIER_PREFIX "u_pmx"
source "{case_sdc}"
if {{$PINMUX_HIER_PREFIX ne "u_pmx"}} {{
  puts "MUTATED_PREFIX_AFTER_CASE: $PINMUX_HIER_PREFIX"
  exit 1
}}
if {{[info exists _pmx_hp] || [info exists _pmx_padring] || [info exists _pmx_tmp]}} {{
  puts "LEAKED_LOCAL_AFTER_CASE"
  exit 1
}}

source "{exc_sdc}"
if {{$PINMUX_HIER_PREFIX ne "u_pmx"}} {{
  puts "MUTATED_PREFIX_AFTER_EXC: $PINMUX_HIER_PREFIX"
  exit 1
}}
if {{[info exists _pmx_hp] || [info exists _pmx_padring] || [info exists _pmx_tmp]}} {{
  puts "LEAKED_LOCAL_AFTER_EXC"
  exit 1
}}

# Edge case: PINMUX_HIER_PREFIX="/" must normalize to empty (no leading slash)
set captured_slash {{}}
proc get_pins {{args}} {{
  global captured_slash
  set pat [lindex $args end]
  lappend captured_slash $pat
  return [list $pat]
}}
set PINMUX_HIER_PREFIX "/"
set PINMUX_PADRING_INST "u_padring/"
source "{case_sdc}"
foreach p $captured_slash {{
  if {{[string match "/*" $p]}} {{
    puts "BAD_SLASH_PREFIX: $p"
    exit 1
  }}
}}

if {{[llength $captured_pins] == 0}} {{
  puts "NO_PINS_CAPTURED"
  exit 1
}}
foreach p $captured_pins {{
  if {{![string match "u_pmx/*" $p]}} {{
    puts "BAD_PIN_PREFIX: $p"
    exit 1
  }}
}}

puts "TCL_OK [llength $captured_pins]"
""",
        encoding="utf-8",
    )
    proc = subprocess.run(["tclsh", str(driver)], capture_output=True, text=True)
    assert proc.returncode == 0, f"tclsh check failed:\n{proc.stdout}\n{proc.stderr}"
    assert "TCL_OK" in proc.stdout

    # Verify commented loopback break template uses "${_pmx_hp}${_pmx_padring}/u_pad_..."
    exc_txt = exc_sdc.read_text(encoding="utf-8")
    assert '# set_false_path -through [get_pins -quiet "${_pmx_hp}${_pmx_padring}/u_pad_uart0_tx/' in exc_txt


def test_sdc_static_expansion_and_quoting_contract(tmp_path: Path) -> None:
    """Verify 3-dialect SDC double-quoting, static expansion, paired-marker validation, tclsh dry-run, and determinism."""
    from pinmux_gen.emitters.sdc import (
        SDC_DIALECTS,
        SDC_STRIP_MARKERS,
        SDC_SUBST_VARS,
        expand_sdc_static,
    )
    from pinmux_gen.utils import sha256_file

    spec = _make_demo_spec(tmp_path, "sdc_static.xlsx")
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"
    runner = CliRunner()
    for out_d in (out1, out2):
        res = runner.invoke(
            main,
            ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out_d), "--targets", "sdc,manifest"],
        )
        assert res.exit_code == 0, res.output

    # 1. Byte-level determinism across two runs + manifest v1.3 metadata & provenance
    sdc_files1 = sorted((out1 / "sdc").glob("*.sdc"))
    sdc_files2 = sorted((out2 / "sdc").glob("*.sdc"))
    assert [p.name for p in sdc_files1] == [p.name for p in sdc_files2]
    for f1, f2 in zip(sdc_files1, sdc_files2, strict=True):
        assert sha256_file(f1) == sha256_file(f2)
    assert sha256_file(out1 / "manifest" / "pinmux_manifest.yaml") == sha256_file(
        out2 / "manifest" / "pinmux_manifest.yaml"
    )

    manifest = yaml.safe_load((out1 / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    sdc_meta = manifest["artifacts"]["sdc"]
    assert sdc_meta["dialects"] == list(SDC_DIALECTS)
    assert sdc_meta["subst_vars"] == SDC_SUBST_VARS
    assert sdc_meta["strip_markers"] == SDC_STRIP_MARKERS
    prov_arts = manifest["provenance"]["artifacts"]
    for sf in sdc_files1:
        assert f"sdc/{sf.name}" in prov_arts

    # 2. Every get_pins -quiet call (active + commented loopback templates) is double-quoted
    gp_call_re = re.compile(r"\[get_pins\s+-quiet\s+((?:\\.|[^\]])+)\]")
    valid_stmt_re = re.compile(r'^(?:set_case_analysis [01]|set_false_path -through) \[get_pins -quiet "[^"]+"\]$')
    for sf in sdc_files1:
        raw = sf.read_text(encoding="utf-8")
        calls = gp_call_re.findall(raw)
        assert calls, f"No get_pins -quiet calls found in {sf.name}"
        for arg in calls:
            assert arg.startswith('"') and arg.endswith('"'), f"Unquoted get_pins arg in {sf.name}: {arg}"

        # 3. Static expansion with "u_pinmux", "u_pinmux/", and ""
        for hp in ("u_pinmux", "u_pinmux/", ""):
            exp = expand_sdc_static(raw, hier_prefix=hp, padring_inst="u_padring")
            assert "${_pmx_" not in exp
            assert "@pinmux_" not in exp
            assert "PINMUX_HIER_PREFIX" not in exp
            assert "PINMUX_PADRING_INST" not in exp
            if hp:
                assert '"u_pinmux*/' not in exp
                assert '"u_pinmux/' in exp
            for line in exp.splitlines():
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                assert valid_stmt_re.match(s), f"Non-static or malformed line in expanded {sf.name}: {s}"

    # 3b. Verify escaped bus indices (\[0\], \[*\]), and commented loopback template expansion
    scen_exp = expand_sdc_static(
        (out1 / "sdc" / "pinmux_case_func_qspi_boot.sdc").read_text(encoding="utf-8"),
        hier_prefix="u_pinmux",
        padring_inst="u_custom_padring/",
    )
    assert 'cfg_pad_qspi_clk_func_sel\\[0\\]"' in scen_exp
    exc_exp = expand_sdc_static(
        (out1 / "sdc" / "pinmux_exceptions.sdc").read_text(encoding="utf-8"),
        hier_prefix="u_pinmux",
        padring_inst="u_custom_padring/",
    )
    assert 'cfg_pad_uart0_tx_func_sel\\[*\\]"' in exc_exp
    assert '# set_false_path -through [get_pins -quiet "u_pinmux/u_custom_padring/u_pad_uart0_tx/' in exc_exp

    # Inherit default padring_inst from preamble when padring_inst=None
    exc_custom_pre = (
        (out1 / "sdc" / "pinmux_exceptions.sdc")
        .read_text(encoding="utf-8")
        .replace('set _pmx_padring "u_padring"', 'set _pmx_padring "u_inherited_ring"')
    )
    exc_inherited = expand_sdc_static(exc_custom_pre, hier_prefix="u_pinmux")
    assert '# set_false_path -through [get_pins -quiet "u_pinmux/u_inherited_ring/u_pad_uart0_tx/' in exc_inherited

    # Reject Tcl-unsafe characters in hier_prefix / padring_inst and unbraced $_pmx_ residual
    for bad_hp in ('u_pmx"bad', "u_pmx;evil", "u_pmx [cmd]", "u_pmx$var"):
        with pytest.raises(ValueError, match="Unsafe Tcl"):
            expand_sdc_static(exc_custom_pre, hier_prefix=bad_hp)
    with pytest.raises(ValueError, match="Unsafe Tcl"):
        expand_sdc_static(exc_custom_pre, hier_prefix="u_pmx", padring_inst="u_ring;bad")
    unbraced_var = (
        (out1 / "sdc" / "pinmux_case_func_base.sdc")
        .read_text(encoding="utf-8")
        .replace(
            SDC_STRIP_MARKERS["epilogue_begin"],
            'set_case_analysis 0 [get_pins -quiet "$_pmx_hp*/x"]\n' + SDC_STRIP_MARKERS["epilogue_begin"],
        )
    )
    with pytest.raises(ValueError, match="Residual"):
        expand_sdc_static(unbraced_var, hier_prefix="u_pinmux")

    # 4. Broken/duplicate/out-of-order strip markers and residual Tcl/vars must fail fast with ValueError
    sample_txt = sdc_files1[0].read_text(encoding="utf-8")
    for marker_key in ("preamble_begin", "preamble_end", "epilogue_begin", "epilogue_end"):
        broken = sample_txt.replace(SDC_STRIP_MARKERS[marker_key], "")
        with pytest.raises(ValueError):
            expand_sdc_static(broken, hier_prefix="u_pinmux")
    dup_pre = f"{SDC_STRIP_MARKERS['preamble_begin']}\n{SDC_STRIP_MARKERS['preamble_end']}\n" + sample_txt
    with pytest.raises(ValueError, match="Duplicate preamble"):
        expand_sdc_static(dup_pre, hier_prefix="u_pinmux")
    swapped = (
        f"{SDC_STRIP_MARKERS['epilogue_begin']}\n{SDC_STRIP_MARKERS['epilogue_end']}\n"
        f"{SDC_STRIP_MARKERS['preamble_begin']}\n{SDC_STRIP_MARKERS['preamble_end']}\n"
    )
    with pytest.raises(ValueError, match="before preamble"):
        expand_sdc_static(swapped, hier_prefix="u_pinmux")
    stray_var = sample_txt.replace(
        SDC_STRIP_MARKERS["epilogue_begin"],
        'set_case_analysis 0 [get_pins -quiet "${_pmx_unknown}*/x"]\n' + SDC_STRIP_MARKERS["epilogue_begin"],
    )
    with pytest.raises(ValueError, match="Residual"):
        expand_sdc_static(stray_var, hier_prefix="u_pinmux")
    stray_tcl = sample_txt.replace(
        SDC_STRIP_MARKERS["epilogue_begin"],
        "set illegal_var 1\n" + SDC_STRIP_MARKERS["epilogue_begin"],
    )
    with pytest.raises(ValueError, match="Non-static Tcl"):
        expand_sdc_static(stray_tcl, hier_prefix="u_pinmux")

    # 5. Static-expanded SDC files dry-run cleanly in tclsh with NO PINMUX_HIER_PREFIX / PINMUX_PADRING_INST
    if shutil.which("tclsh"):
        exp_dir = tmp_path / "expanded_sdc"
        exp_dir.mkdir()
        exp_paths: list[Path] = []
        for sf in sdc_files1:
            ep = exp_dir / sf.name
            ep.write_text(
                expand_sdc_static(sf.read_text(encoding="utf-8"), hier_prefix="u_pinmux", padring_inst="u_padring"),
                encoding="utf-8",
            )
            exp_paths.append(ep)
        src_cmds = "\n".join(f'source "{p}"' for p in exp_paths)
        drv = tmp_path / "dry_static_sdc.tcl"
        drv.write_text(
            f"""
set captured {{}}
proc get_pins {{args}} {{
  global captured
  set pat [lindex $args end]
  lappend captured $pat
  return [list $pat]
}}
proc set_case_analysis {{val pins}} {{}}
proc set_false_path {{args}} {{}}
{src_cmds}
if {{[llength $captured] == 0}} {{ puts "EMPTY"; exit 1 }}
foreach p $captured {{
  if {{![string match "u_pinmux/*" $p]}} {{ puts "BAD_PREFIX: $p"; exit 1 }}
}}
puts "STATIC_TCL_OK [llength $captured]"
""",
            encoding="utf-8",
        )
        proc = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "STATIC_TCL_OK" in proc.stdout
