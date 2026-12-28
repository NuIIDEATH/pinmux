"""Package house ballmap CSV round-trip checker (diff-pkg)."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from .ir import VALID_EDGE_SIDES, Pad
from .parser import parse_spec

_NON_PKG_KINDS = frozenset({"CORNER", "BREAKER", "POC"})


@dataclass
class PkgDiffIssue:
    """Single diff-pkg diagnostic."""

    level: str  # ERROR | INFO
    pad_name: str
    message: str


@dataclass
class PkgDiffResult:
    """Aggregated diff-pkg result."""

    issues: list[PkgDiffIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[PkgDiffIssue]:
        return [i for i in self.issues if i.level == "ERROR"]

    @property
    def infos(self) -> list[PkgDiffIssue]:
        return [i for i in self.issues if i.level == "INFO"]


def diff_package(
    spec_path: str | Path,
    returned_csv_path: str | Path,
    tech_path: str | Path,
    reg_layout_path: str | Path | None = None,
    pkg_variant: str | None = None,
) -> PkgDiffResult:
    """Verify a package house returned ballmap CSV against the pinmux spec."""
    ir = parse_spec(spec_path, tech_path, reg_layout_path, pkg_variant=pkg_variant)
    res = PkgDiffResult()
    for code, loc, msg in ir.parse_errors:
        res.issues.append(PkgDiffIssue("ERROR", loc, f"{code}: {msg}"))

    with Path(returned_csv_path).open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        present_cols = {c.strip() for c in (reader.fieldnames or []) if c}
        if "Pad_Name" not in present_cols:
            res.issues.append(PkgDiffIssue("ERROR", "CSV", "Returned ballmap CSV missing required 'Pad_Name' column"))
            return res
        if "Ball_No" not in present_cols:
            res.issues.append(PkgDiffIssue("ERROR", "CSV", "Returned ballmap CSV missing required 'Ball_No' column"))
            return res

        ret_rows: dict[str, dict[str, str]] = {}
        seen_balls: dict[str, str] = {}
        ret_ring_orders: dict[str, int] = {}
        seen_ring_orders: dict[int, str] = {}

        for row in reader:
            cleaned = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            name = cleaned.get("Pad_Name", "")
            if not name:
                continue
            if name in ret_rows:
                res.issues.append(PkgDiffIssue("ERROR", name, f"Duplicate Pad_Name '{name}' in returned ballmap"))
            ret_rows[name] = cleaned

            ball = cleaned.get("Ball_No", "")
            if ball and ball.upper() != "NC":
                ball_key = ball.upper()
                if ball_key in seen_balls and seen_balls[ball_key] != name:
                    res.issues.append(
                        PkgDiffIssue(
                            "ERROR",
                            name,
                            f"Duplicate Ball_No '{ball}' in returned ballmap (already assigned to {seen_balls[ball_key]})",
                        )
                    )
                seen_balls[ball_key] = name

            if "Ring_Order" in present_cols:
                ro_raw = cleaned.get("Ring_Order", "")
                if ro_raw != "":
                    try:
                        ro_val = int(ro_raw, 10)
                        if ro_val in seen_ring_orders and seen_ring_orders[ro_val] != name:
                            res.issues.append(
                                PkgDiffIssue(
                                    "ERROR",
                                    name,
                                    f"Duplicate Ring_Order {ro_val} in returned ballmap (already assigned to {seen_ring_orders[ro_val]})",
                                )
                            )
                        seen_ring_orders[ro_val] = name
                        ret_ring_orders[name] = ro_val
                    except ValueError:
                        res.issues.append(
                            PkgDiffIssue("ERROR", name, f"Invalid Ring_Order '{ro_raw}' in returned ballmap")
                        )

    spec_pads = {p.pad_name: p for p in ir.pads if p.pad_kind not in _NON_PKG_KINDS}
    mode_entry_pads = {dm.pad_name for dm in ir.dft_pin_maps if dm.dft_role == "MODE_ENTRY"}
    ball_banks = {p.ball_no.upper(): p.io_bank for p in spec_pads.values() if p.ball_no and p.ball_no.upper() != "NC"}
    spec_sorted = sorted(spec_pads.values(), key=lambda p: (p.ring_order, p.pad_name))
    spec_rank = {p.pad_name: idx for idx, p in enumerate(spec_sorted)}

    dual_pad_primary: dict[str, Pad] = {}
    dual_pad_pairs: dict[str, list[str]] = {}
    for p in spec_pads.values():
        cd_p = ir.tech.io_cells.get(p.cell_type)
        if cd_p and cd_p.dual_pad and p.diff_pair:
            dual_pad_pairs.setdefault(p.diff_pair, []).append(p.pad_name)
    for members in dual_pad_pairs.values():
        prim = next((spec_pads[m] for m in members if spec_pads[m].pad_role == "P"), None)
        if prim is not None:
            for m in members:
                if spec_pads[m].pad_role == "N":
                    dual_pad_primary[m] = prim

    # Check missing/extra pads
    for name in sorted(spec_pads.keys() - ret_rows.keys()):
        res.issues.append(PkgDiffIssue("ERROR", name, f"Pad '{name}' missing from returned ballmap"))
    for name in sorted(ret_rows.keys() - spec_pads.keys()):
        res.issues.append(PkgDiffIssue("ERROR", name, f"Unexpected extra pad '{name}' in returned ballmap"))

    diff_pair_sides: dict[str, set[str]] = {}
    diff_pair_banks: dict[str, set[str]] = {}
    diff_pair_members: dict[str, list[str]] = {}

    for name in sorted(spec_pads.keys() & ret_rows.keys()):
        sp = spec_pads[name]
        rp = ret_rows[name]

        if "Analog_Sig" in present_cols:
            ret_ana = rp.get("Analog_Sig", "")
            if ret_ana != sp.analog_sig:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"Analog_Sig changed: spec='{sp.analog_sig}' vs returned='{ret_ana}'")
                )

        if "IO_Bank" in present_cols:
            ret_bank = rp.get("IO_Bank", "")
            if ret_bank != sp.io_bank:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"IO_Bank swapped: spec='{sp.io_bank}' vs returned='{ret_bank}'")
                )
        else:
            ret_bank = sp.io_bank

        if "Diff_Pair" in present_cols:
            ret_diff = rp.get("Diff_Pair", "")
            if ret_diff != sp.diff_pair:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"Diff_Pair changed: spec='{sp.diff_pair}' vs returned='{ret_diff}'")
                )

        if "Pad_Kind" in present_cols:
            ret_kind = rp.get("Pad_Kind", "").upper()
            if ret_kind != sp.pad_kind:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"Pad_Kind changed: spec='{sp.pad_kind}' vs returned='{ret_kind}'")
                )

        if "IO_Voltage" in present_cols:
            ret_volt = rp.get("IO_Voltage", "")
            if ret_volt != sp.io_voltage:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"IO_Voltage changed: spec='{sp.io_voltage}' vs returned='{ret_volt}'")
                )

        if "Side" in present_cols:
            ret_side = rp.get("Side", "").upper()
            if not ret_side or ret_side not in VALID_EDGE_SIDES:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"Invalid or empty Side '{rp.get('Side', '')}' in returned ballmap")
                )
            elif ret_side != sp.side:
                res.issues.append(PkgDiffIssue("INFO", name, f"Side updated: '{sp.side}' -> '{ret_side}'"))

        if sp.diff_pair:
            ret_side_dp = rp.get("Side", sp.side).upper() if "Side" in present_cols else sp.side
            diff_pair_sides.setdefault(sp.diff_pair, set()).add(ret_side_dp)
            diff_pair_banks.setdefault(sp.diff_pair, set()).add(ret_bank)
            diff_pair_members.setdefault(sp.diff_pair, []).append(name)

        if "Ball_No" in present_cols:
            ret_ball = rp.get("Ball_No", "")
            ctrl = dual_pad_primary.get(name, sp)
            old_bank = ball_banks.get(ret_ball.upper())
            if old_bank is not None and old_bank != sp.io_bank:
                res.issues.append(
                    PkgDiffIssue("ERROR", name, f"Ball_No {ret_ball} belongs to bank {old_bank}, not {sp.io_bank}")
                )
            elif sp.ball_no and ret_ball == "":
                res.issues.append(PkgDiffIssue("ERROR", name, f"Ball_No unexpectedly cleared (spec='{sp.ball_no}')"))
            elif ctrl.strap_sig and sp.ball_no.upper() != "NC" and ret_ball.upper() == "NC":
                res.issues.append(
                    PkgDiffIssue(
                        "ERROR",
                        name,
                        f"Strap pad '{name}' (Strap_Sig='{ctrl.strap_sig}') cannot be changed to NC",
                    )
                )
            elif ctrl.pad_name in mode_entry_pads and sp.ball_no.upper() != "NC" and ret_ball.upper() == "NC":
                res.issues.append(
                    PkgDiffIssue(
                        "ERROR",
                        name,
                        f"MODE_ENTRY pad '{name}' cannot be changed to NC (loses test mode entry)",
                    )
                )
            elif (
                sp.pad_kind in ("PG", "ANA_CELL", "ANA_DIRECT")
                and sp.ball_no.upper() != "NC"
                and ret_ball.upper() == "NC"
            ):
                res.issues.append(
                    PkgDiffIssue(
                        "ERROR",
                        name,
                        f"Bonded {sp.pad_kind} pad '{name}' cannot be changed to NC",
                    )
                )
            elif (
                ctrl.is_signal_pad
                and sp.ball_no.upper() != "NC"
                and ret_ball.upper() == "NC"
                and ctrl.rst_ie != "0"
                and not (
                    ctrl.rst_pull != "NONE"
                    and (
                        bool((cd_ctrl := ir.tech.io_cells.get(ctrl.cell_type)) and cd_ctrl.ports.get("pull_ports"))
                        if ir.tech.target == "asic"
                        else True
                    )
                )
            ):
                res.issues.append(
                    PkgDiffIssue(
                        "ERROR",
                        name,
                        f"Bonded pad '{name}' changed to NC but reset state (Rst_IE={ctrl.rst_ie}, Rst_Pull={ctrl.rst_pull}) risks floating leakage",
                    )
                )
            elif ret_ball and ret_ball.upper() != sp.ball_no.upper():
                res.issues.append(
                    PkgDiffIssue(
                        "INFO",
                        name,
                        f"Ball_No updated: '{sp.ball_no}' -> '{ret_ball}'"
                        + (
                            " (new ball, bank ownership requires package review)"
                            if old_bank is None and ret_ball.upper() != "NC"
                            else ""
                        ),
                    )
                )

    if "Ball_No" in present_cols:
        for dp, members in sorted(dual_pad_pairs.items()):
            if len(members) == 2 and all(m in ret_rows for m in members):
                nc_flags = {ret_rows[m].get("Ball_No", "").upper() == "NC" for m in members}
                if len(nc_flags) > 1:
                    res.issues.append(
                        PkgDiffIssue(
                            "ERROR",
                            dp,
                            f"Dual-pad Diff_Pair '{dp}' cannot be half-unbonded in returned ballmap ({members})",
                        )
                    )

    for dp, sides in sorted(diff_pair_sides.items()):
        if len(sides) > 1:
            res.issues.append(PkgDiffIssue("ERROR", dp, f"Diff_Pair '{dp}' split across sides: {sorted(sides)}"))
    for dp, banks in sorted(diff_pair_banks.items()):
        if len(banks) > 1:
            res.issues.append(PkgDiffIssue("ERROR", dp, f"Diff_Pair '{dp}' split across IO_Banks: {sorted(banks)}"))

    if "Ring_Order" in present_cols:
        ret_sorted = sorted(ret_ring_orders.items(), key=lambda kv: (kv[1], kv[0]))
        ret_rank = {name: idx for idx, (name, _) in enumerate(ret_sorted)}
        for dp, members in sorted(diff_pair_members.items()):
            if len(members) == 2:
                p0, p1 = members[0], members[1]
                if p0 in spec_rank and p1 in spec_rank and abs(spec_rank[p0] - spec_rank[p1]) == 1:
                    if p0 not in ret_rank or p1 not in ret_rank:
                        res.issues.append(
                            PkgDiffIssue("ERROR", dp, f"Diff_Pair '{dp}' Ring_Order cleared in returned ballmap")
                        )
                    elif abs(ret_rank[p0] - ret_rank[p1]) != 1:
                        res.issues.append(
                            PkgDiffIssue(
                                "ERROR",
                                dp,
                                f"Diff_Pair '{dp}' Ring_Order is not adjacent: "
                                f"{p0}={ret_ring_orders[p0]}, {p1}={ret_ring_orders[p1]}",
                            )
                        )

    return res
