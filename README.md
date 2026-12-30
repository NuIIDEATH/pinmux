# pinmux_gen

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)

`pinmux_gen` is a standalone **Pinmux Compiler** for SoC top-level and subsystem integration. Driven by a single source of truth (a 7-sheet Excel specification + foundry IO library YAML), it runs static Spec Linter signoff checks and deterministically generates downstream deliverables across RTL, CSR, PnR, STA, low-power UPF, verification, packaging, and PCB workflows.

---

## v1.4.0 Integration Notes

Follow the [Integration Guide](INTEGRATION.md) to place `pinmux_ret_aon` between domain-exit isolation and the padring, and provide an independent `pmu_save_<domain>` control for each switchable domain. Custom physical library definitions must declare `supply_roles` for every power/ground pin. Staggered dual-row placement, POC hookup, and Innovus database verification callbacks are documented in the same guide.

The generator records input, source, and artifact digests, and refuses to overwrite locally modified managed files.

## Key Features

- **Single Source of Truth (SSOT)**: One `pinmux_spec.xlsx` (or LLM-friendly `pinmux_spec.yaml`) + `pad_tech_*.yaml` drives all downstream artifacts; `init-excel` generates a standard template with hidden `_Enums` data validation dropdowns, and `yaml2excel` / `excel2yaml` provide lossless bidirectional conversion.
- **Static Spec Linter**: Enforces structural, electrical, DFT, clock, and low-power rules (including `MODE_ENTRY` anti-lockout, bank POC driver completeness, strap reset safety, unbonded `NC` anti-floating, SSO power/ground ratios, cross-bank `BREAKER` checks, and identifier collision checks) with `--strict` zero-warning gating.
- **Four-Layer Decoupled SystemVerilog RTL**:
  - `pinmux_pkg.sv`: Global enums and technology-independent attribute types.
  - `pinmux_core_{domain}.sv`: Per-domain functional muxing, automatic single-`Func0` passthrough, input qualification gating, multi-source `IN_MUX` (`REG_SEL` / `PRI_ORDER`), balanced-binary `CKMUX` trees, native/virtual open-drain (OD), and strap bypass.
  - `dft_pad_bypass_{domain}.sv`: 6-level priority override chain (`IDDQ > SCAN > ATB > sleep retention > software override > functional`) with analog anti-crowbar interlock, compound boolean `Enable_Expr`, shared multi-pad DFT signals, `rtl_mux` / `port_hook` modes, and dynamic `SLEEP_MODE` with hardware `RTE` / DFT penetration control.
  - `padring_{target}.sv` (and optional `pinmux_ret_aon.sv`): Supports `split_by_side` with cross-side POC net promotion, `pg_in_rtl` toggle, full pin polarity adaptation (`active: low/high`), `tie_offs`, orientation-sensitive cells (`module_ns` / `module_ew` for `_H`/`_V`), discrete drive-strength pins (`ds_ports`), dynamic dual-voltage control (`ports.vsel` / `Vsel_Ctrl`), and dual-pad single-cell folding (`dual_pad: true`, `pad_p`/`pad_n`, `Pad_Role=P/N`); passes Verilator `-Wall` with zero `UNDRIVEN` / `UNUSEDSIGNAL` waivers on generated RTL.
- **SystemRDL 2.0 CSR Export & ASIC/FPGA Isomorphism**:
  - Generates per-`CSR_Group` `.rdl` files (compatible with PeakRDL and external `csr_gen` flows) with static WARL pruning, SystemRDL keyword escaping, dynamic `DS` bit-width matching, and shared `sleep_mode_e` enums.
  - Supports `--tech pad_tech_fpga.yaml --csr-tech pad_tech_asic.yaml` so FPGA prototypes share byte-identical CSR layouts with ASIC tapeout without modifying the Excel spec.
- **Full Backend & Signoff Deliverables**:
  - **Portable 3-Dialect SDC**: Emits Synopsys / Cadence / Vivado compatible SDC with double-quoted `get_pins -quiet`, paired strip markers for static Managed XDC / `soc_sdc` expansion (`expand_sdc_static`), static config/strap `-through` false paths, DFT mode constraints, and multi-scenario functional timing cases.
  - **UPF Fragment**: Emits IEEE 1801 UPF 2.1 by default (`set_port_attributes -driver_supply/-receiver_supply`, `connect_supply_net`, and `set_isolation` with `-location parent -isolation_supply_set SS_AON` and independent isolation signals), with optional `upf_version=1.0` support.
  - **PnR Scripts**: Dialect-pure Synopsys (DC/ICC2) and Cadence (Genus/Innovus Common UI) preserve scripts (`dont_touch` + `ungroup` in `synth`, `size_only` in `pnr`), supporting `wire_bond_single`, `wire_bond_staggered`, and `flip_chip` (center-based `Bump_Coord`, tech `bump_origin_offset` for ICC2, fail-closed Innovus `.center` -> `.bbox` -> `.location` checks in `innovus_check.tcl`).
  - **Formal & Simulation Verification**: Point-to-point connectivity truth tables (`formal_conn_*.csv`), generated `verify/pinmux_safety_assertions.sv` (S1-S4 hardware safety invariant checker compatible with both `iverilog` and `FORMAL`), and JasperGold signoff Tcl scripts (`jg_conn.tcl`, `jg_fpv.tcl`, `jg_superlint.tcl`).
  - **Package & Hardware Handoff**: `pkg_pinmap.csv`, `pcb_symbol_pins.csv`, `ibis_map.csv`, `hw_pinout_guide.xlsx`, multi-package bond-out variants (`--pkg <name>` reading `Ball_No_<pkg>` with byte-identical RTL/CSR), and `diff-pkg` round-trip validation for returned package ballmaps (blocking cross-bank swaps, split diff pairs, tampered analog pins, and duplicate balls).
  - **Interactive Offline HTML Viewer**: Zero-dependency standalone `html/pinmux_viewer.html` (`--targets html`) with interactive Wire-Bond/Flip-Chip die ring canvas, mode-perspective switching (`POR`/`Func`/`Sleep`/`DFT`/`Timing`), live search, 32-bit WARL CSR bit-field bar, sortable table, and SVG/CSV export.
- **Byte-Level Determinism**: Consecutive runs produce byte-identical SHA-256 digests across all outputs (including `.xlsx`).

---

## Screenshots

Interactive offline HTML viewer generated by `pinmux_gen gen --targets html` (`html/pinmux_viewer.html`):

![Die Ring & CSR Inspector (Dark Theme)](docs/images/viewer-physical-dark.png)

| Light Theme (Documentation Export) | Sortable Pinout Table |
| :---: | :---: |
| ![Die Ring View (Light Theme)](docs/images/viewer-physical-light.png) | ![Pinout Table View](docs/images/viewer-table.png) |

---

## Documentation

| Document | Audience |
| :--- | :--- |
| [User Guide (EN)](docs/USER_GUIDE.md) / [用户手册 (中文)](docs/USER_GUIDE.zh-CN.md) | SoC / IC engineers using `pinmux_gen` CLI, Excel/YAML specs, and tech libraries |
| [Developer Guide (EN)](docs/DEVELOPER_GUIDE.md) / [开发文档 (中文)](docs/DEVELOPER_GUIDE.zh-CN.md) | Contributors extending IR, linter, elaborator, emitters, and test gates |
| [LLM Guide](docs/LLM_GUIDE.md) | Compact reference for LLMs authoring specs, running CLI, or editing the repo |
| [Integration Guide](INTEGRATION.md) | Top-level `pinmux_ret_aon` wiring, PMU sequencing, and Innovus handoff |

---

## Compiler Pipeline

```text
pinmux_spec.xlsx + pad_tech_*.yaml (+ reg_layout.yaml)
                        │
                        ▼
               Parser & Normalized IR
                        │
                        ▼
               Spec Linter (--strict)
                        │
                        ▼
           Elaborator (ElaboratedDesign)
                        │
   ┌──────┬──────┬──────┼──────┬──────┬─────────┬──────────┐
   ▼      ▼      ▼      ▼      ▼      ▼         ▼          ▼
  RTL    CSR    PnR    SDC    UPF   Verify   Pkg/PCB   Manifest
 (.sv)  (.rdl) (.io/  (.sdc) (.upf) (.csv)  (.csv/     (.yaml)
                .tcl)                        .xlsx)
```

---

## Quick Start

### 1. Installation

Use a Python 3.10+ virtual environment (`uv` or `pip`):

```bash
# Using uv
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# Or using pip
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Generate Standard Excel Template

The repository includes an example workbook at `input/pinmux_spec.xlsx`. To generate a fresh template:

```bash
pinmux_gen init-excel \
  --tech config/pad_tech_asic.yaml \
  --out input/pinmux_demo.xlsx \
  --with-examples
```

### 3. Static Linter Check

```bash
pinmux_gen lint \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --strict
```

### 4. Generate Full ASIC Deliverables

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --out out/asic \
  --targets all \
  --strict
```

> Optional flags:
> - `--reg-layout config/reg_layout.yaml`: Custom register field layout (defaults to the built-in 11-field layout when omitted).
> - `--targets rtl,csr,pnr,sdc,upf,verify,pkg_pcb,wrappers,sw,html,manifest`: Select specific output targets (`wrappers` emits `pinmux_domain_<domain>_wrap.sv` and `pinmux_ref_top.sv`; `sw` emits C99 `<chip>_pinmux.h` and `<chip>_pinctrl.dtsi`).
> - `--pkg <name>`: Select a multi-package bond-out variant (reads `Ball_No_<name>` in `01_PinList`, e.g., `--pkg QFN64` or `--pkg BGA144`, while keeping RTL/CSR identical).
> - `--run-csr`: Invoke an external CSR generator (resolved via `reg_layout.yaml` -> `CSR_GEN_PATH` env var -> `csr_gen` on `PATH` -> `python3 -m csr_gen`).

### 5. FPGA Prototype Generation (ASIC-Isomorphic CSRs)

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_fpga.yaml \
  --csr-tech config/pad_tech_asic.yaml \
  --out out/fpga \
  --targets rtl,csr,manifest \
  --strict
```

### 6. Package Ballmap Round-Trip Check

```bash
pinmux_gen diff-pkg \
  --spec input/pinmux_spec.xlsx \
  --returned pkg_returned_ballmap.csv \
  --tech config/pad_tech_asic.yaml
```

### 7. LLM-Friendly YAML Workflow (`yaml2excel` / `excel2yaml`)

LLMs and git-reviewable flows can author a compact `pinmux_spec.yaml` (omitting boilerplate columns via defaults, using `funcs: [SIG0, SIG1]` or `funcs: {0: SIG0}`, and `pkg_balls: {QFN64: Q10}`), then either compile directly with `--spec pinmux_spec.yaml` or render a formatted, human-readable 7-sheet Excel workbook:

```bash
# Export an existing Excel spec to LLM-friendly YAML
pinmux_gen excel2yaml \
  --spec input/pinmux_spec.xlsx \
  --out input/pinmux_spec.yaml

# Convert LLM-authored YAML into a styled 7-sheet Excel workbook with dropdowns
pinmux_gen yaml2excel \
  --yaml input/pinmux_spec.yaml \
  --tech config/pad_tech_asic.yaml \
  --out input/pinmux_spec_readable.xlsx

# Or run lint / gen directly on the YAML spec
pinmux_gen gen \
  --spec input/pinmux_spec.yaml \
  --tech config/pad_tech_asic.yaml \
  --out out/asic \
  --targets all \
  --strict
```

### 8. Spec Diff & ECO/ABI Impact Analyzer (`diff-spec`)

Compare any two Excel or YAML specs to categorize **ABI-breaking** (CSR offset/WARL/enum), **RTL interface**, and **Physical / Low-Power / Package** changes:

```bash
pinmux_gen diff-spec \
  --old v1/pinmux_spec.xlsx \
  --new v2/pinmux_spec.yaml \
  --tech config/pad_tech_asic.yaml \
  --format markdown \
  --fail-on-abi-break
```

---

## Input Specification

`pinmux_spec.xlsx` contains 7 standard worksheets (plus a hidden `_Enums` sheet for dropdown validation):

| Sheet | Purpose |
| :--- | :--- |
| `00_Global` | Chip name, max mux functions, domain/side split switches, package style, DFT mode, and AON domain list |
| `01_PinList` | Full chip pad list (digital, analog, PG, POC, corner, breaker, reset state, and `Func0`..`Func7`) |
| `02_SignalAttr` | IP signal direction, `Idle_Val`, clock/open-drain flags, multi-source `IN_MUX` policy, and `expand`/`pack` bus style |
| `03_DftModes` | DFT mode priority, boolean `Enable_Expr`, and unused pad safety policy |
| `04_DftPinMap` | Per-mode borrowed test pin roles (`SCAN_CLK/RST/IN/OUT/BI`, `MODE_ENTRY`, `ANA_FORCE`) and attribute overrides |
| `05_IoBanks` | IO bank supply/ground rails, core rails, nominal voltage, and SSO ratio limits |
| `06_TimingModes` | Multi-scenario functional STA clock and mux locking configuration |

Reference technology libraries are in [config/pad_tech_asic.yaml](config/pad_tech_asic.yaml) and [config/pad_tech_fpga.yaml](config/pad_tech_fpga.yaml); the register layout template is in [config/reg_layout.yaml](config/reg_layout.yaml).

---

## Output Directory Layout

```text
out/
├── pinmux_spec.snapshot.yaml          # Normalized text snapshot for Git diff / CI audit
├── rtl/
│   ├── pinmux_pkg.sv
│   ├── pinmux_core_<domain>.sv
│   ├── dft_pad_bypass_<domain>.sv
│   ├── pinmux_ret_aon.sv              # Generated when soft retention, RTE emulation, or pre-ISO save is needed
│   └── padring_<target>.sv            # Includes per-side wrappers when split_by_side=true
├── wrappers/
│   ├── pinmux_ref_top.sv              # Ready-to-wire reference top connecting all 4 RTL layers
│   └── pinmux_domain_<domain>_wrap.sv # Per-domain wrapper connecting pinmux_core and dft_pad_bypass
├── csr/
│   └── pinmux_csr_<group>.rdl         # SystemRDL 2.0 register description
├── sw/
│   ├── <chip>_pinmux.h                # C99 register offsets, masks, and per-scenario init tables
│   └── <chip>_pinctrl.dtsi            # Linux Device Tree pinctrl fragment
├── pnr/
│   ├── chip.io                        # Innovus IO placement (replaced by innovus_bump.tcl for flip_chip)
│   ├── innovus_check.tcl              # ASIC physical handoff verification script (built-in Common UI verifier)
│   ├── icc2_io_place.tcl              # ICC2 IO placement script
│   ├── pinmux_preserve_snps.tcl       # Synopsys preserve constraints
│   └── pinmux_preserve_cdns.tcl       # Cadence Common UI preserve constraints
├── sdc/
│   ├── pinmux_case_func_base.sdc
│   ├── pinmux_exceptions.sdc
│   ├── pinmux_case_<mode>.sdc
│   └── pinmux_case_func_<scenario>.sdc
├── upf/
│   └── pinmux_upf_fragment.upf
├── verify/
│   ├── formal_conn_func.csv
│   ├── formal_conn_<mode>.csv
│   ├── pinmux_safety_assertions.sv
│   ├── tb_pinmux_smoke.sv
│   ├── jg_conn.tcl                    # JasperGold Connectivity App runner
│   ├── jg_conn_map.csv                # JasperGold Connectivity App rules
│   ├── jg_fpv.tcl                     # JasperGold FPV S1-S4 proof script
│   └── jg_superlint.tcl               # JasperGold Superlint script with waivers
├── pkg_pcb/
│   ├── pkg_pinmap.csv
│   ├── pcb_symbol_pins.csv
│   ├── ibis_map.csv
│   └── hw_pinout_guide.xlsx
├── html/
│   └── pinmux_viewer.html             # Standalone offline interactive die-ring & CSR viewer
└── manifest/
    └── pinmux_manifest.yaml
```

---

## Testing & Quality Gates

```bash
# Run full test suite (4-layer funnel, PeakRDL, Verilator, Icarus Verilog, Hypothesis fuzzing, tclsh dry-run)
pytest --import-mode=importlib -vv

# Lint & format checks
ruff check src tests
ruff format --check src tests
```

> Tests that invoke external EDA tools (`verilator`, `iverilog`, `tclsh`) skip cleanly if those binaries are not installed on `PATH`, while all Python and PeakRDL tests still run.

---

## Repository Structure

```text
.
├── config/                  # Example ASIC/FPGA pad tech libraries and register layout YAML
├── input/                   # Example 7-sheet pinmux_spec.xlsx
├── src/pinmux_gen/          # Core compiler source
│   ├── ir.py                # Data models and shared single-source-of-truth helpers
│   ├── parser.py            # Excel/YAML parser
│   ├── linter.py            # Static Spec Linter
│   ├── elaborator.py        # Frozen read-only lowering layer (ElaboratedDesign)
│   ├── publication.py       # Staged generation, digest inventory, atomic publish & rollback
│   ├── csr_adapter.py       # SystemRDL 2.0 export and external CSR tool invocation
│   ├── pkg_diff.py          # Package ballmap round-trip checker
│   ├── spec_diff.py         # Semantic ECO / ABI diff engine (Excel/YAML)
│   ├── yaml_spec.py         # Lossless Excel <-> YAML spec converter
│   ├── template_gen.py      # 7-sheet Excel template generator
│   ├── cli.py               # CLI entrypoint
│   └── emitters/            # RTL / Wrappers / SW / PnR / SDC / UPF / Verify / PCB / HTML / Manifest emitters
├── tests/                   # Unit tests, 4-layer verification funnel, property fuzzing, and scale benchmark
├── INTEGRATION.md           # Top-level integration, PMU sequencing, and Innovus handoff guide
├── pyproject.toml
└── LICENSE
```

---

## License

Released under the [MIT License](LICENSE).
