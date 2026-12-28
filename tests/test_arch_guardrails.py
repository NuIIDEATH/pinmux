"""AST architectural guardrails & ElaboratedDesign immutability tests (Track B / Phase B3)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from pinmux_gen.elaborator import elaborate_design
from pinmux_gen.parser import parse_spec
from pinmux_gen.template_gen import generate_excel_template
from tests._fixtures import build_320pin_soc_spec

REPO_ROOT = Path(__file__).resolve().parents[1]
EMITTER_FILES = [
    *sorted((REPO_ROOT / "src" / "pinmux_gen" / "emitters").glob("*.py")),
    REPO_ROOT / "src" / "pinmux_gen" / "csr_adapter.py",
]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"

_FORBIDDEN_CALL_NAMES = frozenset(
    {
        "check_field_warl",
        "get_effective_field_width",
        "eval_bool_expr",
        "extract_expr_polarities",
    }
)


def test_dumb_emitter_ast_guardrails() -> None:
    """Enforce that emitters and csr_adapter never re-derive logic owned by Elaborator."""
    violations: list[str] = []
    for py_file in EMITTER_FILES:
        if py_file.name == "__init__.py":
            continue
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(rel))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in _FORBIDDEN_CALL_NAMES:
                    violations.append(f"{rel}:{node.lineno}: forbidden call '{func.id}()'")
                elif isinstance(func, ast.Attribute):
                    if func.attr in _FORBIDDEN_CALL_NAMES:
                        violations.append(f"{rel}:{node.lineno}: forbidden method call '.{func.attr}()'")
                    if (
                        func.attr == "removeprefix"
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == "pd_"
                    ):
                        violations.append(f"{rel}:{node.lineno}: forbidden .removeprefix('pd_')")
                    if (
                        func.attr == "port_name"
                        and node.args
                        and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == "hold"
                    ):
                        violations.append(f"{rel}:{node.lineno}: forbidden .port_name('hold')")
            elif isinstance(node, ast.Attribute) and node.attr in {"effective_csr_tech", "timing_scenarios"}:
                violations.append(f"{rel}:{node.lineno}: forbidden attribute '.{node.attr}'")

    assert not violations, "Dumb-emitter AST violations:\n" + "\n".join(violations)


def test_elaborated_design_immutability_and_consistency(tmp_path: Path) -> None:
    """ElaboratedDesign is strictly frozen, collision-free, and ASIC/FPGA+csr-tech isomorphic."""
    demo_xlsx = generate_excel_template(ASIC_TECH, tmp_path / "demo.xlsx", with_examples=True, overwrite=True)
    ir_asic = parse_spec(demo_xlsx, ASIC_TECH)
    ir_fpga_iso = parse_spec(demo_xlsx, FPGA_TECH, None, ASIC_TECH)

    d_asic = elaborate_design(ir_asic)
    d_fpga = elaborate_design(ir_fpga_iso)

    # Strictly frozen Pydantic models
    with pytest.raises(ValidationError):
        d_asic.active_padring_sides = ("N",)  # type: ignore[misc]
    with pytest.raises(ValidationError):
        d_asic.pads[0].has_hw_hold = True  # type: ignore[misc]
    with pytest.raises(ValidationError):
        d_asic.sdc_cases[0].title = "mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        d_asic.symbols.dft_enable_idents = ()  # type: ignore[misc]

    # Case-insensitive unique artifact paths
    paths_low = [v.lower() for v in d_asic.symbols.artifact_paths.values()]
    assert len(paths_low) == len(set(paths_low))

    # ASIC vs FPGA+--csr-tech ASIC isomorphism on every signal pad
    for rp_a in d_asic.pads:
        rp_f = d_fpga.pad_by_name[rp_a.pad_name]
        assert rp_a.warl_fields == rp_f.warl_fields, f"warl_fields drift on {rp_a.pad_name}"
        assert rp_a.has_hw_hold == rp_f.has_hw_hold, f"has_hw_hold drift on {rp_a.pad_name}"
        assert rp_a.needs_soft_ret == rp_f.needs_soft_ret, f"needs_soft_ret drift on {rp_a.pad_name}"
        assert rp_a.hold_port_name == rp_f.hold_port_name, f"hold_port_name drift on {rp_a.pad_name}"
        assert rp_a.iso_signal == rp_f.iso_signal, f"iso_signal drift on {rp_a.pad_name}"
        assert rp_a.upf_clamp0_pins == rp_f.upf_clamp0_pins, f"upf_clamp0_pins drift on {rp_a.pad_name}"
        assert rp_a.upf_clamp1_pins == rp_f.upf_clamp1_pins, f"upf_clamp1_pins drift on {rp_a.pad_name}"
        assert rp_a.static_fallbacks == rp_f.static_fallbacks, f"static_fallbacks drift on {rp_a.pad_name}"

    # 320+ pin spec elaborates cleanly with unique artifact paths
    soc320 = build_320pin_soc_spec(tmp_path / "soc320.xlsx")
    d320 = elaborate_design(parse_spec(soc320, ASIC_TECH))
    assert len(d320.pads) >= 320
    p320_low = [v.lower() for v in d320.symbols.artifact_paths.values()]
    assert len(p320_low) == len(set(p320_low))
