# pinmux_gen v1.4.0 Integration Guide

This document describes top-level SoC integration, always-on retention wiring, PMU sequencing, Innovus physical handoff verification, and build/recovery workflows for `pinmux_gen` v1.4.0.

## Always-On Stage Wiring

Inspect `padring.aon_stage.connections` in `manifest/pinmux_manifest.yaml`. Every pad listed there must pass through `pinmux_ret_aon` in the following top-level order:

```text
pinmux_core -> dft_pad_bypass -> domain-exit isolation -> pinmux_ret_aon -> padring
                                          ^                     ^
                                   pd_main_iso_en         pmu_save_main
```

- Insert UPF-specified isolation only on cross-domain paths carrying an `isolate` signal. Power `pinmux_ret_aon` from the always-on supply and connect `rst_n` to the always-on POR (never to a switchable domain reset). The `clk` port is retained for interface compatibility; the latches are level-gated by the save/hold controls.
- For each suffix in `control_fields`, wire `<pad>_pad_<suffix>` from `dft_pad_bypass` (through isolation where applicable) to `<pad>_in_<suffix>` on `pinmux_ret_aon`, and wire `<pad>_out_<suffix>` to the matching padring control input. Pad readback (`pad_c`) remains on its direct path.
- Wire `hold_input` to `aon_hold_input`. When `aon_hold_output` is present, connect it to `<pad>_pad_hold_en` on the padring (e.g., `pad_gpio0_0_pad_hold_en -> pad_gpio0_0_in_hold_en`, `pad_gpio0_0_out_hold_en -> padring`). When an FPGA target lacks physical `RTE`, `pinmux_ret_aon` emulates retention transparently. Soft-retention pads use `<pad>_soft_hold_en` with no extra IO macro pin.
- Bidirectional strap pins must explicitly set `Rst_OE=0`. During always-on POR (`!rst_n`), `pinmux_ret_aon` preserves each pad's static reset electrical state (`pull`/`ds`/`smt`/`sr`; pads with `Rst_Ana_En=1` keep `ana_en=1` with `ie=oe=pull=0`; strap and `MODE_ENTRY` pads keep `ie=1`), while disabling all output enables. `MODE_ENTRY` pads remain forced-input in functional mode and cannot be disabled by software.
- Whenever any muxed function on a pad is declared open-drain (`Is_OD=Y`), sleep `TIE1` releases the bus so an external pull-up provides the high level. Explicitly configuring `Sleep_Mode=TIE1` on an OD pad still triggers a strict-mode warning.

### PMU Power-Down & Wake Sequence

1. Exit test modes, finish CSR configuration, and let functional signals settle. Do not switch modes, modify CSRs, or reset the always-on stage while retention is active.
2. Assert `Hold_Ctrl`. `KEEP` pads and unborrowed `FUNC_HOLD` pads latch the last visible state (or hand off to physical `RTE`). Wait for data and control paths to settle.
3. Assert the independent `pmu_save_<domain>` signal (e.g., `pmu_save_main` for `MAIN` or `PD_MAIN`). Wait for latches to close, then assert domain-exit isolation (`pd_<domain>_iso_en`), then power down the domain. Isolation applies only upstream of `pinmux_ret_aon` (clamping regular controls to `0` and hold controls to `1`).
4. On wake-up, restore power, reset, and CSR configuration first. Once upstream controls are stable, deassert isolation, then `pmu_save_<domain>`, then `Hold_Ctrl`. Run scan/DFT only while powered up with both `pmu_save` and isolation deasserted.
5. Top-level STA must verify setup, hold, and minimum pulse width on all latch-closing/opening edges using target library models. Switchable-domain pads without `Hold_Ctrl` do not receive automatic power-down retention; review UPF warnings before signoff.

## Library, Input, and DFT Mode Contracts

- Physical helper cells (`PG`, `POC`, etc.) must declare `supply_roles` for every entry in `supply_pins`. Each `PG` cell may map to only one rail role (`io_vdd`, `io_vss`, `core_vdd`, `core_vss`).
- All seven input worksheets must contain literal values (convert formulas to values before running). Keep standard headers and avoid duplicate keys, incomplete rows, or non-canonical packed bus indices. Bonded flip-chip bump coordinates must be finite and unique.
- `Enable_Expr` supports scalar signals, parentheses, logical/bitwise boolean operators, and explicit 1-bit `0`/`1` constants. The compiler solves `func_base` to deactivate all DFT modes and each DFT mode SDC to activate the target while suppressing all higher-priority modes (up to 100,000 search nodes; unsolvable or unverified expressions fail generation).
- `port_hook` retains low-power logic, analog anti-crowbar interlock, and `MODE_ENTRY` protection while leaving DFT test insertion for netlist-level flows. After netlist replacement, re-verify connectivity, priority truth tables, and S1-S4 assertions.
- `diff-pkg` rejects swapping an existing ball into a different `IO_Bank`. Newly assigned balls without prior bank ownership are flagged for package engineering review.

## Innovus Physical Handoff

`chip.io` defines IO ring ordering and `innovus_bump.tcl` creates/assigns flip-chip bumps (set `PINMUX_SKIP_PHY_PORTS=1` when `ANA_DIRECT` bumps are wired outside RTL). Project-side scripts must complete non-RTL physical cell creation, PG/POC hookup, and staggered dual-row pitch/offset placement. After placement in an Innovus Common UI session with the design loaded, run `source out/pnr/innovus_check.tcl`; it ships with a built-in `get_db` verifier (checking cell master, net connection, placed status, and bump net/coordinate tolerance `< 1e-3`). To enforce custom staggered pitch/offset or legacy DB rules, define a custom `pinmux_verify {kind args}` command before sourcing.

| Callback Signature | Database Check Requirement |
| --- | --- |
| `cell instance master` | Instance exists and is bound to the specified library cell master |
| `net instance/pin net_name` | Physical helper and signal/analog IO cell supply pins, POC driver, and all POC sinks are electrically connected to the target net |
| `row instance side row order` | Built-in default verifies placed status; override to also check side, inner/outer row, ring order, and staggered pitch/offset |
| `bump bump_name net_name x y` | In `flip_chip` mode, bonded bump instance, signal/supply net, and geometric center `(x, y)` match (`.center` -> `.bbox` midpoint -> `.location`, fail-closed; set `bump_origin_offset` in `pad_tech_*.yaml` for ICC2 lower-left origin cells) |

Return integer `1` only when a check succeeds. Missing callbacks, non-`1` returns, or database query errors abort the check script.

## Generation, Verification & Recovery

```bash
export CSR_GEN_PATH="$PWD/../csr_gen"
pinmux_gen gen --strict --spec input/pinmux_spec.xlsx --tech config/pad_tech_asic.yaml --reg-layout config/reg_layout.yaml --run-csr --out out
pinmux_gen gen --strict --spec input/pinmux_spec.xlsx --tech config/pad_tech_fpga.yaml --csr-tech config/pad_tech_asic.yaml --reg-layout config/reg_layout.yaml --out out-fpga
python -m tests.check_csr_sleep out
pytest -p no:cacheprovider --import-mode=importlib -ra
ruff check src tests
ruff format --check src tests
```

- `gen` stages all emitters and external CSR generation in a temporary directory. Initial publication renames the stage atomically; updates to existing directories replace managed files with rollback on error.
- `.pinmux-files.json` tracks digests of all managed files, cleans up obsolete managed outputs per target, preserves unmanaged user files, and refuses to overwrite locally modified managed files. Partial target builds invalidate stale manifests and block mixing outputs from changed inputs.
- `manifest/pinmux_manifest.yaml` records SHA-256 digests of the workbook, physical tech YAML, CSR tech YAML, register layout, generator source tree, and emitted managed artifacts under `provenance`.
- `verify/tb_pinmux_smoke.sv` is a self-checking smoke testbench instantiated around `wrappers/pinmux_ref_top.sv` that drives POR and `FUNC_SEL` toggles and prints `PINMUX_SMOKE_PASS`. End-to-end APB -> Core -> DFT -> AON -> Padring sleep simulation is verified by `tests/check_csr_sleep.py` and `tests/csr_sleep_tb.sv`.
