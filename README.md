<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/hero-light.svg">
    <img src="./assets/readme/hero-light.svg" width="100%" alt="pinmux_gen — SoC Pinmux Compiler turning one Excel or YAML spec and foundry IO library into deterministic RTL, SystemRDL CSRs, PnR, SDC, UPF, JasperGold verification, and an offline HTML viewer">
  </picture>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0284c7.svg" alt="License: MIT"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-0284c7.svg" alt="Python 3.10+"></a>
  <a href="src/pinmux_gen/__init__.py"><img src="https://img.shields.io/badge/Release-v1.4.0-059669.svg" alt="Release v1.4.0"></a>
  <a href="docs/USER_GUIDE.md"><img src="https://img.shields.io/badge/RTL-4--Layer%20SV-0f172a.svg" alt="4-Layer SystemVerilog RTL"></a>
  <a href="docs/USER_GUIDE.md"><img src="https://img.shields.io/badge/CSR-SystemRDL%202.0-7c3aed.svg" alt="SystemRDL 2.0"></a>
  <a href="docs/USER_GUIDE.md"><img src="https://img.shields.io/badge/SDC-Synopsys%20%7C%20Cadence%20%7C%20Vivado-d97706.svg" alt="3-Dialect Static SDC"></a>
  <a href="INTEGRATION.md"><img src="https://img.shields.io/badge/UPF-2.1%20%2F%201.0-059669.svg" alt="UPF 2.1 and 1.0"></a>
</p>

<p align="center">
  <a href="docs/USER_GUIDE.md">User Guide</a> ·
  <a href="docs/USER_GUIDE.zh-CN.md">用户手册</a> ·
  <a href="docs/DEVELOPER_GUIDE.md">Developer Guide</a> ·
  <a href="docs/DEVELOPER_GUIDE.zh-CN.md">开发文档</a> ·
  <a href="docs/LLM_GUIDE.md">LLM Guide</a> ·
  <a href="INTEGRATION.md">Integration</a>
</p>

**`pinmux_gen`** compiles one 7-sheet Excel (`pinmux_spec.xlsx`) or LLM-friendly YAML (`pinmux_spec.yaml`) pinout specification plus a foundry IO technology library (`pad_tech_*.yaml`) into byte-identical deliverables across RTL, CSR, PnR, STA, UPF, formal verification, packaging, PCB, software, and interactive HTML review.

---

## Live Proof: Offline Die-Ring & CSR Viewer

Every build can emit a zero-dependency `html/pinmux_viewer.html` (`--targets html`) for interactive die-ring inspection, mode switching (`POR` / `Func` / `Sleep` / `DFT` / `Timing`), live search, 32-bit WARL CSR bitmaps, and SVG/CSV export:

<p align="center">
  <img src="./docs/images/viewer-physical-dark.png" width="100%" alt="pinmux_gen offline HTML viewer in dark theme showing the SoC die pad-ring and PAD_UART0_TX inspector drawer with active state matrix, AON power rails, functions, and 32-bit CSR register map">
</p>

| Light Theme (Spec & Datasheet Export) | Sortable Pinout Table |
| :---: | :---: |
| ![Offline HTML viewer in light theme showing die pad-ring and bank color coding](./docs/images/viewer-physical-light.png) | ![Sortable pinout table showing pad kinds, IO banks, cells, mode states, and mux functions](./docs/images/viewer-table.png) |

---

## Quick Start

Requires **Python 3.10+**.

### Install

```bash
uv venv && source .venv/bin/activate
uv pip install -e .
```

*(Or `python3 -m venv .venv && source .venv/bin/activate && pip install -e .`)*

### 1. Compile the Shipped ASIC Demo (`--strict`)

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --out out/asic \
  --targets all \
  --strict
```

### 2. Generate FPGA RTL with ASIC-Isomorphic CSRs

Keep the exact same spec and byte-identical SystemRDL register map while swapping the physical IO library:

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_fpga.yaml \
  --csr-tech config/pad_tech_asic.yaml \
  --out out/fpga \
  --targets rtl,csr,manifest \
  --strict
```

### 3. Author or Review Specs in YAML (`excel2yaml` / `yaml2excel`)

```bash
# Convert Excel -> YAML, compile directly from YAML, and export back to Excel
pinmux_gen excel2yaml --spec input/pinmux_spec.xlsx --out input/pinmux_spec.yaml --force
pinmux_gen gen --spec input/pinmux_spec.yaml --tech config/pad_tech_asic.yaml \
  --out out/asic --targets all --strict
pinmux_gen yaml2excel --yaml input/pinmux_spec.yaml --tech config/pad_tech_asic.yaml \
  --out input/readable.xlsx --force
```

<details>
<summary>More CLI workflows: multi-package variants (<code>--pkg</code>), ballmap round-trip (<code>diff-pkg</code>), and ABI/ECO diff (<code>diff-spec</code>)</summary>

```bash
# Multi-package bond-out variant (reads Ball_No_QFN64; RTL/CSR stay byte-identical)
pinmux_gen gen --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --pkg QFN64 --out out/qfn64 --targets all --strict

# Validate a package house returned ballmap CSV (blocks cross-bank swaps, split diff pairs, floating NC)
pinmux_gen diff-pkg --spec input/pinmux_spec.xlsx --returned pkg_returned_ballmap.csv --tech config/pad_tech_asic.yaml

# Categorize ABI-breaking, RTL, and physical/LP spec changes in CI
pinmux_gen diff-spec --old v1/pinmux_spec.xlsx --new v2/pinmux_spec.yaml --tech config/pad_tech_asic.yaml --format markdown --fail-on-abi-break

# Generate a blank or example-filled 7-sheet Excel template with dropdown validation
pinmux_gen init-excel --tech config/pad_tech_asic.yaml --out input/new_soc.xlsx --with-examples
```

</details>

---

## Compiler Architecture & Core Capabilities

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/pipeline-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/pipeline-light.svg">
    <img src="./assets/readme/pipeline-light.svg" width="100%" alt="pinmux_gen 4-stage deterministic compiler pipeline from Excel/YAML spec and foundry tech YAML through Static Spec Linter, Frozen Elaborator, and Atomic Publisher to RTL, CSR, SW, SDC, UPF, PnR, JasperGold, package/PCB, and HTML viewer deliverables">
  </picture>
</p>

| Capability | What You Get |
| :--- | :--- |
| **Static Spec Linter** | `--strict` catches `MODE_ENTRY` lockouts, missing bank POC drivers, unsafe strap resets, floating `NC` pads, SSO ratio violations, cross-domain `pack` buses, voltage-tolerance hazards, and cross-layer port collisions before RTL is emitted. |
| **4-Layer SystemVerilog RTL & Wrappers** | Decoupled `pinmux_core`, `dft_pad_bypass` (6-level priority + analog anti-crowbar interlock), `pinmux_ret_aon`, and `padring` plus ready-to-wire `pinmux_ref_top.sv`. Supports `_H`/`_V` orientation cells, `ds_ports`, `VSEL`, and `dual_pad` macros. |
| **SystemRDL 2.0 & Software Handoff** | Per-`CSR_Group` `.rdl` with static WARL pruning, optional `--run-csr` hook, C99 `<chip>_pinmux.h` (32/64-bit masks and per-scenario init tables), and Linux `<chip>_pinctrl.dtsi`. |
| **3-Dialect Static SDC & UPF 2.1/1.0** | Synopsys / Cadence / Vivado compatible SDC with double-quoted `get_pins` and paired strip markers (`expand_sdc_static`) for Managed XDC / `soc_sdc`, plus IEEE 1801 UPF isolation and supply hookup fragments. |
| **PnR & Flip-Chip Signoff** | `chip.io`, `innovus_bump.tcl`, fail-closed Common UI `innovus_check.tcl` (`.center` → `.bbox` midpoint → `.location`), ICC2 `icc2_io_place.tcl` with tech `bump_origin_offset`, and phased Synopsys/Cadence preserve scripts. |
| **Formal & Package Round-Trip** | JasperGold Connectivity (`jg_conn.tcl` + 2-line CSV), FPV S1–S4 (`jg_fpv.tcl`), Superlint (`jg_superlint.tcl`), self-checking `tb_pinmux_smoke.sv`, `hw_pinout_guide.xlsx`, `diff-pkg`, and `diff-spec`. |
| **Byte-Identical Atomic Publish** | Staged builds with `.pinmux-files.json` SHA-256 tamper protection, rollback on error, and `manifest/pinmux_manifest.yaml` (schema `1.4`, with `upf_contract` & `scenario_selections`) provenance digests. |

---

## Documentation

| Guide | Audience |
| :--- | :--- |
| [User Guide (EN)](docs/USER_GUIDE.md) · [用户手册 (中文)](docs/USER_GUIDE.zh-CN.md) | CLI reference, 7-sheet Excel & YAML spec format, foundry tech YAML (`bump_origin_offset`, `dual_pad`, `VSEL`), deliverables, and troubleshooting |
| [Developer Guide (EN)](docs/DEVELOPER_GUIDE.md) · [开发文档 (中文)](docs/DEVELOPER_GUIDE.zh-CN.md) | 4-stage architecture, Dumb-Emitter AST guardrails, module map, contracts, extension workflow, and test gates |
| [LLM Guide](docs/LLM_GUIDE.md) | Compact machine-readable reference for LLMs authoring specs, running CLI, integrating `soc_sdc`, or editing the compiler |
| [Integration Guide](INTEGRATION.md) | Top-level `pinmux_ret_aon` wiring, PMU power-down/wake sequence, and Innovus physical handoff callbacks |

---

## License

Released under the [MIT License](LICENSE).
