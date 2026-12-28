"""Tests for LLM-friendly YAML <-> Excel spec conversion and direct YAML CLI input."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import yaml
from click.testing import CliRunner

from pinmux_gen.cli import main
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import generate_excel_template
from pinmux_gen.utils import sha256_file

REPO_ROOT = Path(__file__).resolve().parent.parent
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"


def test_excel_yaml_excel_roundtrip_is_byte_identical_in_all_outputs(tmp_path: Path) -> None:
    """demo.xlsx -> excel2yaml -> yaml2excel -> gen must match demo.xlsx and direct YAML gen byte-for-byte."""
    demo_xlsx = tmp_path / "demo.xlsx"
    generate_excel_template(ASIC_TECH, demo_xlsx, with_examples=True, overwrite=True)

    runner = CliRunner()
    demo_yaml = tmp_path / "demo.yaml"
    r_e2y = runner.invoke(main, ["excel2yaml", "--spec", str(demo_xlsx), "--out", str(demo_yaml)])
    assert r_e2y.exit_code == 0, r_e2y.output
    assert demo_yaml.is_file()

    # Check exported YAML structure is clean and human/LLM readable
    doc = yaml.safe_load(demo_yaml.read_text(encoding="utf-8"))
    assert doc["schema_version"] == "1.0"
    assert isinstance(doc["global"]["aon_domains"], list)
    assert isinstance(doc["global"]["split_by_domain"], bool)
    assert any("funcs" in p for p in doc["pads"])

    rt_xlsx = tmp_path / "roundtrip.xlsx"
    r_y2e = runner.invoke(
        main, ["yaml2excel", "--yaml", str(demo_yaml), "--tech", str(ASIC_TECH), "--out", str(rt_xlsx)]
    )
    assert r_y2e.exit_code == 0, r_y2e.output
    assert rt_xlsx.is_file()

    # Determinism of yaml2excel output
    rt_xlsx2 = tmp_path / "roundtrip2.xlsx"
    r_y2e2 = runner.invoke(
        main, ["yaml2excel", "--yaml", str(demo_yaml), "--tech", str(ASIC_TECH), "--out", str(rt_xlsx2)]
    )
    assert r_y2e2.exit_code == 0, r_y2e2.output
    assert sha256_file(rt_xlsx) == sha256_file(rt_xlsx2)

    # Generate full outputs from: (1) original Excel, (2) direct YAML, (3) round-tripped Excel
    out_orig = tmp_path / "out_orig"
    out_yaml = tmp_path / "out_yaml"
    out_rt = tmp_path / "out_rt"
    for spec_p, out_p in ((demo_xlsx, out_orig), (demo_yaml, out_yaml), (rt_xlsx, out_rt)):
        r = runner.invoke(
            main,
            [
                "gen",
                "--spec",
                str(spec_p),
                "--tech",
                str(ASIC_TECH),
                "--out",
                str(out_p),
                "--targets",
                "all",
                "--strict",
            ],
        )
        assert r.exit_code == 0, f"{spec_p.name} gen failed:\n{r.output}"

    def _norm_text(p: Path) -> str:
        lines = p.read_text(encoding="utf-8").splitlines()
        return "\n".join(
            line
            for line in lines
            if "spec_sha256" not in line.lower() and "spec sha256" not in line.lower() and "spec:" not in line.lower()
        )

    # Snapshot IR (excluding spec_sha256) must be 100% identical across Excel, YAML, and round-trip Excel
    snap_orig = yaml.safe_load((out_orig / "pinmux_spec.snapshot.yaml").read_text(encoding="utf-8"))
    snap_yaml = yaml.safe_load((out_yaml / "pinmux_spec.snapshot.yaml").read_text(encoding="utf-8"))
    snap_rt = yaml.safe_load((out_rt / "pinmux_spec.snapshot.yaml").read_text(encoding="utf-8"))
    for s in (snap_orig, snap_yaml, snap_rt):
        s.pop("spec_sha256", None)
        if isinstance(s.get("inputs"), dict):
            s["inputs"].pop("workbook", None)
    assert snap_orig == snap_yaml
    assert snap_orig == snap_rt

    # All hardware/tool deliverables (excluding spec_sha256 banner line) must be 100% identical
    for subdir in ("rtl", "wrappers", "csr", "sw", "pnr", "sdc", "upf", "verify", "pkg_pcb", "html"):
        orig_files = sorted(f for f in (out_orig / subdir).rglob("*") if f.is_file())
        yaml_files = sorted(f for f in (out_yaml / subdir).rglob("*") if f.is_file())
        rt_files = sorted(f for f in (out_rt / subdir).rglob("*") if f.is_file())
        assert [f.relative_to(out_orig) for f in orig_files] == [f.relative_to(out_yaml) for f in yaml_files]
        assert [f.relative_to(out_orig) for f in orig_files] == [f.relative_to(out_rt) for f in rt_files]
        for fo, fy, fr in zip(orig_files, yaml_files, rt_files, strict=True):
            if fo.suffix == ".xlsx":
                continue
            assert _norm_text(fo) == _norm_text(fy), f"YAML mismatch on {fo.relative_to(out_orig)}"
            assert _norm_text(fo) == _norm_text(fr), f"Roundtrip Excel mismatch on {fo.relative_to(out_orig)}"


def test_minimal_llm_yaml_defaults_optional_cols_and_direct_cli(tmp_path: Path) -> None:
    """Minimal LLM-authored YAML with defaults, list/dict funcs, pkg_balls, and optional cols compiles cleanly."""
    llm_yaml = tmp_path / "llm_spec.yaml"
    llm_yaml.write_text(
        """schema_version: "1.0"
global:
  chip_name: mini_llm_soc
  split_by_domain: true
  aon_domains: [AON]

io_banks:
  - io_bank: BANK0_1V8
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 12

signals:
  - signal_name: UART0_TX
    owner_ip: uart0
    dir: O
  - signal_name: UART0_RX
    owner_ip: uart0
    dir: I
    idle_val: 1
  - signal_name: GPIO[0]
    owner_ip: gpio0
    dir: IO
    idle_val: 0

pads:
  - pad_name: PAD_VDDIO0
    pad_kind: PG
    ball_no: A1
    pkg_balls: {QFN32: "1"}
    side: N
    io_bank: BANK0_1V8
    cell_type: VDDIO_1V8
  - pad_name: PAD_VSSIO0
    pad_kind: PG
    ball_no: A2
    pkg_balls: {QFN32: "2"}
    side: N
    io_bank: BANK0_1V8
    cell_type: VSSIO_1V8
  - pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0_1V8
    cell_type: POC_1V8
  - pad_name: PAD_UART0_TX
    ball_no: B1
    pkg_balls: {QFN32: "3"}
    side: N
    io_bank: BANK0_1V8
    power_domain: MAIN
    csr_group: MAIN_NS
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_ds: 4mA
    rst_smt: false
    hold_ctrl: pmu_main_hold
    iso_ctrl: pmu_main_iso
    sleep_mode: HIGHZ
    funcs: [UART0_TX, "GPIO[0]"]
  - pad_name: PAD_UART0_RX
    ball_no: B2
    pkg_balls: {QFN32: "4"}
    side: N
    io_bank: BANK0_1V8
    power_domain: MAIN
    csr_group: MAIN_NS
    cell_type: GPIO_1V8_BI
    rst_ds: 4mA
    hold_ctrl: pmu_main_hold
    iso_ctrl: pmu_main_iso
    sleep_mode: HIGHZ
    funcs: {0: UART0_RX}

timing_scenarios:
  - scenario_name: func_uart
    pad_name: PAD_UART0_TX
    lock_func: UART0_TX
""",
        encoding="utf-8",
    )

    runner = CliRunner()
    # Direct lint on YAML
    r_lint = runner.invoke(
        main, ["lint", "--spec", str(llm_yaml), "--tech", str(ASIC_TECH), "--pkg", "QFN32", "--strict"]
    )
    assert r_lint.exit_code == 0, r_lint.output

    # Convert YAML -> readable Excel
    out_xlsx = tmp_path / "llm_spec.xlsx"
    r_conv = runner.invoke(
        main, ["yaml2excel", "--yaml", str(llm_yaml), "--tech", str(ASIC_TECH), "--out", str(out_xlsx)]
    )
    assert r_conv.exit_code == 0, r_conv.output

    # Inspect Excel formatting & dynamic columns
    wb = openpyxl.load_workbook(out_xlsx)
    assert "_Enums" in wb.sheetnames
    assert wb["_Enums"].sheet_state == "hidden"
    ws_pin = wb["01_PinList"]
    hdrs = [ws_pin.cell(1, c).value for c in range(1, ws_pin.max_column + 1)]
    assert "Ball_No_QFN32" in hdrs
    assert "Iso_Ctrl" in hdrs
    assert ws_pin.freeze_panes == "A2"
    wb.close()

    # Direct gen on YAML with --pkg QFN32
    out_dir = tmp_path / "out_llm"
    r_gen = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(llm_yaml),
            "--tech",
            str(ASIC_TECH),
            "--pkg",
            "QFN32",
            "--out",
            str(out_dir),
            "--targets",
            "rtl,sdc,upf,pkg_pcb,html,manifest",
            "--strict",
        ],
    )
    assert r_gen.exit_code == 0, r_gen.output
    assert (out_dir / "html" / "pinmux_viewer.html").is_file()


def test_yaml_spec_error_handling_and_force_flag(tmp_path: Path) -> None:
    """Unknown keys, non-mapping YAML, and overwrite protection fail cleanly."""
    runner = CliRunner()

    bad_top = tmp_path / "bad_top.yaml"
    bad_top.write_text("pin_list: []\n", encoding="utf-8")
    r1 = runner.invoke(main, ["yaml2excel", "--yaml", str(bad_top), "--out", str(tmp_path / "a.xlsx")])
    assert r1.exit_code == 1
    assert "Unknown top-level key" in r1.output

    bad_pad = tmp_path / "bad_pad.yaml"
    bad_pad.write_text("pads:\n  - pad_name: P0\n    bogus_col: 1\n", encoding="utf-8")
    r2 = runner.invoke(main, ["yaml2excel", "--yaml", str(bad_pad), "--out", str(tmp_path / "b.xlsx")])
    assert r2.exit_code == 1
    assert "Unknown key 'bogus_col'" in r2.output

    bad_list = tmp_path / "bad_list.yaml"
    bad_list.write_text("- not_a_mapping\n", encoding="utf-8")
    r3 = runner.invoke(main, ["yaml2excel", "--yaml", str(bad_list), "--out", str(tmp_path / "c.xlsx")])
    assert r3.exit_code == 1

    # Overwrite protection without --force
    ok_yaml = tmp_path / "ok.yaml"
    ok_yaml.write_text("global:\n  chip_name: demo\npads: []\n", encoding="utf-8")
    out_x = tmp_path / "exist.xlsx"
    assert runner.invoke(main, ["yaml2excel", "--yaml", str(ok_yaml), "--out", str(out_x)]).exit_code == 0
    assert runner.invoke(main, ["yaml2excel", "--yaml", str(ok_yaml), "--out", str(out_x)]).exit_code == 1
    assert runner.invoke(main, ["yaml2excel", "--yaml", str(ok_yaml), "--out", str(out_x), "--force"]).exit_code == 0


def test_yaml_audit_regressions(tmp_path: Path) -> None:
    """Verify all audit fixes: E_MUX_RST_FUNC_MISSING, E_SHEET_INVALID parity, upf_version float, duplicate/unknown keys, formulas."""
    runner = CliRunner()

    # 1. Muxed pad omitting rst_func must fail E_MUX_RST_FUNC_MISSING (not silently defaulted to 0)
    # 2. Duplicate io_banks & missing required fields (Side, Dir) must report E_SHEET_INVALID just like Excel
    bad_semantic = tmp_path / "semantic.yaml"
    bad_semantic.write_text(
        """global:
  chip_name: audit_yaml
  upf_version: 1.0
io_banks:
  - io_bank: BANK0
    io_supply_net: VDDIO
    io_ground_net: VSSIO
    core_supply_net: VDD
    core_ground_net: VSS
    nominal_voltage: 1.8V
  - io_bank: BANK0
    io_supply_net: VDDIO
    io_ground_net: VSSIO
    core_supply_net: VDD
    core_ground_net: VSS
    nominal_voltage: 1.8V
signals:
  - signal_name: S0
    owner_ip: ip0
    dir: O
  - signal_name: S1
    owner_ip: ip0
    dir: O
  - signal_name: MISSING_DIR
    owner_ip: ip0
pads:
  - pad_name: PAD_MUX
    ball_no: A1
    side: N
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    cell_type: GPIO_1V8_BI
    funcs: [S0, S1]
  - pad_name: PAD_NO_SIDE
    ball_no: A2
    io_bank: BANK0
    power_domain: MAIN
    csr_group: MAIN
    cell_type: GPIO_1V8_BI
    funcs: [S0]
""",
        encoding="utf-8",
    )
    ir_sem = parse_spec(bad_semantic, ASIC_TECH)
    assert ir_sem.global_cfg.upf_version == "1.0"
    res_sem = lint_ir(ir_sem)
    codes = {e.code for e in res_sem.errors}
    assert "E_MUX_RST_FUNC_MISSING" in codes
    assert "E_SHEET_INVALID" in codes
    sheet_msgs = [e.message for e in res_sem.errors if e.code == "E_SHEET_INVALID"]
    assert any("duplicate BANK0" in m for m in sheet_msgs)
    assert any("missing Dir" in m for m in sheet_msgs)
    assert any("missing Side" in m for m in sheet_msgs)

    # 3. Numeric float upf_version=1.0 in Excel survives excel2yaml -> yaml2excel -> parse_spec as "1.0"
    demo_xlsx = tmp_path / "upf10.xlsx"
    generate_excel_template(ASIC_TECH, demo_xlsx, with_examples=True, overwrite=True)
    wb = openpyxl.load_workbook(demo_xlsx)
    ws_g = wb["00_Global"]
    for r in range(2, ws_g.max_row + 1):
        if ws_g.cell(r, 1).value == "upf_version":
            ws_g.cell(r, 2, 1.0)  # float 1.0 in Excel
    ws_s = wb["02_SignalAttr"]
    ws_s.cell(2, 6, 1)  # numeric 1 for Is_Clock -> True
    wb.save(demo_xlsx)
    wb.close()

    exp_yaml = tmp_path / "upf10.yaml"
    assert runner.invoke(main, ["excel2yaml", "--spec", str(demo_xlsx), "--out", str(exp_yaml)]).exit_code == 0
    doc = yaml.safe_load(exp_yaml.read_text(encoding="utf-8"))
    assert doc["global"]["upf_version"] == "1.0"
    assert doc["signals"][0]["is_clock"] is True
    assert parse_spec(exp_yaml, ASIC_TECH).global_cfg.upf_version == "1.0"

    # 4. Unknown global key, dual timing keys, duplicate aliases, case-colliding pkg_balls, nested scalar
    bad_cases = [
        ("unknown_global.yaml", "global:\n  chip: typo\npads: []\n", "Unknown key 'chip' in global"),
        (
            "dual_timing.yaml",
            "timing_modes: []\ntiming_scenarios: []\npads: []\n",
            "Specify only one of 'timing_modes' or 'timing_scenarios'",
        ),
        (
            "dup_alias.yaml",
            "pads:\n  - name: P0\n    pad_name: P1\n",
            "Duplicate/conflicting key",
        ),
        (
            "dup_func.yaml",
            "pads:\n  - pad_name: P0\n    funcs: {0: S0}\n    func0: S1\n",
            "Duplicate/conflicting key",
        ),
        (
            "pkg_case.yaml",
            "pads:\n  - pad_name: P0\n    pkg_balls: {QFN64: A1}\n  - pad_name: P1\n    pkg_balls: {qfn64: A2}\n",
            "Case-colliding package variant",
        ),
        (
            "nested_scalar.yaml",
            "pads:\n  - pad_name: [P0]\n",
            "Expected scalar value",
        ),
    ]
    for fname, content, expected_msg in bad_cases:
        p = tmp_path / fname
        p.write_text(content, encoding="utf-8")
        r = runner.invoke(main, ["yaml2excel", "--yaml", str(p), "--out", str(tmp_path / f"{fname}.xlsx")])
        assert r.exit_code == 1, f"{fname} unexpectedly succeeded"
        assert expected_msg in r.output, f"{fname} output: {r.output}"

    # 5. excel2yaml rejects formula cells and missing required sheets
    wb_formula = openpyxl.load_workbook(demo_xlsx)
    wb_formula["01_PinList"].cell(2, 1, "=1+1")
    f_xlsx = tmp_path / "formula.xlsx"
    wb_formula.save(f_xlsx)
    wb_formula.close()
    rf = runner.invoke(main, ["excel2yaml", "--spec", str(f_xlsx), "--out", str(tmp_path / "f.yaml")])
    assert rf.exit_code == 1
    assert "Formula or error cell" in rf.output

    wb_empty = openpyxl.Workbook()
    e_xlsx = tmp_path / "random.xlsx"
    wb_empty.save(e_xlsx)
    wb_empty.close()
    re_res = runner.invoke(main, ["excel2yaml", "--spec", str(e_xlsx), "--out", str(tmp_path / "e.yaml")])
    assert re_res.exit_code == 1
    assert "Missing required sheet" in re_res.output
