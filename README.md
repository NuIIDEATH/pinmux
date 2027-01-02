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

**`pinmux_gen`** compiles a 7-sheet Excel (`pinmux_spec.xlsx`) or YAML (`pinmux_spec.yaml`) pinout specification and an IO technology library (`pad_tech_*.yaml`) into deterministic 4-layer SystemVerilog RTL, SystemRDL 2.0 CSRs, SDC/UPF/PnR/formal handoffs, software headers/DTSI, an offline HTML viewer, and an integration manifest for ASIC and FPGA SoC flows.

<p align="center"><a href="#quick-start">Quick Start</a> · <a href="#soc-development-tools">SoC Development Tools</a> · <a href="#documentation">Documentation</a></p>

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

Expected output:

```text
OK: target=asic, pads=29, csr_groups=3 -> out/asic
```

`out/asic/` contains `rtl/`, `wrappers/`, `csr/`, `sw/`, `sdc/`, `upf/`, `pnr/`, `verify/`, `pkg_pcb/`, `html/`, `manifest/pinmux_manifest.yaml`, and `pinmux_spec.snapshot.yaml` (plus `.pinmux-files.json` for tamper-checked atomic updates).

### 2. Target FPGA While Keeping ASIC-Isomorphic CSRs

Keep the same pinout spec and byte-identical SystemRDL CSR map while swapping the physical IO library:

```bash
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_fpga.yaml \
  --csr-tech config/pad_tech_asic.yaml \
  --out out/fpga \
  --targets rtl,csr,manifest \
  --strict
```

### 3. Optional External CSR Build (`--run-csr`) & YAML Round-Trip

`pinmux_gen` emits SystemRDL 2.0 (`csr/pinmux_csr_<group>.rdl`) without an external CSR tool. To invoke the default `csr_gen` adapter (`csr_gen from-rdl` then `csr_gen gen`) after RDL emission, set `CSR_GEN_PATH` (or `external_csr_tool.csr_gen_path` in `config/reg_layout.yaml`, or put `csr_gen` on `PATH`) and run `pinmux_gen gen --run-csr`:

```bash
export CSR_GEN_PATH="$PWD/../soc_csr_gen"
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --reg-layout config/reg_layout.yaml \
  --out out/asic \
  --targets all \
  --run-csr \
  --strict
```

To author or diff specs in YAML and round-trip back to Excel:

```bash
pinmux_gen excel2yaml --spec input/pinmux_spec.xlsx --out input/pinmux_spec.yaml --force
pinmux_gen gen --spec input/pinmux_spec.yaml --tech config/pad_tech_asic.yaml --out out/asic --targets all --strict
pinmux_gen yaml2excel --yaml input/pinmux_spec.yaml --tech config/pad_tech_asic.yaml --out input/readable.xlsx --force
```

<details>
<summary>More CLI workflows: multi-package variants (<code>--pkg</code>), ballmap round-trip (<code>diff-pkg</code>), ABI/ECO diff (<code>diff-spec</code>), and template generation</summary>

```bash
# Multi-package bond-out variant (reads Ball_No_QFN64; RTL and CSR stay byte-identical)
pinmux_gen gen --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --pkg QFN64 --out out/qfn64 --targets all --strict

# Validate a package house returned ballmap CSV (blocks cross-bank swaps, split diff pairs, floating NC)
pinmux_gen diff-pkg --spec input/pinmux_spec.xlsx --returned pkg_returned_ballmap.csv --tech config/pad_tech_asic.yaml

# Categorize ABI-breaking, RTL, and physical/LP spec changes in CI
pinmux_gen diff-spec --old v1/pinmux_spec.xlsx --new v2/pinmux_spec.yaml --tech config/pad_tech_asic.yaml --format markdown --fail-on-abi-break

# Generate a blank or example-filled 7-sheet Excel template with cascading dropdowns and auto-masking
pinmux_gen init-excel --tech config/pad_tech_asic.yaml --out input/new_soc.xlsx --with-examples
```

</details>

---

## How It Works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/pipeline-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/pipeline-light.svg">
    <img src="./assets/readme/pipeline-light.svg" width="100%" alt="pinmux_gen 4-stage deterministic compiler pipeline from Excel/YAML spec and foundry tech YAML through Static Spec Linter, Frozen Elaborator, and Atomic Publisher to RTL, CSR, SW, SDC, UPF, PnR, JasperGold, package/PCB, and HTML viewer deliverables">
  </picture>
</p>

`pinmux_gen` runs a 4-stage pipeline: **Parser** (Excel/YAML + tech/reg YAML) → **Static Spec Linter** (`--strict` gate) → **Frozen Elaborator** (single source of truth for WARL pruning, AON retention, SDC cases, and UPF contract) → **Dumb Emitters & Atomic Publisher** (staged build, `.pinmux-files.json` tamper guard, and provenance manifest).

### Deliverables & Downstream Handoff

| Deliverable | Output Path | Where It Goes |
| :--- | :--- | :--- |
| **4-Layer RTL & Wrappers** | `rtl/*.sv`, `wrappers/pinmux_ref_top.sv`, `wrappers/pinmux_domain_*_wrap.sv` | Top-level SoC RTL integration (`pinmux_core_*` → `dft_pad_bypass_*` → `pinmux_ret_aon` → `padring_*`); see [INTEGRATION.md](INTEGRATION.md) for always-on retention wiring and PMU sequencing. |
| **CSR & Software** | `csr/pinmux_csr_<group>.rdl`, `sw/<chip>_pinmux.h`, `sw/<chip>_pinctrl.dtsi` | Feed `.rdl` to an external CSR generator (or use `--run-csr` with `csr_gen`); C99 header provides 32/64-bit masks and RMW scenario init tables; DTSI provides per-IP pinctrl states. |
| **Timing Constraints** | `sdc/pinmux_case_*.sdc`, `sdc/pinmux_exceptions.sdc` | Source directly in Synopsys / Cadence / Vivado STA, or strip preamble/epilogue markers via `expand_sdc_static` and `manifest/pinmux_manifest.yaml` (`scenario_selections`, `artifacts.sdc`) for Managed XDC or top-level SDC assembly. |
| **Low-Power Intent** | `upf/pinmux_upf_fragment.upf` | IEEE 1801 UPF 2.1/1.0 port supplies, cell PG hookups, and domain-exit isolation policies; paired with structured `upf_contract` and strip markers in `manifest/pinmux_manifest.yaml` (schema `1.4`) for top-level UPF assembly. |
| **Physical PnR** | `pnr/chip.io` or `pnr/innovus_bump.tcl`, `pnr/innovus_check.tcl`, `pnr/icc2_io_place.tcl`, `pnr/pinmux_preserve_{snps,cdns}.tcl` | IO ring / flip-chip bump placement (`bump_origin_offset` for ICC2), Common UI verification (`innovus_check.tcl`), and `dont_touch` / `size_only` preservation. |
| **Verification & Package** | `verify/jg_{conn,fpv,superlint}.tcl`, `verify/jg_conn_map.csv`, `verify/pinmux_safety_assertions.sv`, `verify/tb_pinmux_smoke.sv`, `pkg_pcb/*` | JasperGold connectivity/FPV/Superlint setup, smoke TB, IBIS/PCB/package CSVs, and `hw_pinout_guide.xlsx`. |
| **Offline Viewer & Manifest** | `html/pinmux_viewer.html`, `manifest/pinmux_manifest.yaml` | Standalone browser die-ring/CSR review and machine-readable contract (schema `1.4`, SHA-256 provenance). |

### ASIC vs. FPGA Targets

- **ASIC (`pad_tech_asic.yaml`)**: Instantiates foundry IO and physical cells (`_H`/`_V` orientation variants, `ds_ports`, `VSEL`, `dual_pad` macros), emits UPF supply hookups and isolation policies, and generates Innovus/ICC2 placement and preserve scripts.
- **FPGA (`pad_tech_fpga.yaml`)**: Swaps physical padring cells (such as `IOBUF` and `BUFGMUX`) without changing the pinout spec. Pass `--csr-tech config/pad_tech_asic.yaml` to preserve the exact ASIC WARL CSR bitfields, while `pinmux_ret_aon` transparently emulates retention when physical `RTE` pins are absent.

### Offline Die-Ring & CSR Viewer

Every build can emit a zero-dependency `html/pinmux_viewer.html` (`--targets html`) for die-ring inspection, mode switching (`POR` / `Func` / `Sleep` / `DFT` / `Timing`), live search, 32-bit WARL CSR bitmaps, and SVG/CSV export:

<p align="center">
  <img src="./docs/images/viewer-physical-dark.png" width="100%" alt="pinmux_gen offline HTML viewer in dark theme showing the SoC die pad-ring and PAD_UART0_TX inspector drawer with active state matrix, AON power rails, functions, and 32-bit CSR register map">
</p>

| Light Theme (Spec & Datasheet Export) | Sortable Pinout Table |
| :---: | :---: |
| ![Offline HTML viewer in light theme showing die pad-ring and bank color coding](./docs/images/viewer-physical-light.png) | ![Sortable pinout table showing pad kinds, IO banks, cells, mode states, and mux functions](./docs/images/viewer-table.png) |

### Scope & Limitations

- Input worksheets must contain literal values; formula cells in data sheets are rejected by the parser and `excel2yaml`.
- Non-RTL physical cell creation, PG/POC routing, and staggered dual-row pitch/offset checks remain project-side PnR tasks (custom `pinmux_verify` callbacks can extend `innovus_check.tcl`; see [INTEGRATION.md](INTEGRATION.md)).
- `dft_bypass_gen: port_hook` preserves low-power logic, analog anti-crowbar interlock, and `MODE_ENTRY` protection while deferring scan insertion to netlist-level flows; re-verify connectivity and S1–S4 safety assertions after netlist replacement.
- Emitted C headers and Linux pinctrl `.dtsi` files are static templates; board-level electrical signoff and target driver verification are outside this compiler's scope.

---

## SoC Development Tools

For a chip build, `pinmux_gen gen --run-csr` can emit pinmux RTL, `.rdl` blocks (compiled into CSR RTL via `csr_gen`), SDC/UPF fragments, and `manifest/pinmux_manifest.yaml`. Downstream, `MICA` wires the RTL alongside `soc_crg`, while `soc_sdc` and `soc_upf` consume the manifest contracts (or stripped fragments) for chip-top timing and low-power assembly.

| Tool | Use it for | How it fits here |
| :--- | :--- | :--- |
| [`csr_gen`](https://github.com/NuIIDEATH/soc_csr_gen) | Register RTL and software headers | With `--run-csr`, `csr_gen from-rdl` converts SystemRDL to Excel, then `csr_gen gen` compiles the workbook. |
| [`soc_crg`](https://github.com/NuIIDEATH/soc_crg) | Clock and reset generation | Supplies clock/reset RTL and CRG manifests paired with `pinmux_manifest.yaml` for top-level integration and STA. |
| **`pinmux_gen`** (this project) | Pad multiplexing and I/O controls | Emits 4-layer pinmux RTL, wrappers, SystemRDL, SDC/UPF fragments, PnR/formal handoffs, and manifest v1.4. |
| [`MICA`](https://github.com/NuIIDEATH/MICA) | RTL integration and wrappers | Wires emitted `rtl/*.sv` and `wrappers/*.sv` with CSR, CRG, and IP blocks following [INTEGRATION.md](INTEGRATION.md). |
| [`soc_sdc`](https://github.com/NuIIDEATH/sdc_gen) | Timing constraints (SDC) | Reads `pinmux_manifest.yaml` `scenario_selections` and `sdc/*.sdc` strip markers alongside `soc_crg` manifests for top-level SDC. |
| [`soc_upf`](https://github.com/NuIIDEATH/upf_gen) | Power intent (UPF) | Reads manifest v1.4 `upf_contract` for structured top-level UPF, or strips `pinmux_upf_fragment.upf` via `artifacts.upf` markers. |

---

## Documentation

| Guide | Audience |
| :--- | :--- |
| [User Guide (EN)](docs/USER_GUIDE.md) · [用户手册 (中文)](docs/USER_GUIDE.zh-CN.md) | CLI reference, 7-sheet Excel & YAML spec format, foundry tech YAML (`bump_origin_offset`, `dual_pad`, `VSEL`), deliverables, and troubleshooting |
| [Developer Guide (EN)](docs/DEVELOPER_GUIDE.md) · [开发文档 (中文)](docs/DEVELOPER_GUIDE.zh-CN.md) | 4-stage architecture, Dumb-Emitter AST guardrails, module map, contracts, extension workflow, and test gates |
| [LLM Guide](docs/LLM_GUIDE.md) | Compact machine-readable reference for LLMs authoring specs, running CLI, integrating `soc_sdc`/`soc_upf`, or editing the compiler |
| [Integration Guide](INTEGRATION.md) | Top-level `pinmux_ret_aon` wiring, PMU power-down/wake sequence, `--run-csr` / `CSR_GEN_PATH` flow, and Innovus physical handoff callbacks |

---

## License

Released under the [MIT License](LICENSE).
