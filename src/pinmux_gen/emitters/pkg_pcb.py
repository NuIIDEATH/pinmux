"""Package & PCB deliverables emitter."""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..utils import save_workbook_deterministic, write_text_file

_NON_PKG_KINDS = frozenset({"CORNER", "BREAKER", "POC"})
_HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
_HEADER_FONT = Font(color="FFFFFF", bold=True, name="Calibri", size=11)
_HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)


def emit_pkg_pcb(target: ElaboratedDesign | PinmuxIR, out_dir: str | Path) -> list[Path]:
    """Emit pkg_pinmap.csv, pcb_symbol_pins.csv, ibis_map.csv, hw_pinout_guide.xlsx."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    written: list[Path] = []

    p1 = out_root / design.symbols.artifact_paths["pkg_pcb:pinmap"]
    write_text_file(p1, _emit_pkg_pinmap(ir))
    written.append(p1)

    p2 = out_root / design.symbols.artifact_paths["pkg_pcb:pcb_symbol"]
    write_text_file(p2, _emit_pcb_symbol_pins(design, ir))
    written.append(p2)

    p3 = out_root / design.symbols.artifact_paths["pkg_pcb:ibis"]
    write_text_file(p3, _emit_ibis_map(ir))
    written.append(p3)

    p4 = out_root / design.symbols.artifact_paths["pkg_pcb:hw_guide"]
    _emit_hw_pinout_guide(design, ir, p4)
    written.append(p4)

    return written


def _emit_pkg_pinmap(ir: PinmuxIR) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "Ring_Order",
            "Pad_Name",
            "Pad_Kind",
            "Ball_No",
            "Side",
            "Ring_Row",
            "IO_Bank",
            "IO_Voltage",
            "Diff_Pair",
            "Analog_Sig",
            "Signal_Class",
        ]
    )
    for p in ir.pads:
        if p.pad_kind in _NON_PKG_KINDS:
            continue
        w.writerow(
            [
                p.ring_order,
                p.pad_name,
                p.pad_kind,
                p.ball_no,
                p.side,
                p.ring_row,
                p.io_bank,
                p.io_voltage,
                p.diff_pair,
                p.analog_sig,
                p.signal_class,
            ]
        )
    return buf.getvalue()


def _emit_pcb_symbol_pins(design: ElaboratedDesign, ir: PinmuxIR) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Part", "Pin_Number", "Pin_Name", "Pin_Type", "IO_Bank", "Voltage"])
    for p in ir.pads:
        if p.pad_kind in _NON_PKG_KINDS:
            continue
        if not p.ball_no or p.ball_no.upper() == "NC":
            continue
        rp = design.pad_by_name[p.pad_name]
        ctrl = (ir.get_pad(rp.dual_pad_partner) or p) if (rp.is_dual_pad_secondary and rp.dual_pad_partner) else p
        if p.pad_kind == "PG":
            part = "PG"
            ptype = "Power"
        elif p.is_analog_only:
            part = "ANALOG"
            ptype = "Passive"
        else:
            part = p.io_bank
            dirs = {
                ir.signal_attrs[sig].dir
                for _, sig in ctrl.active_func_entries
                if sig != "RSVD" and sig in ir.signal_attrs
            }
            for dm in ctrl.dft_mappings:
                if dm.dft_role == "SCAN_OUT":
                    dirs.add("O")
                elif dm.dft_role == "SCAN_BI":
                    dirs.add("IO")
                elif dm.dft_role in ("SCAN_CLK", "SCAN_RST", "SCAN_IN", "MODE_ENTRY"):
                    dirs.add("I")
            if dirs == {"I"}:
                ptype = "Input"
            elif dirs == {"O"}:
                ptype = "Output"
            elif not dirs:
                cd = ir.tech.io_cells.get(ctrl.cell_type)
                if cd and cd.category == "digital_in":
                    ptype = "Input"
                elif cd and cd.category == "digital_out":
                    ptype = "Output"
                else:
                    ptype = "Bidirectional"
            else:
                ptype = "Bidirectional"
        w.writerow([part, p.ball_no, p.pad_name, ptype, p.io_bank, p.io_voltage])
    return buf.getvalue()


def _emit_ibis_map(ir: PinmuxIR) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Pad_Name", "Ball_No", "Cell_Type", "IO_Voltage", "IBIS_Model"])
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        cd = ir.tech.io_cells.get(p.cell_type)
        ibis = cd.ibis_model if cd and cd.ibis_model else ""
        w.writerow([p.pad_name, p.ball_no, p.cell_type, p.io_voltage, ibis])
    return buf.getvalue()


def _style_guide_sheet(ws: Any, headers: list[str]) -> None:
    ws.append(headers)
    for col_idx, name in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = _HEADER_ALIGN
        ws.column_dimensions[get_column_letter(col_idx)].width = max(12, min(32, len(name) + 6))
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 24


def _emit_hw_pinout_guide(design: ElaboratedDesign, ir: PinmuxIR, out_path: Path) -> None:
    wb = openpyxl.Workbook()

    ws1 = wb.active
    ws1.title = "Pinout_Overview"
    _style_guide_sheet(
        ws1,
        [
            "Pad_Name",
            "Ball_No",
            "IO_Bank",
            "Domain",
            "Cell_Type",
            "Voltage",
            "Rst_Func",
            "Rst_Pull",
            "Rst_DS",
            "Rst_IE",
            "Rst_OE",
            "Rst_Ana_En",
            "Sleep_Mode",
            "Funcs",
        ],
    )
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        if p.is_analog_only:
            ws1.append(
                [
                    p.pad_name,
                    p.ball_no,
                    p.io_bank,
                    p.power_domain,
                    p.cell_type,
                    p.io_voltage,
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                ]
            )
            continue
        rp = design.pad_by_name[p.pad_name]
        ctrl = (ir.get_pad(rp.dual_pad_partner) or p) if (rp.is_dual_pad_secondary and rp.dual_pad_partner) else p
        funcs_str = ", ".join(f"F{i}:{n}" for i, n in ctrl.active_func_entries)
        if rp.is_dual_pad_secondary and rp.dual_pad_partner:
            funcs_str = f"{funcs_str} (via {rp.dual_pad_partner})".strip()
        rst_sig = ctrl.funcs.get(ctrl.rst_func_idx, "")
        rst_func_fmt = f"{ctrl.rst_func_idx}:{rst_sig}" if rst_sig else "-"
        ws1.append(
            [
                p.pad_name,
                p.ball_no,
                p.io_bank,
                p.power_domain,
                p.cell_type,
                p.io_voltage,
                rst_func_fmt,
                ctrl.rst_pull,
                ctrl.rst_ds,
                ctrl.rst_ie,
                ctrl.rst_oe,
                ctrl.rst_ana_en if ctrl.pad_kind == "ANA_MIXED" else "",
                ctrl.sleep_mode,
                funcs_str,
            ]
        )

    ws2 = wb.create_sheet("Bootstrap_Risks")
    _style_guide_sheet(ws2, ["Pad_Name", "Ball_No", "Strap_Sig", "Rst_Pull", "Rst_IE", "Rst_OE", "Note"])
    for p in ir.pads:
        if p.strap_sig:
            ws2.append(
                [p.pad_name, p.ball_no, p.strap_sig, p.rst_pull, p.rst_ie, p.rst_oe, "Do not overdrive during POR"]
            )

    ws3 = wb.create_sheet("Voltage_OD_Analog")
    _style_guide_sheet(
        ws3,
        ["Pad_Name", "Pad_Kind", "IO_Voltage", "Ext_Max_Voltage", "Fail_Safe", "Native_OD", "Analog_Sig", "Note"],
    )
    for p in ir.pads:
        if p.is_phys_pad:
            continue
        rp = design.pad_by_name[p.pad_name]
        ctrl = (ir.get_pad(rp.dual_pad_partner) or p) if (rp.is_dual_pad_secondary and rp.dual_pad_partner) else p
        cd = ir.tech.io_cells.get(ctrl.cell_type)
        has_od = any((n in ir.signal_attrs and ir.signal_attrs[n].is_od) for _, n in ctrl.active_func_entries)
        if p.pad_kind.startswith("ANA") or has_od or (cd and cd.fail_safe) or bool(p.ext_max_voltage):
            ws3.append(
                [
                    p.pad_name,
                    p.pad_kind,
                    p.io_voltage,
                    p.ext_max_voltage,
                    "Y" if (cd and cd.fail_safe) else "N",
                    "Y" if (cd and cd.native_od) else "N",
                    ctrl.analog_sig,
                    "Check external pull-up / analog isolation",
                ]
            )

    save_workbook_deterministic(wb, out_path)
