# pinmux_gen v1.4.0 Developer Guide

[English](DEVELOPER_GUIDE.md) | [简体中文](DEVELOPER_GUIDE.zh-CN.md) | [User Guide](USER_GUIDE.md) | [LLM Guide](LLM_GUIDE.md)

This guide explains the internal compiler architecture, single-source-of-truth invariants, data contracts, extension workflow, and quality gates for contributors to `pinmux_gen`.

---

## 1. Four-Stage Compiler Architecture

`pinmux_gen` is structured as a strict, deterministic frontend compiler:

```text
Excel (.xlsx) / YAML (.yaml) + pad_tech_*.yaml (+ reg_layout.yaml)
    │
    ▼
[1. Parser]          src/pinmux_gen/parser.py (+ yaml_spec.py)
    │                Safe format decoding only; no uncaught ValueError/loops.
    │  PinmuxIR
    ▼
[2. Spec Linter]     src/pinmux_gen/linter.py
    │                Static structural/electrical/DFT/LP/identifier checks.
    │                Includes lowered 4-layer port consistency check.
    ▼
[3. Elaborator]      src/pinmux_gen/elaborator.py
    │                Computes all derived decisions once and freezes them.
    │  ElaboratedDesign (frozen Pydantic models + MappingProxyType)
    ▼
[4. Dumb Emitters]   src/pinmux_gen/emitters/*.py + csr_adapter.py
                     Pure serialization; zero re-derivation of business rules.
```

### Dumb-Emitter AST Guardrails

`tests/test_arch_guardrails.py` parses every emitter (and `csr_adapter.py`) with Python's `ast` module and forbids:
- Calls to `check_field_warl()`, `get_effective_field_width()`, `eval_bool_expr()`, `extract_expr_polarities()`.
- `.removeprefix("pd_")` and `.port_name("hold")` calls.
- Direct attribute access to `.effective_csr_tech` or `.timing_scenarios`.

Any new derived rule belongs in **`elaborator.py`** (`ResolvedPadControl`, `ResolvedScenarioSelection`, `SymbolTable`, `ArtifactRegistry`), then read by emitters.

---

## 2. Module Map

| Module | Responsibility |
| :--- | :--- |
| `src/pinmux_gen/ir.py` | Pydantic models (`TechConfig`, `GlobalConfig`, `Pad`, `IoCellDef`, `PhysCellDef`, `PinmuxIR`) and shared helpers (`check_field_warl`, `get_effective_field_width`) |
| `src/pinmux_gen/utils.py` | Safe integer/SV-literal parsing, `ceil_log2`, `SV_KEYWORDS`, `RDL_KEYWORDS`, recursive-descent `eval_bool_expr` (no `eval()`), deterministic `.xlsx` timestamp normalization, `write_text_file` (LF-only), SHA-256 |
| `src/pinmux_gen/parser.py` | Loads `.xlsx`/`.yaml`, `pad_tech_*.yaml`, `reg_layout.yaml`; validates `bump_origin_offset`; builds `InMux`, `BankPocNet`, `DomainInfo`, `ClockPinInfo` |
| `src/pinmux_gen/yaml_spec.py` | Lossless bidirectional Excel <-> YAML (`schema_version: "1.0"`); rejects duplicate/case-colliding headers |
| `src/pinmux_gen/linter.py` | All `E_*` / `W_*` rules, numeric `Ext_Max_Voltage`, `E_PACK_CROSS_DOMAIN`, `pinmux_ret_aon` reserved-port collisions (incl. `analog_sig`), and lowered `pinmux_ref_top` / domain-wrapper port consistency |
| `src/pinmux_gen/elaborator.py` | Produces frozen `ElaboratedDesign`, `ArtifactRegistry`, pre-solved `sdc_cases`, `scenario_selections`, and `ResolvedPadControl` |
| `src/pinmux_gen/publication.py` | `TARGETS`, `source_digest()` (includes `src/pinmux_gen/assets/*`), staged build, atomic publish, `.pinmux-files.json` tamper guard & rollback |
| `src/pinmux_gen/csr_adapter.py` | SystemRDL 2.0 emission with WARL pruning and external `csr_gen` runner (`sys.executable` fallback) |
| `src/pinmux_gen/spec_diff.py` | Semantic ECO/ABI diff between two specs (fails on `parse_errors`; Markdown `|` escaping) |
| `src/pinmux_gen/pkg_diff.py` | Returned ballmap CSV round-trip validator (honors `pull_ports` for `NC` anti-floating) |
| `src/pinmux_gen/template_gen.py` | Standard 7-sheet Excel template generator with hidden `_Enums` dropdown sheet |
| `src/pinmux_gen/cli.py` | Click CLI entrypoint (`init-excel`, `lint`, `gen`, `diff-pkg`, `diff-spec`, `yaml2excel`, `excel2yaml`) |

### Emitters (`src/pinmux_gen/emitters/`)

| Emitter | Outputs |
| :--- | :--- |
| `rtl.py` | `pinmux_pkg.sv`, `pinmux_core_*.sv`, `dft_pad_bypass_*.sv`, `pinmux_ret_aon.sv`, `padring_*.sv` |
| `wrappers.py` | `pinmux_domain_<dom>_wrap.sv`, `pinmux_ref_top.sv` (`_split_aon_port` uses `rsplit` + `known_pad_lowers` + external port conflict check) |
| `sdc.py` | 3-dialect SDC files + `expand_sdc_static()` + shared constants `SDC_DIALECTS`, `SDC_SUBST_VARS`, `SDC_STRIP_MARKERS` |
| `upf.py` | IEEE 1801 UPF 2.1 / 1.0 fragment with paired strip markers + `collect_upf_contract()` SSOT |
| `pnr.py` | `chip.io` / `innovus_bump.tcl`, `innovus_check.tcl`, `icc2_io_place.tcl`, `pinmux_preserve_{snps,cdns}.tcl` |
| `verify.py` | `formal_conn_*.csv`, `pinmux_safety_assertions.sv`, `tb_pinmux_smoke.sv`, `jg_conn.tcl`, `jg_conn_map.csv` (2-line `CONNECTION` + `,COND_EXPR,`), `jg_fpv.tcl`, `jg_superlint.tcl` |
| `sw.py` | `<chip>_pinmux.h` (32/64-bit `ULL` masks, per-scenario tables from `scenario_selections`), `<chip>_pinctrl.dtsi` (`bias-bus-hold;` for `KEEPER`, unique `*_alt_<pad>_<sig>` IN_MUX nodes) |
| `pkg_pcb.py` | `pkg_pinmap.csv`, `pcb_symbol_pins.csv`, `ibis_map.csv`, `hw_pinout_guide.xlsx` (includes `Ext_Max_Voltage`) |
| `html.py` | Single-file offline `pinmux_viewer.html` from `src/pinmux_gen/assets/viewer.{html,css,js}` (single-pass `re.sub`, no `innerHTML` on dynamic data) |
| `manifest.py` | `pinmux_manifest.yaml` (schema `1.4`, includes `upf_contract` and `artifacts.upf` metadata) |

---

## 3. Core Contracts

### 3.1 Byte-Level Determinism

- Always write text via `write_text_file()` (LF newlines).
- Always save `.xlsx` via `save_workbook_deterministic()` (fixed ZIP timestamps).
- Always sort dict/set keys before emitting RTL ports, CSR registers, JSON, YAML, or CSV rows.
- Never embed wall-clock timestamps or random IDs in generated artifacts.
- `source_digest()` hashes all `*.py` and `assets/*.{html,css,js}` under `src/pinmux_gen/`.

### 3.2 Static SDC Contract (3-Dialect)

Every file under `out/sdc/*.sdc` strictly follows:
1. Header banner ending with `# Compatible with Synopsys / Cadence / Vivado`.
2. `# @pinmux_preamble_begin` ... `# @pinmux_preamble_end` (normalizes `PINMUX_HIER_PREFIX` and `PINMUX_PADRING_INST`, unsets `_pmx_tmp`).
3. Pure static body: only comments, blank lines, `set_case_analysis`, and `set_false_path -through`, with **every** `get_pins -quiet "..."` argument double-quoted and bus indices escaped (`\[0\]`, `\[*\]`).
4. `# @pinmux_epilogue_begin` ... `# @pinmux_epilogue_end` (`unset -nocomplain _pmx_hp _pmx_padring`).

`pinmux_manifest.yaml` (`schema_version: "1.4"`) exposes `artifacts.sdc.{hier_prefix_var, padring_inst_var, subst_vars, strip_markers, dialects}` from `sdc.py` constants, plus `artifacts.upf.{hier_prefix_var, padring_inst_var, skip_phy_ports_var, subst_vars, strip_markers}` and top-level `upf_contract` from `upf.py:collect_upf_contract()`.

### 3.3 Flip-Chip Bump Coordinate Contract

- `Bump_Coord` in the spec is always the **bump geometric center** `(cx, cy)`.
- `TechConfig.bump_origin_offset = (dx, dy)` (validated finite 2-tuple, default `(0.0, 0.0)`) adjusts **ICC2** `create_bump -origin {cx+dx cy+dy}` only.
- **Innovus** `innovus_bump.tcl` emits `-location {cx cy}`.
- **Innovus** `innovus_check.tcl` checks `.center` -> `.bbox` midpoint (flat or nested) -> `.location` with strict numeric validation and tolerance `< 1e-3`, failing closed (`return 0`) if no valid coordinate is returned.

### 3.4 Safety Invariants (S1-S4)

- **S1**: No output contention / unintended drive during POR or sleep.
- **S2**: Analog anti-crowbar interlock (`ana_en == 1` forces `ie=0, oe=0, pull=0, od=0`).
- **S3**: `MODE_ENTRY` pads remain forced-input in functional mode; `IE_OVR_*`, `OE_OVR_*`, and `ANA_EN` are statically pruned from WARL/CSR/RTL.
- **S4**: DFT priority chain strictly follows `IDDQ > SCAN > ATB > sleep > SW override > functional`.

---

## 4. Extending `pinmux_gen`

- **Add a new target**:
  1. Append target name to `TARGETS` in `publication.py`.
  2. Register artifact path(s) in `elaborator.py` `ArtifactRegistry`.
  3. Implement `emit_<target>(target: ElaboratedDesign | PinmuxIR, out_dir)` under `emitters/`.
  4. Wire into `cli.py:_generate()` and `emitters/manifest.py`.
  5. Add tests covering determinism, tamper guard, and AST guardrails.
- **Add a new lint rule**:
  - Put raw-spec checks in the appropriate `_check_*` helper in `linter.py`.
  - Put lowered/cross-layer checks in `_check_lowered_design()`.
  - Always include sheet/row/pad location and add a negative regression test.

---

## 5. Testing & Quality Gates

```bash
# Lint & format
ruff check src tests
ruff format --check src tests

# Frontend viewer syntax check
node --check src/pinmux_gen/assets/viewer.js

# Full test suite (unit, 4-layer funnel, Hypothesis property fuzzing, PeakRDL, Verilator, Icarus, tclsh, gcc)
pytest -p no:cacheprovider --import-mode=importlib -vv

# Optional: force Verilator for 4-layer hardware trap simulation
PINMUX_SIM=verilator pytest -p no:cacheprovider --import-mode=importlib tests/test_four_layer_funnel.py -k test_layer3 -vv
```

Test suites of note:
- `tests/test_arch_guardrails.py`: Dumb-emitter AST rules & `ElaboratedDesign` immutability.
- `tests/test_property_invariants.py`: Hypothesis switch-matrix closure, adversarial fuzzing, cross-tool symbol closure (SDC, PnR, UPF, `jg_conn_map.csv`, Manifest).
- `tests/test_hardware_invariants.py`: 20k-vector random simulation & mutation kill.
- `tests/test_scale_benchmark.py`: 320+ pin SoC compile time (`< 5.0s`), determinism, PeakRDL, and strict Verilator `-Wall`.
- `tests/test_v140_final_closure.py`: Regressions for all v1.4.0 P0/P1/P2 closure fixes.
- `tests/_sim.py`: Unified simulator helper (`iverilog`, `verilator`, `xrun`, `vcs`, `questa`).
