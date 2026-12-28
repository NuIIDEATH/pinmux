"""Specification diff & ECO/ABI impact analyzer (pinmux_gen diff-spec)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .elaborator import elaborate_design
from .parser import parse_spec


@dataclass(frozen=True)
class SpecDiffChange:
    """Single categorized change between two pinmux specifications."""

    category: str  # abi_breaking | rtl_interface | physical_lp
    subject: str
    field: str
    old: Any
    new: Any
    detail: str


@dataclass
class SpecDiffResult:
    """Categorized specification diff result."""

    changes: list[SpecDiffChange] = field(default_factory=list)

    @property
    def abi_breaking(self) -> list[SpecDiffChange]:
        return [c for c in self.changes if c.category == "abi_breaking"]

    @property
    def rtl_interface(self) -> list[SpecDiffChange]:
        return [c for c in self.changes if c.category == "rtl_interface"]

    @property
    def physical_lp(self) -> list[SpecDiffChange]:
        return [c for c in self.changes if c.category == "physical_lp"]

    @property
    def has_abi_break(self) -> bool:
        return bool(self.abi_breaking)

    def to_dict(self) -> dict[str, Any]:
        def _ser(items: list[SpecDiffChange]) -> list[dict[str, Any]]:
            return [
                {
                    "subject": c.subject,
                    "field": c.field,
                    "old": c.old,
                    "new": c.new,
                    "detail": c.detail,
                }
                for c in items
            ]

        return {
            "summary": {
                "total": len(self.changes),
                "abi_breaking": len(self.abi_breaking),
                "rtl_interface": len(self.rtl_interface),
                "physical_lp": len(self.physical_lp),
            },
            "abi_breaking": _ser(self.abi_breaking),
            "rtl_interface": _ser(self.rtl_interface),
            "physical_lp": _ser(self.physical_lp),
        }

    def format_text(self) -> str:
        lines = [
            f"Summary: total={len(self.changes)} "
            f"(abi_breaking={len(self.abi_breaking)}, "
            f"rtl_interface={len(self.rtl_interface)}, "
            f"physical_lp={len(self.physical_lp)})"
        ]
        for label, items in (
            ("ABI_BREAKING", self.abi_breaking),
            ("RTL_INTERFACE", self.rtl_interface),
            ("PHYSICAL_LP", self.physical_lp),
        ):
            for c in items:
                lines.append(f"[{label}] {c.subject}.{c.field}: {c.detail}")
        return "\n".join(lines)

    def format_markdown(self) -> str:
        lines = [
            "## Pinmux Spec Diff Report",
            "",
            f"- **ABI-Breaking**: {len(self.abi_breaking)}",
            f"- **RTL / Hardware Interface**: {len(self.rtl_interface)}",
            f"- **Physical / Low-Power / Package**: {len(self.physical_lp)}",
        ]
        for title, items in (
            ("### ABI-Breaking Changes", self.abi_breaking),
            ("### RTL / Hardware Interface Changes", self.rtl_interface),
            ("### Physical / Low-Power / Package Changes", self.physical_lp),
        ):
            if not items:
                continue
            lines.extend(["", title, "", "| Subject | Field | Detail |", "| :--- | :--- | :--- |"])
            for c in items:
                detail_esc = c.detail.replace("|", "\\|")
                lines.append(f"| `{c.subject}` | `{c.field}` | {detail_esc} |")
        return "\n".join(lines)


def diff_specs(
    old_spec: str | Path,
    new_spec: str | Path,
    tech_path: str | Path,
    *,
    reg_layout_path: str | Path | None = None,
    csr_tech_path: str | Path | None = None,
    pkg_variant: str | None = None,
) -> SpecDiffResult:
    """Compare two pinmux specifications (.xlsx or .yaml) and categorize ECO/ABI impact."""
    old_ir = parse_spec(old_spec, tech_path, reg_layout_path, csr_tech_path, pkg_variant=pkg_variant)
    new_ir = parse_spec(new_spec, tech_path, reg_layout_path, csr_tech_path, pkg_variant=pkg_variant)
    for tag, ir_obj in (("old", old_ir), ("new", new_ir)):
        if ir_obj.parse_errors:
            msgs = "; ".join(f"{c} ({loc}): {m}" for c, loc, m in ir_obj.parse_errors)
            raise ValueError(f"Failed to parse {tag} spec: {msgs}")
    old_d = elaborate_design(old_ir)
    new_d = elaborate_design(new_ir)

    res = SpecDiffResult()

    def _add(cat: str, subj: str, fld: str, old_v: Any, new_v: Any, detail: str) -> None:
        res.changes.append(SpecDiffChange(cat, subj, fld, old_v, new_v, detail))

    old_pads = {p.pad_name: p for p in old_ir.pads}
    new_pads = {p.pad_name: p for p in new_ir.pads}

    # Removed pads
    for name in sorted(old_pads.keys() - new_pads.keys()):
        op = old_pads[name]
        _add("rtl_interface", name, "pad", op.pad_kind, None, f"Pad removed (was {op.pad_kind})")
        if op.has_csr:
            _add(
                "abi_breaking",
                name,
                "csr_reg",
                f"{op.csr_group}@0x{op.reg_offset or 0:X}",
                None,
                f"CSR register removed ({op.csr_group} @ 0x{op.reg_offset or 0:X})",
            )

    # Added pads
    for name in sorted(new_pads.keys() - old_pads.keys()):
        np = new_pads[name]
        _add("rtl_interface", name, "pad", None, np.pad_kind, f"Pad added ({np.pad_kind}, cell={np.cell_type})")

    # Modified pads
    for name in sorted(old_pads.keys() & new_pads.keys()):
        op, np = old_pads[name], new_pads[name]
        orp, nrp = old_d.pad_by_name[name], new_d.pad_by_name[name]

        # ABI-breaking CSR checks
        if op.has_csr != np.has_csr:
            _add(
                "abi_breaking",
                name,
                "has_csr",
                op.has_csr,
                np.has_csr,
                f"CSR presence changed {op.has_csr} -> {np.has_csr}",
            )
        if op.has_csr and np.has_csr:
            if op.csr_group != np.csr_group:
                _add(
                    "abi_breaking",
                    name,
                    "csr_group",
                    op.csr_group,
                    np.csr_group,
                    f"CSR_Group moved {op.csr_group} -> {np.csr_group}",
                )
            if op.reg_offset != np.reg_offset:
                _add(
                    "abi_breaking",
                    name,
                    "reg_offset",
                    op.reg_offset,
                    np.reg_offset,
                    f"Reg_Offset shifted 0x{op.reg_offset or 0:X} -> 0x{np.reg_offset or 0:X}",
                )
            if orp.warl_fields != nrp.warl_fields:
                _add(
                    "abi_breaking",
                    name,
                    "warl_fields",
                    list(orp.warl_fields),
                    list(nrp.warl_fields),
                    f"CSR WARL fields changed {list(orp.warl_fields)} -> {list(nrp.warl_fields)}",
                )

        # Function mappings (both RTL and ABI when existing func index reassigned/removed)
        if op.funcs != np.funcs:
            _add("rtl_interface", name, "funcs", op.funcs, np.funcs, f"Func map changed {op.funcs} -> {np.funcs}")
            if op.has_csr:
                for fi, old_sig in sorted(op.funcs.items()):
                    if np.funcs.get(fi) != old_sig:
                        _add(
                            "abi_breaking",
                            name,
                            f"Func{fi}",
                            old_sig,
                            np.funcs.get(fi),
                            f"Func{fi} reassigned {old_sig!r} -> {np.funcs.get(fi)!r}",
                        )

        # RTL cell / kind / role / reset-functional changes
        for fld in (
            "pad_kind",
            "cell_type",
            "pad_role",
            "analog_sig",
            "strap_sig",
            "rst_func_idx",
            "rst_ie",
            "rst_oe",
            "rst_ana_en",
        ):
            ov, nv = getattr(op, fld), getattr(np, fld)
            if ov != nv:
                _add("rtl_interface", name, fld, ov, nv, f"{fld} changed {ov!r} -> {nv!r}")

        # Physical / Low-power / Package / reset-electrical changes
        for fld in (
            "power_domain",
            "hold_ctrl",
            "iso_ctrl",
            "sleep_mode",
            "io_bank",
            "io_voltage",
            "ext_max_voltage",
            "ball_no",
            "bump_coord",
            "side",
            "ring_row",
            "ring_order",
            "diff_pair",
            "rst_pull",
            "rst_ds",
            "rst_smt",
            "rst_sr",
        ):
            ov, nv = getattr(op, fld), getattr(np, fld)
            if ov != nv:
                _add("physical_lp", name, fld, ov, nv, f"{fld} changed {ov!r} -> {nv!r}")

    # IN_MUX ABI & RTL checks
    old_im = {k: v for k, v in old_ir.in_muxes.items() if v.multi_src_mode == "REG_SEL"}
    new_im = {k: v for k, v in new_ir.in_muxes.items() if v.multi_src_mode == "REG_SEL"}
    for sig in sorted(old_im.keys() | new_im.keys()):
        oim, nim = old_im.get(sig), new_im.get(sig)
        if oim is not None and nim is None:
            _add("abi_breaking", oim.reg_name, "in_mux", oim.reg_offset, None, f"IN_MUX register removed for {sig}")
        elif oim is None and nim is not None:
            _add(
                "rtl_interface",
                nim.reg_name,
                "in_mux",
                None,
                f"{nim.csr_group}@0x{nim.reg_offset or 0:X}",
                f"IN_MUX register added for {sig} ({nim.csr_group}@0x{nim.reg_offset or 0:X})",
            )
        elif oim is not None and nim is not None:
            if oim.csr_group != nim.csr_group or oim.reg_offset != nim.reg_offset:
                _add(
                    "abi_breaking",
                    nim.reg_name,
                    "reg_offset",
                    f"{oim.csr_group}@0x{oim.reg_offset or 0:X}",
                    f"{nim.csr_group}@0x{nim.reg_offset or 0:X}",
                    f"IN_MUX offset changed {oim.csr_group}@0x{oim.reg_offset or 0:X} -> {nim.csr_group}@0x{nim.reg_offset or 0:X}",
                )
            o_srcs = [(s.sel_idx, s.pad_name) for s in oim.sources]
            n_srcs = [(s.sel_idx, s.pad_name) for s in nim.sources]
            if o_srcs != n_srcs:
                _add(
                    "abi_breaking",
                    nim.reg_name,
                    "sources",
                    o_srcs,
                    n_srcs,
                    f"IN_MUX source indices changed {o_srcs} -> {n_srcs}",
                )
            if oim.rst_sel_idx != nim.rst_sel_idx:
                _add(
                    "rtl_interface",
                    nim.reg_name,
                    "rst_sel_idx",
                    oim.rst_sel_idx,
                    nim.rst_sel_idx,
                    f"IN_MUX reset selection changed {oim.rst_sel_idx} -> {nim.rst_sel_idx}",
                )

    # Signal attribute changes (union: additions, removals, and field edits)
    for sig in sorted(old_ir.signal_attrs.keys() | new_ir.signal_attrs.keys()):
        oa, na = old_ir.signal_attrs.get(sig), new_ir.signal_attrs.get(sig)
        if oa is None and na is not None:
            _add("rtl_interface", f"signal:{sig}", "signal", None, na.dir, f"Signal '{sig}' added (dir={na.dir})")
        elif oa is not None and na is None:
            _add("rtl_interface", f"signal:{sig}", "signal", oa.dir, None, f"Signal '{sig}' removed (was dir={oa.dir})")
        elif oa is not None and na is not None:
            for fld in ("dir", "oe_pol", "owner_ip", "is_clock", "is_od", "port_style", "multi_src_mode", "idle_val"):
                ov, nv = getattr(oa, fld), getattr(na, fld)
                if ov != nv:
                    _add("rtl_interface", f"signal:{sig}", fld, ov, nv, f"{fld} changed {ov!r} -> {nv!r}")

    # IO Bank supply / VSEL changes
    for bname in sorted(old_ir.io_banks.keys() | new_ir.io_banks.keys()):
        ob, nb = old_ir.io_banks.get(bname), new_ir.io_banks.get(bname)
        if ob is None and nb is not None:
            _add("physical_lp", f"bank:{bname}", "io_bank", None, bname, f"IO_Bank '{bname}' added")
        elif ob is not None and nb is None:
            _add("physical_lp", f"bank:{bname}", "io_bank", bname, None, f"IO_Bank '{bname}' removed")
        elif ob is not None and nb is not None:
            for fld in (
                "io_supply_net",
                "io_ground_net",
                "core_supply_net",
                "core_ground_net",
                "nominal_voltage",
                "vsel_ctrl",
            ):
                ov, nv = getattr(ob, fld), getattr(nb, fld)
                if ov != nv:
                    _add("physical_lp", f"bank:{bname}", fld, ov, nv, f"{fld} changed {ov!r} -> {nv!r}")

    # DFT modes & pin maps
    old_dm = {m.mode_name: m for m in old_ir.dft_modes}
    new_dm = {m.mode_name: m for m in new_ir.dft_modes}
    for mname in sorted(old_dm.keys() | new_dm.keys()):
        om, nm = old_dm.get(mname), new_dm.get(mname)
        if om is None and nm is not None:
            _add("rtl_interface", f"dft_mode:{mname}", "mode", None, mname, f"DFT mode '{mname}' added")
        elif om is not None and nm is None:
            _add("rtl_interface", f"dft_mode:{mname}", "mode", mname, None, f"DFT mode '{mname}' removed")
        elif om is not None and nm is not None:
            for fld in ("priority", "enable_expr", "unused_pad_policy", "force_ana_off"):
                ov, nv = getattr(om, fld), getattr(nm, fld)
                if ov != nv:
                    _add("rtl_interface", f"dft_mode:{mname}", fld, ov, nv, f"{fld} changed {ov!r} -> {nv!r}")

    old_dp = {
        (d.mode_name, d.pad_name): (d.dft_role, d.dft_sig, tuple(sorted(d.attr_override.items())))
        for d in old_ir.dft_pin_maps
    }
    new_dp = {
        (d.mode_name, d.pad_name): (d.dft_role, d.dft_sig, tuple(sorted(d.attr_override.items())))
        for d in new_ir.dft_pin_maps
    }
    for key in sorted(old_dp.keys() | new_dp.keys()):
        if old_dp.get(key) != new_dp.get(key):
            _add(
                "rtl_interface",
                f"dft_pin:{key[0]}/{key[1]}",
                "mapping",
                old_dp.get(key),
                new_dp.get(key),
                f"DFT pin map changed {old_dp.get(key)!r} -> {new_dp.get(key)!r}",
            )

    # 00_Global config changes
    old_g = old_ir.global_cfg.model_dump()
    new_g = new_ir.global_cfg.model_dump()
    rtl_global_keys = {
        "chip_name",
        "split_by_domain",
        "split_by_side",
        "pg_in_rtl",
        "dft_bypass_gen",
        "default_oe_pol",
        "max_func_num",
        "reg_addr_step",
    }
    for gk in sorted(old_g.keys() | new_g.keys()):
        if old_g.get(gk) != new_g.get(gk):
            cat = "rtl_interface" if gk in rtl_global_keys else "physical_lp"
            _add(
                cat, "global", gk, old_g.get(gk), new_g.get(gk), f"{gk} changed {old_g.get(gk)!r} -> {new_g.get(gk)!r}"
            )

    # 06_TimingModes changes
    old_tm = {(t.scenario_name, t.pad_name): (t.lock_func, t.lock_inmux_pad) for t in old_ir.timing_scenarios}
    new_tm = {(t.scenario_name, t.pad_name): (t.lock_func, t.lock_inmux_pad) for t in new_ir.timing_scenarios}
    for key in sorted(old_tm.keys() | new_tm.keys()):
        if old_tm.get(key) != new_tm.get(key):
            _add(
                "physical_lp",
                f"timing:{key[0]}/{key[1]}",
                "lock",
                old_tm.get(key),
                new_tm.get(key),
                f"Timing lock changed {old_tm.get(key)!r} -> {new_tm.get(key)!r}",
            )

    return res
