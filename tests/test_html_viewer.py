"""Comprehensive verification tests for the standalone offline HTML viewer (--targets html)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import yaml
from click.testing import CliRunner

from pinmux_gen.cli import main
from pinmux_gen.elaborator import elaborate_design
from pinmux_gen.emitters.html import emit_html, escape_json_for_html
from pinmux_gen.parser import parse_spec
from pinmux_gen.publication import source_digest
from pinmux_gen.template_gen import (
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
    generate_excel_template,
)
from pinmux_gen.utils import sha256_file
from tests._fixtures import build_320pin_soc_spec

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"
REG_LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"
VIEWER_JS = REPO_ROOT / "src" / "pinmux_gen" / "assets" / "viewer.js"


def _extract_embedded_json(html_path: Path) -> dict[str, Any]:
    text = html_path.read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html>"), "HTML must start with <!DOCTYPE html>"
    assert "<!--__PINMUX_BANNER__-->" not in text
    assert "/*__PINMUX_CSS__*/" not in text
    assert "__PINMUX_JSON__" not in text
    assert "/*__PINMUX_JS__*/" not in text
    assert text.count("</script>") == 2
    m = re.search(
        r'<script\s+id="pinmux-data"\s+type="application/json">(.*?)</script>',
        text,
        re.S,
    )
    assert m is not None, "Missing embedded pinmux-data JSON script tag"
    return json.loads(m.group(1))


def _set_global(spec_path: Path, key: str, value: str) -> None:
    wb = openpyxl.load_workbook(spec_path)
    ws = wb["00_Global"]
    for row in ws.iter_rows(min_row=2):
        if row[0].value == key:
            row[1].value = value
            break
    wb.save(spec_path)
    wb.close()


def _make_minimal_spec(path: Path) -> Path:
    """Minimal 0-DFT, 0-Timing workbook."""
    wb = openpyxl.Workbook()
    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    for k, v in [
        ("chip_name", "mini_soc"),
        ("max_func_num", 8),
        ("split_by_domain", "true"),
        ("split_by_side", "false"),
        ("pkg_style", "wire_bond_single"),
        ("pg_in_rtl", "true"),
        ("dft_bypass_gen", "rtl_mux"),
        ("default_oe_pol", "high"),
        ("reg_addr_step", "0x4"),
    ]:
        ws_g.append([k, v, ""])
    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append(IO_BANKS_COLS)
    ws_b.append(["BANK0", "VDDIO_1V8", "VSSIO", "VDD_MAIN", "VSS", "1.8V", 16])
    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    ws_s.append(["GPIO0[0]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "expand"])
    wb.create_sheet("03_DftModes")
    wb.create_sheet("04_DftPinMap")
    wb.create_sheet("06_TimingModes")
    ws_p = wb.create_sheet("01_PinList")
    ws_p.append(PINLIST_COLS)
    for row in [
        [
            1,
            "PAD_VDD",
            "PG",
            "P1",
            "N",
            "OUTER",
            "",
            "BANK0",
            "",
            "",
            "1.8V",
            "VDDIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            2,
            "PAD_VSS",
            "PG",
            "P2",
            "N",
            "OUTER",
            "",
            "BANK0",
            "",
            "",
            "1.8V",
            "VSSIO_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            3,
            "PAD_POC",
            "POC",
            "",
            "N",
            "OUTER",
            "",
            "BANK0",
            "",
            "",
            "1.8V",
            "POC_1V8",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "PG",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
        [
            4,
            "PAD_G0",
            "DIGITAL",
            "A1",
            "N",
            "OUTER",
            "",
            "BANK0",
            "MAIN",
            "MAIN",
            "1.8V",
            "GPIO_1V8_BI",
            "",
            "0",
            "PD",
            "4mA",
            0,
            "SLOW",
            "AUTO",
            "AUTO",
            "NONE",
            "",
            "",
            "",
            "",
            "",
            "GPIO",
            "GPIO0[0]",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
    ]:
        ws_p.append(row)
    wb.save(path)
    wb.close()
    return path


def test_html_viewer_switch_matrix_and_320pin(tmp_path: Path) -> None:
    runner = CliRunner()

    # 1. wire_bond_single, wire_bond_staggered, flip_chip, split_by_domain=false
    for tag, overrides in [
        ("single", {}),
        ("staggered", {"pkg_style": "wire_bond_staggered"}),
        ("flip_chip", {"pkg_style": "flip_chip"}),
        ("flat_dom", {"split_by_domain": "false"}),
    ]:
        spec = tmp_path / f"{tag}.xlsx"
        generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
        for k, v in overrides.items():
            _set_global(spec, k, v)
        if overrides.get("pkg_style") == "flip_chip":
            wb = openpyxl.load_workbook(spec)
            ws = wb["01_PinList"]
            for idx, row in enumerate(ws.iter_rows(min_row=2), start=1):
                if row[2].value not in ("CORNER", "BREAKER", "POC") and str(row[3].value or "").upper() != "NC":
                    row[6].value = f"{idx * 100},{idx * 50}"
            wb.save(spec)
            wb.close()
        out = tmp_path / f"out_{tag}"
        r = runner.invoke(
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
                "html,manifest",
                "--strict",
            ],
        )
        assert r.exit_code == 0, f"{tag} failed:\n{r.output}"
        html_p = out / "html" / "pinmux_viewer.html"
        assert html_p.is_file()
        data = _extract_embedded_json(html_p)
        assert data["schema_version"] == "1.0"
        assert data["meta"]["pkg_style"] == overrides.get("pkg_style", "wire_bond_single")
        if tag == "flat_dom":
            dom_names = {d["name"] for d in data["domains"]}
            assert "ALL" not in dom_names
            assert {"AON", "MAIN"}.issubset(dom_names)

    # 2. FPGA + --csr-tech ASIC (checks EMULATE_RTE on hardware-hold pads)
    spec_fpga = tmp_path / "fpga.xlsx"
    generate_excel_template(ASIC_TECH, spec_fpga, with_examples=True, overwrite=True)
    out_fpga = tmp_path / "out_fpga"
    r_f = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec_fpga),
            "--tech",
            str(FPGA_TECH),
            "--csr-tech",
            str(ASIC_TECH),
            "--out",
            str(out_fpga),
            "--targets",
            "html,manifest",
            "--strict",
        ],
    )
    assert r_f.exit_code == 0, r_f.output
    data_f = _extract_embedded_json(out_fpga / "html" / "pinmux_viewer.html")
    assert data_f["meta"]["target"] == "fpga"
    assert data_f["meta"]["csr_tech_file"] is not None
    p_g0 = next(p for p in data_f["pads"] if p["pad_name"] == "PAD_GPIO0_0")
    assert p_g0["aon"]["emulate_rte"] is True
    assert p_g0["states"]["sleep"]["hold"] == "EMULATE_RTE"

    # 3. Minimal 0-DFT / 0-Timing workbook
    spec_min = _make_minimal_spec(tmp_path / "mini.xlsx")
    out_min = tmp_path / "out_mini"
    r_m = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec_min),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out_min),
            "--targets",
            "html",
            "--strict",
        ],
    )
    assert r_m.exit_code == 0, r_m.output
    data_m = _extract_embedded_json(out_min / "html" / "pinmux_viewer.html")
    assert [m["id"] for m in data_m["modes"]] == ["por", "func", "sleep"]
    assert data_m["meta"]["counts"]["total"] == 4

    # 4. 320+ pin SoC spec
    spec320 = build_320pin_soc_spec(tmp_path / "soc320.xlsx")
    out320 = tmp_path / "out320"
    r320 = runner.invoke(
        main,
        [
            "gen",
            "--spec",
            str(spec320),
            "--tech",
            str(ASIC_TECH),
            "--out",
            str(out320),
            "--targets",
            "html",
            "--strict",
        ],
    )
    assert r320.exit_code == 0, r320.output
    data320 = _extract_embedded_json(out320 / "html" / "pinmux_viewer.html")
    assert data320["meta"]["counts"]["total"] >= 320


def test_html_viewer_truth_consistency_with_elaborated_design(tmp_path: Path) -> None:
    spec = tmp_path / "demo.xlsx"
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    design = elaborate_design(ir)
    out = tmp_path / "out_truth"
    html_p = emit_html(design, out)
    data = _extract_embedded_json(html_p)

    # Pad count & WARL fields match ElaboratedDesign exactly
    assert len(data["pads"]) == len(ir.pads)
    pad_map = {p["pad_name"]: p for p in data["pads"]}
    for p in ir.pads:
        rp = design.pad_by_name[p.pad_name]
        hp = pad_map[p.pad_name]
        if p.has_csr:
            active_fields = tuple((f["name"].lower(), f["width"]) for f in hp["csr"]["fields"] if not f["pruned"])
            assert active_fields == rp.warl_fields, f"WARL mismatch on {p.pad_name}"

    # Bank SSO & IN_MUX consistency
    bank_map = {b["name"]: b for b in data["banks"]}
    assert bank_map["BANK0_1V8"]["pg_pairs"] >= 1
    assert any(im["signal"] == "UART0_RX" and len(im["sources"]) == 2 for im in data["in_muxes"])

    # Mode states: POR, Func, Sleep (HW_RTE vs SOFT_RET), DFT (IDDQ, SCAN, ATB), Scenario
    p_gpio0 = pad_map["PAD_GPIO0_0"]
    assert p_gpio0["states"]["por"]["ie"] == 1
    assert p_gpio0["states"]["por"]["oe"] == 0
    assert p_gpio0["states"]["sleep"]["hold"] == "HW_RTE"

    p_i2c_sda = pad_map["PAD_I2C0_SDA"]
    assert p_i2c_sda["states"]["sleep"]["hold"] == "SOFT_RET"

    p_tx = pad_map["PAD_UART0_TX"]
    assert p_tx["states"]["func"]["in_iso"] == 0
    assert p_tx["states"]["dft:IDDQ"]["ie"] == 0 and p_tx["states"]["dft:IDDQ"]["oe"] == 0
    assert p_tx["states"]["dft:IDDQ"]["pull"] == "NONE"
    assert p_tx["states"]["dft:SCAN"]["role"] == "SCAN_OUT"
    assert p_tx["states"]["dft:SCAN"]["oe"] == 1
    assert p_tx["states"]["dft:SCAN"]["ds"] == "8mA"

    p_me = pad_map["PAD_MODE_EN"]
    for mid in ("sleep", "dft:IDDQ", "dft:SCAN", "dft:ATB"):
        assert p_me["states"][mid]["ie"] == 1 and p_me["states"][mid]["oe"] == 0
    assert p_me["states"]["dft:SCAN"]["in_iso"] == 1

    p_ana = pad_map["PAD_ADC_IN0"]
    assert p_ana["states"]["dft:ATB"]["role"] == "ANA_FORCE"
    assert p_ana["states"]["dft:ATB"]["ana_en"] == 1
    assert p_ana["states"]["dft:ATB"]["ie"] == 0 and p_ana["states"]["dft:ATB"]["oe"] == 0
    assert p_ana["states"]["dft:ATB"]["pull"] == "NONE"
    assert p_ana["states"]["dft:IDDQ"]["ana_en"] == 0

    p_qspi = pad_map["PAD_QSPI_CLK"]
    assert p_qspi["states"]["scen:func_qspi_boot"]["badge"] == "LOCKED"
    assert p_qspi["states"]["scen:func_qspi_boot"]["active_signal"] == "QSPI0_CLK"

    # OD TIE1 release check (modify PAD_I2C0_SCL Sleep_Mode=TIE1)
    wb = openpyxl.load_workbook(spec)
    ws = wb["01_PinList"]
    hdrs = [c.value for c in ws[1]]
    slp_col = hdrs.index("Sleep_Mode") + 1
    for row in ws.iter_rows(min_row=2):
        if row[1].value == "PAD_I2C0_SCL":
            row[slp_col - 1].value = "TIE1"
            break
    spec_od = tmp_path / "od_tie1.xlsx"
    wb.save(spec_od)
    wb.close()
    d_od = elaborate_design(parse_spec(spec_od, ASIC_TECH, REG_LAYOUT))
    od_data = _extract_embedded_json(emit_html(d_od, tmp_path / "out_od"))
    p_scl = next(p for p in od_data["pads"] if p["pad_name"] == "PAD_I2C0_SCL")
    assert p_scl["states"]["sleep"]["oe"] == 0
    assert "OD Release" in p_scl["states"]["sleep"]["note"]


def test_html_viewer_xss_determinism_provenance_and_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. XSS escaping & NaN rejection unit tests
    tricky = {"note": "</script><img src=x onerror=alert(1)>&\u2028\u2029"}
    escaped = escape_json_for_html(tricky)
    assert "</script>" not in escaped
    assert "<" not in escaped and ">" not in escaped and "&" not in escaped
    assert "\u2028" not in escaped and "\u2029" not in escaped
    assert json.loads(escaped) == tricky
    with pytest.raises(ValueError):
        escape_json_for_html({"x": float("nan")})
    with pytest.raises(ValueError):
        escape_json_for_html({"x": float("inf")})

    # 2. Byte-for-byte determinism & manifest/provenance closure
    spec = tmp_path / "det.xlsx"
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    runner = CliRunner()
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    r1 = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out1), "--targets", "all", "--strict"]
    )
    r2 = runner.invoke(
        main, ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out2), "--targets", "all", "--strict"]
    )
    assert r1.exit_code == 0 and r2.exit_code == 0
    h1 = out1 / "html" / "pinmux_viewer.html"
    h2 = out2 / "html" / "pinmux_viewer.html"
    assert sha256_file(h1) == sha256_file(h2)

    manifest = yaml.safe_load((out1 / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["artifacts"]["html"]["viewer"] == "html/pinmux_viewer.html"
    assert manifest["provenance"]["artifacts"]["html/pinmux_viewer.html"] == sha256_file(h1)

    # 3. Standalone --targets html
    out_only = tmp_path / "run_html_only"
    r3 = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out_only), "--targets", "html", "--strict"],
    )
    assert r3.exit_code == 0, r3.output
    assert (out_only / "html" / "pinmux_viewer.html").is_file()
    assert not (out_only / "rtl").exists()

    # 4. source_digest includes assets/viewer.{html,css,js} and changes when viewer.js changes
    import pinmux_gen.publication as pub_mod

    d_before = source_digest()
    assert len(d_before) == 64
    assets_dir = REPO_ROOT / "src" / "pinmux_gen" / "assets"
    for fname in ("viewer.html", "viewer.css", "viewer.js"):
        assert (assets_dir / fname).is_file()

    real_sha = pub_mod.sha256_file

    def _patched_sha(p: Path) -> str:
        if Path(p).name == "viewer.js":
            return "f" * 64
        return real_sha(p)

    monkeypatch.setattr(pub_mod, "sha256_file", _patched_sha)
    d_after = source_digest()
    assert d_after != d_before


def test_html_viewer_v130_closure_regressions(tmp_path: Path) -> None:
    """Regressions for v1.3.0 audit: ANA_MIXED Force_Ana_Off, MODE_ENTRY override, SSO, reg_width=64, flip_chip aux."""
    spec = tmp_path / "closure.xlsx"
    generate_excel_template(ASIC_TECH, spec, with_examples=True, overwrite=True)
    wb = openpyxl.load_workbook(spec)

    # 1. Set PAD_ADC_IN0 (ANA_MIXED) to Rst_Ana_En=1, Rst_Pull=PU
    ws_p = wb["01_PinList"]
    hdr_p = [c.value for c in ws_p[1]]
    col_pull = hdr_p.index("Rst_Pull")
    col_ana = hdr_p.index("Rst_Ana_En")
    for row in ws_p.iter_rows(min_row=2):
        if row[1].value == "PAD_ADC_IN0":
            row[col_pull].value = "PU"
            row[col_ana].value = 1
            break

    # 2. Add Attr_Override PULL=PU on PAD_MODE_EN in SCAN mode
    ws_dm = wb["04_DftPinMap"]
    hdr_dm = [c.value for c in ws_dm[1]]
    col_ovr = hdr_dm.index("Attr_Override")
    found_me = False
    for row in ws_dm.iter_rows(min_row=2):
        if row[0].value == "SCAN" and row[1].value == "PAD_MODE_EN":
            row[col_ovr].value = "PULL=PU"
            found_me = True
            break
    if not found_me:
        ws_dm.append(["SCAN", "PAD_MODE_EN", "MODE_ENTRY", "", "PULL=PU"])

    wb.save(spec)
    wb.close()

    ir = parse_spec(spec, ASIC_TECH, REG_LAYOUT)
    design = elaborate_design(ir)
    data = _extract_embedded_json(emit_html(design, tmp_path / "out_closure"))
    pad_map = {p["pad_name"]: p for p in data["pads"]}

    # ANA_MIXED: S2 interlock in func -> Force_Ana_Off restores pull=PU in SCAN -> ANA_FORCE keeps pull=NONE in ATB
    p_adc = pad_map["PAD_ADC_IN0"]
    assert p_adc["states"]["func"]["ana_en"] == 1
    assert p_adc["states"]["func"]["pull"] == "NONE"
    assert p_adc["states"]["dft:SCAN"]["ana_en"] == 0
    assert p_adc["states"]["dft:SCAN"]["pull"] == "PU"
    assert p_adc["states"]["dft:ATB"]["ana_en"] == 1
    assert p_adc["states"]["dft:ATB"]["pull"] == "NONE"

    # MODE_ENTRY in SCAN: in_iso == 1, respects PULL=PU override, keeps ie=1, oe=0
    p_me = pad_map["PAD_MODE_EN"]
    assert p_me["states"]["dft:SCAN"]["in_iso"] == 1
    assert p_me["states"]["dft:SCAN"]["pull"] == "PU"
    assert p_me["states"]["dft:SCAN"]["ie"] == 1
    assert p_me["states"]["dft:SCAN"]["oe"] == 0

    # No-hold / Sleep_Mode=NONE pad stays badge="FUNC" in sleep mode
    p_no_sleep = next(
        p
        for p in data["pads"]
        if p["pad_kind"] in ("DIGITAL", "ANA_MIXED")
        and (not p["hold_ctrl"] or p["sleep_mode"] == "NONE")
        and p["pad_name"] != "PAD_MODE_EN"
    )
    assert p_no_sleep["states"]["sleep"]["badge"] == "FUNC"

    # 3. Bank SSO parity with linter.py (Clock + Output/IO + SCAN_OUT/SCAN_BI) and 0 PG pairs -> sso_limit=0, sso_warn=True
    for b in data["banks"]:
        expected_out_hs = sum(
            1
            for p in ir.pads
            if p.io_bank == b["name"]
            and p.is_signal_pad
            and (
                p.signal_class in ("HighSpeed", "Clock")
                or any(ir.signal_attrs[s].dir in ("O", "IO") for s in p.funcs.values() if s in ir.signal_attrs)
                or any(d.pad_name == p.pad_name and d.dft_role in ("SCAN_OUT", "SCAN_BI") for d in ir.dft_pin_maps)
            )
        )
        assert b["out_hs_cnt"] == expected_out_hs
    spec_sso = _make_minimal_spec(tmp_path / "sso.xlsx")
    wb2 = openpyxl.load_workbook(spec_sso)
    ws_p2 = wb2["01_PinList"]
    # Remove PG pads so bank has 0 PG pairs while PAD_G0 is IO output
    for ridx in range(ws_p2.max_row, 1, -1):
        if ws_p2.cell(ridx, 3).value == "PG":
            ws_p2.delete_rows(ridx)
    wb2.save(spec_sso)
    wb2.close()
    ir_sso = parse_spec(spec_sso, ASIC_TECH, REG_LAYOUT)
    data_sso = _extract_embedded_json(emit_html(elaborate_design(ir_sso), tmp_path / "out_sso"))
    b0 = data_sso["banks"][0]
    assert b0["pg_pairs"] == 0
    assert b0["out_hs_cnt"] == 1
    assert b0["sso_limit"] == 0
    assert b0["sso_warn"] is True

    # 4. Custom reg_width=64 layout
    rl_data = yaml.safe_load(REG_LAYOUT.read_text(encoding="utf-8"))
    rl_data["reg_width"] = 64
    rl64 = tmp_path / "reg_layout_64.yaml"
    rl64.write_text(yaml.safe_dump(rl_data, sort_keys=False), encoding="utf-8")
    spec64 = tmp_path / "spec64.xlsx"
    generate_excel_template(ASIC_TECH, spec64, with_examples=True, overwrite=True)
    _set_global(spec64, "reg_addr_step", "0x8")
    ir64 = parse_spec(spec64, ASIC_TECH, rl64)
    data64 = _extract_embedded_json(emit_html(elaborate_design(ir64), tmp_path / "out_64"))
    p_csr64 = next(p for p in data64["pads"] if p["csr"]["has_csr"])
    assert p_csr64["csr"]["reg_width"] == 64

    # 5. Flip-chip with bump coords on CORNER/POC still produces valid JSON
    spec_fc = tmp_path / "fc_aux.xlsx"
    generate_excel_template(ASIC_TECH, spec_fc, with_examples=True, overwrite=True)
    _set_global(spec_fc, "pkg_style", "flip_chip")
    wb_fc = openpyxl.load_workbook(spec_fc)
    ws_fc = wb_fc["01_PinList"]
    for idx, row in enumerate(ws_fc.iter_rows(min_row=2), start=1):
        if str(row[3].value or "").upper() != "NC":
            row[6].value = f"{idx * 100},{idx * 50}"
    wb_fc.save(spec_fc)
    wb_fc.close()
    ir_fc = parse_spec(spec_fc, ASIC_TECH, REG_LAYOUT)
    data_fc = _extract_embedded_json(emit_html(elaborate_design(ir_fc), tmp_path / "out_fc"))
    assert any(p["pad_kind"] == "CORNER" and p["bump_coord"] is not None for p in data_fc["pads"])
    assert any(p["pad_kind"] == "POC" and p["bump_coord"] is not None for p in data_fc["pads"])


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_viewer_js_syntax_check() -> None:
    proc = subprocess.run(["node", "--check", str(VIEWER_JS)], capture_output=True, text=True)
    assert proc.returncode == 0, f"viewer.js syntax error:\n{proc.stdout}\n{proc.stderr}"
