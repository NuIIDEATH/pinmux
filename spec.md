# SoC Pinmux Compiler (`pinmux_gen`) Architecture Specification

| Attribute | Description |
| --- | --- |
| **Document Version** | v1.2.1 (Locked Baseline) |
| **Scope** | Standalone Pinmux compiler for SoC top-level and subsystem integration (Python + Excel / YAML) |
| **Core Pipeline** | Single Source of Truth (SSOT) -> Normalized IR -> Static Spec Linter -> Frozen Elaborator -> Multi-Target Emitters |
| **Downstream Targets** | RTL, SystemRDL 2.0 CSRs, Innovus / ICC2 PnR, Portable SDC, UPF, Formal & Simulation Verification, Package & PCB |

---

## 1. System Positioning & Architectural Principles

### 1.1 Four Core Principles

1. **Separation of Planning, Foundry Tech, and Bus/Access Control**:
   - **Master Workbook (`pinmux_spec.xlsx`)**: Describes chip pin planning, function muxing, power domains, DFT overrides, and package assignments. Passthrough vs. muxed status is derived automatically from populated `Func*` columns.
   - **Technology Dictionary (`pad_tech_{asic,fpga}.yaml`)**: Encapsulates foundry IO cell port names, active polarities, encoding truth tables, bank-level private nets (e.g., `POC`), `CKMUX` cells, physical orientations, and IBIS models. Switching `--tech` targets ASIC tapeout or FPGA prototyping with zero workbook edits.
   - **External CSR & Access Control (SystemRDL 2.0)**: `pinmux_gen` does not generate bus decoders, `LOCK` bits, or write masks. It exports per-`CSR_Group` SystemRDL 2.0 with native enums and static WARL pruning, delegating bus decode and security firewalls (TZPC/XPU) to external CSR flows.

2. **Scoped Fragments + Manifest Contract**: Emits only Pinmux-boundary SDC / UPF / PnR fragments plus a machine-readable `pinmux_manifest.yaml` contract for top-level CRG, SDC, UPF, and integration scripts.
3. **Power-Domain Locality**: `pinmux_core_{domain}` and `dft_pad_bypass_{domain}` are split per `Power_Domain` to prevent high-speed signals from detouring across domains into always-on (AON) logic.
4. **Determinism & Auditability**: All outputs use deterministic ordering, inject tool version and input SHA-256 digests in headers, and emit a plain-text `pinmux_spec.snapshot.yaml` plus provenance digests for Git diff and CI signoff.

### 1.2 Architectural Trade-offs (Inspired by OpenTitan)

| Aspect | Adopted | Deliberately Omitted | Implementation in `pinmux_gen` |
| --- | --- | --- | --- |
| **Tech Decoupling** | Tech-independent `pad_attr_t` and multi-target ASIC/FPGA switching | — | Zero tech dependency in `pinmux_core` and `dft_pad_bypass`; all cell adaptation lives in `padring` |
| **Mux Topology** | Separate muxed vs. dedicated passthrough paths | Full crossbar; manual `MIO`/`DIO` column | Per-pad `Func0..N`; single `Func0` auto-reduces to zero-delay passthrough and prunes `FUNC_SEL` |
| **OD & Attribute Validity** | Separate `od_en` and `virt_od_en`; per-cell valid attributes | Runtime hardware WARL masking | **Static WARL pruning** during SystemRDL export against `pad_tech.yaml` |
| **Low Power & Security** | Retention after mux, before pad | Monolithic `topgen`, pervasive `mubi`, built-in `LOCK`/Lifecycle | Retention at domain boundary via `pinmux_ret_aon`; security isolation via `CSR_Group` |
| **DFT Takeover** | Declarative `Dft_Role` | Netlist-only post-synthesis insertion | Dedicated DFT hard-bypass layer supporting `rtl_mux` and `port_hook` modes |

---

## 2. Hardware Layering & Signal Control Specification

### 2.1 Four-Layer Decoupled RTL Architecture

1. **`pinmux_pkg.sv` (Shared Package)**:
   - Defines technology-independent `pad_attr_t` (`pull`, `ds`, `smt`, `sr`, `od_en`, `virt_od_en`, `ana_en`, `ie`, `oe`) and shared enums (`pull_e`, `slew_e`, `sleep_mode_e`).

2. **`pinmux_core_{domain}.sv` (Per-Domain Digital Mux Core)**:
   - Zero technology dependency; instantiated per `Power_Domain` (e.g., `pinmux_core_aon`, `pinmux_core_main`).
   - Implements `Func0..N` auto-passthrough/muxing, input qualification gating, multi-source `IN_MUX`, balanced-binary `CKMUX` trees, and software `IE`/`OE` overrides.

3. **`dft_pad_bypass_{domain}.sv` (Per-Domain DFT Hard-Bypass Layer)**:
   - Placed in the **same power domain** as `pinmux_core_{domain}`, adjacent to the padring.
   - Driven directly by top-level hardwired test signals (independent of `Func0..N` and APB CSRs); arbitrates multi-mode DFT priority, applies `Unused_Pad_Policy`, keeps `SCAN_CLK`/`SCAN_RST` combinational-free, gates `ANA_EN`, and enforces the analog anti-crowbar interlock.

4. **`padring_{target}.sv` (Tech Adaptation & Physical IO Instantiation)** (+ optional `pinmux_ret_aon.sv`):
   - Pure structural wrapper driven by `pad_tech_{target}.yaml`.
   - Handles active-low polarity inversion (`oe` -> `OEN`), `PE/PS` or `PU/PD` lookup tables, `virt_od_en` expansion, bank-level `POC` private net wiring, `inout wire` analog `AIO` passthrough, and physical IO cell (or FPGA `IOBUF`/`IBUF`) instantiation. Supports `split_by_side` (`N`/`S`/`E`/`W` wrappers).

### 2.2 Six-Level Control & Override Priority Chain

Digital and mixed-signal pad controls are resolved inside-out across **6 strict priority levels** (later levels unconditionally override earlier levels):

1. **Functional Layer (`pinmux_core_{domain}`)**: Zero-delay passthrough or `FUNC_SEL` muxing; `Dir=O` defaults to `oe=1, ie=0`; `Dir=I` defaults to `oe=0, ie=1`; **`Dir=IO` (especially `Is_OD=Y`) defaults to `ie=1`** (supporting I2C multi-master arbitration, clock stretching, and GPIO readback).
2. **Software Override Layer (`pinmux_core_{domain}`)**: `IE_OVR_EN=1` / `OE_OVR_EN=1` overrides `ie` / `oe` with `IE_OVR_VAL` / `OE_OVR_VAL`.
3. **Sleep Retention & Domain-Exit Clamp (`dft_pad_bypass_{domain}` + `pinmux_ret_aon`)**:
   - Software-selected `SLEEP_MODE` takes effect when `Hold_Ctrl` is asserted. Open-drain pads release the bus on `TIE1`.
   - Hardware `RTE` is preferred when supported by the target IO cell; otherwise `pinmux_ret_aon.sv` provides level-gated always-on latches for soft retention, FPGA `RTE` emulation, and pre-isolation control saving via independent `pmu_save_<domain>`. See [INTEGRATION.md](INTEGRATION.md).
4. **DFT Hard-Bypass Layer (`dft_pad_bypass_{domain}`)**: Arbitrates `03_DftModes` in descending `Priority` order; borrowed pads in `04_DftPinMap` switch to test paths while unborrowed non-analog-only pads follow `Unused_Pad_Policy`.
5. **Analog Anti-Crowbar Hardware Interlock (`dft_pad_bypass_{domain}` output)**: Whenever effective `ana_en_eff == 1` (functional or `ATB` `ANA_FORCE`), hardware forces `IE=0, OE=0, PULL=NONE` to prevent crowbar current in digital input buffers.
6. **Tech Encoding & Polarity Adaptation (`padring_{target}`)**: Applies `active: low` inversions, pull/drive encodings, and `virt_od_en` expansion (`Dir=O`: `cell_i=0, cell_oe=~pad_o`; `Dir=IO`: `cell_i=0, cell_oe=pad_oe & ~pad_o`).

### 2.3 Auto-Passthrough & Input Qualification Gating

- **`Func0..N` Auto-Derivation**:
  - **Only `Func0` populated**: Auto-reduces to passthrough (`has_mux=false`), zero mux delay, `FUNC_SEL` pruned from SystemRDL.
  - **2+ functions, or 1 function at `Func1..N`**: Generates standard `FUNC_SEL` mux (`has_mux=true`). Put `RSVD` in `Func1` to reserve a Metal ECO mux slot on a single-function pad.
  - **All `Func0..N` empty** (e.g., dedicated `POR_N` or `MODE_ENTRY`): Omitted from `pinmux_core` functional muxes; no CSR allocated if no configurable electrical attributes exist.
- **Universal Input Qualification Gating**: Every functional input (single-source or multi-source `IN_MUX`) is gated by selection, input isolation, and effective `IE`, clamping to `02_SignalAttr.Idle_Val` when inactive:

```systemverilog
assign pad_a_uart0_rx_en   = (cfg_pad_a_func_sel == FUNC_UART0_RX) & ~pad_a_core_in_iso & pad_a_core_ie;
assign uart0_rx_from_pad_a = pad_a_uart0_rx_en ? pad_a_core_c : 1'b1; // Idle_Val = 1
```

Multi-pad shared inputs default to `IN_MUX_{SIGNAL}` (`REG_SEL`), falling back to `Idle_Val` on out-of-range select values or when the selected source pad is inactive.

### 2.4 Clock Paths, IP Port Naming & Dual DFT Modes

- **Clock Handling by Direction**:
  - **Muxed clock outputs**: Balanced-binary `CKMUX2` tree from `pad_tech.yaml` in `pinmux_core`.
  - **Clock inputs (`Is_Clock=Y`)**: Protected `CKMUX2` tree (single-source or multi-source `REG_SEL`) with no ordinary combinational gate on the clock path.
  - **`SCAN_CLK` / `SCAN_RST` test bypass**: Zero combinational gates from physical `pad_c` to `dft_scan_clk` / `dft_scan_rst_n`.
- **IP-Side Port Naming**:
  - Default `expand` style: `pin_{signal_lower}_{dir}` (`_o`, `_i`, `_oe`), grouped by `Owner_IP` with pad traceability comments. Wide uniform buses can opt into `Port_Style=pack`.
- **Dual DFT Bypass Modes (`00_Global.dft_bypass_gen`)**:
  - `rtl_mux` (default): Emits complete priority-arbitrated DFT bypass logic.
  - `port_hook`: Retains analog interlock, sleep control, and `MODE_ENTRY` protection with `dont_touch` boundaries for netlist-level DFT insertion.

### 2.5 Analog Passthrough Modes & Netlist Invariants

| `Pad_Kind` | Use Case | `padring` Behavior | Core & DFT Behavior | CSR |
| --- | --- | --- | --- | --- |
| **`ANA_MIXED`** | GPIO shared with ADC/DAC/COMP | Instantiates `mixed_ana` cell; `AIO` exposed as `inout wire` (switched `sw_en_port` or tap `null`) | Full digital path + anti-crowbar interlock; `SCAN`/`IDDQ` force `ana_en=0`; `ATB` `ANA_FORCE` forces `ana_en=1` | Yes (`ANA_EN`) |
| **`ANA_CELL`** | Dedicated ADC, VREF, BG, ATB | Instantiates ESD cell; `PAD` <-> `AIO` pure `inout wire` | Completely bypassed; exempt from `Unused_Pad_Policy` | No |
| **`ANA_DIRECT`** | XTAL, USB, MIPI, PCIe, LPDDR hard macros | No foundry cell instantiated (`module: null`); listed in Manifest for `chip_top` direct wire | Completely bypassed; exempt from `Unused_Pad_Policy` | No |

- **Netlist Safety Rule**: All `PAD` and `Analog_Sig` ports are strictly `inout wire` (never `logic` or unidirectional `assign`) to preserve AMS current continuity and LVS connectivity.
- **FPGA Degradation**: Under `pad_tech_fpga.yaml`, `ANA_DIRECT`/`ANA_CELL` follow `fpga_analog_mode` (`stub` or `omit`), and `ANA_MIXED` degrades to digital `IOBUF`.

---

## 3. Directory Layout & CLI

### 3.1 Repository Layout

```text
pinmux_gen/
├── config/
│   ├── pad_tech_asic.yaml         # ASIC IO library dictionary (POC nets, orientations, IBIS)
│   ├── pad_tech_fpga.yaml         # FPGA prototype mapping dictionary
│   └── reg_layout.yaml            # SystemRDL 2.0 field template & external CSR tool contract
├── input/
│   └── pinmux_spec.xlsx           # Master 7-sheet specification workbook
├── src/pinmux_gen/
│   ├── cli.py                     # CLI entrypoint (init-excel / lint / gen / diff-pkg)
│   ├── ir.py                      # Unified IR models & shared helpers
│   ├── parser.py                  # Excel + YAML parser, wildcard expansion, auto-passthrough
│   ├── linter.py                  # Static rule gate engine (ERROR / WARNING)
│   ├── elaborator.py              # Frozen read-only lowering layer (ElaboratedDesign)
│   ├── publication.py             # Staged generation, digest inventory, atomic publish/rollback
│   ├── csr_adapter.py             # SystemRDL 2.0 exporter & external CSR runner
│   ├── pkg_diff.py                # Package ballmap round-trip checker
│   ├── template_gen.py            # Standard 7-sheet Excel template generator
│   └── emitters/                  # rtl / pnr / sdc / upf / verify / pkg_pcb / manifest
└── out/
    ├── pinmux_spec.snapshot.yaml  # Normalized text snapshot for Git diff / CI audit
    ├── rtl/                       # pinmux_pkg.sv, pinmux_core_{domain}.sv, dft_pad_bypass_{domain}.sv, [pinmux_ret_aon.sv], padring_{target}.sv
    ├── csr/                       # pinmux_csr_{csr_group}.rdl
    ├── pnr/                       # chip.io / innovus_bump.tcl, innovus_check.tcl, icc2_io_place.tcl, pinmux_preserve_{snps,cdns}.tcl
    ├── sdc/                       # pinmux_case_func_base.sdc, pinmux_case_func_{scenario}.sdc, pinmux_case_{dft}.sdc, pinmux_exceptions.sdc
    ├── upf/                       # pinmux_upf_fragment.upf
    ├── verify/                    # formal_conn_func.csv, formal_conn_{dft}.csv, pinmux_safety_assertions.sv, tb_pinmux_smoke.sv
    ├── pkg_pcb/                   # pkg_pinmap.csv, pcb_symbol_pins.csv, ibis_map.csv, hw_pinout_guide.xlsx
    └── manifest/                  # pinmux_manifest.yaml
```

### 3.2 CLI Commands

```bash
# Generate standard 7-sheet Excel template with dropdown validations
pinmux_gen init-excel --tech config/pad_tech_asic.yaml --out input/pinmux_spec.xlsx

# Run Spec Linter only (--strict promotes warnings to errors)
pinmux_gen lint --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --strict

# Generate full ASIC deliverables and optionally invoke external CSR generator
pinmux_gen gen --spec input/pinmux_spec.xlsx \
               --tech config/pad_tech_asic.yaml \
               --reg-layout config/reg_layout.yaml \
               --out out/ --run-csr --strict

# Zero-spec-change FPGA prototype with ASIC-isomorphic CSR layout
pinmux_gen gen --spec input/pinmux_spec.xlsx \
               --tech config/pad_tech_fpga.yaml \
               --csr-tech config/pad_tech_asic.yaml \
               --out out_fpga/ --targets all --strict

# Validate returned package ballmap CSV against master workbook
pinmux_gen diff-pkg --spec input/pinmux_spec.xlsx --returned returned_ballmap.csv --tech config/pad_tech_asic.yaml
```

---

## 4. Configuration Schema (YAML)

### 4.1 Technology Library: `pad_tech_asic.yaml`

```yaml
meta:
  target: "asic"                  # asic | fpga
  foundry: "TSMC"
  process: "28HPC+"
  version: "1.2"
  fpga_analog_mode: "stub"        # fpga only: stub | omit

bump_cell: "BUMP"

side_orient:
  N: "R180"
  S: "R0"
  E: "R90"
  W: "R270"
  NW: "R180"
  NE: "R90"
  SE: "R0"
  SW: "R270"

std_cells:
  ckmux2:
    module: "CKMUX2D2BWP30P140"
    ports: { i0: "I0", i1: "I1", sel: "S", z: "Z" }
    dont_touch_synth: true
    size_only_pnr: true

electrical_enums:
  pull: ["NONE", "PU", "PD", "KEEPER"]
  slew: ["SLOW", "FAST"]

phys_cells:
  VDDIO_1V8: { module: "PVDD2DGZ_H",  kind: "PG",      supply_pins: ["VDDPST"], supply_roles: { VDDPST: io_vdd } }
  VSSIO_1V8: { module: "PVSS2DGZ_H",  kind: "PG",      supply_pins: ["VSSPST"], supply_roles: { VSSPST: io_vss } }
  VDDCORE:   { module: "PVDD1DGZ_H",  kind: "PG",      supply_pins: ["VDD"],    supply_roles: { VDD: core_vdd } }
  VSSCORE:   { module: "PVSS1DGZ_H",  kind: "PG",      supply_pins: ["VSS"],    supply_roles: { VSS: core_vss } }
  POC_1V8:
    module: "PPOC_1V8_H"
    kind: "POC"
    supply_pins: ["VDD", "VDDPST"]
    supply_roles: { VDD: core_vdd, VDDPST: io_vdd }
    bank_net_drivers: { POC_OUT: "poc_h" }
  CORNER:  { module: "PCORNERG_H",  kind: "CORNER" }
  BREAKER: { module: "PFILLER_BRK", kind: "BREAKER" }
  FILLERS: ["PFILLER20_H", "PFILLER10_H", "PFILLER5_H", "PFILLER1_H"]

io_cells:
  GPIO_1V8_BI:
    module: "PRDW1216SCDG_H"
    category: "digital_bi"        # digital_bi | digital_in | digital_out | mixed_ana | ana_cell | ana_direct
    voltages: ["1.8V"]
    fail_safe: false
    native_od: false
    ibis_model: "PRDW1216_1V8"
    supply_pins: { core_vdd: "VDD", core_vss: "VSS", io_vdd: "VDDPST", io_vss: "VSSPST" }
    bank_net_sinks: { POC: "poc_h" }
    ports:
      pad:        { name: "PAD" }
      i:          { name: "I",   active: "high" }
      c:          { name: "C",   active: "high" }
      oe:         { name: "OEN", active: "low"  }
      ie:         { name: "IE",  active: "high" }
      smt:        { name: "SMT", active: "high" }
      sr:         { name: "SR",  active: "high" }
      ds:         { name: "DS",  width: 2 }
      pull_ports: ["PE", "PS"]
      hold:       { name: "RTE", active: "high" }
    encode:
      pull: { NONE: "2'b00", PD: "2'b10", PU: "2'b11" }
      ds:   { 2mA: "2'b00", 4mA: "2'b01", 8mA: "2'b10", 12mA: "2'b11" }
      slew: { FAST: "1'b0", SLOW: "1'b1" }
    tie_offs: {}
```

### 4.2 Register Layout & SystemRDL Contract: `reg_layout.yaml`

```yaml
reg_width: 32
addr_step: 0x4

pad_reg_fields:
  - { name: "FUNC_SEL",   bits: "3:0",   sw: "rw", hw: "r", warl_require: "has_mux",          rst_from: "Rst_Func",      bind_enum: true }
  - { name: "PULL",       bits: "5:4",   sw: "rw", hw: "r", warl_require: "ports.pull_ports", rst_from: "Rst_Pull" }
  - { name: "DS",         bits: "8:6",   sw: "rw", hw: "r", warl_require: "ports.ds",         rst_from: "Rst_DS" }
  - { name: "SMT",        bits: "9:9",   sw: "rw", hw: "r", warl_require: "ports.smt",        rst_from: "Rst_SMT" }
  - { name: "SR",         bits: "10:10", sw: "rw", hw: "r", warl_require: "ports.sr",         rst_from: "Rst_SR" }
  - { name: "IE_OVR_EN",  bits: "11:11", sw: "rw", hw: "r", warl_require: "ports.ie",         rst_from: "Rst_IE_OvrEn" }
  - { name: "IE_OVR_VAL", bits: "12:12", sw: "rw", hw: "r", warl_require: "ports.ie",         rst_from: "Rst_IE_OvrVal" }
  - { name: "OE_OVR_EN",  bits: "13:13", sw: "rw", hw: "r", warl_require: "ports.oe",         rst_from: "Rst_OE_OvrEn" }
  - { name: "OE_OVR_VAL", bits: "14:14", sw: "rw", hw: "r", warl_require: "ports.oe",         rst_from: "Rst_OE_OvrVal" }
  - { name: "ANA_EN",     bits: "15:15", sw: "rw", hw: "r", warl_require: "is_mixed_ana",     rst_from: "Rst_Ana_En" }
  - { name: "SLEEP_MODE", bits: "18:16", sw: "rw", hw: "r", warl_require: "has_sleep",        rst_from: "Sleep_Mode" }

in_mux_reg:
  base_align: 0x100
  name_template: "IN_MUX_{signal_upper}"
  field_name: "SEL"

external_csr_tool:
  export_format: "systemrdl"
  omitted_field_policy: "omit"    # omit | ro_zero
  command: "python3 {tool_path} --in {rdl_file} --out {out_dir} --prefix pinmux_csr_{csr_group}"
  core_cfg_port_pattern: "cfg_{reg_lower}_{field_lower}"
  csr_hwif_expr: "hwif_out.{reg_lower}.{field_lower}.value"
```

---

## 5. Master Workbook Specification (`pinmux_spec.xlsx`)

### 5.1 Sheet `00_Global`

| Key | Type / Enum | Default | Description |
| --- | --- | --- | --- |
| `chip_name` | string | `soc_top` | Chip prefix and top-level identifier |
| `max_func_num` | int | `8` | Max mux functions per pad |
| `split_by_domain` | bool | `true` | Split `pinmux_core` and `dft_pad_bypass` by `Power_Domain` |
| `split_by_side` | bool | `false` | Split `padring` into `N`/`S`/`E`/`W` wrappers |
| `pkg_style` | `wire_bond_single` / `wire_bond_staggered` / `flip_chip` | `wire_bond_single` | Package style driving Innovus/ICC2 scripts |
| `pg_in_rtl` | bool | `false` | Instantiate PG/Corner/Breaker/POC in `padring.sv` |
| `dft_bypass_gen` | `rtl_mux` / `port_hook` | `rtl_mux` | Full DFT mux or netlist-insertion boundary hook |
| `default_oe_pol` | `high` / `low` | `high` | Default IP-side `OE` polarity |
| `reg_addr_step` | hex | `0x4` | Auto address increment step within each `CSR_Group` |
| `aon_domains` | csv | `AON,PD_AON` | Always-on domain names |
| `upf_version` | `2.1` / `1.0` | `2.1` | IEEE 1801 UPF output version |
| `padring_inst` | string | `u_padring` | Top-level padring instance name |
| `iso_ctrl_pattern` | string | `pd_{domain_lower}_iso_en` | Default UPF isolation signal pattern |

### 5.2 Sheet `01_PinList`

| Column | Required | Example | Description |
| --- | --- | --- | --- |
| `Ring_Order` | No | `1`, `2`, `3` | Physical ring order (defaults to row order) |
| `Pad_Name` | Yes | `PAD_UART0_TX` | Globally unique top-level pad port name |
| `Pad_Kind` | No | `DIGITAL` | `DIGITAL` (default) / `ANA_MIXED` / `ANA_CELL` / `ANA_DIRECT` / `PG` / `BREAKER` / `CORNER` / `POC` |
| `Ball_No` | No | `A12` / `NC` | Package ball number (`NC` triggers anti-floating checks) |
| `Side` | Yes | `N` | `N` / `S` / `E` / `W` (`NE`/`NW`/`SE`/`SW` for `CORNER`) |
| `Ring_Row` | No | `OUTER` | `OUTER` (default) or `INNER` (`wire_bond_staggered`) |
| `Bump_Coord` | No | `1200.5,3400.0` | Flip-chip bump coordinates in um |
| `IO_Bank` | Yes | `BANK0_1V8` | Must exist in `05_IoBanks` |
| `Power_Domain` | Cond | `AON` / `MAIN` | Control logic power domain (empty for analog-only/phys cells) |
| `CSR_Group` | No | `MAIN_SEC` | Register group for access isolation (defaults to `Power_Domain`) |
| `IO_Voltage` | Yes | `1.8V` | Cross-checked against `pad_tech.yaml` and `05_IoBanks` |
| `Cell_Type` | Yes | `GPIO_1V8_BI` | Entry in `pad_tech.yaml` `io_cells` or `phys_cells` |
| `Reg_Offset` | No | `0x000` | Manual offset within `CSR_Group` (auto-allocated if empty) |
| `Rst_Func` | Cond | `0` or `GPIO0[0]` | Required when `has_mux=true`; `0`/empty for auto-passthrough |
| `Rst_Pull` | Cond | `PU` | `NONE` / `PU` / `PD` / `KEEPER` |
| `Rst_DS` | Cond | `4mA` | Key in `Cell_Type.encode.ds` |
| `Rst_SMT` / `Rst_SR` | No | `0` / `SLOW` | Reset Schmitt trigger and slew rate |
| `Rst_IE` / `Rst_OE` | No | `AUTO` | `AUTO`, `0`, or `1` |
| `Sleep_Mode` | No | `HIGHZ` | `NONE` / `TIE0` / `TIE1` / `HIGHZ` / `KEEP` |
| `Hold_Ctrl` | Cond | `main_pad_hold` | Required when `Sleep_Mode != NONE` |
| `Analog_Sig` | Cond | `adc0_ch3` | Required for `ANA_MIXED` / `ANA_CELL` / `ANA_DIRECT` |
| `Rst_Ana_En` | Cond | `0` | Reset `ANA_EN` for `ANA_MIXED` (`0` or `1`) |
| `Strap_Sig` | No | `boot_mode[0]` | Power-on bootstrap bypass signal name |
| `Diff_Pair` | No | `USB0_D` | Differential pair group name |
| `Signal_Class` | No | `HighSpeed` | `PG` / `Analog` / `Clock` / `HighSpeed` / `GPIO` / `Reset` |
| `Func0`..`FuncN` | Cond | `GPIO0[0]` | Auto-derives passthrough vs. mux; use empty or `-` when unused |

### 5.3 Sheets `02_SignalAttr`, `03_DftModes`, `04_DftPinMap`, `05_IoBanks`, `06_TimingModes`

- **`02_SignalAttr`**: Supports bus wildcards (`GPIO0[*]`, `SPI0_D[3:0]`) with `Owner_IP`, `Dir` (`I`/`O`/`IO`), `Idle_Val` (required for `I`/`IO`), `OE_Pol`, `Is_Clock`, `Is_OD`, `Multi_Src_Mode` (`REG_SEL`/`PRI_ORDER`), and `Port_Style` (`expand`/`pack`).
- **`03_DftModes`**: `Mode_Name`, unique descending `Priority`, boolean `Enable_Expr`, `Unused_Pad_Policy` (`OE0_IE0_PULL_NONE`, `OE0_IE0_KEEP_PULL`, `FUNC_HOLD`, `FUNC_KEEP`), and `Force_Ana_Off`.
- **`04_DftPinMap`**: Per-mode borrowed pad roles: `SCAN_CLK`/`SCAN_RST` (`IE=1, OE=0, SMT=1`, zero-comb passthrough), `SCAN_IN`, `SCAN_OUT`, `SCAN_BI`, `MODE_ENTRY` (always-on input protection), and `ANA_FORCE`.
- **`05_IoBanks`**: `IO_Bank`, `IO_Supply_Net`, `IO_Ground_Net`, `Core_Supply_Net`, `Core_Ground_Net`, `Nominal_Voltage`, and `Max_SSO_Ratio`.
- **`06_TimingModes`**: `Scenario_Name`, `Pad_Name`, `Lock_Func`, and optional `Lock_InMux_Pad`.

---

## 6. SystemRDL 2.0 Export (`csr_adapter.py`)

1. **Per-`CSR_Group` Isolation**: Emits one `out/csr/pinmux_csr_{csr_group}.rdl` per group for clean security/domain APB slave separation.
2. **Static WARL Pruning & Native Enums**: Emits `FUNC_SEL` with local `encode` enums only when `has_mux=true`; prunes unsupported fields per `omitted_field_policy` (`omit` or `ro_zero`).
3. **Appended `IN_MUX` Registers**: Aligns multi-source input select registers at `base_align` with source-pad enums.
4. **Stable Module-Boundary Ports**: `pinmux_core_{domain}` receives flat boundary ports matching `core_cfg_port_pattern`, isolating SDC anchors from synthesis multibit register merging.

---

## 7. Static Spec Linter Rules

All `ERROR` rules block generation; `WARNING` rules summarize and block under `--strict`:

| Category | Level | Rule Summary |
| --- | --- | --- |
| **Uniqueness & Naming** | ERROR | Unique `Pad_Name`, `Ball_No` (except `NC`), per-group `Reg_Offset`, `Priority`, `Ring_Order`, domain stems, and final RTL/RDL identifiers |
| **Library & Voltage** | ERROR | Valid `Cell_Type`, `IO_Voltage`, `supply_roles`, required cell ports/polarities, `DS`/`PULL` encodings, and bank nominal voltage |
| **Signals & Auto-Passthrough** | ERROR | All `Func*` exist in `02_SignalAttr`; `I`/`IO` require `Idle_Val`; auto-passthrough `Rst_Func` must be `0`/empty; consistent `pack` bus `Dir`/`Owner_IP`/`Idle_Val` |
| **Bank POC Closure** | ERROR | Every bank with `bank_net_sinks` must contain a matching `POC` driver |
| **Analog Compliance** | ERROR | Unique `Analog_Sig` on `ANA_*`; forbidden on `DIGITAL`; `ANA_CELL`/`ANA_DIRECT` forbid `Func*` and digital `Dft_Role`; `ANA_MIXED` requires `mixed_ana` cell |
| **DFT Anti-Lockout** | ERROR | `Enable_Expr` input pads must be `MODE_ENTRY` with safe reset state; test clocks/resets require single source and `IE=1, OE=0` |
| **Strap & Unbonded NC** | ERROR | Straps require `Rst_IE=1, Rst_OE=0, Rst_Ana_En=0`, non-output reset func; `NC` pads require `Rst_IE=0` or `Rst_Pull != NONE` |
| **Domain & Clock Readiness** | ERROR | No cross-domain `CSR_Group`; clock muxes/inputs require `std_cells.ckmux2`; `Hold_Ctrl` must not equal `Iso_Ctrl` or `pmu_save` |
| **Package Round-Trip** | ERROR | `diff-pkg` blocks cross-bank ball moves, split `Diff_Pair`, tampered `Analog_Sig`/`Pad_Kind`/`IO_Voltage`, and `NC` on critical pads |
| **Physical & Multi-Source Health** | WARNING | Multi-output reset fanout, cross-domain shared inputs, SSO ratio violations, missing cross-bank `BREAKER`, ignored `Iso_Ctrl` |

---

## 8. Downstream Deliverables & Signoff Handoff

### 8.1 Physical Implementation (`out/pnr/`)

- **Package Placement**: `chip.io` (Innovus `version = 2` for single/staggered wire-bond), `innovus_bump.tcl` (flip-chip), `innovus_check.tcl` (ASIC database verification callbacks), and `icc2_io_place.tcl`.
- **Phased Preserve Constraints (`pinmux_preserve_snps.tcl` / `pinmux_preserve_cdns.tcl`)**:

| Target | Synthesis (DC / Genus) | PnR (ICC2 / Innovus) | Purpose |
| --- | --- | --- | --- |
| Physical IO cell instances | `set_dont_touch` | `set_dont_touch` | Prevent IO cell removal or replacement |
| Top-level `PAD` & analog nets | `set_dont_touch [get_nets ...]` | `set_dont_touch [get_nets ...]` | Prevent digital buffering on analog nets |
| `CKMUX` instances | `set_dont_touch` | **`set_size_only`** | Prevent glitchy restructuring while allowing CTS sizing |
| `pinmux_core_{domain}` | `set_ungroup false` | Keep boundary | Preserve Portable SDC port anchors |
| `dft_pad_bypass_{domain}` (`port_hook`) | `set_dont_touch` | Release after DFT | Preserve netlist-insertion boundary |

### 8.2 Portable STA / SDC (`out/sdc/`)

All fragments accept `${PINMUX_HIER_PREFIX}` and anchor on module boundary ports:
- `pinmux_case_func_base.sdc`: Solves and disables all DFT modes.
- `pinmux_case_{dft_mode}.sdc`: Activates target DFT mode and suppresses all higher-priority modes.
- `pinmux_case_func_{scenario}.sdc`: Locks `FUNC_SEL` and `IN_MUX` boundary ports per `06_TimingModes`.
- `pinmux_exceptions.sdc`: `-through` false paths on static CSR config and strap ports (never on dynamic `IP_O`/`IP_I`/`IP_OE` data paths).

### 8.3 Low-Power UPF (`out/upf/pinmux_upf_fragment.upf`)

- Emits `set_port_attributes` (UPF 2.1) or `set_related_supply_net` (UPF 1.0), `connect_supply_net` using `[list "..."]` for Tcl variable expansion, and `set_isolation` upstream of `pinmux_ret_aon` with independent `iso_signal` (clamping hold controls to `1` and regular controls to `0`).

### 8.4 Verification, Package & PCB (`out/verify/`, `out/pkg_pcb/`)

- **Verification**: `formal_conn_func.csv`, per-mode `formal_conn_{mode}.csv`, `pinmux_safety_assertions.sv` (S1-S4 checker), and `tb_pinmux_smoke.sv` (`SKIP` skeleton).
- **Package & PCB**: `pkg_pinmap.csv`, `ibis_map.csv`, `pcb_symbol_pins.csv` (multi-part schematic symbol table), and `hw_pinout_guide.xlsx` (overview, bootstrap risks, voltage/OD/analog checklist).

---

## 9. Top-Level Integration Contract: `pinmux_manifest.yaml` (v1.2 Schema)

`pinmux_manifest.yaml` is the machine-readable contract for top-level integration, provenance auditing, and downstream automation:

- `meta`: `chip_name`, `target`, `pkg_style`, `tech_file`, optional `csr_tech_file`, `spec_sha256`, `generated_by`.
- `provenance`: `inputs` (workbook, tech, csr_tech, reg_layout SHA-256), `generator_sha256`, and `artifacts` (SHA-256 of emitted managed files).
- `domains`: Per-domain `core_module`, `dft_bypass_module`, `csr_groups`, `pad_count`, `in_mux_signals`.
- `padring`: `top_module`, `inst_name`, `split_by_side`, `pg_in_rtl`, `dft_bypass_mode`, `has_soft_ret_aon`, `has_aon_stage`, `aon_stage` (`required`, `module`, `sequence`, `control_fields`, `connections`), `bank_poc_nets`, `bank_poc_nets_all`.
- `clock_pins`, `signal_to_pads`, `analog_connections`, and `artifacts`.
