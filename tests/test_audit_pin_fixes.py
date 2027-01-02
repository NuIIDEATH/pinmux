"""Regression tests for 2027-01-02 pinmux audit findings (PIN-01, PIN-02, PIN-03)."""

from __future__ import annotations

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
from pinmux_gen.elaborator import elaborate_design
from pinmux_gen.emitters.sdc import emit_sdc
from pinmux_gen.emitters.sw import emit_sw
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import generate_excel_template

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"


def _make_demo(tmp_path: Path, name: str = "demo.xlsx") -> Path:
    spec = tmp_path / name
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    return spec


def _parse_dtsi_states(dtsi_text: str) -> dict[str, list[tuple[str, str]]]:
    """Parse pinctrl state blocks from DTSI into {state_label: [(pad, func), ...]}."""
    states: dict[str, list[tuple[str, str]]] = {}
    cur_state: str | None = None
    cur_pad: str | None = None
    cur_func: str | None = None
    depth = 0
    for raw_line in dtsi_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("/*") or line.startswith("//") or line.startswith("*"):
            continue
        if depth == 1 and ":" in line and line.endswith("{"):
            cur_state = line.split(":", 1)[0].strip()
            states[cur_state] = []
        elif depth == 2 and line.endswith("{"):
            cur_pad = None
            cur_func = None
        elif depth == 3:
            m_p = re.match(r'^pins\s*=\s*"([^"]+)";$', line)
            m_f = re.match(r'^function\s*=\s*"([^"]+)";$', line)
            if m_p:
                cur_pad = m_p.group(1)
            if m_f:
                cur_func = m_f.group(1)

        opens = line.count("{")
        closes = line.count("}")
        if depth == 3 and closes > 0 and cur_state is not None and cur_pad is not None and cur_func is not None:
            states[cur_state].append((cur_pad, cur_func))
            cur_pad = None
            cur_func = None
        depth += opens - closes
        if depth == 1:
            cur_state = None
    return states


def _parse_c_scen_table(h_text: str, table_name: str) -> list[tuple[str, int, int, int, int]]:
    """Parse static const *_scen_<table>_table[...] rows -> [(grp_macro, offset, mask, val, is_in_mux)]."""
    m = re.search(rf"{re.escape(table_name)}\[\d+\]\s*=\s*\{{(.*?)\}};", h_text, re.S)
    assert m, f"Table '{table_name}' not found in generated C header"
    row_re = re.compile(
        r"\{\s*([A-Z0-9_]+)\s*,\s*0x([0-9A-Fa-f]+)U\s*,\s*0x([0-9A-Fa-f]+)(?:ULL|U)\s*,\s*0x([0-9A-Fa-f]+)(?:ULL|U)\s*,\s*(\d+)U\s*\}"
    )
    rows: list[tuple[str, int, int, int, int]] = []
    for rm in row_re.finditer(m.group(1)):
        rows.append(
            (
                rm.group(1),
                int(rm.group(2), 16),
                int(rm.group(3), 16),
                int(rm.group(4), 16),
                int(rm.group(5), 10),
            )
        )
    return rows


def _rdl_reset_image(rdl_files: dict[str, Path]) -> dict[tuple[str, int], int]:
    """Compile generated SystemRDL files and return {(CSR_GROUP_UPPER, offset): reset_word}."""
    image: dict[tuple[str, int], int] = {}
    for grp, rdl_path in rdl_files.items():
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl_path))
        root = rdlc.elaborate()
        grp_u = grp.upper()
        for reg in root.top.registers():
            rst_word = 0
            for fld in reg.fields():
                rval = fld.get_property("reset") or 0
                rst_word |= int(rval) << fld.low
            image[(grp_u, reg.address_offset)] = rst_word
    return image


def test_pin01_ana_mixed_scenario_clears_ana_en_and_matches_sdc(tmp_path: Path) -> None:
    """PIN-01: Scenario C init table clears ANA_EN via RMW without disturbing other bits and matches SDC."""
    spec = _make_demo(tmp_path)
    wb = openpyxl.load_workbook(spec)
    ws_p = wb["01_PinList"]
    hdrs = [c.value for c in ws_p[1]]
    for r in range(2, ws_p.max_row + 1):
        if ws_p.cell(r, 2).value == "PAD_ADC_IN0":
            ws_p.cell(r, hdrs.index("Rst_Ana_En") + 1, 1)
    ws_tm = wb["06_TimingModes"]
    ws_tm.append(["adc_gpio", "PAD_ADC_IN0", "GPIO0[5]", ""])
    wb.save(spec)
    wb.close()

    out = tmp_path / "out_pin01"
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

    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    design = elaborate_design(ir)
    assert design.scenario_selections["adc_gpio"].pads["PAD_ADC_IN0"].clear_ana_en is True

    # Build POR reset image directly from generated SystemRDL
    rdl_files = {p.stem.removeprefix("pinmux_csr_").upper(): p for p in sorted((out / "csr").glob("*.rdl"))}
    reset_img = _rdl_reset_image(rdl_files)

    adc_pad = ir.get_pad("PAD_ADC_IN0")
    assert adc_pad is not None and adc_pad.reg_offset is not None
    adc_key = (adc_pad.csr_group.upper(), adc_pad.reg_offset)
    por_word = reset_img[adc_key]
    assert (por_word >> 15) & 1 == 1, "RDL POR reset must have ana_en[15] == 1"

    # Apply generated C scenario table RMW entries to the RDL POR reset image
    h_txt = (out / "sw" / "soc_top_pinmux.h").read_text(encoding="utf-8")
    assert "#define SOC_TOP_SCEN_ADC_GPIO_COUNT (1U)" in h_txt
    rows = _parse_c_scen_table(h_txt, "soc_top_scen_adc_gpio_table")
    assert len(rows) == 1

    img_after = dict(reset_img)
    for grp_macro, off, mask, val, _is_im in rows:
        assert (val & ~mask) == 0, "Pre-shifted value must never have bits set outside mask"
        grp_name = grp_macro.removeprefix("SOC_TOP_CSR_GROUP_")
        cur = img_after[(grp_name, off)]
        img_after[(grp_name, off)] = (cur & ~mask) | val

    post_word = img_after[adc_key]
    assert (post_word >> 15) & 1 == 0, "ANA_EN bit 15 must be cleared after applying adc_gpio scenario table"
    assert (post_word & ~(1 << 15)) == (por_word & ~(1 << 15)), "All non-ANA_EN electrical bits must be preserved"

    # Cross-check against SDC assumptions for adc_gpio
    sdc_txt = (out / "sdc" / "pinmux_case_func_adc_gpio.sdc").read_text(encoding="utf-8")
    assert 'set_case_analysis 0 [get_pins -quiet "${_pmx_hp}*/cfg_pad_adc_in0_ana_en"]' in sdc_txt

    # Also verify multi-func ANA_MIXED pad sets FUNC_SEL AND clears ANA_EN atomically in one entry
    multi_yaml = tmp_path / "ana_multi.yaml"
    multi_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: ana_soc
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 16
signals:
  - signal_name: GPIO0_0
    owner_ip: gpio0
    dir: IO
    idle_val: 0
  - signal_name: UART0_TX
    owner_ip: uart0
    dir: O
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
    pad_name: PAD_MIX
    pad_kind: ANA_MIXED
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: AON
    csr_group: AON
    io_voltage: 1.8V
    cell_type: GPIO_ANA_SW_1V8
    rst_func: 0
    rst_pull: NONE
    rst_ds: 4mA
    rst_ie: 0
    rst_oe: 0
    rst_ana_en: 1
    analog_sig: adc0_in
    funcs: [GPIO0_0, UART0_TX]
timing_scenarios:
  - scenario_name: mix_uart
    pad_name: PAD_MIX
    lock_func: UART0_TX
""",
        encoding="utf-8",
    )
    ir_m = parse_spec(multi_yaml, ASIC_TECH, REG_LAYOUT)
    assert not lint_ir(ir_m).errors
    out_m = tmp_path / "out_ana_multi"
    rdl_m = emit_csr_rdl(ir_m, out_m)
    emit_sdc(ir_m, out_m)
    sw_m = emit_sw(ir_m, out_m)
    img_m = _rdl_reset_image({k.upper(): v for k, v in rdl_m.items()})
    h_m = (out_m / sw_m["c_header"]).read_text(encoding="utf-8")
    rows_m = _parse_c_scen_table(h_m, "ana_soc_scen_mix_uart_table")
    assert len(rows_m) == 1
    grp_m, off_m, mask_m, val_m, is_im_m = rows_m[0]
    assert is_im_m == 0
    assert (mask_m & 0xF) == 0xF and ((mask_m >> 15) & 1) == 1
    por_m = img_m[("AON", off_m)]
    post_m = (por_m & ~mask_m) | val_m
    assert (post_m & 0xF) == 1, "FUNC_SEL must be updated to 1 (UART0_TX)"
    assert ((post_m >> 15) & 1) == 0, "ANA_EN bit 15 must be cleared to 0"
    assert (post_m & ~0x800F) == (por_m & ~0x800F), "Unrelated bits must remain intact"

    if shutil.which("gcc"):
        c_chk = tmp_path / "chk_pin01.c"
        c_chk.write_text(
            f'#include "{out / "sw" / "soc_top_pinmux.h"}"\n'
            "int main(void) {\n"
            "    uint32_t r = 0x00008050U;\n"
            "    for (unsigned i = 0; i < SOC_TOP_SCEN_ADC_GPIO_COUNT; ++i) {\n"
            "        r = (r & ~soc_top_scen_adc_gpio_table[i].mask) | soc_top_scen_adc_gpio_table[i].value;\n"
            "    }\n"
            "    return (r == 0x00000050U) ? 0 : 1;\n"
            "}\n",
            encoding="utf-8",
        )
        exe = tmp_path / "chk_pin01"
        p_cc = subprocess.run(
            ["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-pedantic", str(c_chk), "-o", str(exe)],
            capture_output=True,
            text=True,
        )
        assert p_cc.returncode == 0, p_cc.stdout + p_cc.stderr
        assert subprocess.run([str(exe)]).returncode == 0


def test_pin02_dtsi_no_duplicate_pad_in_state_and_inmux_combo(tmp_path: Path) -> None:
    """PIN-02: Same-IP mutually exclusive functions on one pad never collide in <ip>_default."""
    # 1. Exact audit repro: UART0_TX.Owner_IP -> gpio0 on demo spec
    spec = _make_demo(tmp_path)
    wb = openpyxl.load_workbook(spec)
    ws_s = wb["02_SignalAttr"]
    for r in range(2, ws_s.max_row + 1):
        if ws_s.cell(r, 1).value == "UART0_TX":
            ws_s.cell(r, 2, "gpio0")
    wb.save(spec)
    wb.close()

    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    assert not lint_ir(ir).errors
    out = tmp_path / "out_pin02"
    sw = emit_sw(ir, out)
    dtsi_txt = (out / sw["dtsi"]).read_text(encoding="utf-8")
    states = _parse_dtsi_states(dtsi_txt)

    # Invariant: no state may assign the same pad twice
    for st_name, pairs in states.items():
        pads_in_state = [p for p, _ in pairs]
        assert len(pads_in_state) == len(set(pads_in_state)), f"Duplicate pad in DTS state '{st_name}': {pairs}"

    # PAD_UART0_TX reset function is Func1 (UART0_TX) -> stays in gpio0_default; GPIO0[0] moves to alt state
    assert ("PAD_UART0_TX", "UART0_TX") in states["gpio0_default"]
    assert ("PAD_UART0_TX", "GPIO0[0]") not in states["gpio0_default"]
    assert states["gpio0_alt_pad_uart0_tx_gpio0_0"] == [("PAD_UART0_TX", "GPIO0[0]")]

    # 2. Combined same-IP multi-func + multi-source IN_MUX on the same pad
    combo_yaml = tmp_path / "dts_combo.yaml"
    combo_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: combo_soc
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
  - signal_name: UART0_TX
    owner_ip: uart0
    dir: O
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
    pad_name: PAD_A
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
    pad_name: PAD_B
    pad_kind: DIGITAL
    ball_no: A2
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 1
    rst_pull: PU
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    funcs: [UART0_CTS, UART0_TX, UART0_RX]
  - ring_order: 6
    pad_name: PAD_C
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
    funcs: [UART0_CTS]
""",
        encoding="utf-8",
    )
    ir_c = parse_spec(combo_yaml, ASIC_TECH, REG_LAYOUT)
    assert not lint_ir(ir_c).errors
    out_c = tmp_path / "out_combo"
    sw_c = emit_sw(ir_c, out_c)
    dtsi_c = (out_c / sw_c["dtsi"]).read_text(encoding="utf-8")
    states_c = _parse_dtsi_states(dtsi_c)

    for st_name, pairs in states_c.items():
        pads_in_state = [p for p, _ in pairs]
        assert len(pads_in_state) == len(set(pads_in_state)), f"Duplicate pad in DTS state '{st_name}': {pairs}"

    # On PAD_B: UART0_RX is non-default IN_MUX alt; UART0_CTS is default IN_MUX alt (PAD_C is reset default);
    # UART0_TX (Rst_Func=1) stays in uart0_default.
    assert ("PAD_B", "UART0_TX") in states_c["uart0_default"]
    assert states_c["uart0_alt_pad_b_uart0_rx"] == [("PAD_B", "UART0_RX")]
    assert states_c["uart0_alt_pad_b_uart0_cts"] == [("PAD_B", "UART0_CTS")]


def test_pin03_reg_offset_32bit_bounds_manual_auto_and_boundary(tmp_path: Path) -> None:
    """PIN-03: Enforce 32-bit CSR offset upper bound for manual pads, auto-allocated pads, and IN_MUX."""
    # 1. Exact audit repro: manual Reg_Offset = 0x100000000 must fail lint & gen --strict
    spec_man = _make_demo(tmp_path, "man_ovf.xlsx")
    wb = openpyxl.load_workbook(spec_man)
    ws_p = wb["01_PinList"]
    hdrs = [c.value for c in ws_p[1]]
    for r in range(2, ws_p.max_row + 1):
        if ws_p.cell(r, 2).value == "PAD_UART0_RX":
            ws_p.cell(r, hdrs.index("Reg_Offset") + 1, "0x100000000")
    wb.save(spec_man)
    wb.close()

    ir_man = parse_spec(spec_man, ASIC_TECH, REG_LAYOUT)
    lint_man = lint_ir(ir_man)
    codes_man = {e.code for e in lint_man.errors}
    assert "E_REG_OFFSET_RANGE" in codes_man

    runner = CliRunner()
    res_cli = runner.invoke(
        main,
        ["gen", "--spec", str(spec_man), "--tech", str(ASIC_TECH), "--out", str(tmp_path / "out_bad"), "--strict"],
    )
    assert res_cli.exit_code != 0

    # Direct emit_sw fail-closed guard if linter is bypassed
    with pytest.raises(ValueError, match="32-bit"):
        emit_sw(ir_man, tmp_path / "out_sw_bypass")

    # 2. Manual pad at legal 0xFFFFFFFC in MAIN_NS pushes auto-allocated IN_MUX_UART0_RX to 0x100000000 -> caught
    spec_im = _make_demo(tmp_path, "inmux_ovf.xlsx")
    wb = openpyxl.load_workbook(spec_im)
    ws_p = wb["01_PinList"]
    hdrs = [c.value for c in ws_p[1]]
    for r in range(2, ws_p.max_row + 1):
        if ws_p.cell(r, 2).value == "PAD_UART0_RX":
            ws_p.cell(r, hdrs.index("Reg_Offset") + 1, "0xFFFFFFFC")
    wb.save(spec_im)
    wb.close()

    ir_im = parse_spec(spec_im, ASIC_TECH, REG_LAYOUT)
    lint_im = lint_ir(ir_im)
    assert any(e.code == "E_REG_OFFSET_RANGE" and "IN_MUX:UART0_RX" in e.location for e in lint_im.errors)

    # 3. Auto-allocated pad overflow via huge reg_addr_step (0x80000000 -> 0x0, 0x80000000, 0x100000000)
    spec_step = _make_demo(tmp_path, "step_ovf.xlsx")
    wb = openpyxl.load_workbook(spec_step)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "reg_addr_step":
            ws_g.cell(r, 2, "0x80000000")
    wb.save(spec_step)
    wb.close()

    ir_step = parse_spec(spec_step, ASIC_TECH, REG_LAYOUT)
    lint_step = lint_ir(ir_step)
    assert any(e.code == "E_REG_OFFSET_RANGE" and "01_PinList!" in e.location for e in lint_step.errors)

    # 4. Last legal aligned offset (0xFFFFFFFC for 32-bit, 0xFFFFFFF8 for 64-bit) in group with no IN_MUX -> PASS
    spec_ok32 = _make_demo(tmp_path, "max_ok32.xlsx")
    wb = openpyxl.load_workbook(spec_ok32)
    ws_p = wb["01_PinList"]
    hdrs = [c.value for c in ws_p[1]]
    for r in range(2, ws_p.max_row + 1):
        if ws_p.cell(r, 2).value == "PAD_ADC_IN0":
            ws_p.cell(r, hdrs.index("Reg_Offset") + 1, "0xFFFFFFFC")
    wb.save(spec_ok32)
    wb.close()

    ir_ok32 = parse_spec(spec_ok32, ASIC_TECH, REG_LAYOUT)
    assert not lint_ir(ir_ok32).errors
    out_ok32 = tmp_path / "out_ok32"
    sw_ok32 = emit_sw(ir_ok32, out_ok32)
    h_ok32 = (out_ok32 / sw_ok32["c_header"]).read_text(encoding="utf-8")
    assert "0xFFFFFFFCU" in h_ok32

    if shutil.which("gcc"):
        p_gcc = subprocess.run(
            [
                "gcc",
                "-std=c99",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-pedantic",
                "-fsyntax-only",
                "-x",
                "c",
                str(out_ok32 / sw_ok32["c_header"]),
            ],
            capture_output=True,
            text=True,
        )
        assert p_gcc.returncode == 0, p_gcc.stdout + p_gcc.stderr

    # 64-bit reg_layout: 0xFFFFFFFC exceeds 32-bit space (ends at 0x100000004) and is unaligned; 0xFFFFFFF8 is legal
    rl64 = tmp_path / "rl64.yaml"
    rl64_data = yaml.safe_load(REG_LAYOUT.read_text(encoding="utf-8"))
    rl64_data["reg_width"] = 64
    rl64_data["addr_step"] = 8
    rl64.write_text(yaml.safe_dump(rl64_data, sort_keys=False), encoding="utf-8")

    spec_ok64 = _make_demo(tmp_path, "max_ok64.xlsx")
    wb = openpyxl.load_workbook(spec_ok64)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "reg_addr_step":
            ws_g.cell(r, 2, "0x8")
    ws_p = wb["01_PinList"]
    hdrs = [c.value for c in ws_p[1]]
    for r in range(2, ws_p.max_row + 1):
        if ws_p.cell(r, 2).value == "PAD_ADC_IN0":
            ws_p.cell(r, hdrs.index("Reg_Offset") + 1, "0xFFFFFFF8")
    wb.save(spec_ok64)
    wb.close()

    ir_ok64 = parse_spec(spec_ok64, ASIC_TECH, rl64)
    assert not lint_ir(ir_ok64).errors
    out_ok64 = tmp_path / "out_ok64"
    sw_ok64 = emit_sw(ir_ok64, out_ok64)
    assert "0xFFFFFFF8U" in (out_ok64 / sw_ok64["c_header"]).read_text(encoding="utf-8")
