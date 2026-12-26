# pinmux_gen Design Audit

## v1.2.1 Remediation Record (2026-12-26)

All 10 high-priority findings (H1-H10), 6 medium-priority findings (M1-M6), and 3 design contracts documented below have been resolved across the compiler, technology configs, example workbook, and regression test suite. The original pre-fix audit record is preserved below for traceability.

| Scope | Fix & Verification Summary |
| --- | --- |
| H1, H8 | Unified physical `supply_roles`, validated target cell ports, polarities, and `DS` bit widths, and added `ANA_CELL` POC hookup. Verified custom `VCCIO` UPF and flip-chip bump nets. |
| H2-H4, retention timing, `port_hook` | Added independent always-on `pmu_save_<domain>` control, per-pad POR electrical reset state in `pinmux_ret_aon`, reachable `RTE` emulation / soft retention, open-drain `TIE1` bus release, and always-on `MODE_ENTRY` input protection. Verified via Icarus Verilog and Verilator APB-to-padring simulation. |
| H5, H6 | Checked test clock/reset sources and directions by final port name, added exact boolean solver with priority suppression, rejected invalid bit widths and unsolvable expressions, and simulated XOR SDC values directly against generated RTL. |
| H7, H9, H10, M1, M2, M4 | Added worksheet structure/formula checks, post-WARL field validation, original ball-to-bank ownership checks, final namespace collision checks, finite unique bump coordinates, and template/alignment gates while preserving legal intra-bank ball swaps. |
| M3 | Emitted `pnr/innovus_check.tcl` requiring site-specific database verification callbacks (`cell`, `net`, `row`, `bump`) with parameterized hierarchy prefixes, verified in `tclsh`. |
| M5, M6, Elaborator snapshot | Added staged atomic publication with managed-file inventory, rollback, provenance digests, `SKIP`-printing smoke skeleton, and deep-copied read-only `ElaboratedDesign` views. |

Verification: 92 pytest tests passing (including 40 non-root design-closure tests, 20,000-cycle random hardware invariant simulation, Hypothesis property fuzzing, and 320-pin scale benchmark), `ruff check` and `ruff format --check` clean, byte-identical determinism verified, ASIC vs FPGA+`--csr-tech` RDL byte-identical, and `diff-pkg` round-trip reporting 0 errors / 0 updates.

**Integration Boundary**: Follow [INTEGRATION.md](INTEGRATION.md) for top-level wiring, PMU sequencing, physical POC hookup, and staggered row verification. Commercial STA, full PnR, power-aware gate-level simulation, and foundry library signoff remain the responsibility of the project integration environment.

---

## Pre-Fix Audit Record (v1.2.0 Baseline)

Date: 2026-12-26 | Baseline: v1.2.0 | Compared against `README.md` and `spec.md`

**Prior to v1.2.1, `gen --strict` alone was not sufficient as a hardware signoff gate.** Ten high-priority (H1-H10) and six medium-priority (M1-M6) issues were reproduced against isolated test cases.

### Baseline & Scope

- Audited 18 Python modules under `src/pinmux_gen` (8,767 LOC), 11 test/helper files (6,959 LOC), 3 YAML configs, the example workbook, and generated outputs.
- Executed `pytest`, `ruff`, Icarus Verilog, Verilator, SystemRDL compilation, and `tclsh` dry-runs.

### High-Priority Findings (Hardware Behavior & Handoff Correctness)

#### H1: Physical Supply Pin Misrouted to Ground in UPF
Renaming `phys_cells.VDDIO_1V8.supply_pins` to `[VCCIO]` with `pg_in_rtl=true` and `flip_chip` assigned the Innovus bump to `VDDIO_1V8`, while UPF fell back to `connect_supply_net VSS` for unrecognized pin names. Fix: bind explicit `supply_roles` on physical cells and reject unknown supply pins.

#### H2: Software-Selected Sleep State Inverted by Static UPF Clamps
Programming `PAD_GPIO1_2` (reset `TIE0`) to `HIGHZ` at runtime yielded logical `OE=0` at hold, while static UPF isolation still clamped `OE` to `1` and `O` to `0`. Furthermore, writing `TIE1` on an OD pad drove strong high. Fix: latch final controls in `pinmux_ret_aon` before upstream isolation and release open-drain outputs on `TIE1`.

#### H3: Retention Capability Coupled to Reset Value & CSR Tech
- `I2C0_SCL` (no `RTE`, reset `HIGHZ`) passed through when switched to `KEEP` or `ATB` `FUNC_HOLD`.
- Under FPGA + `--csr-tech ASIC`, `PAD_GPIO0_0` (reset `KEEP`) lost hardware `RTE` without soft-retention fallback.
Fix: model target hardware capabilities independently from CSR layout and allocate `pinmux_ret_aon` / `RTE` emulation for all reachable retention modes.

#### H4: Strap and `MODE_ENTRY` Effective Directions Not Guaranteed
Setting `Rst_OE=AUTO` (or an uncached formula `=0`) on bidirectional strap `PAD_GPIO0_0` allowed `core_oe=1`, overpowering external strap resistors. Software could also disable `IE` on `PAD_MODE_EN` before entering DFT. Fix: require explicit `Rst_OE=0` on bidirectional straps, reject formulas, and keep `MODE_ENTRY` input enabled at all times.

#### H5: Cross-Mode Role Reuse Broke Test Clock Passthrough
Mapping a second pad to `dft_scan_clk` via `SCAN_IN` inserted an `always_comb` mux while the manifest still claimed `passthrough_to_crg: true`. `Attr_Override` (`IE=0;OE=1`) could also disable `SCAN_CLK`. Fix: collect all drivers by final DFT signal name and enforce single-source, fixed-direction `IE=1, OE=0` on test clocks/resets.

#### H6: Generated SDC Could Fail to Activate Target DFT Mode
`scan_a ^ scan_b`, `dft_scan_mode & 2'b10`, and invalid `1'b2` literals could pass strict generation with wrong or uncompilable `set_case_analysis` assignments. Fix: unify expression parsing, restrict to 1-bit constants, solve and verify exact mode activation/suppression, and reject unsolvable expressions.

#### H7: Silent Row Drops and Overwrites During Excel Parsing
Duplicate `05_IoBanks` rows silently overwrote earlier definitions; rows with missing required fields in `04_DftPinMap` were silently skipped; formulas without cached values silently evaluated to empty. Fix: validate headers, duplicate keys, required columns, and formula cells before normalization.

#### H8: Missing Tech Library Fields Produced Broken or Truncated RTL
Setting `module: null` on ASIC digital cells, omitting `ports.od` on `native_od: true` cells, adding `bank_net_sinks` to `ANA_CELL`, or overflowing 1-bit `DS` encodings passed strict generation with silent disconnects/truncation. Fix: validate required ports, polarities, `DS` encoding widths, and `ANA_CELL` POC connections.

#### H9: WARL Pruning Could Freeze Mux While SDC Still Referenced Pruned Port
Setting `FUNC_SEL` `warl_require: ports.func_sel` pruned `FUNC_SEL` from RDL/core while SDC still emitted `cfg_*_func_sel`. Fix: validate post-WARL field presence and bit widths against muxed pads.

#### H10: `diff-pkg` Allowed Swapping Existing Balls Across Banks
Swapping `Ball_No` between `BANK0` and `BANK1` pads while keeping `IO_Bank` unchanged passed `diff-pkg`. Fix: build an original ball-to-bank ownership map and reject cross-bank ball moves.

### Medium-Priority Findings (Generation, Verification & Publication)

| ID | Summary | Resolution |
| --- | --- | --- |
| M1 | Non-canonical `GPIO0[00]` collided with `GPIO0[0]`; `Analog_Sig` or custom `core_cfg_port_pattern` could collide with auto-generated ports | Unified final-namespace and canonical packed-index collision checks across rendered modules |
| M2 | Duplicate or `nan` flip-chip bump coordinates passed linting | Enforced finite numeric coordinates and normalized duplicate bump detection |
| M3 | Innovus POC connections, staggered rows, and flip-chip bumps were comment-only without verification hooks | Added `pnr/innovus_check.tcl` requiring project database verification callbacks |
| M4 | Unaligned `in_mux_reg.base_align=5` or unknown template placeholder `{signal_lower}` caused alignment violations or `KeyError` | Validated allowed/required template placeholders and address alignment |
| M5 | Reusing an output directory left stale `pinmux_ret_aon.sv` or partial builds on external failure | Added staged atomic publication, `.pinmux-files.json` managed inventory, rollback, and provenance digests |
| M6 | Unwired `tb_pinmux_smoke.sv` printed `PASS` | Updated smoke skeleton to print `SKIP`; added real end-to-end CSR sleep simulation in `tests/check_csr_sleep.py` |

### Three Clarified Design Contracts

1. **Retention Latch Timing**: Replaced clocked sampling with level-gated always-on latches controlled by independent `pmu_save_<domain>` and `soft_hold_en`, preserving last visible state across hold/save/ISO/power-down.
2. **`port_hook` Boundary**: Retained analog anti-crowbar interlock, low-power sleep control, and `MODE_ENTRY` protection inside `port_hook` shells while keeping `dont_touch` for netlist-level DFT insertion.
3. **Read-Only Elaborated Model**: Isolated `ElaboratedDesign.ir` as a deep-copied snapshot and wrapped derived mappings as read-only views (`MappingProxyType`).
