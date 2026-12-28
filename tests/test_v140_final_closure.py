"""Final closure regression tests for pinmux_gen v1.4.0 (P0-1, P1-1..P1-10, P2-1..P2-6)."""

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
from pinmux_gen.csr_adapter import emit_csr_rdl
from pinmux_gen.elaborator import elaborate_design
from pinmux_gen.emitters.html import emit_html
from pinmux_gen.emitters.pkg_pcb import emit_pkg_pcb
from pinmux_gen.emitters.pnr import emit_pnr
from pinmux_gen.emitters.rtl import emit_rtl
from pinmux_gen.emitters.sw import emit_sw
from pinmux_gen.emitters.upf import emit_upf
from pinmux_gen.emitters.verify import emit_verify
from pinmux_gen.emitters.wrappers import _emit_ref_top, _Port, _split_aon_port, emit_wrappers
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.pkg_diff import diff_package
from pinmux_gen.spec_diff import diff_specs
from pinmux_gen.template_gen import generate_excel_template
from pinmux_gen.yaml_spec import excel_to_yaml
from tests._stubs import STUBS_SV

REPO_ROOT = Path(__file__).resolve().parent.parent
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"


def _make_demo(tmp_path: Path, name: str = "demo.xlsx") -> Path:
    return generate_excel_template(ASIC_TECH, tmp_path / name, with_examples=True, overwrite=True)


def _write_64bit_reg_layout(path: Path) -> Path:
    base = yaml.safe_load((REPO_ROOT / "config" / "reg_layout.yaml").read_text(encoding="utf-8"))
    base["reg_width"] = 64
    base["addr_step"] = 8
    path.write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")
    return path


def test_p0_1_ref_top_in_out_pad_names_and_port_conflict(tmp_path: Path) -> None:
    """P0-1: Pads containing '_in_' or '_out_' wire cleanly through pinmux_ret_aon in pinmux_ref_top.sv."""
    assert _split_aon_port("pad_clk_out_0_in_o", "_in_") == ("pad_clk_out_0", "o")
    assert _split_aon_port("pad_clk_out_0_out_o", "_out_") == ("pad_clk_out_0", "o")
    assert _split_aon_port("pad_adc_in_0_in_hold_en", "_in_") == ("pad_adc_in_0", "hold_en")
    assert _split_aon_port("pad_adc_in_0_out_virt_od_en", "_out_") == ("pad_adc_in_0", "virt_od_en")
    assert _split_aon_port("pmu_save_main", "_in_") is None
    assert _split_aon_port("pmu_save_in_o", "_in_", {"pad_a"}) is None

    spec_yaml = tmp_path / "in_out_pads.yaml"
    spec_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: aon_split_soc
  split_by_domain: true
  aon_domains: [AON]
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: CLK_OUT0
    owner_ip: crg
    dir: O
    is_clock: true
  - signal_name: ADC_DIG_IN0
    owner_ip: adc0
    dir: I
    idle_val: 0
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0
    cell_type: POC_1V8
  - ring_order: 4
    pad_name: PAD_CLK_OUT_0
    pad_kind: DIGITAL
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 0
    rst_oe: 1
    sleep_mode: KEEP
    hold_ctrl: main_pad_hold
    funcs: [CLK_OUT0]
  - ring_order: 5
    pad_name: PAD_ADC_IN_0
    pad_kind: DIGITAL
    ball_no: A2
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    sleep_mode: KEEP
    hold_ctrl: main_pad_hold
    funcs: [ADC_DIG_IN0]
""",
        encoding="utf-8",
    )

    ir = parse_spec(spec_yaml, ASIC_TECH)
    res = lint_ir(ir)
    assert not res.errors, [e.format_line() for e in res.errors]

    out = tmp_path / "out"
    rtl_files = emit_rtl(ir, out)
    wrap_arts = emit_wrappers(ir, out)
    ref_txt = (out / wrap_arts["ref_top"]).read_text(encoding="utf-8")
    assert ".pad_clk_out_0_in_o(" in ref_txt
    assert ".pad_clk_out_0_out_o(pad_clk_out_0_pad_o_post_aon)" in ref_txt
    assert ".pad_adc_in_0_in_o(" in ref_txt
    assert ".pad_adc_in_0_out_o(pad_adc_in_0_pad_o_post_aon)" in ref_txt
    assert "pad_clk_pad_0" not in ref_txt
    assert "pad_adc_pad_0" not in ref_txt

    # Conflicting external port width/direction in _emit_ref_top must raise ValueError
    with pytest.raises(ValueError, match="Conflicting top-level port"):
        _emit_ref_top(
            ir,
            [("pinmux_core_a", [_Port("input", "logic", "", "shared_sig")])],
            [("dft_pad_bypass_a", [])],
            None,
            "padring_asic",
            [_Port("input", "logic", "[3:0]", "shared_sig")],
        )

    if shutil.which("verilator"):
        stubs = tmp_path / "stubs.sv"
        stubs.write_text(STUBS_SV, encoding="utf-8")
        vlt = tmp_path / "stubs.vlt"
        vlt.write_text(
            "`verilator_config\n"
            'lint_off -rule UNUSEDSIGNAL -file "*/stubs.sv"\n'
            'lint_off -rule UNDRIVEN -file "*/stubs.sv"\n'
            'lint_off -rule DECLFILENAME -file "*/stubs.sv"\n',
            encoding="utf-8",
        )
        vp = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-Wno-TIMESCALEMOD",
                "-Wno-MULTITOP",
                "--top-module",
                "pinmux_ref_top",
                str(vlt),
                str(stubs),
                *map(str, rtl_files),
                str(out / wrap_arts["ref_top"]),
            ],
            capture_output=True,
            text=True,
        )
        assert vp.returncode == 0, vp.stdout + vp.stderr


def test_p1_1_numeric_ext_max_voltage(tmp_path: Path) -> None:
    """P1-1: Ext_Max_Voltage compares numerically (low voltage passes, over-tolerance fails, bad format errors)."""
    spec = _make_demo(tmp_path, "volt.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws = wb["01_PinList"]
    hdrs = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    ext_col = len(hdrs) + 1
    ws.cell(1, ext_col, "Ext_Max_Voltage")
    for r in range(2, ws.max_row + 1):
        nm = ws.cell(r, 2).value
        if nm == "PAD_UART0_TX":
            ws.cell(r, ext_col, "1.2V")  # < 1.8V on non-fail-safe -> OK
        elif nm == "PAD_I2C0_SCL":
            ws.cell(r, ext_col, "3.3V")  # == 3.3V_TOL on fail-safe -> OK
        elif nm == "PAD_I2C0_SDA":
            ws.cell(r, ext_col, "5.0V")  # > 3.3V_TOL -> E_EXT_VOLTAGE_UNSAFE
        elif nm == "PAD_UART0_RX":
            ws.cell(r, ext_col, "badV")  # invalid format -> E_ENUM_INVALID
    wb.save(spec)
    wb.close()

    res = lint_ir(parse_spec(spec, ASIC_TECH))
    errs = [(e.code, e.location) for e in res.errors]
    assert not any(c == "E_EXT_VOLTAGE_UNSAFE" and "PAD_UART0_TX" in loc for c, loc in errs)
    assert not any(c == "E_EXT_VOLTAGE_UNSAFE" and "PAD_I2C0_SCL" in loc for c, loc in errs)
    assert any(c == "E_EXT_VOLTAGE_UNSAFE" and "PAD_I2C0_SDA" in loc for c, loc in errs)
    assert any(c == "E_ENUM_INVALID" and "PAD_UART0_RX" in loc for c, loc in errs)


def test_p1_2_pack_cross_domain_and_aon_reserved_port_collision(tmp_path: Path) -> None:
    """P1-2: Cross-domain Port_Style=pack triggers E_PACK_CROSS_DOMAIN; Hold_Ctrl=clk/rst_n triggers E_IDENT_COLLISION."""
    spec_yaml = tmp_path / "p1_2.yaml"
    spec_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: p12_soc
  split_by_domain: true
  aon_domains: [AON]
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: GPIO0[*]
    owner_ip: gpio0
    dir: IO
    idle_val: 0
    port_style: pack
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0
    cell_type: POC_1V8
  - ring_order: 4
    pad_name: PAD_G0
    pad_kind: DIGITAL
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: AON
    csr_group: AON
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: ["GPIO0[0]"]
  - ring_order: 5
    pad_name: PAD_G1
    pad_kind: DIGITAL
    ball_no: A2
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    sleep_mode: KEEP
    hold_ctrl: clk
    funcs: ["GPIO0[1]"]
""",
        encoding="utf-8",
    )

    res = lint_ir(parse_spec(spec_yaml, ASIC_TECH))
    assert "E_PACK_CROSS_DOMAIN" in {e.code for e in res.errors}

    # Separate clean spec where only Hold_Ctrl=clk collides with pinmux_ret_aon reserved port
    spec_clk = tmp_path / "p1_2_clk.yaml"
    spec_clk.write_text(
        spec_yaml.read_text(encoding="utf-8").replace("port_style: pack", "port_style: expand"),
        encoding="utf-8",
    )
    res_clk = lint_ir(parse_spec(spec_clk, ASIC_TECH))
    assert "E_IDENT_COLLISION" in {e.code for e in res_clk.errors}


def test_p1_3_spec_diff_parse_errors_and_full_dimensions(tmp_path: Path) -> None:
    """P1-3: diff_specs rejects parse_errors, detects new IN_MUX/reset/oe_pol/global/timing changes, and escapes '|'."""
    old_spec = _make_demo(tmp_path, "old.xlsx")
    bad_spec = _make_demo(tmp_path, "bad.xlsx")
    wb_bad = openpyxl.load_workbook(bad_spec)
    ws_p = wb_bad["01_PinList"]
    hdrs = [ws_p.cell(1, c).value for c in range(1, ws_p.max_column + 1)]
    ws_p.cell(2, hdrs.index("Reg_Offset") + 1, "not_an_int")
    wb_bad.save(bad_spec)
    wb_bad.close()

    with pytest.raises(ValueError, match="Failed to parse new spec"):
        diff_specs(old_spec, bad_spec, ASIC_TECH)

    new_spec = _make_demo(tmp_path, "new.xlsx")
    wb_new = openpyxl.load_workbook(new_spec)
    ws_g = wb_new["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "pkg_style":
            ws_g.cell(r, 2, "wire_bond_staggered")
    ws_p2 = wb_new["01_PinList"]
    p_hdrs = [ws_p2.cell(1, c).value for c in range(1, ws_p2.max_column + 1)]
    for r in range(2, ws_p2.max_row + 1):
        if ws_p2.cell(r, 2).value == "PAD_UART0_TX":
            ws_p2.cell(r, p_hdrs.index("Rst_Pull") + 1, "PD")
            ws_p2.cell(r, p_hdrs.index("Rst_IE") + 1, 1)
    ws_s = wb_new["02_SignalAttr"]
    s_hdrs = [ws_s.cell(1, c).value for c in range(1, ws_s.max_column + 1)]
    for r in range(2, ws_s.max_row + 1):
        if ws_s.cell(r, 1).value == "GPIO0[*]":
            ws_s.cell(r, s_hdrs.index("OE_Pol") + 1, "low")
    ws_dm = wb_new["03_DftModes"]
    ws_dm.cell(2, 3, "dft_iddq_mode | dft_extra")
    ws_tm = wb_new["06_TimingModes"]
    ws_tm.append(["func_extra", "PAD_UART0_TX", "0", "", "extra"])
    wb_new.save(new_spec)
    wb_new.close()

    rep = diff_specs(old_spec, new_spec, ASIC_TECH)
    fields_seen = {(c.subject, c.field) for c in [*rep.abi_breaking, *rep.rtl_interface, *rep.physical_lp]}
    assert ("global", "pkg_style") in fields_seen
    assert ("PAD_UART0_TX", "rst_pull") in fields_seen
    assert ("PAD_UART0_TX", "rst_ie") in fields_seen
    assert ("signal:GPIO0[0]", "oe_pol") in fields_seen
    assert ("timing:func_extra/PAD_UART0_TX", "lock") in fields_seen
    md = rep.format_markdown()
    assert r"dft_iddq_mode \| dft_extra" in md


def test_p1_4_mode_entry_prunes_oe_ovr_and_ana_en(tmp_path: Path) -> None:
    """P1-4: MODE_ENTRY prunes IE_OVR_*, OE_OVR_*, and ANA_EN across WARL, RDL, and RTL."""
    spec_yaml = tmp_path / "me_ana.yaml"
    spec_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: me_soc
  split_by_domain: true
  aon_domains: [AON]
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_AON
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: TEST_MODE_IN
    owner_ip: sys
    dir: I
    idle_val: 0
dft_modes:
  - mode_name: SCAN
    priority: 80
    enable_expr: dft_scan_mode
    unused_pad_policy: OE0_IE0_KEEP_PULL
    force_ana_off: true
dft_pin_maps:
  - mode_name: SCAN
    pad_name: PAD_ME_ANA
    dft_role: MODE_ENTRY
    dft_sig: mode_entry_pin
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0
    cell_type: POC_1V8
  - ring_order: 4
    pad_name: PAD_ME_ANA
    pad_kind: ANA_MIXED
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: AON
    csr_group: AON
    io_voltage: 1.8V
    cell_type: GPIO_ANA_SW_1V8
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    analog_sig: adc_me_ch
    rst_ana_en: 0
    funcs: [TEST_MODE_IN]
""",
        encoding="utf-8",
    )

    ir = parse_spec(spec_yaml, ASIC_TECH)
    res = lint_ir(ir)
    assert not res.errors, [e.format_line() for e in res.errors]

    design = elaborate_design(ir)
    wf = dict(design.pad_by_name["PAD_ME_ANA"].warl_fields)
    for fld in ("ie_ovr_en", "ie_ovr_val", "oe_ovr_en", "oe_ovr_val", "ana_en"):
        assert fld not in wf, f"{fld} should be pruned on MODE_ENTRY"

    out = tmp_path / "out_me"
    emit_rtl(design, out)
    emit_csr_rdl(design, out)
    core_sv = (out / "rtl" / "pinmux_core_aon.sv").read_text(encoding="utf-8")
    assert "cfg_pad_me_ana_oe_ovr_en" not in core_sv
    assert "cfg_pad_me_ana_ana_en" not in core_sv
    assert "assign pad_me_ana_core_oe = 1'b0;" in core_sv
    assert re.search(r"assign\s+pad_me_ana_core_ana_en\s*=\s*1'b0;", core_sv)
    rdl_txt = (out / "csr" / "pinmux_csr_aon.rdl").read_text(encoding="utf-8")
    assert "oe_ovr_en" not in rdl_txt.lower()
    assert "ana_en" not in rdl_txt.lower()


def test_p1_5_pkg_diff_missing_ball_no_and_pull_ports_nc(tmp_path: Path) -> None:
    """P1-5: diff_package rejects missing Ball_No column and honors pull_ports for NC pads."""
    spec = _make_demo(tmp_path, "pkg.xlsx")
    bad_csv = tmp_path / "no_ball.csv"
    with bad_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Pad_Name", "Side"])
        w.writerow(["PAD_UART0_TX", "N"])
    res_bad = diff_package(spec, bad_csv, ASIC_TECH)
    assert any("Ball_No" in e.message for e in res_bad.errors)

    # Custom tech with pull_ports only (no pull_en/pull_sel)
    tech_data = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    tech_data["io_cells"]["GPIO_PULL_PORTS"] = {
        "module": "IO_PULL_PORTS",
        "category": "digital_bi",
        "voltages": ["1.8V"],
        "ports": {
            "pad": "PAD",
            "i": "I",
            "c": "C",
            "oe": {"name": "OEN", "active": "low"},
            "ie": {"name": "IE", "active": "high"},
            "pull_ports": ["PU", "PD"],
            "ds": {"name": "DS", "width": 2},
            "smt": {"name": "SMT", "active": "high"},
            "sr": {"name": "SR", "active": "high"},
        },
        "encode": {
            "pull": {"NONE": "2'b00", "PU": "2'b01", "PD": "2'b10"},
            "ds": {"2mA": "2'b00", "4mA": "2'b01", "8mA": "2'b10", "12mA": "2'b11"},
        },
    }
    tech_yaml = tmp_path / "pull_ports_tech.yaml"
    tech_yaml.write_text(yaml.safe_dump(tech_data, sort_keys=False), encoding="utf-8")

    spec_yaml = tmp_path / "pp_nc.yaml"
    spec_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: pp_soc
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: SIG0
    owner_ip: ip0
    dir: IO
    idle_val: 0
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_PP
    pad_kind: DIGITAL
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_PULL_PORTS
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [SIG0]
""",
        encoding="utf-8",
    )
    ret_csv = tmp_path / "ret_nc.csv"
    with ret_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Pad_Name", "Ball_No"])
        w.writerow(["PAD_VDD0", "P1"])
        w.writerow(["PAD_VSS0", "P2"])
        w.writerow(["PAD_PP", "NC"])
    res_ok = diff_package(spec_yaml, ret_csv, tech_yaml)
    assert not res_ok.errors, res_ok.errors

    # Negative check: cell without hardware pull changed to NC with Rst_IE=1 must fail anti-floating check
    tech_data["io_cells"]["GPIO_NO_PULL"] = {
        "module": "IO_NO_PULL",
        "category": "digital_bi",
        "voltages": ["1.8V"],
        "ports": {
            "pad": "PAD",
            "i": "I",
            "c": "C",
            "oe": {"name": "OEN", "active": "low"},
            "ie": {"name": "IE", "active": "high"},
            "ds": {"name": "DS", "width": 2},
        },
        "encode": {"ds": {"2mA": "2'b00", "4mA": "2'b01", "8mA": "2'b10", "12mA": "2'b11"}},
    }
    tech_yaml.write_text(yaml.safe_dump(tech_data, sort_keys=False), encoding="utf-8")
    spec_nopull = tmp_path / "nopull_nc.yaml"
    spec_nopull.write_text(
        spec_yaml.read_text(encoding="utf-8")
        .replace("cell_type: GPIO_PULL_PORTS", "cell_type: GPIO_NO_PULL")
        .replace("rst_pull: PD", "rst_pull: NONE"),
        encoding="utf-8",
    )
    res_np = diff_package(spec_nopull, ret_csv, tech_yaml)
    assert any("floating" in e.message.lower() for e in res_np.errors), res_np.errors


def test_p1_6_yaml_spec_64bit_reg_layout_lf_and_dup_headers(tmp_path: Path) -> None:
    """P1-6: excel2yaml uses LF-only, omits reg_addr_step when absent (allowing 64-bit layout), and rejects dup headers."""
    spec = _make_demo(tmp_path, "orig.xlsx")
    # Remove reg_addr_step row from 00_Global so 64-bit reg_layout.addr_step=8 takes effect
    wb = openpyxl.load_workbook(spec)
    ws_g = wb["00_Global"]
    for r in range(ws_g.max_row, 1, -1):
        if ws_g.cell(r, 1).value == "reg_addr_step":
            ws_g.delete_rows(r, 1)
    wb.save(spec)
    wb.close()

    y_path = tmp_path / "out.yaml"
    excel_to_yaml(spec, y_path)
    raw_bytes = y_path.read_bytes()
    assert b"\r\n" not in raw_bytes

    rl64 = _write_64bit_reg_layout(tmp_path / "reg_layout_64.yaml")
    ir64 = parse_spec(y_path, ASIC_TECH, rl64)
    assert ir64.global_cfg.reg_addr_step == 8
    res64 = lint_ir(ir64)
    assert not res64.errors, [e.format_line() for e in res64.errors]

    # Duplicate header in 01_PinList -> ValueError
    dup_xlsx = _make_demo(tmp_path, "dup.xlsx")
    wb_d = openpyxl.load_workbook(dup_xlsx)
    ws_p = wb_d["01_PinList"]
    ws_p.cell(1, ws_p.max_column + 1, "Pad_Name")
    wb_d.save(dup_xlsx)
    wb_d.close()
    with pytest.raises(ValueError, match="Duplicate header 'Pad_Name'"):
        excel_to_yaml(dup_xlsx, tmp_path / "dup.yaml")


def test_p1_7_sw_64bit_multi_group_scenarios_and_dtsi_keeper_alt_inmux(tmp_path: Path) -> None:
    """P1-7: 64-bit SW header uses ULL masks & per-scenario tables; DTSI emits bias-bus-hold & alt IN_MUX nodes."""
    spec = _make_demo(tmp_path, "sw64.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws_g = wb["00_Global"]
    for r in range(ws_g.max_row, 1, -1):
        if ws_g.cell(r, 1).value == "reg_addr_step":
            ws_g.delete_rows(r, 1)
    ws_p = wb["01_PinList"]
    hdrs = [ws_p.cell(1, c).value for c in range(1, ws_p.max_column + 1)]
    for r in range(2, ws_p.max_row + 1):
        if ws_p.cell(r, 2).value == "PAD_UART0_TX":
            ws_p.cell(r, hdrs.index("Rst_Pull") + 1, "KEEPER")
    wb.save(spec)
    wb.close()

    tech_keeper = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    tech_keeper["io_cells"]["GPIO_1V8_BI"]["encode"]["pull"]["KEEPER"] = "2'b11"
    tech_k_path = tmp_path / "tech_keeper.yaml"
    tech_k_path.write_text(yaml.safe_dump(tech_keeper, sort_keys=False), encoding="utf-8")

    rl64 = _write_64bit_reg_layout(tmp_path / "rl64.yaml")
    ir = parse_spec(spec, tech_k_path, rl64)
    assert not lint_ir(ir).errors

    out = tmp_path / "out_sw64"
    sw_arts = emit_sw(ir, out)
    h_txt = (out / sw_arts["c_header"]).read_text(encoding="utf-8")
    dtsi_txt = (out / sw_arts["dtsi"]).read_text(encoding="utf-8")

    assert "0x000000000000000FULL" in h_txt
    assert "SOC_TOP_CSR_GROUP_MAIN_NS" in h_txt
    assert "soc_top_scen_func_qspi_boot_table" in h_txt
    assert "bias-bus-hold;" in dtsi_txt
    assert re.search(r"uart0_alt_pad_gpio1_2_uart0_rx:", dtsi_txt)

    # Same pad carrying 2 non-default IN_MUX signals of the same Owner_IP must emit distinct DTS labels
    multi_alt_yaml = tmp_path / "multi_alt.yaml"
    multi_alt_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: malt_soc
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: UART0_RX
    owner_ip: uart0
    dir: I
    idle_val: 1
  - signal_name: UART0_CTS
    owner_ip: uart0
    dir: I
    idle_val: 1
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0
    cell_type: POC_1V8
  - ring_order: 4
    pad_name: PAD_DEF_RX
    pad_kind: DIGITAL
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PU
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [UART0_RX]
  - ring_order: 5
    pad_name: PAD_DEF_CTS
    pad_kind: DIGITAL
    ball_no: A2
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PU
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [UART0_CTS]
  - ring_order: 6
    pad_name: PAD_ALT
    pad_kind: DIGITAL
    ball_no: A3
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PU
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [UART0_RX, UART0_CTS]
""",
        encoding="utf-8",
    )
    ir_ma = parse_spec(multi_alt_yaml, ASIC_TECH)
    assert not lint_ir(ir_ma).errors
    sw_ma = emit_sw(ir_ma, tmp_path / "out_ma")
    dtsi_ma = (tmp_path / "out_ma" / sw_ma["dtsi"]).read_text(encoding="utf-8")
    assert "uart0_alt_pad_alt_uart0_rx: uart0-alt-pad-alt-uart0-rx {" in dtsi_ma
    assert "uart0_alt_pad_alt_uart0_cts: uart0-alt-pad-alt-uart0-cts {" in dtsi_ma

    if shutil.which("gcc"):
        c_test = tmp_path / "chk64.c"
        c_test.write_text(
            f'#include "{out / sw_arts["c_header"]}"\n'
            "int main(void) { return (int)sizeof(soc_top_scen_func_qspi_boot_table) > 0 ? 0 : 1; }\n",
            encoding="utf-8",
        )
        p_gcc = subprocess.run(
            ["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-pedantic", "-fsyntax-only", str(c_test)],
            capture_output=True,
            text=True,
        )
        assert p_gcc.returncode == 0, p_gcc.stdout + p_gcc.stderr


def test_p1_8_jg_conn_emulate_rte_pri_order_and_port_hook(tmp_path: Path) -> None:
    """P1-8: jg_conn_map covers emulate_rte & PRI_ORDER; port_hook skips DFT rules; JG defaults to pinmux_ref_top."""
    # 1. FPGA + --csr-tech ASIC -> emulate_rte pads include in_hold_en == 0 in jg_conn_map.csv
    spec = _make_demo(tmp_path, "fpga_jg.xlsx")
    ir_fpga = parse_spec(spec, FPGA_TECH, None, ASIC_TECH)
    out_fpga = tmp_path / "out_fpga"
    ver_fpga = emit_verify(ir_fpga, out_fpga)
    jg_map_fpga = (out_fpga / ver_fpga["jg_conn_map"]).read_text(encoding="utf-8")
    assert "u_pinmux_ret_aon.pad_uart0_tx_in_hold_en == 0" in jg_map_fpga
    fpv_txt = (out_fpga / ver_fpga["jg_fpv"]).read_text(encoding="utf-8")
    sl_txt = (out_fpga / ver_fpga["jg_superlint"]).read_text(encoding="utf-8")
    assert '"pinmux_ref_top"' in fpv_txt and "PINMUX_WRAPPERS_DIR" in fpv_txt
    assert '"pinmux_ref_top"' in sl_txt and "PINMUX_WRAPPERS_DIR" in sl_txt

    # 2. port_hook omits DFT rules in jg_conn_map.csv
    wb = openpyxl.load_workbook(spec)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "dft_bypass_gen":
            ws_g.cell(r, 2, "port_hook")
    wb.save(spec)
    wb.close()
    ir_ph = parse_spec(spec, ASIC_TECH)
    out_ph = tmp_path / "out_ph"
    ver_ph = emit_verify(ir_ph, out_ph)
    jg_ph_txt = (out_ph / ver_ph["jg_conn_map"]).read_text(encoding="utf-8")
    assert ",dft_" not in jg_ph_txt and "conn_dft_" not in jg_ph_txt
    assert "port_hook" in (out_ph / ver_ph["jg_conn"]).read_text(encoding="utf-8")

    # 3. PRI_ORDER passthrough higher-priority source -> ie_ovr suppression in jg_conn_map.csv
    pri_yaml = tmp_path / "pri.yaml"
    pri_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: pri_soc
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: PRI_IN
    owner_ip: ip0
    dir: I
    idle_val: 1
    multi_src_mode: PRI_ORDER
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0
    cell_type: POC_1V8
  - ring_order: 4
    pad_name: PAD_P0
    pad_kind: DIGITAL
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [PRI_IN]
  - ring_order: 5
    pad_name: PAD_P1
    pad_kind: DIGITAL
    ball_no: A2
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [PRI_IN]
""",
        encoding="utf-8",
    )
    ir_pri = parse_spec(pri_yaml, ASIC_TECH)
    out_pri = tmp_path / "out_pri"
    ver_pri = emit_verify(ir_pri, out_pri)
    pri_csv = (out_pri / ver_pri["jg_conn_map"]).read_text(encoding="utf-8")
    assert "u_pinmux_core_main.cfg_pad_p0_ie_ovr_en == 1 && u_pinmux_core_main.cfg_pad_p0_ie_ovr_val == 0" in pri_csv


def test_p1_9_icc2_flip_chip_phy_guard_and_p2_dual_pad_html_upf_hw_guide(tmp_path: Path) -> None:
    """P1-9 + P2-2..P2-5: ICC2 flip_chip guards ANA_DIRECT bumps; dual_pad secondary inherits HTML fields & skipped in UPF; hw_guide has Ext_Max_Voltage."""
    # 1. ICC2 flip_chip PINMUX_SKIP_PHY_PORTS guard
    fc_spec = _make_demo(tmp_path, "fc_icc2.xlsx")
    wb = openpyxl.load_workbook(fc_spec)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "pkg_style":
            ws_g.cell(r, 2, "flip_chip")
    ws_p = wb["01_PinList"]
    hdrs = [ws_p.cell(1, c).value for c in range(1, ws_p.max_column + 1)]
    ext_col = len(hdrs) + 1
    ws_p.cell(1, ext_col, "Ext_Max_Voltage")
    for r in range(2, ws_p.max_row + 1):
        ws_p.cell(r, 7, f"{r * 10},100")
        if ws_p.cell(r, 2).value == "PAD_I2C0_SCL":
            ws_p.cell(r, ext_col, "3.3V")
    wb.save(fc_spec)
    wb.close()

    ir_fc = parse_spec(fc_spec, ASIC_TECH)
    out_fc = tmp_path / "out_fc"
    emit_pnr(ir_fc, out_fc)
    emit_pkg_pcb(ir_fc, out_fc)
    icc2_txt = (out_fc / "pnr" / "icc2_io_place.tcl").read_text(encoding="utf-8")
    assert "PINMUX_SKIP_PHY_PORTS" in icc2_txt

    # P2-4: hw_pinout_guide.xlsx Voltage_OD_Analog includes Ext_Max_Voltage
    wb_g = openpyxl.load_workbook(out_fc / "pkg_pcb" / "hw_pinout_guide.xlsx")
    ws_v = wb_g["Voltage_OD_Analog"]
    v_hdrs = [ws_v.cell(1, c).value for c in range(1, ws_v.max_column + 1)]
    assert "Ext_Max_Voltage" in v_hdrs
    ext_idx = v_hdrs.index("Ext_Max_Voltage") + 1
    i2c_vals = [
        ws_v.cell(r, ext_idx).value for r in range(2, ws_v.max_row + 1) if ws_v.cell(r, 1).value == "PAD_I2C0_SCL"
    ]
    assert i2c_vals == ["3.3V"]
    wb_g.close()

    # 2. dual_pad secondary inherits HTML metadata & skipped in UPF section 4
    tech_data = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    tech_data["io_cells"]["ANA_DIFF_BI"] = {
        "module": "IO_ANA_DIFF_BI",
        "category": "mixed_ana",
        "voltages": ["1.8V"],
        "dual_pad": True,
        "ports": {
            "pad_p": "PADP",
            "pad_n": "PADN",
            "i": "I",
            "c": "C",
            "oe": {"name": "OEN", "active": "low"},
            "ie": {"name": "IE", "active": "high"},
            "ana_en": {"name": "ANA_EN", "active": "high"},
            "pull_en": {"name": "PE", "active": "high"},
            "pull_sel": {"name": "PS", "active": "high"},
            "ds": {"name": "DS", "width": 1},
        },
        "analog": {"aio_port": "AIO"},
        "encode": {"pull": {"NONE": "2'b00", "PU": "2'b01", "PD": "2'b10"}, "ds": {"2mA": "1'b0", "4mA": "1'b1"}},
    }
    dp_tech = tmp_path / "dp_tech.yaml"
    dp_tech.write_text(yaml.safe_dump(tech_data, sort_keys=False), encoding="utf-8")

    dp_yaml = tmp_path / "dp.yaml"
    dp_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: dp_soc
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: DIFF_CLK
    owner_ip: crg
    dir: I
    idle_val: 0
    is_clock: true
pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_DIFF_P
    pad_kind: ANA_MIXED
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: ANA_DIFF_BI
    rst_func: 0
    rst_pull: PD
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    analog_sig: diff_aio
    rst_ana_en: 0
    diff_pair: DP_CLK
    pad_role: P
    funcs: [DIFF_CLK]
  - ring_order: 4
    pad_name: PAD_DIFF_N
    pad_kind: ANA_MIXED
    ball_no: A2
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: ANA_DIFF_BI
    diff_pair: DP_CLK
    pad_role: N
""",
        encoding="utf-8",
    )
    ir_dp = parse_spec(dp_yaml, dp_tech)
    assert not lint_ir(ir_dp).errors
    out_dp = tmp_path / "out_dp"
    html_p = emit_html(ir_dp, out_dp)
    upf_p = emit_upf(ir_dp, out_dp)

    upf_txt = upf_p.read_text(encoding="utf-8")
    assert "ANA_MIXED PAD_DIFF_P" in upf_txt
    assert "ANA_MIXED PAD_DIFF_N" not in upf_txt

    m = re.search(
        r'<script id="pinmux-data" type="application/json">\s*(.*?)\s*</script>', html_p.read_text("utf-8"), re.S
    )
    assert m is not None
    payload = json.loads(m.group(1))
    by_pad = {p["pad_name"]: p for p in payload["pads"]}
    assert by_pad["PAD_DIFF_N"]["is_dual_pad_secondary"] is True
    assert by_pad["PAD_DIFF_N"]["rst_pull"] == "PD"
    assert by_pad["PAD_DIFF_N"]["csr"]["has_csr"] is True
    assert by_pad["PAD_DIFF_N"]["analog_sig"] == "diff_aio"


def test_p1_10_verilator_per_top_obj_dir_and_cli_smoke(tmp_path: Path) -> None:
    """P1-10: CLI --targets all --strict succeeds end-to-end with zero errors/warnings."""
    spec = _make_demo(tmp_path, "cli_demo.xlsx")
    out = tmp_path / "out_cli"
    r = CliRunner().invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out), "--targets", "all", "--strict"],
    )
    assert r.exit_code == 0, r.output
    assert (out / "wrappers" / "pinmux_ref_top.sv").is_file()
    assert (out / "sw" / "soc_top_pinmux.h").is_file()
    assert (out / "html" / "pinmux_viewer.html").is_file()
