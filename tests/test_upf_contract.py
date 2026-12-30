"""Regression tests for UPF integration contract and Manifest v1.4 schema."""

from __future__ import annotations

import re
from pathlib import Path

import openpyxl
import yaml
from click.testing import CliRunner

from pinmux_gen.cli import main
from pinmux_gen.elaborator import elaborate_design
from pinmux_gen.emitters.upf import UPF_STRIP_MARKERS, UPF_SUBST_VARS, collect_upf_contract, emit_upf
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import generate_excel_template

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"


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
    else:
        ws.append([key, value, ""])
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


def test_manifest_v14_schema_and_artifacts_upf(tmp_path: Path) -> None:
    """Manifest v1.4 exposes artifacts.upf metadata and always emits top-level upf_contract."""
    spec = _make_demo_spec(tmp_path)
    runner = CliRunner()

    out_all = tmp_path / "out_all"
    res = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out_all), "--targets", "upf,manifest"],
    )
    assert res.exit_code == 0, res.output
    manifest = yaml.safe_load((out_all / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "1.4"
    assert manifest["artifacts"]["upf"] == {
        "fragment": "upf/pinmux_upf_fragment.upf",
        "version": "2.1",
        "hier_prefix_var": "PINMUX_HIER_PREFIX",
        "padring_inst_var": "PINMUX_PADRING_INST",
        "skip_phy_ports_var": "PINMUX_SKIP_PHY_PORTS",
        "subst_vars": dict(UPF_SUBST_VARS),
        "strip_markers": {k: list(v) for k, v in UPF_STRIP_MARKERS.items()},
    }
    uc = manifest["upf_contract"]
    assert uc["upf_version"] == "2.1"
    assert uc["padring_inst"] == "u_padring"
    assert uc["aon"]["supply_set"] == "SS_AON"
    assert uc["aon"]["ret_aon_module"] == "pinmux_ret_aon"
    assert uc["aon"]["domains"] == ["AON", "PD_AON"]

    # Even when UPF target is disabled (--targets rtl,manifest), upf_contract must still be emitted.
    out_rtl_only = tmp_path / "out_rtl_only"
    res2 = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out_rtl_only), "--targets", "rtl,manifest"],
    )
    assert res2.exit_code == 0, res2.output
    m2 = yaml.safe_load((out_rtl_only / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    assert m2["schema_version"] == "1.4"
    assert "upf" not in m2["artifacts"]
    assert m2["upf_contract"] == uc


def test_upf_fragment_markers_present(tmp_path: Path) -> None:
    """pinmux_upf_fragment.upf contains paired preamble and phy_ports strip markers."""
    spec = _make_demo_spec(tmp_path)
    out = tmp_path / "out"
    ir = parse_spec(spec, ASIC_TECH)
    upf_path = emit_upf(ir, out)
    txt = upf_path.read_text(encoding="utf-8")

    pre_b, pre_e = UPF_STRIP_MARKERS["preamble"]
    phy_b, phy_e = UPF_STRIP_MARKERS["phy_ports"]
    assert txt.count(pre_b) == 1
    assert txt.count(pre_e) == 1
    assert txt.index(pre_b) < txt.index(pre_e)

    assert txt.count(phy_b) == 1
    assert txt.count(phy_e) == 1
    assert txt.index(phy_b) < txt.index(phy_e)
    phy_block = txt[txt.index(phy_b) : txt.index(phy_e)]
    assert "PINMUX_SKIP_PHY_PORTS" in phy_block


def test_upf_contract_matches_fragment_ssot(tmp_path: Path) -> None:
    """Every UPF statement count in pinmux_upf_fragment.upf matches collect_upf_contract (2.1 and 1.0)."""
    for upf_ver in ("2.1", "1.0"):
        sub = tmp_path / f"v_{upf_ver.replace('.', '_')}"
        sub.mkdir()
        spec = _make_demo_spec(sub)
        _set_global(spec, "upf_version", upf_ver)
        out = sub / "out"
        design = elaborate_design(parse_spec(spec, ASIC_TECH))
        contract = collect_upf_contract(design)
        upf_txt = emit_upf(design, out).read_text(encoding="utf-8")

        if upf_ver == "2.1":
            port_stmts = re.findall(r"^\s*set_port_attributes\s+", upf_txt, re.M)
        else:
            port_stmts = re.findall(r"^\s*set_related_supply_net\s+", upf_txt, re.M)
        assert len(port_stmts) == len(contract["port_supplies"])

        csn_stmts = re.findall(r"^\s*connect_supply_net\s+", upf_txt, re.M)
        total_pg_pins = sum(len(pg["pins"]) for pg in contract["pg_connections"])
        assert len(csn_stmts) == total_pg_pins

        iso_stmts = re.findall(r"^\s*set_isolation\s+", upf_txt, re.M)
        assert len(iso_stmts) == len(contract["sleep_isolations"]["policies"])

        # Elements stored in contract must be prefix-free relative paths with elements_need_hier_prefix=True
        for pol in contract["sleep_isolations"]["policies"]:
            assert pol["elements_need_hier_prefix"] is True
            for e in pol["elements"]:
                assert "${PINMUX_HIER_PREFIX}" not in e
                assert f'"${{PINMUX_HIER_PREFIX}}{e}"' in upf_txt


def test_upf_contract_io_banks_closure(tmp_path: Path) -> None:
    """All banks referenced in port_supplies/pg_connections exist in io_banks with matching role_nets."""
    for pg_in_rtl in ("false", "true"):
        sub = tmp_path / f"pg_{pg_in_rtl}"
        sub.mkdir()
        spec = _make_demo_spec(sub)
        _set_global(spec, "pg_in_rtl", pg_in_rtl)
        contract = collect_upf_contract(parse_spec(spec, ASIC_TECH))

        assert contract["pg_in_rtl"] is (pg_in_rtl == "true")
        io_banks = contract["io_banks"]
        assert list(io_banks.keys()) == sorted(io_banks.keys())

        for ps in contract["port_supplies"]:
            b = ps["io_bank"]
            assert b in io_banks
            assert ps["supply_set"] == io_banks[b]["supply_set"]
            assert ps["power_net"] == io_banks[b]["io_supply_net"]
            assert ps["ground_net"] == io_banks[b]["io_ground_net"]

        for pg in contract["pg_connections"]:
            b = pg["io_bank"]
            assert b in io_banks
            for pinfo in pg["pins"]:
                assert io_banks[b]["role_nets"][pinfo["role"]] == pinfo["net"]

        has_phys_pg = any(pg["is_phys_pad"] for pg in contract["pg_connections"])
        assert has_phys_pg is (pg_in_rtl == "true")

    # FPGA target without supply_pins keeps pg_connections=[] and role_nets={}
    fpga_spec = _make_demo_spec(tmp_path, "fpga_spec.xlsx")
    fpga_contract = collect_upf_contract(parse_spec(fpga_spec, FPGA_TECH))
    assert fpga_contract["pg_connections"] == []
    assert all(b["role_nets"] == {} for b in fpga_contract["io_banks"].values())


def test_upf_contract_phy_and_ana_mixed_and_dual_pad(tmp_path: Path) -> None:
    """ANA_DIRECT is phy-owned & omitted from pg_connections; ANA_MIXED & dual_pad secondary handled properly."""
    spec = _make_demo_spec(tmp_path)
    contract = collect_upf_contract(parse_spec(spec, ASIC_TECH))

    phy_ports = [ps for ps in contract["port_supplies"] if ps["is_phy_owned"]]
    assert phy_ports, "Demo spec must contain ANA_DIRECT PHY-owned pads"
    phy_names = {ps["pad_name"] for ps in phy_ports}
    assert all(ps["pad_kind"] == "ANA_DIRECT" and ps["analog_sig"] for ps in phy_ports)
    pg_names = {pg["pad_name"] for pg in contract["pg_connections"]}
    assert phy_names.isdisjoint(pg_names)

    ana_mixed_pads = [ps["pad_name"] for ps in contract["port_supplies"] if ps["pad_kind"] == "ANA_MIXED"]
    assert ana_mixed_pads
    assert [a["pad_name"] for a in contract["ana_mixed_checks"]] == ana_mixed_pads

    # Dual-pad secondary port appears in port_supplies, but is skipped in pg_connections / sleep_isolations / ana_mixed_checks
    custom_tech = tmp_path / "dual_tech.yaml"
    tech_data = yaml.safe_load(ASIC_TECH.read_text(encoding="utf-8"))
    tech_data["io_cells"]["LVDS_DUAL_1V8"] = {
        "module": "LVDS_DUAL_1V8_CELL",
        "category": "digital_bi",
        "dual_pad": True,
        "voltages": ["1.8V"],
        "ports": {
            "pad_p": "PADP",
            "pad_n": "PADN",
            "i": "A",
            "o": "Y",
            "oe": {"name": "OE", "active": "high"},
            "ie": {"name": "IE", "active": "high"},
            "hold": {"name": "HOLD", "active": "high"},
        },
        "supply_pins": {"io_vdd": "VDDIO", "io_vss": "VSSIO"},
    }
    custom_tech.write_text(yaml.safe_dump(tech_data, sort_keys=False), encoding="utf-8")

    dual_spec = _make_demo_spec(tmp_path, "dual_spec.xlsx")
    wb = openpyxl.load_workbook(dual_spec)
    ws_pin = wb["01_PinList"]
    hdr = [c.value for c in ws_pin[1]]
    if "Pad_Role" not in hdr:
        ws_pin.cell(row=1, column=len(hdr) + 1, value="Pad_Role")
        hdr.append("Pad_Role")
    row_p: list[object] = [""] * len(hdr)
    row_n: list[object] = [""] * len(hdr)
    for idx, col in enumerate(hdr):
        if col == "Ring_Order":
            row_p[idx], row_n[idx] = 200, 201
        elif col == "Pad_Name":
            row_p[idx], row_n[idx] = "PAD_LVDS_P", "PAD_LVDS_N"
        elif col == "Pad_Kind":
            row_p[idx], row_n[idx] = "DIGITAL", "DIGITAL"
        elif col == "Ball_No":
            row_p[idx], row_n[idx] = "M1", "M2"
        elif col == "Side":
            row_p[idx], row_n[idx] = "E", "E"
        elif col == "Ring_Row":
            row_p[idx], row_n[idx] = "OUTER", "OUTER"
        elif col == "IO_Bank":
            row_p[idx], row_n[idx] = "BANK0_1V8", "BANK0_1V8"
        elif col == "Power_Domain":
            row_p[idx], row_n[idx] = "MAIN", "MAIN"
        elif col == "CSR_Group":
            row_p[idx], row_n[idx] = "MAIN_NS", "MAIN_NS"
        elif col == "IO_Voltage":
            row_p[idx], row_n[idx] = "1.8V", "1.8V"
        elif col == "Cell_Type":
            row_p[idx], row_n[idx] = "LVDS_DUAL_1V8", "LVDS_DUAL_1V8"
        elif col == "Pad_Role":
            row_p[idx], row_n[idx] = "P", "N"
        elif col == "Diff_Pair":
            row_p[idx], row_n[idx] = "LVDS_CLK", "LVDS_CLK"
        elif col == "Func0":
            row_p[idx] = "LVDS_TX"
        elif col == "Rst_Func":
            row_p[idx], row_n[idx] = 0, 0
        elif col == "Rst_IE":
            row_p[idx], row_n[idx] = "AUTO", "AUTO"
        elif col == "Rst_OE":
            row_p[idx], row_n[idx] = "AUTO", "AUTO"
        elif col == "Rst_Pull":
            row_p[idx], row_n[idx] = "NONE", "NONE"
        elif col == "Rst_SMT":
            row_p[idx], row_n[idx] = 0, 0
        elif col == "Rst_SR":
            row_p[idx], row_n[idx] = "SLOW", "SLOW"
        elif col == "Hold_Ctrl":
            row_p[idx] = "pmu_hold_main"
        elif col == "Sleep_Mode":
            row_p[idx], row_n[idx] = "KEEP", "NONE"
    ws_pin.append(row_p)
    ws_pin.append(row_n)
    ws_sig = wb["02_SignalAttr"]
    ws_sig.append(["LVDS_TX", "lvds0", "O", 0, "high", "N", "N", "REG_SEL", "expand"])
    wb.save(dual_spec)
    wb.close()

    dual_contract = collect_upf_contract(parse_spec(dual_spec, custom_tech))
    ps_names = {ps["pad_name"] for ps in dual_contract["port_supplies"]}
    assert {"PAD_LVDS_P", "PAD_LVDS_N"}.issubset(ps_names)
    dual_pg_names = {pg["pad_name"] for pg in dual_contract["pg_connections"]}
    assert "PAD_LVDS_P" in dual_pg_names
    assert "PAD_LVDS_N" not in dual_pg_names
    iso_pads = {pol["pad_name"] for pol in dual_contract["sleep_isolations"]["policies"]}
    assert "PAD_LVDS_P" in iso_pads
    assert "PAD_LVDS_N" not in iso_pads


def test_upf_contract_warnings_and_determinism(tmp_path: Path) -> None:
    """Missing Hold_Ctrl populates unisolated_pads; merged domain sets warning; two runs are byte-identical."""
    spec = _make_demo_spec(tmp_path)
    _set_global(spec, "split_by_domain", "false")
    _modify_pin_row(spec, "PAD_UART0_TX", "Hold_Ctrl", "")
    _modify_pin_row(spec, "PAD_UART0_TX", "Sleep_Mode", "NONE")

    runner = CliRunner()
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    r1 = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out1), "--targets", "upf,manifest"],
    )
    r2 = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out2), "--targets", "upf,manifest"],
    )
    assert r1.exit_code == 0, r1.output
    assert r2.exit_code == 0, r2.output

    m1_bytes = (out1 / "manifest" / "pinmux_manifest.yaml").read_bytes()
    m2_bytes = (out2 / "manifest" / "pinmux_manifest.yaml").read_bytes()
    assert m1_bytes == m2_bytes

    m1_text = m1_bytes.decode("utf-8")
    assert "&id" not in m1_text and "*id" not in m1_text
    manifest = yaml.safe_load(m1_text)
    sleep_iso = manifest["upf_contract"]["sleep_isolations"]
    assert sleep_iso["merged_domain_bypass_warning"] is True
    assert any(u["pad_name"] == "PAD_UART0_TX" and u["upf_domain"] == "PD_MAIN" for u in sleep_iso["unisolated_pads"])
    assert all(p["pad_name"] != "PAD_UART0_TX" for p in sleep_iso["policies"])

    upf_txt = (out1 / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "split_by_domain=false merges multiple domains" in upf_txt
    assert "unisolated non-AON pad PAD_UART0_TX" in upf_txt
