"""CLI entrypoint for pinmux_gen v1.4."""

from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import click
import openpyxl.utils.exceptions
import yaml

from . import __version__
from .csr_adapter import emit_csr_rdl, run_external_csr
from .elaborator import ElaboratedDesign, elaborate_design
from .emitters.html import emit_html
from .emitters.manifest import emit_manifest
from .emitters.pkg_pcb import emit_pkg_pcb
from .emitters.pnr import emit_pnr
from .emitters.rtl import emit_rtl
from .emitters.sdc import emit_sdc
from .emitters.sw import emit_sw
from .emitters.upf import emit_upf
from .emitters.verify import emit_verify
from .emitters.wrappers import emit_wrappers
from .linter import lint_ir
from .parser import parse_spec, write_snapshot
from .pkg_diff import diff_package
from .publication import TARGETS as ALL_TARGETS
from .publication import publish
from .spec_diff import diff_specs
from .template_gen import generate_excel_template
from .yaml_spec import excel_to_yaml, yaml_to_excel


def _find_default_asic_tech() -> Path | None:
    """Safely search for bundled config/pad_tech_asic.yaml relative to CWD or package."""
    candidates = [
        Path.cwd() / "config" / "pad_tech_asic.yaml",
        Path(__file__).resolve().parent / "config" / "pad_tech_asic.yaml",
    ]
    pkg_parent = Path(__file__).resolve().parents
    if len(pkg_parent) > 2:
        candidates.append(pkg_parent[2] / "config" / "pad_tech_asic.yaml")
    for c in candidates:
        if c.is_file():
            return c
    return None


@click.group()
@click.version_option(__version__, prog_name="pinmux_gen")
def main() -> None:
    """pinmux_gen: SoC Pinmux compiler (Excel/YAML -> RTL / Wrappers / SystemRDL / SW / PnR / SDC / UPF / Verify / PCB / HTML / Manifest)."""


_CLI_INPUT_ERRORS = (
    OSError,
    ValueError,
    yaml.YAMLError,
    openpyxl.utils.exceptions.InvalidFileException,
    zipfile.BadZipFile,
)


@main.command("init-excel")
@click.option("--tech", type=click.Path(exists=True, path_type=Path), required=True, help="Path to pad_tech_*.yaml")
@click.option("--out", "out_path", type=click.Path(path_type=Path), required=True, help="Output Excel path")
@click.option("--with-examples", is_flag=True, help="Populate demo SoC rows")
@click.option("--force", is_flag=True, help="Overwrite existing output file")
def cmd_init_excel(tech: Path, out_path: Path, with_examples: bool, force: bool) -> None:
    """Generate a standardized 7-sheet pinmux_spec.xlsx template."""
    try:
        created = generate_excel_template(tech, out_path, with_examples=with_examples, overwrite=force)
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    click.echo(f"Generated Excel template: {created}")


@main.command("lint")
@click.option(
    "--spec",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Path to pinmux_spec.xlsx or pinmux_spec.yaml",
)
@click.option("--tech", type=click.Path(exists=True, path_type=Path), required=True, help="Path to pad_tech_*.yaml")
@click.option(
    "--csr-tech",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Optional tech YAML for CSR WARL pruning (e.g., ASIC CSR layout on FPGA target)",
)
@click.option(
    "--reg-layout", type=click.Path(exists=True, path_type=Path), default=None, help="Path to reg_layout.yaml"
)
@click.option("--pkg", default=None, help="Optional package bond-out variant (reads Ball_No_<pkg> column)")
@click.option("--strict", is_flag=True, help="Treat warnings as errors")
def cmd_lint(
    spec: Path, tech: Path, csr_tech: Path | None, reg_layout: Path | None, pkg: str | None, strict: bool
) -> None:
    """Run static Spec Linter rules."""
    try:
        ir = parse_spec(spec, tech, reg_layout, csr_tech, pkg_variant=pkg)
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    res = lint_ir(ir)
    for issue in res.issues:
        click.echo(issue.format_line(), err=(issue.level == "ERROR"))
    if res.has_failure(strict=strict):
        click.echo(f"FAIL: {len(res.errors)} error(s), {len(res.warnings)} warning(s)", err=True)
        sys.exit(1)
    click.echo(f"PASS: 0 errors, {len(res.warnings)} warning(s)")


@main.command("gen")
@click.option(
    "--spec",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Path to pinmux_spec.xlsx or pinmux_spec.yaml",
)
@click.option("--tech", type=click.Path(exists=True, path_type=Path), required=True, help="Path to pad_tech_*.yaml")
@click.option(
    "--csr-tech",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Optional tech YAML for CSR WARL pruning (e.g., ASIC CSR layout on FPGA target)",
)
@click.option(
    "--reg-layout", type=click.Path(exists=True, path_type=Path), default=None, help="Path to reg_layout.yaml"
)
@click.option("--out", "out_dir", type=click.Path(path_type=Path), required=True, help="Output directory")
@click.option(
    "--targets",
    default="all",
    help="Comma-separated targets: rtl,csr,pnr,sdc,upf,verify,pkg_pcb,wrappers,sw,html,manifest,all",
)
@click.option("--pkg", default=None, help="Optional package bond-out variant (reads Ball_No_<pkg> column)")
@click.option("--run-csr", is_flag=True, help="Invoke external csr_gen tool after emitting SystemRDL")
@click.option("--strict", is_flag=True, help="Treat lint warnings as errors")
def cmd_gen(
    spec: Path,
    tech: Path,
    csr_tech: Path | None,
    reg_layout: Path | None,
    out_dir: Path,
    targets: str,
    pkg: str | None,
    run_csr: bool,
    strict: bool,
) -> None:
    """Compile pinmux_spec.xlsx or pinmux_spec.yaml into downstream deliverables."""
    raw_targets = {t.strip().lower() for t in targets.split(",") if t.strip()}
    if not raw_targets:
        click.echo("ERROR: --targets must not be empty", err=True)
        sys.exit(2)
    unknown = sorted(raw_targets - (set(ALL_TARGETS) | {"all"}))
    if unknown:
        click.echo(f"ERROR: Unknown target(s): {', '.join(unknown)}", err=True)
        sys.exit(2)
    if "all" in raw_targets:
        active_targets = set(ALL_TARGETS)
    else:
        active_targets = raw_targets

    try:
        ir = parse_spec(spec, tech, reg_layout, csr_tech, pkg_variant=pkg)
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    res = lint_ir(ir)
    for issue in res.issues:
        click.echo(issue.format_line(), err=(issue.level == "ERROR"))
    if res.has_failure(strict=strict):
        click.echo(f"FAIL: {len(res.errors)} error(s), {len(res.warnings)} warning(s)", err=True)
        sys.exit(1)

    try:
        design = elaborate_design(ir)
    except ValueError as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)

    if run_csr:
        active_targets.add("csr")
    out_dir = Path(os.path.abspath(out_dir))
    try:
        out_dir.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".pinmux-", dir=out_dir.parent) as temp:
            stage = Path(temp) / "generated"
            groups = _generate(design, stage, active_targets, run_csr)
            publish(stage, out_dir, active_targets)
        if run_csr:
            for group in groups:
                click.echo(f"  CSR [{group}] -> {out_dir / 'csr' / ('pinmux_csr_' + group.lower())}")
        click.echo(f"OK: target={ir.tech.target}, pads={len(ir.pads)}, csr_groups={len(groups)} -> {out_dir}")
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)


def _generate(design: ElaboratedDesign, out_dir: Path, active_targets: set[str], run_csr: bool) -> list[str]:
    ir = design.ir
    out_dir.mkdir(parents=True, exist_ok=True)
    write_snapshot(ir, out_dir / "pinmux_spec.snapshot.yaml")

    rtl_files: list[Path] = []
    csr_rdl_files: dict[str, Path] = {}
    pnr_files: list[Path] = []
    sdc_artifacts: dict[str, Any] = {}
    upf_file: Path | None = None
    verify_artifacts: dict[str, Any] = {}
    pkg_pcb_files: list[Path] = []
    html_file: Path | None = None
    wrappers_artifacts: dict[str, Any] = {}
    sw_artifacts: dict[str, str] = {}

    if "rtl" in active_targets:
        rtl_files = emit_rtl(design, out_dir)
    if "csr" in active_targets or run_csr:
        csr_rdl_files = emit_csr_rdl(design, out_dir)
        if run_csr:
            try:
                run_external_csr(csr_rdl_files, out_dir, ir.reg_layout)
            except Exception as exc:
                click.echo(f"ERROR: {exc}", err=True)
                sys.exit(2)
    if "pnr" in active_targets:
        pnr_files = emit_pnr(design, out_dir)
    if "sdc" in active_targets:
        sdc_artifacts = emit_sdc(design, out_dir)
    if "upf" in active_targets:
        upf_file = emit_upf(design, out_dir)
    if "verify" in active_targets:
        verify_artifacts = emit_verify(design, out_dir)
    if "pkg_pcb" in active_targets:
        pkg_pcb_files = emit_pkg_pcb(design, out_dir)
    if "html" in active_targets:
        html_file = emit_html(design, out_dir)
    if "wrappers" in active_targets:
        wrappers_artifacts = emit_wrappers(design, out_dir)
    if "sw" in active_targets:
        sw_artifacts = emit_sw(design, out_dir)
    if "manifest" in active_targets:
        emit_manifest(
            design,
            out_dir,
            active_targets=active_targets,
            rtl_files=rtl_files,
            csr_rdl_files=csr_rdl_files,
            pnr_files=pnr_files,
            sdc_artifacts=sdc_artifacts,
            upf_file=upf_file,
            verify_artifacts=verify_artifacts,
            pkg_pcb_files=pkg_pcb_files,
            html_file=html_file,
            wrappers_artifacts=wrappers_artifacts,
            sw_artifacts=sw_artifacts,
        )

    return sorted(csr_rdl_files)


@main.command("diff-pkg")
@click.option(
    "--spec",
    type=click.Path(exists=True, path_type=Path),
    required=True,
    help="Path to pinmux_spec.xlsx or pinmux_spec.yaml",
)
@click.option("--returned", type=click.Path(exists=True, path_type=Path), required=True, help="Returned ballmap CSV")
@click.option("--tech", type=click.Path(exists=True, path_type=Path), default=None, help="Path to pad_tech_*.yaml")
@click.option("--pkg", default=None, help="Optional package bond-out variant (reads Ball_No_<pkg> column)")
def cmd_diff_pkg(spec: Path, returned: Path, tech: Path | None, pkg: str | None) -> None:
    """Compare pinmux_spec.xlsx or pinmux_spec.yaml against a package house returned ballmap CSV."""
    tech_path = tech or _find_default_asic_tech()
    if tech_path is None:
        click.echo("ERROR: Default pad_tech_asic.yaml not found; please pass --tech <path>", err=True)
        sys.exit(2)
    try:
        res = diff_package(spec, returned, tech_path, pkg_variant=pkg)
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    for issue in res.issues:
        click.echo(f"[{issue.level}] {issue.pad_name}: {issue.message}", err=(issue.level == "ERROR"))
    if res.errors:
        click.echo(f"FAIL: {len(res.errors)} error(s)", err=True)
        sys.exit(1)
    click.echo(f"PASS: 0 errors, {len(res.infos)} update(s)")


@main.command("yaml2excel")
@click.option(
    "--yaml", "yaml_path", type=click.Path(exists=True, path_type=Path), required=True, help="Input YAML spec"
)
@click.option("--out", "out_path", type=click.Path(path_type=Path), required=True, help="Output formatted Excel path")
@click.option(
    "--tech",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Optional pad_tech_*.yaml to populate Cell_Type and electrical enum dropdowns",
)
@click.option("--force", is_flag=True, help="Overwrite existing output file")
def cmd_yaml2excel(yaml_path: Path, out_path: Path, tech: Path | None, force: bool) -> None:
    """Convert an LLM-friendly YAML spec into a styled 7-sheet pinmux_spec.xlsx."""
    try:
        created = yaml_to_excel(yaml_path, out_path, tech_path=tech, overwrite=force)
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    click.echo(f"Generated Excel spec: {created}")


@main.command("excel2yaml")
@click.option("--spec", type=click.Path(exists=True, path_type=Path), required=True, help="Input pinmux_spec.xlsx")
@click.option("--out", "out_path", type=click.Path(path_type=Path), required=True, help="Output YAML spec path")
@click.option("--force", is_flag=True, help="Overwrite existing output file")
def cmd_excel2yaml(spec: Path, out_path: Path, force: bool) -> None:
    """Export a 7-sheet pinmux_spec.xlsx into an LLM-friendly pinmux_spec.yaml."""
    try:
        created = excel_to_yaml(spec, out_path, overwrite=force)
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    click.echo(f"Generated YAML spec: {created}")


@main.command("diff-spec")
@click.option(
    "--old", "old_spec", type=click.Path(exists=True, path_type=Path), required=True, help="Old spec (.xlsx/.yaml)"
)
@click.option(
    "--new", "new_spec", type=click.Path(exists=True, path_type=Path), required=True, help="New spec (.xlsx/.yaml)"
)
@click.option("--tech", type=click.Path(exists=True, path_type=Path), required=True, help="Path to pad_tech_*.yaml")
@click.option("--csr-tech", type=click.Path(exists=True, path_type=Path), default=None, help="Optional CSR tech YAML")
@click.option(
    "--reg-layout", type=click.Path(exists=True, path_type=Path), default=None, help="Optional reg_layout.yaml"
)
@click.option("--pkg", default=None, help="Optional package bond-out variant")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["text", "markdown", "json"], case_sensitive=False),
    default="text",
    help="Output report format",
)
@click.option("--fail-on-abi-break", is_flag=True, help="Exit with code 1 if any ABI-breaking change is detected")
def cmd_diff_spec(
    old_spec: Path,
    new_spec: Path,
    tech: Path,
    csr_tech: Path | None,
    reg_layout: Path | None,
    pkg: str | None,
    fmt: str,
    fail_on_abi_break: bool,
) -> None:
    """Compare two pinmux specs and categorize ABI-breaking, RTL, and physical/LP changes."""
    try:
        res = diff_specs(
            old_spec,
            new_spec,
            tech,
            reg_layout_path=reg_layout,
            csr_tech_path=csr_tech,
            pkg_variant=pkg,
        )
    except _CLI_INPUT_ERRORS as exc:
        click.echo(f"ERROR: {exc}", err=True)
        sys.exit(1)
    fmt_l = fmt.lower()
    if fmt_l == "json":
        click.echo(json.dumps(res.to_dict(), indent=2))
    elif fmt_l == "markdown":
        click.echo(res.format_markdown())
    else:
        click.echo(res.format_text())
    if fail_on_abi_break and res.has_abi_break:
        sys.exit(1)


if __name__ == "__main__":
    main()
