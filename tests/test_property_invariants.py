"""Property-based & cross-tool referential integrity tests (Track A / Phase A1)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st
from systemrdl import RDLCompiler
from systemrdl.node import RegNode

from pinmux_gen.csr_adapter import emit_csr_rdl
from pinmux_gen.emitters.html import emit_html
from pinmux_gen.emitters.manifest import emit_manifest
from pinmux_gen.emitters.pkg_pcb import emit_pkg_pcb
from pinmux_gen.emitters.pnr import emit_pnr
from pinmux_gen.emitters.rtl import emit_rtl
from pinmux_gen.emitters.sdc import emit_sdc
from pinmux_gen.emitters.sw import emit_sw
from pinmux_gen.emitters.upf import emit_upf
from pinmux_gen.emitters.verify import emit_verify
from pinmux_gen.emitters.wrappers import emit_wrappers
from pinmux_gen.linter import lint_ir
from pinmux_gen.parser import parse_spec
from pinmux_gen.pkg_diff import diff_package
from pinmux_gen.template_gen import (
    DFT_MODES_COLS,
    DFT_PINMAP_COLS,
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
    TIMING_COLS,
)
from pinmux_gen.utils import eval_bool_expr
from tests._sim import detect_sim, run_sv_sim

REPO_ROOT = Path(__file__).resolve().parents[1]
ASIC_TECH = REPO_ROOT / "config" / "pad_tech_asic.yaml"
FPGA_TECH = REPO_ROOT / "config" / "pad_tech_fpga.yaml"

GLOBAL_SWITCH_ST = st.fixed_dictionaries(
    {
        "split_by_domain": st.sampled_from(["true", "false"]),
        "split_by_side": st.sampled_from(["true", "false"]),
        "pg_in_rtl": st.sampled_from(["true", "false"]),
        "dft_bypass_gen": st.sampled_from(["rtl_mux", "port_hook"]),
        "pkg_style": st.sampled_from(["wire_bond_single", "wire_bond_staggered", "flip_chip"]),
        "upf_version": st.sampled_from(["1.0", "2.1"]),
        "use_fpga": st.booleans(),
        "use_csr_tech": st.booleans(),
    }
)

ADVERSARIAL_CELL_ST = st.sampled_from(
    [
        "",
        "-",
        "0",
        "-4",
        "0x2",
        "not_int",
        "reg",
        "time",
        "arst_n",
        "MAIN",
        "main",
        "func",
        "base",
        "NW",
        "PD_1V8",
        "{bad}",
        "a & (b",
        "0:3",
    ]
)


def _pin_row(
    order: int,
    name: str,
    kind: str = "DIGITAL",
    ball: str = "",
    side: str = "N",
    bank: str = "BANK_MAIN",
    domain: str = "MAIN",
    csr_grp: str = "MAIN",
    cell: str = "GPIO_1V8_BI",
    rst_func: object = "0",
    pull: str = "PD",
    ds: str = "4mA",
    sleep: str = "NONE",
    hold: str = "",
    ana_sig: str = "",
    rst_ana: object = "",
    strap: str = "",
    diff: str = "",
    rst_ie: object = "AUTO",
    rst_oe: object = "AUTO",
    funcs: list[str] | None = None,
    bump_coord: str = "",
) -> list[object]:
    f = (funcs or []) + [""] * 8
    return [
        order,
        name,
        kind,
        ball,
        side,
        "OUTER",
        bump_coord,
        bank,
        domain,
        csr_grp,
        "1.8V",
        cell,
        "",
        rst_func,
        pull,
        ds,
        0,
        "SLOW",
        rst_ie,
        rst_oe,
        sleep,
        hold,
        ana_sig,
        rst_ana,
        strap,
        diff,
        "GPIO",
        f[0],
        f[1],
        f[2],
        f[3],
        f[4],
        f[5],
        f[6],
        f[7],
    ]


def _build_seed_spec(path: Path, cfg: dict[str, Any] | None = None) -> Path:
    c = cfg or {}
    pkg_style = str(c.get("pkg_style", "wire_bond_single"))
    is_fc = pkg_style == "flip_chip"

    def _bc(x: int, y: int) -> str:
        return f"{x},{y}" if is_fc else ""

    wb = openpyxl.Workbook()
    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    globals_rows = [
        ("chip_name", "prop_soc"),
        ("max_func_num", 8),
        ("split_by_domain", c.get("split_by_domain", "true")),
        ("split_by_side", c.get("split_by_side", "false")),
        ("pkg_style", pkg_style),
        ("pg_in_rtl", c.get("pg_in_rtl", "true")),
        ("dft_bypass_gen", c.get("dft_bypass_gen", "rtl_mux")),
        ("default_oe_pol", "high"),
        ("reg_addr_step", "0x4"),
        ("aon_domains", "AON,PD_AON"),
        ("upf_version", c.get("upf_version", "2.1")),
        ("padring_inst", "u_padring"),
        ("iso_ctrl_pattern", "pd_{domain_lower}_iso_en"),
    ]
    for k, v in globals_rows:
        ws_g.append([k, v, ""])

    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append(IO_BANKS_COLS)
    ws_b.append(["BANK_AON", "VDDIO_AON", "VSSIO_AON", "VDD_AON", "VSS", "1.8V", 16])
    ws_b.append(["BANK_MAIN", "VDDIO_MAIN", "VSSIO_MAIN", "VDD_MAIN", "VSS", "1.8V", 16])

    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    for row in [
        ["GPIO0[*]", "gpio0", "IO", 0, "high", "N", "N", "REG_SEL", "pack"],
        ["AON_STRAP_SIG", "aon_sys", "IO", 0, "high", "N", "N", "REG_SEL", "expand"],
        ["UART0_RX", "uart0", "I", 1, "high", "N", "N", "REG_SEL", "expand"],
        ["UART0_TX", "uart0", "O", "", "high", "N", "N", "REG_SEL", "expand"],
        ["I2C0_SDA", "i2c0", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
        ["I2C1_SDA", "i2c1", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"],
        ["CLK_OUT", "crg", "O", "", "high", "Y", "N", "REG_SEL", "expand"],
        ["CLK_IN", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"],
        ["MODE_EN", "sys", "I", 0, "high", "N", "N", "REG_SEL", "expand"],
        ["PRI_RX", "pri", "I", 1, "high", "N", "N", "PRI_ORDER", "expand"],
    ]:
        ws_s.append(row)

    ws_dm = wb.create_sheet("03_DftModes")
    ws_dm.append(DFT_MODES_COLS)
    ws_dm.append(["IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"])
    ws_dm.append(["SCAN", 80, "dft_scan_mode", "OE0_IE0_KEEP_PULL", "Y"])
    ws_dm.append(["ATB", 60, "dft_atb_mode", "FUNC_KEEP", "N"])

    ws_dp = wb.create_sheet("04_DftPinMap")
    ws_dp.append(DFT_PINMAP_COLS)
    ws_dp.append(["IDDQ", "PAD_MODE_EN", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["SCAN", "PAD_MODE_EN", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["ATB", "PAD_MODE_EN", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["SCAN", "PAD_UART_A", "SCAN_IN", "scan_si0", ""])
    ws_dp.append(["SCAN", "PAD_UART_B", "SCAN_OUT", "scan_so0", ""])
    ws_dp.append(["ATB", "PAD_ANA_SW", "ANA_FORCE", "", ""])

    ws_tm = wb.create_sheet("06_TimingModes")
    ws_tm.append(TIMING_COLS)
    ws_tm.append(["qspi_boot", "PAD_UART_A", "UART0_RX", "PAD_UART_B"])

    ws_p = wb.create_sheet("01_PinList")
    ws_p.append(PINLIST_COLS)
    pins = [
        _pin_row(1, "PAD_CNW", "CORNER", "", "NW", "BANK_AON", "", "", "CORNER", "", "", ""),
        _pin_row(
            2, "PAD_VDD_AON", "PG", "P1", "N", "BANK_AON", "", "", "VDDIO_1V8", "", "", "", bump_coord=_bc(10, 10)
        ),
        _pin_row(
            3, "PAD_VSS_AON", "PG", "P2", "N", "BANK_AON", "", "", "VSSIO_1V8", "", "", "", bump_coord=_bc(20, 10)
        ),
        _pin_row(4, "PAD_POC_AON", "POC", "", "N", "BANK_AON", "", "", "POC_1V8", "", "", ""),
        _pin_row(
            5,
            "PAD_MODE_EN",
            "DIGITAL",
            "A1",
            "N",
            "BANK_AON",
            "AON",
            "AON",
            "DIN_1V8",
            "0",
            pull="PD",
            ds="",
            rst_ie="1",
            rst_oe="0",
            funcs=["MODE_EN"],
            bump_coord=_bc(30, 10),
        ),
        _pin_row(
            6,
            "PAD_STRAP",
            "DIGITAL",
            "A2",
            "N",
            "BANK_AON",
            "AON",
            "AON",
            "GPIO_1V8_BI",
            "0",
            pull="PD",
            strap="boot_sel",
            rst_ie="1",
            rst_oe="0",
            funcs=["AON_STRAP_SIG"],
            bump_coord=_bc(40, 10),
        ),
        _pin_row(7, "PAD_CNE", "CORNER", "", "NE", "BANK_AON", "", "", "CORNER", "", "", ""),
        _pin_row(8, "PAD_BRK_E", "BREAKER", "", "E", "BANK_MAIN", "", "", "BREAKER", "", "", ""),
        _pin_row(
            9, "PAD_VDD_MAIN", "PG", "P3", "E", "BANK_MAIN", "", "", "VDDIO_1V8", "", "", "", bump_coord=_bc(50, 20)
        ),
        _pin_row(
            10, "PAD_VSS_MAIN", "PG", "P4", "E", "BANK_MAIN", "", "", "VSSIO_1V8", "", "", "", bump_coord=_bc(50, 30)
        ),
        _pin_row(11, "PAD_POC_MAIN", "POC", "", "E", "BANK_MAIN", "", "", "POC_1V8", "", "", ""),
        _pin_row(
            12,
            "PAD_UART_A",
            "DIGITAL",
            "B1",
            "E",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["GPIO0[1]", "UART0_RX", "PRI_RX"],
            bump_coord=_bc(50, 40),
        ),
        _pin_row(
            13,
            "PAD_UART_B",
            "DIGITAL",
            "B2",
            "E",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            sleep="TIE0",
            hold="main_pad_hold",
            funcs=["UART0_TX", "UART0_RX", "PRI_RX"],
            bump_coord=_bc(50, 50),
        ),
        _pin_row(
            14,
            "PAD_I2C0_SDA",
            "DIGITAL",
            "B3",
            "E",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            sleep="KEEP",
            hold="main_pad_hold",
            funcs=["I2C0_SDA"],
            bump_coord=_bc(50, 60),
        ),
        _pin_row(
            15,
            "PAD_I2C1_SDA",
            "DIGITAL",
            "B4",
            "E",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "I2C_1V8_FS",
            "0",
            sleep="KEEP",
            hold="main_pad_hold",
            funcs=["I2C1_SDA"],
            bump_coord=_bc(50, 70),
        ),
        _pin_row(16, "PAD_CSE", "CORNER", "", "SE", "BANK_MAIN", "", "", "CORNER", "", "", ""),
        _pin_row(
            17,
            "PAD_CLK_OUT",
            "DIGITAL",
            "C1",
            "S",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            sleep="TIE0",
            hold="main_pad_hold",
            funcs=["GPIO0[2]", "CLK_OUT"],
            bump_coord=_bc(40, 80),
        ),
        _pin_row(
            18,
            "PAD_CLK_IN0",
            "DIGITAL",
            "C2",
            "S",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["CLK_IN", "GPIO0[3]"],
            bump_coord=_bc(30, 80),
        ),
        _pin_row(
            19,
            "PAD_CLK_IN1",
            "DIGITAL",
            "C3",
            "S",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=["GPIO0[4]", "CLK_IN"],
            bump_coord=_bc(20, 80),
        ),
        _pin_row(
            20,
            "PAD_ANA_SW",
            "ANA_MIXED",
            "C4",
            "S",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_ANA_SW_1V8",
            "0",
            sleep="HIGHZ",
            hold="main_pad_hold",
            ana_sig="adc_in0",
            rst_ana=0,
            funcs=["GPIO0[5]"],
            bump_coord=_bc(10, 80),
        ),
        _pin_row(21, "PAD_CSW", "CORNER", "", "SW", "BANK_MAIN", "", "", "CORNER", "", "", ""),
        _pin_row(
            22,
            "PAD_NC",
            "DIGITAL",
            "NC",
            "W",
            "BANK_MAIN",
            "MAIN",
            "MAIN",
            "GPIO_1V8_BI",
            "0",
            pull="PD",
            sleep="HIGHZ",
            hold="main_pad_hold",
            rst_ie="0",
            funcs=["GPIO0[6]"],
        ),
        _pin_row(
            23,
            "PAD_ANA_ONLY",
            "ANA_CELL",
            "D1",
            "W",
            "BANK_MAIN",
            "",
            "",
            "PAD_ANA_ONLY_1V8",
            "",
            pull="",
            ds="",
            ana_sig="vref_1v2",
            bump_coord=_bc(5, 60),
        ),
        _pin_row(
            24,
            "PAD_DP",
            "ANA_DIRECT",
            "D2",
            "W",
            "BANK_MAIN",
            "",
            "",
            "HARD_MACRO_BYPASS",
            "",
            pull="",
            ds="",
            ana_sig="usb_dp",
            diff="USB_DIFF",
            bump_coord=_bc(5, 40),
        ),
        _pin_row(
            25,
            "PAD_DM",
            "ANA_DIRECT",
            "D3",
            "W",
            "BANK_MAIN",
            "",
            "",
            "HARD_MACRO_BYPASS",
            "",
            pull="",
            ds="",
            ana_sig="usb_dm",
            diff="USB_DIFF",
            bump_coord=_bc(5, 30),
        ),
        _pin_row(26, "PAD_BRK_W", "BREAKER", "", "W", "BANK_AON", "", "", "BREAKER", "", "", ""),
    ]
    for row in pins:
        ws_p.append(row)

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()
    return path


def _collect_rtl_ports(rtl_dir: Path) -> tuple[set[str], dict[str, set[str]]]:
    all_ports: set[str] = set()
    by_mod: dict[str, set[str]] = {}
    mod_re = re.compile(r"module\s+([A-Za-z_][A-Za-z0-9_]*)\s*\((.*?)\)\s*;", re.S)
    port_re = re.compile(r"\b(?:input|output|inout)\s+(?:logic|wire)(?:\s*\[[^\]]+\])?\s+([A-Za-z_][A-Za-z0-9_]*)")
    for sv in sorted(rtl_dir.glob("*.sv")):
        txt = sv.read_text(encoding="utf-8")
        for m in mod_re.finditer(txt):
            mname, hdr = m.group(1), m.group(2)
            pnames = set(port_re.findall(hdr))
            by_mod[mname] = pnames
            all_ports.update(pnames)
    return all_ports, by_mod


def _iter_manifest_paths(obj: Any) -> list[str]:
    out: list[str] = []
    if isinstance(obj, str):
        if "/" in obj and not obj.startswith("PINMUX_"):
            out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_iter_manifest_paths(item))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k in (
                "hier_prefix_var",
                "padring_inst_var",
                "skip_phy_ports_var",
                "subst_vars",
                "strip_markers",
                "dialects",
                "version",
            ):
                continue
            out.extend(_iter_manifest_paths(v))
    return out


def _collect_rtl_instances(rtl_dir: Path) -> set[str]:
    insts: set[str] = set()
    inst_re = re.compile(r"^\s+[A-Za-z_][A-Za-z0-9_]*\s+(u_[A-Za-z0-9_]+)\s*\(", re.M)
    for sv in sorted(rtl_dir.glob("*.sv")):
        txt = sv.read_text(encoding="utf-8")
        insts.update(inst_re.findall(txt))
    return insts


def _assert_cross_tool_symbol_closure(out: Path, ir: Any | None = None) -> None:
    all_rtl_ports, by_mod = _collect_rtl_ports(out / "rtl")
    all_rtl_insts = _collect_rtl_instances(out / "rtl")
    padring_insts: set[str] = set()
    inst_re = re.compile(r"^\s+[A-Za-z_][A-Za-z0-9_]*\s+(u_[A-Za-z0-9_]+)\s*\(", re.M)
    for sv in sorted((out / "rtl").glob("padring*.sv")):
        padring_insts.update(inst_re.findall(sv.read_text(encoding="utf-8")))
    dft_ports: set[str] = set()
    for mname, pset in by_mod.items():
        if mname.startswith("dft_pad_bypass"):
            dft_ports.update(pset)

    # SDC pin closure & DFT case_analysis boolean check
    pin_re = re.compile(r'\[get_pins\s+-quiet\s+"\$\{_pmx_hp\}\*/([A-Za-z_][A-Za-z0-9_]*)(?:\\\[.*?\\\])?"\]')
    case_re = re.compile(
        r'set_case_analysis\s+([01])\s+\[get_pins\s+-quiet\s+"\$\{_pmx_hp\}\*/([A-Za-z_][A-Za-z0-9_]*)"\]'
    )
    dft_modes_sorted = ir.get_dft_modes_sorted() if ir is not None else []
    dft_modes_by_name = {m.mode_name.lower(): m for m in dft_modes_sorted}
    for sdc in sorted((out / "sdc").glob("*.sdc")):
        txt = sdc.read_text(encoding="utf-8")
        for pname in pin_re.findall(txt):
            assert pname in all_rtl_ports, f"SDC {sdc.name} references unknown RTL port '{pname}'"
        if ir is not None and sdc.stem == "pinmux_case_func_base":
            vals = {m.group(2): int(m.group(1)) for m in case_re.finditer(txt)}
            for mode_obj in dft_modes_sorted:
                ev = eval_bool_expr(mode_obj.enable_expr, vals)
                assert ev is False, f"func_base SDC unexpectedly activates mode {mode_obj.mode_name}: {vals}"
        elif ir is not None and sdc.stem.startswith("pinmux_case_") and not sdc.stem.startswith("pinmux_case_func_"):
            mkey = sdc.stem.removeprefix("pinmux_case_")
            if mkey in dft_modes_by_name:
                vals = {m.group(2): int(m.group(1)) for m in case_re.finditer(txt)}
                mode_obj = dft_modes_by_name[mkey]
                ev = eval_bool_expr(mode_obj.enable_expr, vals)
                assert ev is True, (
                    f"SDC {sdc.name} does not activate mode {mode_obj.mode_name}: {mode_obj.enable_expr} with {vals}"
                )
                for hi in dft_modes_sorted:
                    if hi.priority > mode_obj.priority:
                        hi_ev = eval_bool_expr(hi.enable_expr, vals)
                        assert hi_ev is False, (
                            f"SDC {sdc.name} fails to suppress higher-priority mode {hi.mode_name}: {vals}"
                        )

    # PnR preserve TCL closure (SNPS & CDNS)
    valid_insts = all_rtl_insts | ({f"u_{d.dft_bypass_module}" for d in ir.domains} if ir is not None else set())
    snps_p = out / "pnr" / "pinmux_preserve_snps.tcl"
    if snps_p.is_file():
        stxt = snps_p.read_text(encoding="utf-8")
        snps_hits = re.findall(r"get_cells\s+-quiet\s+\$\{PINMUX_HIER_PREFIX\}[^\]]*/(u_[A-Za-z0-9_]+)", stxt)
        assert len(snps_hits) > 0, "SNPS preserve regex matched 0 instances"
        for inst in snps_hits:
            assert inst in valid_insts, f"SNPS preserve references unknown cell '{inst}'"
    cdns_p = out / "pnr" / "pinmux_preserve_cdns.tcl"
    if cdns_p.is_file():
        ctxt = cdns_p.read_text(encoding="utf-8")
        cdns_hits = re.findall(r'get_db\s+insts\s+"\$\{PINMUX_HIER_PREFIX\}[^"]*/(u_[A-Za-z0-9_]+)"', ctxt)
        assert len(cdns_hits) > 0, "CDNS preserve regex matched 0 instances"
        for inst in cdns_hits:
            assert inst in valid_insts, f"CDNS preserve references unknown cell '{inst}'"

    # UPF isolation element closure, connect_supply_net padring instance closure, no unexpanded brace vars, & no PD_PD_
    upf_txt = (out / "upf" / "pinmux_upf_fragment.upf").read_text(encoding="utf-8")
    assert "PD_PD_" not in upf_txt, "UPF contains double PD_PD_ domain prefix"
    assert not re.search(r"-(?:ports|elements)\s+\{[^}\n]*\$", upf_txt), (
        "UPF contains unexpanded variable inside curly braces"
    )
    iso_hits = 0
    for elem_m in re.finditer(r"-elements\s+\[list\s+([^\]]+)\]", upf_txt):
        for tok in re.findall(r'"([^"]+)"', elem_m.group(1)):
            pname = tok.rsplit("/", 1)[-1]
            assert pname in dft_ports, f"UPF -elements references unknown dft_pad_bypass port '{pname}'"
            iso_hits += 1
    if "set_isolation " in upf_txt:
        assert iso_hits > 0, "UPF contains set_isolation but matched 0 -elements"
    port_hits = 0
    for cs_m in re.finditer(r'-ports\s+\[list\s+"([^"]+)"\]', upf_txt):
        tok = cs_m.group(1).strip()
        if "/u_" in tok:
            inst_name = tok.split("/")[-2]
            assert inst_name in padring_insts, f"UPF connect_supply_net references unknown padring inst '{inst_name}'"
            port_hits += 1
    if "connect_supply_net " in upf_txt:
        assert port_hits > 0, "UPF contains connect_supply_net but matched 0 -ports"

    # JasperGold jg_conn_map.csv block/port closure
    jg_map = out / "verify" / "jg_conn_map.csv"
    if jg_map.is_file():
        inst_to_mod: dict[str, str] = {f"u_{m}": m for m in by_mod}
        padring_mods = [m for m in by_mod if m.startswith("padring_")]
        if padring_mods:
            inst_to_mod["u_padring"] = padring_mods[0]
        for line in jg_map.read_text(encoding="utf-8").splitlines():
            if line.startswith("CONNECTION,"):
                parts = line.split(",")
                assert len(parts) == 6, f"Bad jg_conn_map row: {line}"
                for blk, sig in ((parts[2], parts[3]), (parts[4], parts[5])):
                    mod = inst_to_mod.get(blk)
                    if mod and mod in by_mod:
                        base_sig = sig.split("[", 1)[0]
                        assert base_sig in by_mod[mod], f"jg_conn_map unknown port '{blk}.{sig}' (mod {mod})"

    # Manifest artifact existence closure
    manifest = yaml.safe_load((out / "manifest" / "pinmux_manifest.yaml").read_text(encoding="utf-8"))
    for rel in _iter_manifest_paths(manifest.get("artifacts", {})):
        assert (out / rel).is_file(), f"Manifest references missing artifact '{rel}'"


@settings(max_examples=40, deadline=10000)
@given(cfg=GLOBAL_SWITCH_ST)
def test_invariant_valid_switch_matrix_closure(tmp_path_factory: Any, cfg: dict[str, Any]) -> None:
    """I2 + I3 + I4: valid global switch matrix produces closed, lint-clean, round-trip-consistent artifacts."""
    work = tmp_path_factory.mktemp("prop_ok")
    spec = _build_seed_spec(work / "spec.xlsx", cfg)
    tech = FPGA_TECH if cfg["use_fpga"] else ASIC_TECH
    csr_tech = ASIC_TECH if (cfg["use_fpga"] and cfg["use_csr_tech"]) else None

    ir = parse_spec(spec, tech, None, csr_tech)
    res = lint_ir(ir)
    assert not res.errors, f"Unexpected lint errors for {cfg}: {[e.format_line() for e in res.errors]}"

    out = work / "out"
    rtl_files = emit_rtl(ir, out)
    wrap_arts = emit_wrappers(ir, out)
    csr_files = emit_csr_rdl(ir, out)
    sw_arts = emit_sw(ir, out)
    pnr_files = emit_pnr(ir, out)
    sdc_arts = emit_sdc(ir, out)
    upf_file = emit_upf(ir, out)
    ver_arts = emit_verify(ir, out)
    pcb_files = emit_pkg_pcb(ir, out)
    html_file = emit_html(ir, out)
    m_path = emit_manifest(
        ir,
        out,
        rtl_files=rtl_files,
        wrappers_artifacts=wrap_arts,
        csr_rdl_files=csr_files,
        sw_artifacts=sw_arts,
        pnr_files=pnr_files,
        sdc_artifacts=sdc_arts,
        upf_file=upf_file,
        verify_artifacts=ver_arts,
        pkg_pcb_files=pcb_files,
        html_file=html_file,
    )

    # I2: Unique artifact paths (case-insensitive) including SDC, wrappers, SW & verify artifacts
    sdc_paths = [
        sdc_arts["func_base"],
        sdc_arts["exceptions"],
        *sdc_arts["dft_modes"].values(),
        *sdc_arts["scenarios"].values(),
    ]
    ver_paths = [
        ver_arts["formal_func"],
        *ver_arts["formal_dft"].values(),
        ver_arts["smoke_tb"],
        ver_arts["safety_assertions"],
        ver_arts["jg_conn"],
        ver_arts["jg_conn_map"],
        ver_arts["jg_fpv"],
        ver_arts["jg_superlint"],
    ]
    wrap_paths = [
        wrap_arts["ref_top"],
        *wrap_arts["domain_wrappers"].values(),
    ]
    sw_paths = [sw_arts["c_header"], sw_arts["dtsi"]]
    all_written = [
        *rtl_files,
        *wrap_paths,
        *csr_files.values(),
        *sw_paths,
        *pnr_files,
        *sdc_paths,
        upf_file,
        *ver_paths,
        *pcb_files,
        html_file,
        m_path,
    ]
    rel_lower = [
        (p if isinstance(p, str) else p.resolve().relative_to(out.resolve()).as_posix()).lower() for p in all_written
    ]
    assert len(rel_lower) == len(set(rel_lower)), f"Duplicate artifact paths: {rel_lower}"

    # I2: FPGA + --csr-tech ASIC matches ASIC baseline on csr/*.rdl & dft_pad_bypass_*.sv headers
    if cfg["use_fpga"] and cfg["use_csr_tech"]:
        ir_asic = parse_spec(spec, ASIC_TECH)
        out_asic = work / "out_asic_ref"
        emit_csr_rdl(ir_asic, out_asic)
        emit_rtl(ir_asic, out_asic)
        for grp, rdl_f in sorted(csr_files.items()):
            assert rdl_f.read_bytes() == (out_asic / "csr" / rdl_f.name).read_bytes(), f"CSR drift on {grp}"
        mod_hdr_re = re.compile(r"module\s+(dft_pad_bypass\w*)\s*\((.*?)\)\s*;", re.S)
        for dft_f in sorted((out / "rtl").glob("dft_pad_bypass*.sv")):
            m_f = mod_hdr_re.search(dft_f.read_text(encoding="utf-8"))
            m_a = mod_hdr_re.search((out_asic / "rtl" / dft_f.name).read_text(encoding="utf-8"))
            assert m_f and m_a and m_f.group(2) == m_a.group(2), f"dft_pad_bypass header drift in {dft_f.name}"

    # I2: SystemRDL compiles cleanly via PeakRDL with no empty registers
    for rdl_path in sorted(csr_files.values()):
        rdlc = RDLCompiler()
        rdlc.compile_file(str(rdl_path))
        root = rdlc.elaborate()
        for node in root.descendants():
            if isinstance(node, RegNode):
                assert any(True for _ in node.fields()), f"Empty register {node.inst_name} in {rdl_path.name}"

    # I3: Package round-trip consistency (0 errors, 0 infos)
    diff_res = diff_package(spec, out / "pkg_pcb" / "pkg_pinmap.csv", tech)
    assert not diff_res.errors, f"Round-trip diff-pkg errors: {diff_res.errors}"
    assert not diff_res.infos, f"Round-trip diff-pkg unexpected infos: {diff_res.infos}"

    # I4: Cross-tool symbol closure
    _assert_cross_tool_symbol_closure(out, ir)


@settings(max_examples=80, deadline=5000)
@given(
    target_sheet=st.sampled_from(
        ["00_Global", "01_PinList", "02_SignalAttr", "03_DftModes", "04_DftPinMap", "05_IoBanks", "06_TimingModes"]
    ),
    row_offset=st.integers(min_value=0, max_value=25),
    col_offset=st.integers(min_value=0, max_value=35),
    bad_val=ADVERSARIAL_CELL_ST,
)
def test_invariant_adversarial_never_crashes_or_hangs(
    tmp_path_factory: Any,
    target_sheet: str,
    row_offset: int,
    col_offset: int,
    bad_val: str,
) -> None:
    """I1: injecting adversarial values into any cell never hangs or raises uncaught exceptions."""
    work = tmp_path_factory.mktemp("prop_adv")
    spec = _build_seed_spec(work / "adv.xlsx")
    wb = openpyxl.load_workbook(spec)
    ws = wb[target_sheet]
    r = 2 + (row_offset % max(1, ws.max_row - 1))
    c = 1 + (col_offset % max(1, ws.max_column))
    ws.cell(row=r, column=c, value=bad_val)
    wb.save(spec)
    wb.close()

    ir = parse_spec(spec, ASIC_TECH)
    res = lint_ir(ir)
    if not res.errors:
        out = work / "out"
        rtl_files = emit_rtl(ir, out)
        wrap_arts = emit_wrappers(ir, out)
        csr_files = emit_csr_rdl(ir, out)
        sw_arts = emit_sw(ir, out)
        pnr_files = emit_pnr(ir, out)
        sdc_arts = emit_sdc(ir, out)
        upf_file = emit_upf(ir, out)
        ver_arts = emit_verify(ir, out)
        pcb_files = emit_pkg_pcb(ir, out)
        html_file = emit_html(ir, out)
        emit_manifest(
            ir,
            out,
            rtl_files=rtl_files,
            wrappers_artifacts=wrap_arts,
            csr_rdl_files=csr_files,
            sw_artifacts=sw_arts,
            pnr_files=pnr_files,
            sdc_artifacts=sdc_arts,
            upf_file=upf_file,
            verify_artifacts=ver_arts,
            pkg_pcb_files=pcb_files,
            html_file=html_file,
        )
        for rdl_path in sorted(csr_files.values()):
            rdlc = RDLCompiler()
            rdlc.compile_file(str(rdl_path))
            rdlc.elaborate()
        _assert_cross_tool_symbol_closure(out, ir)


def _gen_bool_expr_strategy() -> st.SearchStrategy[str]:
    atoms = st.sampled_from(["a", "b", "c", "d", "1'b0", "1'b1", "'0", "'1", "2'h2"])
    return st.recursive(
        atoms,
        lambda children: st.one_of(
            children.map(lambda x: f"~({x})"),
            children.map(lambda x: f"!({x})"),
            children.map(lambda x: f"~~{x}"),
            children.map(lambda x: f"!~{x}"),
            st.tuples(children, st.sampled_from(["&", "&&", "|", "||", "^"]), children).map(
                lambda t: f"({t[0]} {t[1]} {t[2]})"
            ),
            st.tuples(children, st.sampled_from(["&", "&&", "|", "||", "^"]), children).map(
                lambda t: f"{t[0]} {t[1]} {t[2]}"
            ),
        ),
        max_leaves=6,
    )


def _ref_eval_ieee1800(expr: str, vals: dict[str, int]) -> bool:
    """Reference evaluator using Python precedence matching IEEE 1800 (|| < && < | < ^ < & < unary)."""
    toks = re.findall(r"\|\||&&|\d*'[bBdDhHoO][0-9a-fA-F_]+|'[01]|[()~!&|^]|[a-d]", expr)
    idx = 0

    def p_log_or() -> bool:
        nonlocal idx
        v = p_log_and()
        while idx < len(toks) and toks[idx] == "||":
            idx += 1
            r = p_log_and()
            v = v or r
        return v

    def p_log_and() -> bool:
        nonlocal idx
        v = p_bit_or()
        while idx < len(toks) and toks[idx] == "&&":
            idx += 1
            r = p_bit_or()
            v = v and r
        return v

    def p_bit_or() -> bool:
        nonlocal idx
        v = p_bit_xor()
        while idx < len(toks) and toks[idx] == "|":
            idx += 1
            r = p_bit_xor()
            v = v or r
        return v

    def p_bit_xor() -> bool:
        nonlocal idx
        v = p_bit_and()
        while idx < len(toks) and toks[idx] == "^":
            idx += 1
            r = p_bit_and()
            v = v != r
        return v

    def p_bit_and() -> bool:
        nonlocal idx
        v = p_unary()
        while idx < len(toks) and toks[idx] == "&":
            idx += 1
            r = p_unary()
            v = v and r
        return v

    def p_unary() -> bool:
        nonlocal idx
        if toks[idx] in ("~", "!"):
            idx += 1
            return not p_unary()
        if toks[idx] == "(":
            idx += 1
            v = p_log_or()
            idx += 1
            return v
        tok = toks[idx]
        idx += 1
        if "'" in tok:
            if tok in ("'0",):
                return False
            if tok in ("'1",):
                return True
            _, rhs = tok.split("'", 1)
            base_map = {"b": 2, "o": 8, "d": 10, "h": 16}
            return int(rhs[1:].replace("_", ""), base_map[rhs[0].lower()]) != 0
        return bool(vals[tok])

    return p_log_or()


@settings(max_examples=60, deadline=5000)
@given(
    expr=_gen_bool_expr_strategy(),
    vals=st.fixed_dictionaries({k: st.integers(min_value=0, max_value=1) for k in ("a", "b", "c", "d")}),
)
def test_invariant_bool_expr_evaluator_fuzz(expr: str, vals: dict[str, int]) -> None:
    """Fuzz eval_bool_expr against exact IEEE 1800 precedence reference evaluator."""
    got = eval_bool_expr(expr, vals)
    assert got is not None, f"eval_bool_expr returned None for valid expr '{expr}'"
    assert got is _ref_eval_ieee1800(expr, vals), f"Mismatch for expr='{expr}', vals={vals}"


@pytest.mark.skipif(detect_sim() is None, reason="No SV simulator installed")
def test_bool_expr_against_iverilog_oracle(tmp_path: Path) -> None:
    """Verify 50 seeded boolean expressions match real iverilog + vvp evaluation."""
    import random

    rng = random.Random(20261226)
    ops = ["&", "&&", "|", "||", "^"]
    atoms = [
        ("a", "a"),
        ("b", "b"),
        ("c", "c"),
        ("d", "d"),
        ("1'b0", "1'b0"),
        ("1'b1", "1'b1"),
        ("'0", "1'b0"),
        ("'1", "1'b1"),
    ]

    def _gen(depth: int) -> tuple[str, str]:
        if depth <= 0 or rng.random() < 0.35:
            return rng.choice(atoms)
        kind = rng.choice(["bin", "neg", "lneg", "dbl", "paren"])
        if kind == "neg":
            e, s = _gen(depth - 1)
            return f"~({e})", f"~({s})"
        if kind == "lneg":
            e, s = _gen(depth - 1)
            return f"!({e})", f"!({s})"
        if kind == "dbl":
            e, s = _gen(depth - 1)
            return f"~~({e})", f"~(~({s}))"
        op = rng.choice(ops)
        e1, s1 = _gen(depth - 1)
        e2, s2 = _gen(depth - 1)
        if kind == "paren":
            return f"({e1} {op} {e2})", f"({s1} {op} {s2})"
        return f"{e1} {op} {e2}", f"{s1} {op} {s2}"

    cases: list[tuple[str, str, dict[str, int]]] = []
    for _ in range(50):
        expr, sv_expr = _gen(3)
        vals = {k: rng.randint(0, 1) for k in ("a", "b", "c", "d")}
        cases.append((expr, sv_expr, vals))

    lines = [
        "`timescale 1ns/1ps",
        "module tb_oracle;",
        "  logic a, b, c, d;",
        "  initial begin",
    ]
    for idx, (expr, sv_expr, vals) in enumerate(cases):
        exp = 1 if eval_bool_expr(expr, vals) else 0
        lines.append(f"    a={vals['a']}; b={vals['b']}; c={vals['c']}; d={vals['d']}; #1;")
        lines.append(
            f'    if (({sv_expr}) !== 1\'b{exp}) $fatal(1, "ORACLE_MISMATCH idx={idx} expr={sv_expr} exp={exp}");'
        )
    lines.extend(['    $display("ORACLE_50_PASS");', "    $finish;", "  end", "endmodule"])

    tb = tmp_path / "tb_oracle.sv"
    tb.write_text("\n".join(lines), encoding="utf-8")
    rp = run_sv_sim([tb], "tb_oracle", tmp_path / "sim_oracle")
    assert rp.returncode == 0 and "ORACLE_50_PASS" in rp.stdout, rp.stdout + rp.stderr
