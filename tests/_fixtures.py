"""Shared test spec builders."""

from __future__ import annotations

from pathlib import Path

import openpyxl

from pinmux_gen.template_gen import (
    DFT_MODES_COLS,
    DFT_PINMAP_COLS,
    IO_BANKS_COLS,
    PINLIST_COLS,
    SIGNAL_ATTR_COLS,
    TIMING_COLS,
)


def build_320pin_soc_spec(path: Path) -> Path:
    """Synthesize a deterministic 320+ pin SoC spec covering banks, domains, packs, IN_MUX, clocks, OD, analog, DFT."""
    wb = openpyxl.Workbook()
    ws_g = wb.active
    ws_g.title = "00_Global"
    ws_g.append(["Key", "Value", "Description"])
    for k, v in [
        ("chip_name", "scale320_soc"),
        ("max_func_num", 8),
        ("split_by_domain", "true"),
        ("split_by_side", "false"),
        ("pkg_style", "wire_bond_single"),
        ("pg_in_rtl", "true"),
        ("dft_bypass_gen", "rtl_mux"),
        ("default_oe_pol", "high"),
        ("reg_addr_step", "0x4"),
        ("aon_domains", "AON,PD_AON"),
        ("upf_version", "2.1"),
        ("padring_inst", "u_padring"),
    ]:
        ws_g.append([k, v, ""])

    ws_b = wb.create_sheet("05_IoBanks")
    ws_b.append(IO_BANKS_COLS)
    ws_b.append(["BANK_AON_1V8", "VDDIO_AON", "VSSIO_AON", "VDD_AON", "VSS", "1.8V", 24])
    ws_b.append(["BANK_MAIN_1V8", "VDDIO_MAIN", "VSSIO_MAIN", "VDD_MAIN", "VSS", "1.8V", 24])
    ws_b.append(["BANK_MEDIA_1V8", "VDDIO_MEDIA", "VSSIO_MEDIA", "VDD_MEDIA", "VSS", "1.8V", 24])
    ws_b.append(["BANK_ANA_1V8", "AVDD18", "AVSS", "VDD_MAIN", "VSS", "1.8V", 24])

    ws_s = wb.create_sheet("02_SignalAttr")
    ws_s.append(SIGNAL_ATTR_COLS)
    # 4 x 32-bit packed GPIO buses
    for b in range(4):
        ws_s.append([f"GPIO{b}[*]", f"gpio{b}", "IO", 0, "high", "N", "N", "REG_SEL", "pack"])
    # 8 multi-source IN_MUX signals (mix of REG_SEL & PRI_ORDER)
    for i in range(8):
        mode = "REG_SEL" if i < 5 else "PRI_ORDER"
        ws_s.append([f"INMUX_SIG_{i}", "periph", "I", 1 if (i % 2 == 0) else 0, "high", "N", "N", mode, "expand"])
    # 6 muxed clock outputs & 3 multi-source clock inputs
    for i in range(6):
        ws_s.append([f"CLK_OUT_{i}", "crg", "O", "", "high", "Y", "N", "REG_SEL", "expand"])
    for i in range(3):
        ws_s.append([f"CLK_IN_{i}", "crg", "I", 0, "high", "Y", "N", "REG_SEL", "expand"])
    # 16 OD signals (8 native + 8 virtual)
    for i in range(16):
        ws_s.append([f"I2C{i}_SDA", f"i2c{i}", "IO", 1, "high", "N", "Y", "REG_SEL", "expand"])
    # Misc single-purpose / strap / nc signals
    ws_s.append(["ALT_SIG[*]", "misc", "IO", 0, "high", "N", "N", "REG_SEL", "expand"])
    ws_s.append(["BOOT_MODE_EN", "sys", "I", 0, "high", "N", "N", "REG_SEL", "expand"])

    ws_dm = wb.create_sheet("03_DftModes")
    ws_dm.append(DFT_MODES_COLS)
    ws_dm.append(["IDDQ", 100, "dft_iddq_mode", "OE0_IE0_PULL_NONE", "Y"])
    ws_dm.append(["SCAN", 80, "dft_scan_mode & ~scan_dis", "OE0_IE0_KEEP_PULL", "Y"])
    ws_dm.append(["BIST", 70, "dft_bist_mode", "OE0_IE0_KEEP_PULL", "Y"])
    ws_dm.append(["ATB", 60, "dft_atb_mode", "FUNC_KEEP", "N"])
    ws_dm.append(["JTAG_DBG", 40, "jtag_en", "FUNC_HOLD", "N"])

    ws_dp = wb.create_sheet("04_DftPinMap")
    ws_dp.append(DFT_PINMAP_COLS)
    for mode in ("IDDQ", "SCAN", "BIST", "ATB", "JTAG_DBG"):
        ws_dp.append([mode, "PAD_MODE_EN", "MODE_ENTRY", "mode_en_pin", ""])
    ws_dp.append(["SCAN", "PAD_MSP_0", "SCAN_CLK", "dft_scan_clk", ""])
    ws_dp.append(["SCAN", "PAD_MSP_1", "SCAN_RST", "dft_scan_rst_n", ""])
    ws_dp.append(["SCAN", "PAD_MSP_2", "SCAN_IN", "dft_scan_in0", ""])
    ws_dp.append(["SCAN", "PAD_MSP_3", "SCAN_OUT", "dft_scan_out0", ""])
    ws_dp.append(["SCAN", "PAD_MSP_4", "SCAN_BI", "dft_scan_bi0", ""])
    ws_dp.append(["ATB", "PAD_ASW_0", "ANA_FORCE", "", ""])

    ws_tm = wb.create_sheet("06_TimingModes")
    ws_tm.append(TIMING_COLS)

    ws_p = wb.create_sheet("01_PinList")
    ws_p.append(PINLIST_COLS)

    order = 1
    ball_idx = 1

    def _next_ball(prefix: str = "B") -> str:
        nonlocal ball_idx
        b = f"{prefix}{ball_idx}"
        ball_idx += 1
        return b

    def _add(
        name: str,
        kind: str,
        side: str,
        bank: str,
        domain: str,
        csr_grp: str,
        cell: str,
        ball: str = "",
        rst_func: object = "0",
        pull: str = "PD",
        ds: str = "4mA",
        sleep: str = "NONE",
        hold: str = "",
        ana_sig: str = "",
        strap: str = "",
        diff: str = "",
        rst_ie: object = "AUTO",
        rst_oe: object = "AUTO",
        funcs: list[str] | None = None,
    ) -> None:
        nonlocal order
        f = (funcs or []) + [""] * 8
        ws_p.append(
            [
                order,
                name,
                kind,
                ball,
                side,
                "OUTER",
                "",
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
                0 if kind == "ANA_MIXED" else "",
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
        )
        order += 1

    def _add_pg_pairs(side: str, bank: str, pairs: int, tag: str) -> None:
        for i in range(pairs):
            _add(f"PAD_VDD_{tag}_{i}", "PG", side, bank, "", "", "VDDIO_1V8", ball=_next_ball("P"), pull="", ds="")
            _add(f"PAD_VSS_{tag}_{i}", "PG", side, bank, "", "", "VSSIO_1V8", ball=_next_ball("G"), pull="", ds="")

    # ---- Side N: BANK_AON_1V8 (PD_AON: AON_SYS, AON_WKUP) ----
    _add("PAD_CNW", "CORNER", "NW", "BANK_AON_1V8", "", "", "CORNER", pull="", ds="")
    _add_pg_pairs("N", "BANK_AON_1V8", 4, "AON")
    _add("PAD_POC_AON", "POC", "N", "BANK_AON_1V8", "", "", "POC_1V8", pull="", ds="")
    _add(
        "PAD_MODE_EN",
        "DIGITAL",
        "N",
        "BANK_AON_1V8",
        "PD_AON",
        "AON_SYS",
        "GPIO_1V8_BI",
        ball=_next_ball(),
        rst_ie="1",
        rst_oe="0",
        funcs=["BOOT_MODE_EN"],
    )
    # 8 Strap pads in AON_SYS
    for i in range(8):
        _add(
            f"PAD_STRAP_{i}",
            "DIGITAL",
            "N",
            "BANK_AON_1V8",
            "PD_AON",
            "AON_SYS",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            rst_ie="1",
            rst_oe="0",
            strap=f"strap_cfg_{i}",
            funcs=[f"ALT_SIG[{i}]"],
        )
    # 32-bit pack GPIO0 in AON_WKUP
    for i in range(32):
        _add(
            f"PAD_G0_{i}",
            "DIGITAL",
            "N",
            "BANK_AON_1V8",
            "PD_AON",
            "AON_WKUP",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            funcs=[f"GPIO0[{i}]"],
        )
    _add("PAD_CNE", "CORNER", "NE", "BANK_AON_1V8", "", "", "CORNER", pull="", ds="")

    # ---- Side E: BANK_MAIN_1V8 (PD_MAIN: MAIN_SEC, MAIN_NS) ----
    _add("PAD_BRK_E", "BREAKER", "E", "BANK_MAIN_1V8", "", "", "BREAKER", pull="", ds="")
    _add_pg_pairs("E", "BANK_MAIN_1V8", 8, "MAIN")
    _add("PAD_POC_MAIN", "POC", "E", "BANK_MAIN_1V8", "", "", "POC_1V8", pull="", ds="")
    # 64 pack pads: GPIO1[0..31] in MAIN_SEC, GPIO2[0..31] in MAIN_NS
    for i in range(32):
        _add(
            f"PAD_G1_{i}",
            "DIGITAL",
            "E",
            "BANK_MAIN_1V8",
            "PD_MAIN",
            "MAIN_SEC",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=[f"GPIO1[{i}]"],
        )
    for i in range(32):
        _add(
            f"PAD_G2_{i}",
            "DIGITAL",
            "E",
            "BANK_MAIN_1V8",
            "PD_MAIN",
            "MAIN_NS",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=[f"GPIO2[{i}]"],
        )
    # 8 multi-source IN_MUX (3 sources each = 24 pads) in MAIN_NS
    alt_idx = 8
    for im_i in range(8):
        for s_i in range(3):
            pname = f"PAD_IM{im_i}_S{s_i}"
            _add(
                pname,
                "DIGITAL",
                "E",
                "BANK_MAIN_1V8",
                "PD_MAIN",
                "MAIN_NS",
                "GPIO_1V8_BI",
                ball=_next_ball(),
                sleep="HIGHZ",
                hold="main_pad_hold",
                funcs=[f"ALT_SIG[{alt_idx}]", f"INMUX_SIG_{im_i}"],
            )
            alt_idx += 1
            if im_i == 0 and s_i == 1:
                ws_tm.append(["scen_inmux", pname, f"INMUX_SIG_{im_i}", ""])
    ws_tm.append(["scen_main", "PAD_IM0_S0", "INMUX_SIG_0", "PAD_IM0_S1"])

    # 6 muxed clock outputs in MAIN_SEC
    for i in range(6):
        _add(
            f"PAD_COUT_{i}",
            "DIGITAL",
            "E",
            "BANK_MAIN_1V8",
            "PD_MAIN",
            "MAIN_SEC",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            sleep="TIE0",
            hold="main_pad_hold",
            funcs=[f"ALT_SIG[{alt_idx}]", f"CLK_OUT_{i}"],
        )
        alt_idx += 1
    ws_tm.append(["scen_clk", "PAD_COUT_0", "CLK_OUT_0", ""])

    # 3 multi-source clock inputs (2 sources each = 6 pads) in MAIN_SEC
    for i in range(3):
        for s_i in range(2):
            _add(
                f"PAD_CIN{i}_S{s_i}",
                "DIGITAL",
                "E",
                "BANK_MAIN_1V8",
                "PD_MAIN",
                "MAIN_SEC",
                "GPIO_1V8_BI",
                ball=_next_ball(),
                sleep="HIGHZ",
                hold="main_pad_hold",
                funcs=[f"ALT_SIG[{alt_idx}]", f"CLK_IN_{i}"],
            )
            alt_idx += 1

    # 16 I2C OD pads: 8 native OD (soft-ret KEEP) + 8 native OD on BANK_MAIN_1V8
    for i in range(8):
        _add(
            f"PAD_I2C_NAT_{i}",
            "DIGITAL",
            "E",
            "BANK_MAIN_1V8",
            "PD_MAIN",
            "MAIN_NS",
            "I2C_1V8_FS",
            ball=_next_ball(),
            sleep="KEEP",
            hold="main_pad_hold",
            funcs=[f"I2C{i}_SDA"],
        )
    for i in range(8, 16):
        _add(
            f"PAD_I2C_VIRT_{i}",
            "DIGITAL",
            "E",
            "BANK_MAIN_1V8",
            "PD_MAIN",
            "MAIN_NS",
            "I2C_1V8_FS",
            ball=_next_ball(),
            sleep="HIGHZ",
            hold="main_pad_hold",
            funcs=[f"I2C{i}_SDA"],
        )
    # 6 unbonded NC pads
    for i in range(6):
        _add(
            f"PAD_NC_{i}",
            "DIGITAL",
            "E",
            "BANK_MAIN_1V8",
            "PD_MAIN",
            "MAIN_NS",
            "GPIO_1V8_BI",
            ball="NC",
            pull="PD",
            sleep="HIGHZ",
            hold="main_pad_hold",
            rst_ie="0",
            funcs=[f"ALT_SIG[{alt_idx}]"],
        )
        alt_idx += 1
    _add("PAD_CSE", "CORNER", "SE", "BANK_MAIN_1V8", "", "", "CORNER", pull="", ds="")

    # ---- Side S: BANK_MEDIA_1V8 (PD_MEDIA: MEDIA_CTRL) ----
    _add("PAD_BRK_S", "BREAKER", "S", "BANK_MEDIA_1V8", "", "", "BREAKER", pull="", ds="")
    _add_pg_pairs("S", "BANK_MEDIA_1V8", 8, "MEDIA")
    _add("PAD_POC_MEDIA", "POC", "S", "BANK_MEDIA_1V8", "", "", "POC_1V8", pull="", ds="")
    # 32-bit pack GPIO3 + 4 extra soft-ret pads (total 12 soft-ret) + 40 spare digital pads to exceed 320
    for i in range(32):
        _add(
            f"PAD_G3_{i}",
            "DIGITAL",
            "S",
            "BANK_MEDIA_1V8",
            "PD_MEDIA",
            "MEDIA_CTRL",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            sleep="HIGHZ",
            hold="media_pad_hold",
            funcs=[f"GPIO3[{i}]"],
        )
    for i in range(4):
        _add(
            f"PAD_MRET_{i}",
            "DIGITAL",
            "S",
            "BANK_MEDIA_1V8",
            "PD_MEDIA",
            "MEDIA_CTRL",
            "I2C_1V8_FS",
            ball=_next_ball(),
            sleep="KEEP",
            hold="media_pad_hold",
            funcs=[f"ALT_SIG[{alt_idx}]"],
        )
        alt_idx += 1
    for i in range(40):
        _add(
            f"PAD_MSP_{i}",
            "DIGITAL",
            "S",
            "BANK_MEDIA_1V8",
            "PD_MEDIA",
            "MEDIA_CTRL",
            "GPIO_1V8_BI",
            ball=_next_ball(),
            sleep="HIGHZ",
            hold="media_pad_hold",
            funcs=[f"ALT_SIG[{alt_idx}]"],
        )
        alt_idx += 1
    _add("PAD_CSW", "CORNER", "SW", "BANK_MEDIA_1V8", "", "", "CORNER", pull="", ds="")

    # ---- Side W: BANK_ANA_1V8 (8 ANA_MIXED + 8 ANA_CELL + 8 ANA_DIRECT with 4 diff pairs) ----
    _add("PAD_BRK_W", "BREAKER", "W", "BANK_ANA_1V8", "", "", "BREAKER", pull="", ds="")
    _add_pg_pairs("W", "BANK_ANA_1V8", 4, "ANA")
    _add("PAD_POC_ANA", "POC", "W", "BANK_ANA_1V8", "", "", "POC_1V8", pull="", ds="")
    for i in range(4):
        _add(
            f"PAD_ASW_{i}",
            "ANA_MIXED",
            "W",
            "BANK_ANA_1V8",
            "PD_MAIN",
            "MAIN_NS",
            "GPIO_ANA_SW_1V8",
            ball=_next_ball("A"),
            sleep="HIGHZ",
            hold="main_pad_hold",
            ana_sig=f"ana_sw_{i}",
            funcs=[f"ALT_SIG[{alt_idx}]"],
        )
        alt_idx += 1
    for i in range(4):
        _add(
            f"PAD_ATAP_{i}",
            "ANA_MIXED",
            "W",
            "BANK_ANA_1V8",
            "PD_MAIN",
            "MAIN_NS",
            "GPIO_ANA_TAP_1V8",
            ball=_next_ball("A"),
            sleep="HIGHZ",
            hold="main_pad_hold",
            ana_sig=f"ana_tap_{i}",
            funcs=[f"ALT_SIG[{alt_idx}]"],
        )
        alt_idx += 1
    for i in range(8):
        _add(
            f"PAD_AONLY_{i}",
            "ANA_CELL",
            "W",
            "BANK_ANA_1V8",
            "",
            "",
            "PAD_ANA_ONLY_1V8",
            ball=_next_ball("A"),
            pull="",
            ds="",
            ana_sig=f"ana_only_{i}",
        )
    for i in range(4):
        _add(
            f"PAD_DP_{i}",
            "ANA_DIRECT",
            "W",
            "BANK_ANA_1V8",
            "",
            "",
            "HARD_MACRO_BYPASS",
            ball=_next_ball("D"),
            pull="",
            ds="",
            ana_sig=f"hs_dp_{i}",
            diff=f"HS_DIFF_{i}",
        )
        _add(
            f"PAD_DM_{i}",
            "ANA_DIRECT",
            "W",
            "BANK_ANA_1V8",
            "",
            "",
            "HARD_MACRO_BYPASS",
            ball=_next_ball("D"),
            pull="",
            ds="",
            ana_sig=f"hs_dm_{i}",
            diff=f"HS_DIFF_{i}",
        )

    # Closing breaker back to BANK_AON_1V8
    _add("PAD_BRK_N_CLOSE", "BREAKER", "W", "BANK_AON_1V8", "", "", "BREAKER", pull="", ds="")

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()
    return path
