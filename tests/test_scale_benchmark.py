"""320+ pin deterministic SoC scale benchmark (Track A / Phase A3)."""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from click.testing import CliRunner
from systemrdl import RDLCompiler

from pinmux_gen.cli import main
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.pkg_diff import diff_package
from pinmux_gen.utils import sha256_file
from tests._fixtures import build_320pin_soc_spec
from tests._stubs import STUBS_SV

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"


def _tree_sha256(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): sha256_file(p) for p in sorted(root.rglob("*")) if p.is_file()}


def test_scale_320pin_soc_end_to_end(tmp_path: Path) -> None:
    """320+ pin SoC compiles strictly in <5s, passes Verilator/PeakRDL/tclsh/diff-pkg, and is byte-identical."""
    spec = build_320pin_soc_spec(tmp_path / "soc320.xlsx")

    t0 = time.perf_counter()
    ir = parse_spec(spec, ASIC_TECH)
    res = lint_ir(ir)
    assert not res.errors, f"Lint errors: {[e.format_line() for e in res.errors]}"
    assert not res.warnings, f"Lint warnings: {[w.format_line() for w in res.warnings]}"
    assert len(ir.pads) >= 320, f"Expected >=320 pads, got {len(ir.pads)}"

    runner = CliRunner()
    out1 = tmp_path / "out1"
    r1 = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out1), "--targets", "all", "--strict"],
    )
    elapsed = time.perf_counter() - t0
    assert r1.exit_code == 0, r1.output
    assert elapsed < 5.0, f"320-pin compile took {elapsed:.2f}s (target < 5.0s)"

    # Determinism (including .xlsx)
    out2 = tmp_path / "out2"
    r2 = runner.invoke(
        main,
        ["gen", "--spec", str(spec), "--tech", str(ASIC_TECH), "--out", str(out2), "--targets", "all", "--strict"],
    )
    assert r2.exit_code == 0, r2.output
    assert _tree_sha256(out1) == _tree_sha256(out2)

    # PeakRDL compiles all 5 CSR groups
    rdl_files = sorted((out1 / "csr").glob("*.rdl"))
    assert len(rdl_files) == 5
    for rdl in rdl_files:
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl))
        rdlc.elaborate()

    # Round-trip diff-pkg: 0 errors, 0 infos
    dres = diff_package(spec, out1 / "pkg_pcb" / "pkg_pinmap.csv", ASIC_TECH)
    assert not dres.errors and not dres.infos

    # Strict Verilator lint on all RTL + safety assertions (both default & -DFORMAL)
    if shutil.which("verilator"):
        stubs = tmp_path / "stubs320.sv"
        stubs.write_text(STUBS_SV, encoding="utf-8")
        vlt = tmp_path / "strict320.vlt"
        vlt.write_text(
            "`verilator_config\n"
            'lint_off -rule UNUSEDSIGNAL -file "*/stubs320.sv"\n'
            'lint_off -rule UNDRIVEN -file "*/stubs320.sv"\n',
            encoding="utf-8",
        )
        sv_files = [
            *sorted((out1 / "rtl").glob("*.sv")),
            *sorted((out1 / "wrappers").glob("*.sv")),
            out1 / "verify" / "pinmux_safety_assertions.sv",
        ]
        vp = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-Wno-DECLFILENAME",
                "-Wno-MULTITOP",
                str(vlt),
                str(stubs),
                *[str(p) for p in sv_files],
            ],
            capture_output=True,
            text=True,
        )
        assert vp.returncode == 0, f"Verilator strict lint failed:\n{vp.stdout}\n{vp.stderr}"

        vp_f = subprocess.run(
            [
                "verilator",
                "--lint-only",
                "-Wall",
                "-DFORMAL",
                "-Wno-DECLFILENAME",
                "-Wno-MULTITOP",
                str(out1 / "verify" / "pinmux_safety_assertions.sv"),
            ],
            capture_output=True,
            text=True,
        )
        assert vp_f.returncode == 0, f"Verilator -DFORMAL lint failed:\n{vp_f.stdout}\n{vp_f.stderr}"

    # tclsh dry-run over SDC, SNPS/CDNS preserve, ICC2 IO placement, and UPF
    if shutil.which("tclsh"):
        sdc_files = sorted(str(p) for p in (out1 / "sdc").glob("*.sdc"))
        drv = tmp_path / "dry_run_320.tcl"
        drv.write_text(
            f"""
set PINMUX_HIER_PREFIX "u_top/"
set PINMUX_PADRING_INST "u_padring"
proc get_pins {{args}} {{ return [lindex $args end] }}
proc get_cells {{args}} {{ return [lindex $args end] }}
proc get_nets {{args}} {{ return [lindex $args end] }}
proc get_designs {{args}} {{ return [lindex $args end] }}
proc set_case_analysis {{val obj}} {{}}
proc set_false_path {{args}} {{}}
proc set_dont_touch {{obj}} {{}}
proc set_size_only {{obj val}} {{}}
proc set_ungroup {{obj val}} {{}}
proc get_db {{kind pat}} {{ return [list $pat] }}
proc set_db {{objs attr val}} {{}}
proc create_cell {{args}} {{}}
proc create_net {{args}} {{}}
proc connect_net {{args}} {{}}
proc create_io_ring {{args}} {{}}
proc get_io_guides {{args}} {{ return "all_guides" }}
proc add_to_io_guide {{args}} {{}}
proc place_io {{args}} {{}}
proc create_io_filler_cells {{args}} {{}}
proc _check_no_dollar {{val}} {{
  foreach tok $val {{
    if {{[string first "$" $tok] >= 0}} {{
      puts "UNEXPANDED_VAR: $tok"
      exit 1
    }}
  }}
}}
proc set_port_attributes {{args}} {{}}
proc set_related_supply_net {{args}} {{}}
proc connect_supply_net {{args}} {{
  foreach a $args {{ _check_no_dollar $a }}
}}
proc set_isolation {{args}} {{
  foreach a $args {{ _check_no_dollar $a }}
}}
proc set_isolation_control {{args}} {{}}
proc pinmux_verify {{kind args}} {{
  foreach a $args {{ _check_no_dollar [list $a] }}
  return 1
}}

foreach f [list {" ".join(sdc_files)}] {{
  source $f
}}
set PINMUX_STAGE "synth"
source "{out1 / "pnr" / "pinmux_preserve_snps.tcl"}"
source "{out1 / "pnr" / "pinmux_preserve_cdns.tcl"}"
set PINMUX_STAGE "pnr"
source "{out1 / "pnr" / "pinmux_preserve_snps.tcl"}"
source "{out1 / "pnr" / "pinmux_preserve_cdns.tcl"}"
source "{out1 / "pnr" / "icc2_io_place.tcl"}"
source "{out1 / "pnr" / "innovus_check.tcl"}"
source "{out1 / "upf" / "pinmux_upf_fragment.upf"}"
puts "TCLSH_320_PASS"
""",
            encoding="utf-8",
        )
        tp = subprocess.run(["tclsh", str(drv)], capture_output=True, text=True)
        assert tp.returncode == 0 and "TCLSH_320_PASS" in tp.stdout, tp.stdout + tp.stderr
