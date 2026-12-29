"""Tests for Phase 1 & Phase 2 roadmap features: wrappers, innovus_check Common UI, sw emitter, diff-spec, fail-safe/ext_voltage, smoke TB."""

from __future__ import annotations

import json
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

REPO_ROOT = Path(__file__).resolve().parent.parent
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"


def _make_demo(tmp_path: Path, name: str = "demo.xlsx") -> Path:
    p = tmp_path / name
    generate_excel_template(ASIC_TECH, p, with_examples=True, overwrite=True)
    return p


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_innovus_check_builtin_common_ui_callback(tmp_path: Path) -> None:
    """innovus_check.tcl runs end-to-end using built-in Common UI get_db when no custom pinmux_verify is defined."""
    spec = _make_demo(tmp_path)
    out = tmp_path / "out_inv"
    res = CliRunner().invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "pnr", "--strict"]
    )
    assert res.exit_code == 0, res.output
    check_tcl = out / "pnr" / "innovus_check.tcl"
    txt = check_tcl.read_text(encoding="utf-8")
    assert "if {![llength [info commands pinmux_verify]]}" in txt
    assert "get_db insts" in txt

    # Build matching mock Innovus Common UI database from check_tcl in Python, then run built-in pinmux_verify
    import re as _re

    db_setup: list[str] = [
        'set PINMUX_HIER_PREFIX ""',
        'set PINMUX_PADRING_INST "u_padring"',
        "set cell_db [dict create]",
        "set net_db [dict create]",
    ]
    for line in txt.splitlines():
        mc = _re.match(r'^_pinmux_require cell "([^"]+)" \{([^}]+)\}$', line)
        if mc:
            inst = mc.group(1).replace("${PINMUX_HIER_PREFIX}", "").replace("${PINMUX_PADRING_INST}", "u_padring")
            db_setup.append(f'dict set cell_db "{inst}" "{mc.group(2)}"')
        mn = _re.match(r'^_pinmux_require net "([^"]+)" \{([^}]+)\}$', line)
        if mn:
            pin = mn.group(1).replace("${PINMUX_HIER_PREFIX}", "").replace("${PINMUX_PADRING_INST}", "u_padring")
            db_setup.append(f'dict set net_db "{pin}" "{mn.group(2)}"')

    drv = tmp_path / "mock_innovus.tcl"
    drv.write_text(
        "\n".join(db_setup)
        + f"""
proc get_db {{args}} {{
  global cell_db net_db
  set a0 [lindex $args 0]
  set a1 [lindex $args 1]
  if {{$a0 eq "insts"}} {{ return [expr {{[dict exists $cell_db $a1] ? [list "INST:$a1"] : [list]}}] }}
  if {{$a0 eq "pins" || $a0 eq "pg_pins"}} {{ return [expr {{[dict exists $net_db $a1] ? [list "PIN:$a1"] : [list]}}] }}
  if {{$a1 eq ".base_cell.name"}} {{ return [dict get $cell_db [string range $a0 5 end]] }}
  if {{$a1 eq ".net.name"}} {{ return [dict get $net_db [string range $a0 4 end]] }}
  if {{$a1 eq ".place_status"}} {{ return "placed" }}
  return ""
}}
source "{check_tcl}"
puts "COMMON_UI_OK"
""",
        encoding="utf-8",
    )
    proc = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "COMMON_UI_OK" in proc.stdout


@pytest.mark.skipif(detect_sim() is None and shutil.which("verilator") is None, reason="No SV simulator installed")
def test_wrappers_verilator_lint_and_self_checking_smoke_tb(tmp_path: Path) -> None:
    """domain_wrap & pinmux_ref_top pass strict Verilator -Wall and self-checking tb_pinmux_smoke passes."""
    spec = _make_demo(tmp_path)
    out = tmp_path / "out_wrap"
    res = CliRunner().invoke(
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
            "rtl,wrappers,verify,manifest",
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output

    mf = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert mf["artifacts"]["wrappers"]["ref_top"] == "wrappers/pinmux_ref_top.sv"
    assert "MAIN" in mf["artifacts"]["wrappers"]["domain_wrappers"]
    assert "AON" in mf["artifacts"]["wrappers"]["domain_wrappers"]

    stubs = tmp_path / "stubs.sv"
    stubs.write_text(STUBS_SV, encoding="utf-8")
    vlt_cfg = tmp_path / "stubs.vlt"
    vlt_cfg.write_text(
        "`verilator_config\n"
        'lint_off -rule UNUSEDSIGNAL -file "*/stubs.sv"\n'
        'lint_off -rule UNDRIVEN -file "*/stubs.sv"\n'
        'lint_off -rule DECLFILENAME -file "*/stubs.sv"\n',
        encoding="utf-8",
    )
    rtl_svs = sorted((out / "rtl").glob("*.sv"))
    wrap_svs = sorted((out / "wrappers").glob("*.sv"))

    # Strict Verilator -Wall lint on pinmux_ref_top (when verilator is installed)
    if shutil.which("verilator"):
        p_lint = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-Wno-TIMESCALEMOD",
                "-Wno-MULTITOP",
                "--top-module",
                "pinmux_ref_top",
                str(vlt_cfg),
                str(stubs),
                *map(str, rtl_svs),
                *map(str, wrap_svs),
            ],
            capture_output=True,
            text=True,
        )
        assert p_lint.returncode == 0, f"Verilator lint failed:\n{p_lint.stdout}\n{p_lint.stderr}"

        p_smoke_lint = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-Wno-TIMESCALEMOD",
                "-Wno-MULTITOP",
                "--top-module",
                "tb_pinmux_smoke",
                str(vlt_cfg),
                str(stubs),
                *map(str, rtl_svs),
                str(out / "wrappers" / "pinmux_ref_top.sv"),
                str(out / "verify" / "tb_pinmux_smoke.sv"),
            ],
            capture_output=True,
            text=True,
        )
        assert p_smoke_lint.returncode == 0, (
            f"Verilator tb_pinmux_smoke lint failed:\n{p_smoke_lint.stdout}\n{p_smoke_lint.stderr}"
        )

    # Run self-checking tb_pinmux_smoke.sv via unified simulator runner
    if detect_sim() is not None:
        sim_res = run_sv_sim(
            [stubs, *rtl_svs, out / "wrappers" / "pinmux_ref_top.sv", out / "verify" / "tb_pinmux_smoke.sv"],
            "tb_pinmux_smoke",
            tmp_path / "sim_smoke",
        )
        assert sim_res.returncode == 0, sim_res.stdout + sim_res.stderr
        assert "PINMUX_SMOKE_PASS" in sim_res.stdout


def test_sw_c_header_gcc_compile_and_dtsi(tmp_path: Path) -> None:
    """--targets sw emits C99-clean header (gcc -Wall -Wextra -Werror -pedantic) and pinctrl DTSI."""
    spec = _make_demo(tmp_path)
    out = tmp_path / "out_sw"
    res = CliRunner().invoke(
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
            "sw,manifest",
            "--strict",
        ],
    )
    assert res.exit_code == 0, res.output

    mf = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    h_path = out / mf["artifacts"]["sw"]["c_header"]
    dtsi_path = out / mf["artifacts"]["sw"]["dtsi"]
    assert h_path.is_file()
    assert dtsi_path.is_file()

    h_txt = h_path.read_text(encoding="utf-8")
    assert "_CSR_GROUP_MAIN_NS" in h_txt
    assert "_CSR_MAIN_NS_PAD_UART0_TX_OFFSET" in h_txt
    assert "_PAD_UART0_TX_FUNC_UART0_TX" in h_txt
    assert "scen_func_qspi_boot_table" in h_txt

    dtsi_txt = dtsi_path.read_text(encoding="utf-8")
    assert "_pinctrl {" in dtsi_txt
    assert 'pins = "PAD_I2C0_SDA";' in dtsi_txt
    assert "drive-open-drain;" in dtsi_txt

    if shutil.which("gcc"):
        c_test = tmp_path / "check_hdr.c"
        c_test.write_text(
            f'#include "{h_path}"\nint main(void) {{ return (int)sizeof(soc_top_scen_func_qspi_boot_table) > 0 ? 0 : 1; }}\n',
            encoding="utf-8",
        )
        p_gcc = subprocess.run(
            ["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-pedantic", "-fsyntax-only", str(c_test)],
            capture_output=True,
            text=True,
        )
        assert p_gcc.returncode == 0, p_gcc.stdout + p_gcc.stderr


def test_diff_spec_abi_rtl_lp_and_exit_code(tmp_path: Path) -> None:
    """pinmux_gen diff-spec categorizes ABI, RTL, and physical/LP changes and exits 1 with --fail-on-abi-break."""
    old_spec = _make_demo(tmp_path, "v1.xlsx")
    new_spec = _make_demo(tmp_path, "v2.xlsx")

    # Mutate v2: shift Reg_Offset (ABI), move Ball_No (physical/LP), change Func1 (RTL + ABI)
    wb = openpyxl.load_workbook(new_spec)
    ws = wb["01_PinList"]
    hdrs = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    for r in range(2, ws.max_row + 1):
        if ws.cell(r, 2).value == "PAD_UART0_TX":
            ws.cell(r, hdrs.index("Reg_Offset") + 1, "0x80")
            ws.cell(r, hdrs.index("Ball_No") + 1, "Z99")
    wb.save(new_spec)
    wb.close()

    runner = CliRunner()
    r_json = runner.invoke(
        main,
        [
            "diff-spec",
            "--old",
            str(old_spec),
            "--new",
            str(new_spec),
            "--tech",
            str(ASIC_TECH),
            "--format",
            "json",
            "--fail-on-abi-break",
        ],
    )
    assert r_json.exit_code == 1
    report = json.loads(r_json.output)
    assert report["summary"]["abi_breaking"] >= 1
    assert report["summary"]["physical_lp"] >= 1
    assert any(c["subject"] == "PAD_UART0_TX" and c["field"] == "reg_offset" for c in report["abi_breaking"])
    assert any(c["subject"] == "PAD_UART0_TX" and c["field"] == "ball_no" for c in report["physical_lp"])

    r_md = runner.invoke(
        main,
        ["diff-spec", "--old", str(old_spec), "--new", str(new_spec), "--tech", str(ASIC_TECH), "--format", "markdown"],
    )
    assert r_md.exit_code == 0
    assert "## Pinmux Spec Diff Report" in r_md.output


def test_failsafe_od_warning_and_ext_max_voltage_error(tmp_path: Path) -> None:
    """Catch W_OD_NON_FAILSAFE on switchable non-fail-safe OD pad and E_EXT_VOLTAGE_UNSAFE on Ext_Max_Voltage."""
    spec = _make_demo(tmp_path, "fs.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws = wb["01_PinList"]
    hdrs = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    ext_col = len(hdrs) + 1
    ws.cell(1, ext_col, "Ext_Max_Voltage")
    for r in range(2, ws.max_row + 1):
        name = ws.cell(r, 2).value
        # Switch PAD_I2C0_SDA (MAIN domain, Is_OD=Y) from I2C_1V8_FS (fail_safe=true) to GPIO_1V8_BI (fail_safe=false)
        if name == "PAD_I2C0_SDA":
            ws.cell(r, hdrs.index("Cell_Type") + 1, "GPIO_1V8_BI")
        # Set Ext_Max_Voltage=3.3V on 1.8V non-fail-safe PAD_UART0_TX -> E_EXT_VOLTAGE_UNSAFE
        if name == "PAD_UART0_TX":
            ws.cell(r, ext_col, "3.3V")
        # Set Ext_Max_Voltage=3.3V on 1.8V fail-safe tolerant PAD_I2C0_SCL -> OK (I2C_1V8_FS has 3.3V_TOL + fail_safe=true)
        if name == "PAD_I2C0_SCL":
            ws.cell(r, ext_col, "3.3V")
    wb.save(spec)
    wb.close()

    res = lint_ir(parse_spec(spec, ASIC_TECH))
    warn_codes = {(w.code, w.location) for w in res.warnings}
    err_codes = {(e.code, e.location) for e in res.errors}
    assert any(c == "W_OD_NON_FAILSAFE" and "PAD_I2C0_SDA" in loc for c, loc in warn_codes)
    assert any(c == "E_EXT_VOLTAGE_UNSAFE" and "PAD_UART0_TX" in loc for c, loc in err_codes)
    assert not any(c == "E_EXT_VOLTAGE_UNSAFE" and "PAD_I2C0_SCL" in loc for c, loc in err_codes)


def test_r2_commercial_eda_fixes(tmp_path: Path) -> None:
    """Verify R2-1..R2-6: shipped sample --strict, 2-line JG Conn CSV + OD==0, SuperLint reset -none, flip_chip bump callback & PHY guard."""
    runner = CliRunner()

    # R2-1: Shipped input/pinmux_spec.xlsx passes --strict out of the box
    out_sample = tmp_path / "out_sample"
    r_sample = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(REPO_ROOT / "input" / "pinmux_spec.xlsx"),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_sample),
            "--targets",
            "all",
            "--strict",
        ],
    )
    assert r_sample.exit_code == 0, r_sample.output

    # R2-2: jg_conn_map.csv uses 2-line CONNECTION (6 cols) + ,COND_EXPR,<cond>, and OD output rules constrain == 0
    jg_map_lines = (out_sample / "verify" / "jg_conn_map.csv").read_text(encoding="utf-8").splitlines()
    conn_lines = [line for line in jg_map_lines if line.startswith("CONNECTION,")]
    cond_lines = [line for line in jg_map_lines if line.startswith(",COND_EXPR,")]
    assert len(conn_lines) > 0 and len(cond_lines) > 0
    for cl in conn_lines:
        assert len(cl.split(",")) == 6, f"CONNECTION row must be 6 columns: {cl}"
    i2c_out_idx = next(i for i, line in enumerate(jg_map_lines) if "conn_pad_i2c0_sda_f0_pin_i2c0_sda_o" in line)
    assert jg_map_lines[i2c_out_idx + 1].startswith(",COND_EXPR,")
    assert "u_pinmux_core_main.pin_i2c0_sda_o == 0" in jg_map_lines[i2c_out_idx + 1]

    # R2-3: jg_superlint.tcl emits clock -none and reset -none before check_superlint -extract
    jg_sl = (out_sample / "verify" / "jg_superlint.tcl").read_text(encoding="utf-8")
    assert "clock -none\nreset -none\ncheck_superlint -extract" in jg_sl

    # R2-5 & R2-6: flip_chip bump callback unpacks 4 args (bump_name net_name x y) and guards ANA_DIRECT PHY bumps
    fc_spec = _make_demo(tmp_path, "fc.xlsx")
    wb = openpyxl.load_workbook(fc_spec)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "pkg_style":
            ws_g.cell(r, 2, "flip_chip")
    ws_p = wb["01_PinList"]
    for r in range(2, ws_p.max_row + 1):
        ws_p.cell(r, 7, f"{r * 10},100")
    wb.save(fc_spec)
    wb.close()

    out_fc = tmp_path / "out_fc"
    r_fc = runner.invoke(
        main,
        ["gen", "--spec", str(fc_spec), "--tech", str(ASIC_TECH), "--out", str(out_fc), "--targets", "pnr", "--strict"],
    )
    assert r_fc.exit_code == 0, r_fc.output
    bump_tcl = (out_fc / "pnr" / "innovus_bump.tcl").read_text(encoding="utf-8")
    check_tcl = (out_fc / "pnr" / "innovus_check.tcl").read_text(encoding="utf-8")
    assert "PINMUX_SKIP_PHY_PORTS" in bump_tcl
    assert "PINMUX_SKIP_PHY_PORTS" in check_tcl
    assert "lassign $args bump_name net_name x y" in check_tcl

    if shutil.which("tclsh"):
        import re as _re

        db_lines: list[str] = [
            'set PINMUX_HIER_PREFIX ""',
            'set PINMUX_PADRING_INST "u_padring"',
            "set cell_db [dict create]",
            "set net_db [dict create]",
        ]
        for line in check_tcl.splitlines():
            mc = _re.match(r'^_pinmux_require cell "([^"]+)" \{([^}]+)\}$', line)
            if mc:
                inst = mc.group(1).replace("${PINMUX_HIER_PREFIX}", "").replace("${PINMUX_PADRING_INST}", "u_padring")
                db_lines.append(f'dict set cell_db "{inst}" "{mc.group(2)}"')
            mn = _re.match(r'^_pinmux_require net "([^"]+)" \{([^}]+)\}$', line)
            if mn:
                pin = mn.group(1).replace("${PINMUX_HIER_PREFIX}", "").replace("${PINMUX_PADRING_INST}", "u_padring")
                db_lines.append(f'dict set net_db "{pin}" "{mn.group(2)}"')

        drv = tmp_path / "test_fc_bump.tcl"
        drv.write_text(
            "\n".join(db_lines)
            + f"""
set assigned_nets [list]
set bump_db [dict create]
set bump_loc [dict create]
proc create_bump {{args}} {{
  global bump_db bump_loc
  set nm [lindex $args [expr {{[lsearch -exact $args "-name"] + 1}}]]
  set loc [lindex $args [expr {{[lsearch -exact $args "-location"] + 1}}]]
  dict set bump_db $nm ""
  dict set bump_loc $nm $loc
}}
proc assign_signal_to_bump {{args}} {{
  global bump_db assigned_nets
  set nm [lindex $args [expr {{[lsearch -exact $args "-bumps"] + 1}}]]
  set net [lindex $args [expr {{[lsearch -exact $args "-net"] + 1}}]]
  dict set bump_db $nm $net
  lappend assigned_nets $net
}}
set PINMUX_SKIP_PHY_PORTS 1
source "{out_fc / "pnr" / "innovus_bump.tcl"}"
if {{[lsearch -exact $assigned_nets "PAD_USB0_DP"] >= 0}} {{
  puts "PHY_BUMP_NOT_SKIPPED"
  exit 1
}}
proc get_db {{args}} {{
  global cell_db net_db bump_db bump_loc
  set a0 [lindex $args 0]
  set a1 [lindex $args 1]
  if {{$a0 eq "insts"}} {{ return [expr {{[dict exists $cell_db $a1] ? [list "INST:$a1"] : [list]}}] }}
  if {{$a0 eq "pins" || $a0 eq "pg_pins"}} {{ return [expr {{[dict exists $net_db $a1] ? [list "PIN:$a1"] : [list]}}] }}
  if {{$a0 eq "bumps"}} {{ return [expr {{[dict exists $bump_db $a1] ? [list "BUMP:$a1"] : [list]}}] }}
  if {{$a1 eq ".base_cell.name"}} {{ return [dict get $cell_db [string range $a0 5 end]] }}
  if {{$a1 eq ".net.name"}} {{
    if {{[string match "BUMP:*" $a0]}} {{ return [dict get $bump_db [string range $a0 5 end]] }}
    return [dict get $net_db [string range $a0 4 end]]
  }}
  if {{$a1 eq ".location"}} {{ return [dict get $bump_loc [string range $a0 5 end]] }}
  if {{$a1 eq ".place_status"}} {{ return "placed" }}
  return ""
}}
source "{out_fc / "pnr" / "innovus_check.tcl"}"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 999 999] ne "0"}} {{
  puts "BAD_COORD_NOT_REJECTED"
  exit 1
}}
puts "FC_BUMP_OK"
""",
            encoding="utf-8",
        )
        p_fc = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert p_fc.returncode == 0, p_fc.stdout + p_fc.stderr
        assert "FC_BUMP_OK" in p_fc.stdout


def test_flip_chip_bump_center_and_origin_offset(tmp_path: Path) -> None:
    """Verify Innovus .center/.bbox/.location cascade + fail-closed and ICC2 bump_origin_offset."""
    import re as _re

    runner = CliRunner()
    fc_spec = _make_demo(tmp_path, "fc_center.xlsx")
    wb = openpyxl.load_workbook(fc_spec)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "pkg_style":
            ws_g.cell(r, 2, "flip_chip")
    ws_p = wb["01_PinList"]
    uart_tx_coord = ""
    for r in range(2, ws_p.max_row + 1):
        coord = f"{340 if ws_p.cell(r, 2).value == 'PAD_UART0_TX' else r * 10},100"
        ws_p.cell(r, 7, coord)
        if ws_p.cell(r, 2).value == "PAD_UART0_TX":
            uart_tx_coord = coord
    wb.save(fc_spec)
    wb.close()
    assert uart_tx_coord == "340,100"

    # 1. Default bump_origin_offset [0, 0]: ICC2 preserves raw coordinates with no offset comment
    out_def = tmp_path / "out_def"
    r_def = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(fc_spec),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_def),
            "--targets",
            "pnr",
            "--strict",
        ],
    )
    assert r_def.exit_code == 0, r_def.output
    icc2_def = (out_def / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8")
    assert "Applying tech bump_origin_offset" not in icc2_def
    assert "create_bump -cell BUMP -name bump_pad_uart0_tx -origin {340 100}" in icc2_def

    # 2. Custom tech with bump_origin_offset [-20, -20] and fractional [-12.5, -12.5]
    base_tech = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    for tag, off, exp_origin in (
        ("off20", [-20, -20], "{320 80}"),
        ("off125", [-12.5, -12.5], "{327.5 87.5}"),
    ):
        t_obj = yaml.safe_load(yaml.safe_dump(base_tech))
        t_obj["bump_origin_offset"] = off
        t_path = tmp_path / f"tech_{tag}.yaml"
        t_path.write_text(yaml.safe_dump(t_obj, sort_keys=False), encoding="utf-8")
        out_off = tmp_path / f"out_{tag}"
        r_off = runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(fc_spec),
                "--tech",
                str(t_path),
                "--out",
                str(out_off),
                "--targets",
                "pnr",
                "--strict",
            ],
        )
        assert r_off.exit_code == 0, r_off.output
        inv_bump = (out_off / "pnr" / "innovus_bump.tcl").read_text(encoding="utf-8")
        inv_chk = (out_off / "pnr" / "innovus_check.tcl").read_text(encoding="utf-8")
        icc2_off = (out_off / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8")
        assert "create_bump -cell BUMP -name bump_pad_uart0_tx -location {340 100}" in inv_bump
        assert "_pinmux_require bump {bump_pad_uart0_tx} {PAD_UART0_TX} {340} {100}" in inv_chk
        assert "Applying tech bump_origin_offset=" in icc2_off
        assert f"create_bump -cell BUMP -name bump_pad_uart0_tx -origin {exp_origin}" in icc2_off

    # 3. Tclsh verification of .center -> .bbox -> .location cascade and fail-closed behavior
    if shutil.which("tclsh"):
        check_tcl = (out_def / "pnr" / "innovus_check.tcl").read_text(encoding="utf-8")
        db_lines: list[str] = [
            'set PINMUX_HIER_PREFIX ""',
            'set PINMUX_PADRING_INST "u_padring"',
            "set cell_db [dict create]",
            "set net_db [dict create]",
        ]
        for line in check_tcl.splitlines():
            mc = _re.match(r'^_pinmux_require cell "([^"]+)" \{([^}]+)\}$', line)
            if mc:
                inst = mc.group(1).replace("${PINMUX_HIER_PREFIX}", "").replace("${PINMUX_PADRING_INST}", "u_padring")
                db_lines.append(f'dict set cell_db "{inst}" "{mc.group(2)}"')
            mn = _re.match(r'^_pinmux_require net "([^"]+)" \{([^}]+)\}$', line)
            if mn:
                pin = mn.group(1).replace("${PINMUX_HIER_PREFIX}", "").replace("${PINMUX_PADRING_INST}", "u_padring")
                db_lines.append(f'dict set net_db "{pin}" "{mn.group(2)}"')

        drv = tmp_path / "test_bump_modes.tcl"
        drv.write_text(
            "\n".join(db_lines)
            + f"""
set bump_db [dict create]
set bump_ctr [dict create]
set mode "center_over_loc"
proc create_bump {{args}} {{
  global bump_db bump_ctr
  set nm [lindex $args [expr {{[lsearch -exact $args "-name"] + 1}}]]
  set loc [lindex $args [expr {{[lsearch -exact $args "-location"] + 1}}]]
  dict set bump_db $nm ""
  dict set bump_ctr $nm $loc
}}
proc assign_signal_to_bump {{args}} {{
  global bump_db
  set nm [lindex $args [expr {{[lsearch -exact $args "-bumps"] + 1}}]]
  set net [lindex $args [expr {{[lsearch -exact $args "-net"] + 1}}]]
  dict set bump_db $nm $net
}}
set PINMUX_SKIP_PHY_PORTS 1
source "{out_def / "pnr" / "innovus_bump.tcl"}"

proc get_db {{args}} {{
  global cell_db net_db bump_db bump_ctr mode
  set a0 [lindex $args 0]
  set a1 [lindex $args 1]
  if {{$a0 eq "insts"}} {{ return [expr {{[dict exists $cell_db $a1] ? [list "INST:$a1"] : [list]}}] }}
  if {{$a0 eq "pins" || $a0 eq "pg_pins"}} {{ return [expr {{[dict exists $net_db $a1] ? [list "PIN:$a1"] : [list]}}] }}
  if {{$a0 eq "bumps"}} {{ return [expr {{[dict exists $bump_db $a1] ? [list "BUMP:$a1"] : [list]}}] }}
  if {{$a1 eq ".base_cell.name"}} {{ return [dict get $cell_db [string range $a0 5 end]] }}
  if {{$a1 eq ".place_status"}} {{ return "placed" }}
  if {{$a1 eq ".net.name"}} {{
    if {{[string match "BUMP:*" $a0]}} {{ return [dict get $bump_db [string range $a0 5 end]] }}
    return [dict get $net_db [string range $a0 4 end]]
  }}
  set bnm [string range $a0 5 end]
  lassign [dict get $bump_ctr $bnm] cx cy
  if {{$mode eq "center_over_loc"}} {{
    if {{$a1 eq ".center"}} {{ return [list [list $cx $cy]] }}
    if {{$a1 eq ".location"}} {{ return [list [expr {{$cx - 20}}] [expr {{$cy - 20}}]] }}
    return ""
  }}
  if {{$mode eq "center_shifted"}} {{
    if {{$a1 eq ".center"}} {{ return [list [expr {{$cx - 20}}] [expr {{$cy - 20}}]] }}
    return ""
  }}
  if {{$mode eq "bbox_flat"}} {{
    if {{$a1 eq ".center"}} {{ error "no .center attr" }}
    if {{$a1 eq ".bbox"}} {{ return [list [list [expr {{$cx - 20}}] [expr {{$cy - 20}}] [expr {{$cx + 20}}] [expr {{$cy + 20}}]]] }}
    return ""
  }}
  if {{$mode eq "bbox_nested"}} {{
    if {{$a1 eq ".center"}} {{ return [list "" ""] }}
    if {{$a1 eq ".bbox"}} {{ return [list [list [list [expr {{$cx - 20}}] [expr {{$cy - 20}}]] [list [expr {{$cx + 20}}] [expr {{$cy + 20}}]]]] }}
    return ""
  }}
  if {{$mode eq "loc_fallback"}} {{
    if {{$a1 eq ".location"}} {{ return [list $cx $cy] }}
    return ""
  }}
  if {{$mode eq "all_empty"}} {{
    return ""
  }}
  if {{$mode eq "non_numeric"}} {{
    if {{$a1 eq ".location"}} {{ return [list "bad" "coord"] }}
    return ""
  }}
  return ""
}}

# Mode 1: Stylus .center={{cx cy}} wins over .location={{cx-20 cy-20}}
source "{out_def / "pnr" / "innovus_check.tcl"}"

# Shifted .center must be rejected
set mode "center_shifted"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 340 100] ne "0"}} {{ puts "SHIFTED_CENTER_PASS"; exit 1 }}

# Mode 2: .bbox flat {{{{x0 y0 x1 y1}}}} midpoint fallback
set mode "bbox_flat"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 340 100] ne "1"}} {{ puts "BBOX_FLAT_FAIL"; exit 1 }}

# Mode 3: .bbox nested {{{{x0 y0}} {{x1 y1}}}} midpoint fallback
set mode "bbox_nested"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 340 100] ne "1"}} {{ puts "BBOX_NESTED_FAIL"; exit 1 }}

# Mode 4: .location fallback when .center and .bbox are empty
set mode "loc_fallback"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 340 100] ne "1"}} {{ puts "LOC_FALLBACK_FAIL"; exit 1 }}

# Mode 5: Fail-closed when all coordinate queries are empty or non-numeric
set mode "all_empty"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 340 100] ne "0"}} {{ puts "FAIL_OPEN_EMPTY"; exit 1 }}
set mode "non_numeric"
if {{[pinmux_verify bump bump_pad_uart0_tx PAD_UART0_TX 340 100] ne "0"}} {{ puts "FAIL_OPEN_NON_NUM"; exit 1 }}

puts "BUMP_SIGNOFF_ALL_OK"
""",
            encoding="utf-8",
        )
        p_bm = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert p_bm.returncode == 0, p_bm.stdout + p_bm.stderr
        assert "BUMP_SIGNOFF_ALL_OK" in p_bm.stdout
