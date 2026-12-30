# pinmux_gen LLM Guide (v1.4.0)

Compact, machine-friendly reference for LLMs authoring pinmux specs, running `pinmux_gen`, consuming generated artifacts (e.g., `soc_sdc`), or modifying the compiler codebase.

---

## 1. Golden Rules (Read First)

1. **Prefer YAML for authoring specs**: Generate `pinmux_spec.yaml` (`schema_version: "1.0"`), never hand-craft binary `.xlsx`. Run `pinmux_gen yaml2excel` if a human wants Excel.
2. **Never edit generated outputs in `out/`**: `.pinmux-files.json` tamper guard rejects overwriting edited managed files. Fix the input spec/tech YAML or generator code and re-run `gen`.
3. **Never put business logic in emitters**: `tests/test_arch_guardrails.py` enforces Dumb Emitters via AST inspection. Derive once in `src/pinmux_gen/elaborator.py`, serialize in `src/pinmux_gen/emitters/*.py`.
4. **Preserve byte-level determinism**: Sort all emitted keys/sets, use `write_text_file()` (LF) and `save_workbook_deterministic()`, never emit timestamps/random IDs.
5. **Quote YAML bus strings**: Always write `"GPIO0[0]"` (NOT unquoted `[GPIO0[0]]` in flow sequences) to avoid YAML syntax errors.
6. **Never use Python `eval()`**: Use `pinmux_gen.utils.eval_bool_expr()`.

---

## 2. Minimal Valid `pinmux_spec.yaml` Template

Allowed top-level keys: `schema_version`, `global`, `io_banks`, `signals`, `pads`, `dft_modes`, `dft_pin_maps`, `timing_modes` (`timing_scenarios` alias).

```yaml
schema_version: "1.0"
global:
  chip_name: demo_soc
  split_by_domain: true
  aon_domains: [AON]
  # Omit reg_addr_step to inherit reg_layout.yaml addr_step (required for 64-bit layouts).
  # Optional: split_by_side, pkg_style, pg_in_rtl, dft_bypass_gen, default_oe_pol,
  #           upf_version ("2.1"|"1.0"), padring_inst ("u_padring"), iso_ctrl_pattern

io_banks:
  - io_bank: BANK0_1V8
    io_supply_net: VDDIO_1V8
    io_ground_net: VSSIO
    core_supply_net: VDD_MAIN
    core_ground_net: VSS
    nominal_voltage: 1.8V
    max_sso_ratio: 12
    # Optional: vsel_ctrl: pmu_bank0_vsel_1v8

signals:
  - signal_name: UART0_TX
    owner_ip: uart0
    dir: O
  - signal_name: UART0_RX
    owner_ip: uart0
    dir: I
    idle_val: 1
  - signal_name: "GPIO0[*]"
    owner_ip: gpio0
    dir: IO
    idle_val: 0
    port_style: expand   # Use expand if bus spans multiple Power_Domains with split_by_domain=true

pads:
  - ring_order: 1
    pad_name: PAD_VDD0
    pad_kind: PG
    ball_no: P1
    side: N
    io_bank: BANK0_1V8
    cell_type: VDDIO_1V8
  - ring_order: 2
    pad_name: PAD_VSS0
    pad_kind: PG
    ball_no: P2
    side: N
    io_bank: BANK0_1V8
    cell_type: VSSIO_1V8
  - ring_order: 3
    pad_name: PAD_POC0
    pad_kind: POC
    side: N
    io_bank: BANK0_1V8
    cell_type: POC_1V8
  - ring_order: 4
    pad_name: PAD_UART0_TX
    pad_kind: DIGITAL
    ball_no: A1
    pkg_balls: {QFN64: "1"}
    side: N
    io_bank: BANK0_1V8
    power_domain: MAIN
    csr_group: MAIN_NS
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PU
    rst_ds: 4mA
    rst_ie: 0
    rst_oe: 1
    sleep_mode: KEEP
    hold_ctrl: main_pad_hold
    funcs: [UART0_TX, "GPIO0[0]"]
  - ring_order: 5
    pad_name: PAD_UART0_RX
    pad_kind: DIGITAL
    ball_no: A2
    pkg_balls: {QFN64: "2"}
    side: N
    io_bank: BANK0_1V8
    power_domain: MAIN
    csr_group: MAIN_NS
    io_voltage: 1.8V
    cell_type: GPIO_1V8_BI
    rst_func: 0
    rst_pull: PU
    rst_ds: 4mA
    rst_ie: 1
    rst_oe: 0
    sleep_mode: HIGHZ
    hold_ctrl: main_pad_hold
    funcs: [UART0_RX]
```

---

## 3. CLI Cheat Sheet

```bash
pinmux_gen lint --spec spec.yaml --tech config/pad_tech_asic.yaml --strict
pinmux_gen gen --spec spec.yaml --tech config/pad_tech_asic.yaml --out out --targets all --strict
pinmux_gen gen --spec spec.yaml --tech config/pad_tech_fpga.yaml --csr-tech config/pad_tech_asic.yaml --out out-fpga --targets rtl,csr,manifest --strict
pinmux_gen gen --spec spec.yaml --tech config/pad_tech_asic.yaml --pkg QFN64 --out out-qfn64 --targets all --strict
pinmux_gen yaml2excel --yaml spec.yaml --tech config/pad_tech_asic.yaml --out spec.xlsx --force
pinmux_gen excel2yaml --spec spec.xlsx --out spec.yaml --force
pinmux_gen diff-pkg --spec spec.yaml --returned returned.csv --tech config/pad_tech_asic.yaml
pinmux_gen diff-spec --old v1.yaml --new v2.yaml --tech config/pad_tech_asic.yaml --format json --fail-on-abi-break
```

Targets: `rtl`, `csr`, `pnr`, `sdc`, `upf`, `verify`, `pkg_pcb`, `wrappers`, `sw`, `html`, `manifest`, `all`.

---

## 4. Machine-Readable Integration Contracts

### 4.1 `manifest/pinmux_manifest.yaml` (`schema_version: "1.4"`)

- `artifacts.sdc`:
  - `hier_prefix_var`: `"PINMUX_HIER_PREFIX"`
  - `padring_inst_var`: `"PINMUX_PADRING_INST"`
  - `subst_vars`: `{hier_prefix: "_pmx_hp", padring_inst: "_pmx_padring"}`
  - `strip_markers`: `{preamble_begin: "# @pinmux_preamble_begin", preamble_end: "# @pinmux_preamble_end", epilogue_begin: "# @pinmux_epilogue_begin", epilogue_end: "# @pinmux_epilogue_end"}`
  - `dialects`: `["synopsys", "cadence", "vivado"]`
  - File keys: `func_base`, `exceptions`, `dft_modes: {MODE: path}`, `scenarios: {SCEN: path}`.
- `artifacts.upf`:
  - `fragment`, `version`, `hier_prefix_var`, `padring_inst_var`, `skip_phy_ports_var`
  - `subst_vars`: `{hier_prefix: "PINMUX_HIER_PREFIX", padring_inst: "PINMUX_PADRING_INST", skip_phy_ports: "PINMUX_SKIP_PHY_PORTS"}`
  - `strip_markers`: `{preamble: ["# @pinmux_upf_preamble_begin", "# @pinmux_upf_preamble_end"], phy_ports: ["# @pinmux_upf_phy_ports_begin", "# @pinmux_upf_phy_ports_end"]}`
- `upf_contract` (always emitted, SSOT via `collect_upf_contract()`): `{upf_version, padring_inst, pg_in_rtl, split_by_domain, aon, io_banks, port_supplies, pg_connections, sleep_isolations, ana_mixed_checks}`.
- `scenario_selections`: `{SCEN: {pads: {PAD: {signal, func_idx, dir, is_clock, owner_ip}}, in_muxes: {SIG: PAD}}}`.
- `provenance`: `{inputs, generator_sha256, artifacts}`.

### 4.2 Static SDC Expansion (for `soc_sdc` / Vivado Managed XDC)

- Every `out/sdc/*.sdc` uses paired strip markers and double-quoted `get_pins -quiet "..."` with `\[0\]` / `\[*\]` escapes.
- Use `pinmux_gen.emitters.sdc.expand_sdc_static(text, hier_prefix="u_pinmux", padring_inst=None)` (or replicate its 4-step strip + replace + validate logic).
- **Important**: Pass a **non-empty** `hier_prefix` pointing to the parent of `pinmux_core_*` and `dft_pad_bypass_*` (1 level above them) so `*/<pin>` cannot match unrelated IP ports.
- `scenarios[sc]` already includes all `func_base` DFT-inactive `set_case_analysis` statements; combine `scenarios[sc]` + `exceptions` (do not duplicate `func_base`).

### 4.3 Flip-Chip Bump Coordinates

- `Bump_Coord` in spec = **geometric center** `(cx, cy)`.
- `pad_tech_*.yaml` `bump_origin_offset: [dx, dy]` (default `[0, 0]`) adjusts **ICC2** `create_bump -origin {cx+dx cy+dy}` only.
- **Innovus** `innovus_bump.tcl` emits `-location {cx cy}`; `innovus_check.tcl` checks `.center` -> `.bbox` midpoint -> `.location` (fail-closed `return 0`).

### 4.4 High-Risk Spec Mistakes to Avoid

| Mistake | Rule / Consequence |
| :--- | :--- |
| Using `dft_pin_map:` instead of `dft_pin_maps:` | Rejected (`Unknown top-level key`) |
| Using `voltage:` instead of `voltages:` in `pad_tech_*.yaml` | Rejected or mismatch in lint |
| `MODE_ENTRY` pad `Dft_Sig` equals an `Enable_Expr` identifier | `E_DFT_SIG_CONFLICT` |
| `Hold_Ctrl` or `analog_sig` named `clk` / `rst_n` when `pinmux_ret_aon` exists | `E_IDENT_COLLISION` |
| `Port_Style=pack` spanning multiple `Power_Domain`s with `split_by_domain=true` | `E_PACK_CROSS_DOMAIN` |
| `Is_OD=Y` on non-fail-safe cell in switchable domain | `W_OD_NON_FAILSAFE` (fails `--strict`) |
| Duplicate or case-colliding `Func*` / `Ball_No_*` headers | Rejected in `yaml_spec.py` |
| Unquoted `GPIO0[0]` in YAML flow list `[GPIO0[0]]` | YAML `ParserError` |

---

## 5. Codebase Edit Guardrails & Verification

Before finishing any code edit in this repo:

1. **Forbidden in `src/pinmux_gen/emitters/*.py` and `csr_adapter.py`** (`tests/test_arch_guardrails.py`):
   - `check_field_warl()`, `get_effective_field_width()`, `eval_bool_expr()`, `extract_expr_polarities()`
   - `.removeprefix("pd_")`, `.port_name("hold")`
   - `.effective_csr_tech`, `.timing_scenarios`
2. **Run gates**:
   ```bash
   ruff format src tests && ruff check src tests
   node --check src/pinmux_gen/assets/viewer.js
   pytest -p no:cacheprovider --import-mode=importlib -q
   ```
3. **Key files**:
   - IR & helpers: `src/pinmux_gen/ir.py`, `src/pinmux_gen/utils.py`
   - Lowering SSOT: `src/pinmux_gen/elaborator.py`
   - Lint: `src/pinmux_gen/linter.py`
   - Specs: `src/pinmux_gen/parser.py`, `src/pinmux_gen/yaml_spec.py`
   - Contracts: `src/pinmux_gen/emitters/sdc.py`, `src/pinmux_gen/emitters/manifest.py`, `src/pinmux_gen/emitters/pnr.py`
