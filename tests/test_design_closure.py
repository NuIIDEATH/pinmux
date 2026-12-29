"""End-to-end regression cases from AUDIT.md."""

import csv
import shutil
from pathlib import Path

import openpyxl
import pytest
import yaml
from click.testing import CliRunner

from pinmux_gen.cli import main
from pinmux_gen.elaborator import elaborate_design
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import generate_excel_template
from tests._sim import detect_sim, run_sv_sim

REPO_ROOT = Path(__file__).resolve().parents[1]
TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"
LAYOUT = REPO_ROOT / "config" / "reg_layout.yaml"


@pytest.fixture
def spec(tmp_path):
    x = tmp_path / "demo.xlsx"
    generate_excel_template(TECH, x, with_examples=True)
    return x


def edit(spec, changes):
    w = openpyxl.load_workbook(spec)
    for s, addr, v in changes:
        ws = w.worksheets[s]
        if addr == "append":
            ws.append(v)
        else:
            ws[addr] = v
    w.save(spec)


def generate(spec, tech=TECH, layout=LAYOUT, extra=()):
    return CliRunner().invoke(
        main,
        [
            "gen",
            "--strict",
            "--tech",
            str(tech),
            "--spec",
            str(spec),
            "--out",
            str(spec.parent / "out"),
            "--reg-layout",
            str(layout),
            *extra,
        ],
    )


@pytest.mark.parametrize(
    "changes",
    [
        [(3, "C3", "dft_scan_mode & 2'b10")],
        [(3, "C3", "dft_scan_mode & 1'b2")],
        [(3, "C3", "a & ~a")],
        [(4, "append", ["ATB", "PAD_UART0_TX", "SCAN_IN", "dft_scan_clk", ""])],
        [(4, "E2", "IE=0;OE=1")],
        [(1, "T10", "AUTO")],
        [(1, "T10", "=0")],
        [(5, "append", ["BANK0_1V8", "VDDIO_1V8", "VSSIO", "VDD_CHANGED", "VSS", "1.8V", 12])],
        [(4, "B2", None)],
        [(1, "W26", "pad_adc_in0_pad_ie")],
        [(2, "I2", "pack"), (1, "AB7", "GPIO0[00]"), (1, "AB26", None), (1, "AC22", None)],
        *[
            [(0, "B6", "flip_chip")] + [(1, f"G{i}", f"{i},100" if i != 7 else bad) for i in range(2, 31)]
            for bad in ("6.0,100", "nan,100")
        ],
    ],
)
def test_bad_sheet(spec, changes):
    edit(spec, changes)
    r = generate(spec)
    assert r.exit_code == 1 and "ERROR" in r.output, (r.output, r.exception)
    if any(c[2] == "GPIO0[00]" for c in changes):
        assert "E_IDENT_COLLISION" in r.output, r.output
    assert not (spec.parent / "out").exists()


@pytest.mark.parametrize(
    "path,change",
    [
        (TECH, lambda t: t["io_cells"]["I2C_1V8_FS"]["ports"].pop("od")),
        (TECH, lambda t: t["io_cells"]["I2C_1V8_FS"]["ports"]["ds"].update(width="bad")),
        (TECH, lambda t: t["io_cells"]["GPIO_1V8_BI"].update(module=None)),
        (TECH, lambda t: t["io_cells"]["I2C_1V8_FS"]["encode"]["ds"].update({"4mA": "2'b10"})),
        (TECH, lambda t: t["phys_cells"]["VDDIO_1V8"].update(supply_pins=["VCCIO"])),
        (LAYOUT, lambda t: t["pad_reg_fields"][0].update(warl_require="ports.func_sel")),
        (LAYOUT, lambda t: t["external_csr_tool"].update(core_cfg_port_pattern="cfg_{reg_lower}")),
        (LAYOUT, lambda t: t["in_mux_reg"].update(name_template="IN_MUX_{signal_lower}")),
        (LAYOUT, lambda t: t["in_mux_reg"].update(base_align=5)),
        (TECH, lambda t: t.update(bump_origin_offset=[1])),
        (TECH, lambda t: t.update(bump_origin_offset=["bad", 0])),
        (TECH, lambda t: t.update(bump_origin_offset=[True, 0])),
        (TECH, lambda t: t.update(bump_origin_offset=[float("nan"), 0])),
        (TECH, lambda t: t.update(bump_origin_offset=123)),
    ],
)
def test_bad_yaml(spec, path, change):
    obj = yaml.safe_load(path.read_text())
    change(obj)
    y = spec.with_suffix(".yaml")
    y.write_text(yaml.safe_dump(obj))
    r = generate(spec, **({"tech": y} if path == TECH else {"layout": y}))
    assert r.exit_code == 1 and "ERROR" in r.output, (r.output, r.exception)
    assert not (spec.parent / "out").exists()


def test_snapshot(spec):
    ir = parse_spec(spec, TECH)
    d = elaborate_design(ir)
    ir.get_pad("PAD_GPIO1_2").sleep_mode = "TIE1"
    assert d.ir.get_pad("PAD_GPIO1_2").sleep_mode == "TIE0"


@pytest.mark.parametrize("other,expected", [("PAD_WKUP_RX", 1), ("PAD_UART0_RX", 0)])
def test_swap(spec, other, expected):
    assert generate(spec).exit_code == 0
    p = spec.parent / "out/pkg_pcb/pkg_pinmap.csv"
    with p.open() as f:
        rows = list(csv.DictReader(f))
    by = {r["Pad_Name"]: r for r in rows}
    a, b = by["PAD_UART0_TX"], by[other]
    a["Ball_No"], b["Ball_No"] = b["Ball_No"], a["Ball_No"]
    with p.open("w") as f:
        wr = csv.DictWriter(f, fieldnames=rows[0].keys())
        wr.writeheader()
        wr.writerows(rows)
    r = CliRunner().invoke(main, ["diff-pkg", "--spec", str(spec), "--tech", str(TECH), "--returned", str(p)])
    assert r.exit_code == expected, r.output


def simulate(spec, body, files):
    tb = spec.parent / "tb.sv"
    tb.write_text("`timescale 1ns/1ps\nmodule tb;\n" + body + "\nendmodule\n")
    rtl = spec.parent / "out/rtl"
    r = run_sv_sim([tb, *[rtl / (f + ".sv") for f in files]], "tb", spec.parent / "sim_dc")
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(detect_sim() is None, reason="No SV simulator installed")
@pytest.mark.parametrize("fpga", [False, True])
def test_sleep_sequence(spec, fpga):
    r = generate(spec, FPGA_TECH if fpga else TECH, extra=("--csr-tech", str(TECH)))
    assert r.exit_code == 0, r.output
    simulate(
        spec,
        """
logic hold=0, save=0, iso=0, scl=0, atb=0, ip=0;
logic [2:0] sleep_mode=3;
wire oe, he, scl_hold, scl_d, scl_q, od_oe, me, qoe, qip;
dft_pad_bypass_main d(.main_pad_hold(hold),.dft_iddq_mode(1'b0),.dft_scan_mode(1'b0),.dft_atb_mode(atb),
 .pad_gpio1_2_core_sleep_mode(sleep_mode),.pad_gpio1_2_core_oe(1'b1),.pad_gpio1_2_core_ana_en(1'b0),
 .pad_gpio1_2_pad_oe(oe),.pad_gpio1_2_pad_hold_en(he),
 .pad_i2c0_sda_core_sleep_mode(3'd2),.pad_i2c0_sda_core_ana_en(1'b0),.pad_i2c0_sda_pad_oe(od_oe),
 .pad_i2c0_scl_core_sleep_mode(3'd4),.pad_i2c0_scl_core_o(scl),.pad_i2c0_scl_pad_o(scl_d),
 .pad_i2c0_scl_soft_hold_en(scl_hold));
dft_pad_bypass_aon a(.dft_iddq_mode(1'b0),.dft_scan_mode(1'b0),.dft_atb_mode(atb),
 .pad_mode_en_core_ie(1'b0),.pad_mode_en_core_ana_en(1'b1),.pad_mode_en_pad_ie(me));
pinmux_ret_aon ret(.clk(1'b0),.rst_n(1'b1),.pmu_save_main(save),
 .pad_gpio1_2_in_oe(iso ? 1'b0 : oe),.pad_gpio1_2_in_hold_en(iso ? 1'b1 : he),.pad_gpio1_2_out_oe(qoe),
 .pad_gpio0_0_in_hold_en(hold),.pad_gpio0_0_in_o(ip),.pad_gpio0_0_out_o(qip),
 .pad_i2c0_scl_in_o(iso ? 1'b0 : scl_d),.pad_i2c0_scl_soft_hold_en(iso ? 1'b1 : scl_hold),.pad_i2c0_scl_out_o(scl_q));
initial begin
 #1; if(me!==1) $fatal(1,"MODE_ENTRY");
 scl=1; ip=1; #1; hold=1; #1; scl=0; ip=0; #1;
 if(qoe!==0 || od_oe!==0 || scl_q!==1) $fatal(1,"HIGHZ/OD/KEEP");
 """
        + ('if(qip!==1) $fatal(1,"missing FPGA RTE");' if fpga else "")
        + """
 save=1; #1; iso=1; #1; hold=1'bx; sleep_mode='x; #1;
 if(qoe!==0 || scl_q!==1) $fatal(1,"isolation");
 sleep_mode=1; hold=1; iso=0; #1; save=0; #1;
 if(qoe!==1) $fatal(1,"wake TIE0");
 save=1; #1; iso=1; #1;
 if(qoe!==1) $fatal(1,"TIE0 lost");
 iso=0; hold=0; #1; save=0; scl=1; #1; atb=1; #1; scl=0; #1;
 if(scl_q!==1) $fatal(1,"ATB hold");
end
""",
        ["dft_pad_bypass_main", "dft_pad_bypass_aon", "pinmux_ret_aon"],
    )


@pytest.mark.skipif(detect_sim() is None, reason="No SV simulator installed")
def test_hook_and_xor(spec):
    edit(spec, [(0, "B8", "port_hook"), (3, "C3", "scan_a ^ scan_b")])
    r = generate(spec)
    assert r.exit_code == 0, r.output
    import re

    sdc = (spec.parent / "out/sdc/pinmux_case_scan.sdc").read_text()
    assert sorted(re.findall(r'set_case_analysis ([01]) .*scan_[ab]"\]', sdc)) == ["0", "1"]
    simulate(
        spec,
        """
wire an,ie,oe;
wire [1:0] pull_state;
dft_pad_bypass_aon dut(.pad_adc_in0_core_ana_en(1'b1),.pad_adc_in0_core_ie(1'b1),.pad_adc_in0_core_oe(1'b1),.pad_adc_in0_core_pull(2'd1),.pad_adc_in0_pad_ie(ie),.pad_adc_in0_pad_oe(oe),.pad_adc_in0_pad_pull(pull_state),.pad_adc_in0_pad_ana_en(an));
initial #1 if({an,ie,oe,pull_state}!==5'b10000) $fatal(1,"hook interlock");
""",
        ["dft_pad_bypass_aon"],
    )


def test_publish(spec, monkeypatch):
    out = spec.parent / "out"
    assert generate(spec).exit_code == 0
    custom = out / "rtl/notes.txt"
    custom.write_text("mine")

    def files():
        return {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}

    first = files()
    edit(spec, [(0, "B6", "wire_bond_staggered"), (1, "F7", "INNER")])

    def fail(*args):
        raise RuntimeError("external failure")

    monkeypatch.setattr("pinmux_gen.cli.run_external_csr", fail)
    assert generate(spec, extra=("--run-csr",)).exit_code == 2
    assert files() == first
    assert generate(spec).exit_code == 0
    assert custom.read_text() == "mine"
    manifest = yaml.safe_load((out / "manifest/pinmux_manifest.yaml").read_text())
    assert manifest["provenance"]["artifacts"]["rtl/pinmux_pkg.sv"]
    smoke = (out / "verify/tb_pinmux_smoke.sv").read_text()
    assert "pinmux_ref_top u_dut" in smoke and "PINMUX_SMOKE_PASS" in smoke
    edit(spec, [(0, "B6", "flip_chip")] + [(1, f"G{i}", f"{i},100") for i in range(2, 31)])
    assert generate(spec).exit_code == 0
    assert not (out / "pnr/chip.io").exists()
    assert (out / "pnr/innovus_bump.tcl").exists()


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="tclsh not installed")
def test_innovus_handoff(spec):
    import subprocess

    edit(spec, [(0, "B6", "wire_bond_staggered"), (1, "F7", "INNER")])
    r = generate(spec)
    assert r.exit_code == 0, r.output
    check = spec.parent / "out/pnr/innovus_check.tcl"
    assert check.exists()
    text = check.read_text(encoding="utf-8")
    assert "INNER" in text and "POC_OUT" in text and "/POC" in text
    assert "VDDIO_1V8" in text
    for callback, code in [
        ("", 1),
        ('return [expr {$kind ne "row"}]', 1),
        ('return [expr {$kind ne "net"}]', 1),
        (
            'foreach a $args { if {[string first "$" $a] >= 0} { puts "UNEXPANDED:$a"; return 0 } }; return 1',
            0,
        ),
    ]:
        drv = spec.parent / "driver.tcl"
        drv.write_text(
            'set PINMUX_HIER_PREFIX "u_chip/"\n'
            + ("proc pinmux_verify {kind args} {" + callback + "}\n" if callback else "")
            + f"source {{{check}}}\n",
            encoding="utf-8",
        )
        assert subprocess.run(["tclsh", str(drv)]).returncode == code

    # Flip-chip mode emits bump checks
    edit(spec, [(0, "B6", "flip_chip")] + [(1, f"G{i}", f"{i},100") for i in range(2, 31)])
    r_fc = generate(spec)
    assert r_fc.exit_code == 0, r_fc.output
    fc_text = check.read_text(encoding="utf-8")
    assert "_pinmux_require bump " in fc_text


def test_custom_supply_and_analog_sink(spec):
    edit(spec, [(0, "B7", "true"), (0, "B6", "flip_chip")] + [(1, f"G{i}", f"{i},100") for i in range(2, 31)])
    t = yaml.safe_load(TECH.read_text())
    t["phys_cells"]["VDDIO_1V8"].update(supply_pins=["VCCIO"], supply_roles={"VCCIO": "io_vdd"})
    t["io_cells"]["PAD_ANA_ONLY_1V8"]["bank_net_sinks"] = {"POC": "poc_h"}
    y = spec.with_suffix(".yaml")
    y.write_text(yaml.safe_dump(t))
    r = generate(spec, y)
    assert r.exit_code == 0, r.output
    out = spec.parent / "out"
    upf = (out / "upf/pinmux_upf_fragment.upf").read_text()
    assert any("connect_supply_net VDDIO_1V8 " in ln and "/VCCIO" in ln for ln in upf.splitlines())
    assert "bump_pad_vddio_b0 -net VDDIO_1V8" in (out / "pnr/innovus_bump.tcl").read_text()
    assert any(
        "PANALOG_ESD_1V8 " in ln and ".POC(bank_ana_poc_h)" in ln
        for ln in (out / "rtl/padring_asic.sv").read_text().splitlines()
    )


@pytest.mark.skipif(detect_sim() is None, reason="No SV simulator installed")
def test_explicit_literals_and_xor_reach_rtl(spec):
    edit(spec, [(3, "C3", "(scan_a ^ scan_b) & 1'b1 & ~0")])
    r = generate(spec)
    assert r.exit_code == 0, r.output
    d = elaborate_design(parse_spec(spec, TECH))
    case = next(c for c in d.sdc_cases if c.key == "dft:SCAN")
    pins = ",".join(f".{name[2:]}(1'b{bit})" for name, bit in case.assignments)
    simulate(
        spec,
        f"""
wire oe;
dft_pad_bypass_main dut({pins},.main_pad_hold(1'b0),.pad_uart0_tx_core_oe(1'b0),.pad_uart0_tx_core_ana_en(1'b0),.pad_uart0_tx_pad_oe(oe));
initial #1 if(oe!==1'b1) $fatal(1,"case_analysis did not activate SCAN");
""",
        ["dft_pad_bypass_main"],
    )


def test_save_independence(spec):
    edit(spec, [(0, "B14", "pmu_save_{domain_lower}")])
    r = generate(spec)
    assert r.exit_code == 1 and "pmu_save_main" in r.output, r.output


def test_snapshot_views(spec):
    d = elaborate_design(parse_spec(spec, TECH))
    d.ir.get_pad("PAD_GPIO1_2").sleep_mode = "TIE1"
    assert d.ir.get_pad("PAD_GPIO1_2").sleep_mode == "TIE0"
    with pytest.raises(TypeError):
        d.pad_by_name["PAD_GPIO1_2"].static_fallbacks["sleep_mode"] = "3'd2"
    with pytest.raises(TypeError):
        d.symbols.artifact_paths["rtl:pkg"] = "oops"


def test_user_file_protection(spec):
    assert generate(spec).exit_code == 0
    out = spec.parent / "out"
    modified = out / "rtl/pinmux_pkg.sv"
    modified.write_text("local edits")
    r = generate(spec)
    assert r.exit_code == 1 and modified.read_text() == "local edits"


@pytest.mark.parametrize("sheet,cell", [(2, "C2"), (3, "B2"), (1, "K6")])
def test_required_columns(spec, sheet, cell):
    edit(spec, [(sheet, cell, None)])
    r = generate(spec)
    assert r.exit_code == 1 and "E_SHEET_INVALID" in r.output, r.output


def test_partial_build_cannot_mix_changed_inputs(spec):
    assert generate(spec).exit_code == 0
    out = spec.parent / "out"
    snapshot = (out / "pinmux_spec.snapshot.yaml").read_bytes()
    edit(spec, [(1, "U11", "HIGHZ")])
    r = generate(spec, extra=("--targets", "rtl"))
    assert r.exit_code == 1 and (out / "pinmux_spec.snapshot.yaml").read_bytes() == snapshot


def test_interrupted_publish_rolls_back(spec, monkeypatch):
    assert generate(spec).exit_code == 0
    out = spec.parent / "out"

    def contents():
        return {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}

    orig = contents()
    edit(spec, [(1, "U11", "HIGHZ")])
    replace = Path.replace

    def interrupted(path, dest):
        if "generated" in path.parts and path.name == "pinmux_pkg.sv":
            raise OSError("simulated failure")
        return replace(path, dest)

    monkeypatch.setattr(Path, "replace", interrupted)
    r = generate(spec)
    assert r.exit_code == 1 and "simulated failure" in r.output
    assert contents() == orig
