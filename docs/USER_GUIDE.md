# pinmux_gen v1.4.0 User Guide

[English](USER_GUIDE.md) | [简体中文](USER_GUIDE.zh-CN.md) | [Developer Guide](DEVELOPER_GUIDE.md) | [LLM Guide](LLM_GUIDE.md)

`pinmux_gen` compiles a single SoC pinmux specification (`.xlsx` or `.yaml`) plus a foundry IO technology library (`pad_tech_*.yaml`) into deterministic, signoff-ready deliverables for RTL, SystemRDL/CSR, PnR, SDC, UPF, verification, packaging, PCB, software, and interactive HTML review.

---

## 1. Installation

Requires **Python 3.10+**.

```bash
# Recommended: uv
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"

# Or pip
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Optional external tools on `PATH`:
- `verilator` / `iverilog` / `xrun` / `vcs` / `vsim`: RTL lint and simulation.
- `tclsh`: Dry-run checks for SDC, UPF, PnR, and JasperGold Tcl scripts.
- `gcc`: C99 syntax check for generated software header `<chip>_pinmux.h`.
- `csr_gen` (or `CSR_GEN_PATH` env var): External CSR generation via `--run-csr`.

Verify installation:

```bash
pinmux_gen --version
```

---

## 2. CLI Reference

| Command | Purpose |
| :--- | :--- |
| `init-excel` | Generate a standard 7-sheet Excel template with hidden `_Enums` dropdowns |
| `lint` | Run static Spec Linter signoff checks on `.xlsx` or `.yaml` |
| `gen` | Compile spec into downstream deliverables (atomic staged publish) |
| `diff-pkg` | Round-trip compare spec against a package house returned ballmap CSV |
| `diff-spec` | Semantic ECO/ABI diff between two `.xlsx` or `.yaml` specs |
| `yaml2excel` | Convert LLM-friendly `pinmux_spec.yaml` to styled 7-sheet `.xlsx` |
| `excel2yaml` | Export 7-sheet `.xlsx` to compact, git-reviewable `.yaml` |

### Common Workflows

```bash
# 1. Create a demo workbook
pinmux_gen init-excel --tech config/pad_tech_asic.yaml --out input/demo.xlsx --with-examples --force

# 2. Strict lint (treat warnings as errors)
pinmux_gen lint --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --strict

# 3. Full ASIC build
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --out out/asic \
  --targets all \
  --strict

# 4. Selected targets + custom register layout + external CSR tool
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --reg-layout config/reg_layout.yaml \
  --out out/asic \
  --targets rtl,csr,wrappers,sw,sdc,upf,pnr,verify,pkg_pcb,html,manifest \
  --run-csr \
  --strict

# 5. FPGA prototype with ASIC-isomorphic CSR map
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_fpga.yaml \
  --csr-tech config/pad_tech_asic.yaml \
  --out out/fpga \
  --targets rtl,csr,manifest \
  --strict

# 6. Multi-package bond-out variant (reads Ball_No_<pkg> column; RTL/CSR stay byte-identical)
pinmux_gen gen \
  --spec input/pinmux_spec.xlsx \
  --tech config/pad_tech_asic.yaml \
  --pkg QFN64 \
  --out out/qfn64 \
  --targets all \
  --strict

# 7. Returned ballmap check
pinmux_gen diff-pkg \
  --spec input/pinmux_spec.xlsx \
  --returned pkg_returned_ballmap.csv \
  --tech config/pad_tech_asic.yaml

# 8. Semantic spec diff (fail CI on ABI-breaking CSR/mux changes)
pinmux_gen diff-spec \
  --old v1/pinmux_spec.xlsx \
  --new v2/pinmux_spec.yaml \
  --tech config/pad_tech_asic.yaml \
  --format markdown \
  --fail-on-abi-break

# 9. Excel <-> YAML round-trip
pinmux_gen excel2yaml --spec input/pinmux_spec.xlsx --out input/pinmux_spec.yaml --force
pinmux_gen yaml2excel --yaml input/pinmux_spec.yaml --tech config/pad_tech_asic.yaml --out input/readable.xlsx --force
```

### Supported `--targets`

`rtl`, `csr`, `pnr`, `sdc`, `upf`, `verify`, `pkg_pcb`, `wrappers`, `sw`, `html`, `manifest`, or `all`.

---

## 3. Input Specification Format

### 3.1 Seven-Sheet Excel Workbook (`pinmux_spec.xlsx`)

All cells must hold **literal values** (no live Excel formulas).

| Sheet | Purpose | Key Columns / Settings |
| :--- | :--- | :--- |
| `00_Global` | Global switches | `chip_name`, `max_func_num`, `split_by_domain`, `split_by_side`, `pkg_style`, `pg_in_rtl`, `dft_bypass_gen`, `default_oe_pol`, `reg_addr_step`, `aon_domains`, `upf_version`, `padring_inst`, `iso_ctrl_pattern` |
| `01_PinList` | One row per physical pad/ball | `Ring_Order`, `Pad_Name`, `Pad_Kind`, `Ball_No` (or `Ball_No_<pkg>`), `Side`, `Ring_Row`, `Bump_Coord`, `IO_Bank`, `Power_Domain`, `CSR_Group`, `IO_Voltage`, `Cell_Type`, `Rst_*`, `Sleep_Mode`, `Hold_Ctrl`, optional `Iso_Ctrl`, `Strap_Sig`, `Analog_Sig`, `Rst_Ana_En`, `Diff_Pair`, `Pad_Role`, `Signal_Class`, optional `Ext_Max_Voltage`, `Func0..Func7` |
| `02_SignalAttr` | Per-signal metadata | `Signal_Name`, `Owner_IP`, `Dir`, `Idle_Val`, `OE_Pol`, `Is_Clock`, `Is_OD`, `Multi_Src_Mode` (`REG_SEL`/`PRI_ORDER`), `Port_Style` (`expand`/`pack`) |
| `03_DftModes` | Test modes & priority | `Mode_Name`, `Priority` (higher wins), `Enable_Expr`, `Unused_Pad_Policy`, `Force_Ana_Off` |
| `04_DftPinMap` | Borrowed test pins | `Mode_Name`, `Pad_Name`, `Dft_Role` (`SCAN_CLK/RST/IN/OUT/BI`, `MODE_ENTRY`, `ANA_FORCE`), `Dft_Sig`, `Attr_Override` |
| `05_IoBanks` | Power/ground banks | `IO_Bank`, `IO_Supply_Net`, `IO_Ground_Net`, `Core_Supply_Net`, `Core_Ground_Net`, `Nominal_Voltage`, `Max_SSO_Ratio`, optional `Vsel_Ctrl` |
| `06_TimingModes` | STA scenarios | `Scenario_Name`, `Pad_Name`, `Lock_Func`, `Lock_InMux_Pad`, `Comment` |

### 3.2 YAML Specification (`pinmux_spec.yaml`)

`lint`, `gen`, `diff-pkg`, and `diff-spec` accept `.yaml` directly with schema version `"1.0"`. Top-level allowed keys:
`schema_version`, `global`, `io_banks`, `signals`, `pads`, `dft_modes`, `dft_pin_maps`, `timing_modes` (or alias `timing_scenarios`).

YAML supports concise shorthands:
- `funcs: [UART0_TX, "GPIO0[0]"]` or `funcs: {0: UART0_TX, 2: "GPIO0[0]"}` (quote strings containing `[` / `]`).
- `pkg_balls: {QFN64: "12", BGA144: "A3"}` maps to `Ball_No_QFN64` / `Ball_No_BGA144`.
- Omitted `global` keys fall back to defaults (except `reg_addr_step`, which defers to `reg_layout.yaml` when omitted, enabling 64-bit layouts).

---

## 4. Technology Library Configuration (`pad_tech_*.yaml`)

Reference files: [config/pad_tech_asic.yaml](../config/pad_tech_asic.yaml) and [config/pad_tech_fpga.yaml](../config/pad_tech_fpga.yaml).

Key capabilities:
- **Orientation-sensitive cells**: `module_ns` / `module_ew` override `module` for `N/S` and `E/W` edges (`_H` / `_V`).
- **Discrete drive-strength pins**: `ports.ds_ports: ["DS1", "DS0"]` (MSB first; mutually exclusive with `ports.ds`).
- **Dynamic dual-voltage (`VSEL`/`MS`)**: `ports.vsel` wired to `05_IoBanks.Vsel_Ctrl`.
- **Dual-pad single-cell macros**: `dual_pad: true` with `ports.pad_p` / `ports.pad_n` and `Pad_Role: P/N` (e.g., crystal oscillators, LVDS pairs).
- **Flip-chip bump coordinates**:
  - Spec `Bump_Coord` always stores the **bump geometric center** `(cx, cy)`.
  - `bump_origin_offset: [dx, dy]` (top-level or under `meta:`; default `[0, 0]`) defines the offset from bump center to cell origin for **ICC2** `create_bump -origin {cx+dx cy+dy}` (e.g., `[-20, -20]` for a `40x40` bump cell with lower-left origin).
  - **Innovus** `innovus_bump.tcl` always emits `-location {cx cy}` (center-based) without adding `bump_origin_offset`.
  - **Innovus** `innovus_check.tcl` verifies `.center` -> `.bbox` midpoint -> `.location` against `(cx, cy)` and fails closed (`return 0`) when no valid numeric coordinates are found.

---

## 5. Generated Deliverables Overview

| Target | Key Outputs | Notes |
| :--- | :--- | :--- |
| `rtl` | `pinmux_pkg.sv`, `pinmux_core_<dom>.sv`, `dft_pad_bypass_<dom>.sv`, `pinmux_ret_aon.sv`, `padring_<target>.sv` | 4-layer SystemVerilog; Verilator `-Wall` clean |
| `wrappers` | `pinmux_ref_top.sv`, `pinmux_domain_<dom>_wrap.sv` | Ready-to-wire integration wrappers |
| `csr` | `pinmux_csr_<group>.rdl` | SystemRDL 2.0 with static WARL pruning |
| `sw` | `<chip>_pinmux.h`, `<chip>_pinctrl.dtsi` | C99 header (32/64-bit masks, per-scenario tables) & Linux pinctrl DTSI |
| `sdc` | `pinmux_case_func_base.sdc`, `pinmux_case_<dft>.sdc`, `pinmux_case_func_<scen>.sdc`, `pinmux_exceptions.sdc` | 3-dialect (Synopsys / Cadence / Vivado), double-quoted `get_pins`, paired strip markers for static expansion |
| `upf` | `pinmux_upf_fragment.upf` | IEEE 1801 UPF 2.1 (or optional 1.0) |
| `pnr` | `chip.io` / `innovus_bump.tcl`, `innovus_check.tcl`, `icc2_io_place.tcl`, `pinmux_preserve_{snps,cdns}.tcl` | Set `PINMUX_SKIP_PHY_PORTS=1` when `ANA_DIRECT` bumps are outside RTL |
| `verify` | `formal_conn_*.csv`, `pinmux_safety_assertions.sv`, `tb_pinmux_smoke.sv`, `jg_conn.tcl`, `jg_conn_map.csv`, `jg_fpv.tcl`, `jg_superlint.tcl` | Self-checking smoke TB + JasperGold suite (defaults to `pinmux_ref_top`) |
| `pkg_pcb` | `pkg_pinmap.csv`, `pcb_symbol_pins.csv`, `ibis_map.csv`, `hw_pinout_guide.xlsx` | Package/PCB handoff including `Ext_Max_Voltage` |
| `html` | `pinmux_viewer.html` | Zero-dependency offline die-ring & CSR viewer |
| `manifest` | `pinmux_manifest.yaml` (schema `1.4`) | Top-level contract, `upf_contract`, `scenario_selections`, `artifacts.{sdc,upf}` metadata, `provenance` SHA-256 digests |

---

## 6. Safe Publishing, SDC Integration & Troubleshooting

### Atomic Publication & Tamper Guard

- `gen` builds all outputs inside a temporary staging directory and publishes atomically.
- `.pinmux-files.json` tracks SHA-256 digests of generated files. Locally edited managed files are **refused** rather than silently overwritten; unmanaged user files are preserved.

### Static SDC Expansion (for `soc_sdc` / Vivado Managed XDC)

All `out/sdc/*.sdc` files use paired markers (`# @pinmux_preamble_begin` / `_end`, `# @pinmux_epilogue_begin` / `_end`) and double-quoted `get_pins -quiet "..."`. For standalone Tcl loading, pre-set `PINMUX_HIER_PREFIX` / `PINMUX_PADRING_INST` (use `read_xdc -unmanaged` in Vivado). For static Managed XDC / MMMC flows, strip the marked blocks and substitute `${_pmx_hp}` / `${_pmx_padring}` with literal paths (see `pinmux_gen.emitters.sdc.expand_sdc_static`).

### Common Errors

| Symptom | Cause & Fix |
| :--- | :--- |
| `E_PACK_CROSS_DOMAIN` | `Port_Style=pack` bus spans multiple `Power_Domain`s under `split_by_domain=true`. Switch to `expand` or split bus names. |
| `E_EXT_VOLTAGE_UNSAFE` | `Ext_Max_Voltage` exceeds cell voltage tolerance (or non-fail-safe cell with external pull-up > IO voltage). Use a tolerant fail-safe cell. |
| `E_MODE_ENTRY` / lockout error | Input used in `Enable_Expr` lacks `Dft_Role=MODE_ENTRY`. Mark the pin as `MODE_ENTRY`. |
| `E_IDENT_COLLISION` | Duplicate/case-colliding names, reserved AON port (`clk`/`rst_n`), or cross-layer port mismatch in `pinmux_ref_top`. Rename the conflicting signal/hold control. |
| `Invalid bump_origin_offset` | Must be a 2-element numeric YAML list `[dx, dy]` (no booleans, strings, `NaN`, or `Inf`). |
| Tamper guard error on re-run | A managed file in `out/` was edited manually. Revert/remove that file or write to a fresh `--out` directory. |
