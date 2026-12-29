"""Unified intermediate representation (IR) for pinmux_gen v1.4."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from .utils import parse_bit_range

VALID_PAD_KINDS = frozenset({"DIGITAL", "ANA_MIXED", "ANA_CELL", "ANA_DIRECT", "PG", "BREAKER", "CORNER", "POC"})
VALID_SLEEP_MODES = frozenset({"NONE", "TIE0", "TIE1", "HIGHZ", "KEEP"})
VALID_DFT_ROLES = frozenset({"SCAN_CLK", "SCAN_RST", "SCAN_IN", "SCAN_OUT", "SCAN_BI", "MODE_ENTRY", "ANA_FORCE"})
VALID_SIGNAL_DIRS = frozenset({"I", "O", "IO"})
VALID_UNUSED_POLICIES = frozenset({"OE0_IE0_PULL_NONE", "OE0_IE0_KEEP_PULL", "FUNC_HOLD", "FUNC_KEEP"})
VALID_PKG_STYLES = frozenset({"wire_bond_single", "wire_bond_staggered", "flip_chip"})
VALID_DFT_BYPASS_GENS = frozenset({"rtl_mux", "port_hook"})
VALID_OE_POLS = frozenset({"high", "low"})
VALID_MULTI_SRC_MODES = frozenset({"REG_SEL", "PRI_ORDER"})
VALID_PORT_STYLES = frozenset({"expand", "pack"})
VALID_EDGE_SIDES = frozenset({"N", "S", "E", "W"})
VALID_CORNER_SIDES = frozenset({"NE", "NW", "SE", "SW"})
VALID_SIDES = VALID_EDGE_SIDES | VALID_CORNER_SIDES
VALID_RING_ROWS = frozenset({"OUTER", "INNER"})
VALID_RST_OVR = frozenset({"AUTO", "0", "1"})
VALID_UPF_VERSIONS = frozenset({"1.0", "2.1"})
VALID_PAD_ROLES = frozenset({"", "P", "N"})

# Tech-independent enums matching pinmux_pkg.sv
SLEEP_ENCODE: dict[str, int] = {
    "NONE": 0,
    "TIE0": 1,
    "TIE1": 2,
    "HIGHZ": 3,
    "KEEP": 4,
}
PULL_ENCODE: dict[str, int] = {
    "NONE": 0,
    "PU": 1,
    "PD": 2,
    "KEEPER": 3,
}
SLEW_ENCODE: dict[str, int] = {
    "SLOW": 0,
    "FAST": 1,
}


class GlobalConfig(BaseModel):
    """Parameters from Sheet 00_Global (validated by linter)."""

    chip_name: str = "soc_top"
    max_func_num: int = 8
    split_by_domain: bool = True
    split_by_side: bool = False
    pkg_style: str = "wire_bond_single"
    pg_in_rtl: bool = False
    dft_bypass_gen: str = "rtl_mux"
    default_oe_pol: str = "high"
    reg_addr_step: int = 4
    aon_domains: list[str] = Field(default_factory=lambda: ["AON", "PD_AON"])
    upf_version: str = "2.1"
    padring_inst: str = "u_padring"
    iso_ctrl_pattern: str = "pd_{domain_lower}_iso_en"


class StdCellCkmux(BaseModel):
    """Clock mux standard cell definition."""

    module: str
    ports: dict[str, str]
    dont_touch_synth: bool = True
    size_only_pnr: bool = True


class PhysCellDef(BaseModel):
    """Physical ring helper cell definition (PG/Corner/Breaker/POC)."""

    module: str | None = None
    module_ns: str | None = None
    module_ew: str | None = None
    kind: str
    supply_pins: list[str] = Field(default_factory=list)
    supply_roles: dict[str, Literal["core_vdd", "core_vss", "io_vdd", "io_vss"]] = Field(default_factory=dict)
    bank_net_drivers: dict[str, str] = Field(default_factory=dict)

    def resolve_module(self, side: str) -> str | None:
        if side in ("N", "S") and self.module_ns:
            return self.module_ns
        if side in ("E", "W") and self.module_ew:
            return self.module_ew
        return self.module


class IoCellDef(BaseModel):
    """Signal or analog IO cell definition."""

    module: str | None = None
    module_ns: str | None = None
    module_ew: str | None = None
    dual_pad: bool = False
    category: str
    voltages: list[str] = Field(default_factory=list)
    fail_safe: bool = False
    native_od: bool = False
    ibis_model: str | None = None
    supply_pins: dict[str, str] = Field(default_factory=dict)
    bank_net_sinks: dict[str, str] = Field(default_factory=dict)
    analog: dict[str, Any] = Field(default_factory=dict)
    ports: dict[str, Any] = Field(default_factory=dict)
    encode: dict[str, dict[str, str]] = Field(default_factory=dict)
    tie_offs: dict[str, str] = Field(default_factory=dict)

    def resolve_module(self, side: str) -> str | None:
        if side in ("N", "S") and self.module_ns:
            return self.module_ns
        if side in ("E", "W") and self.module_ew:
            return self.module_ew
        return self.module

    def model_post_init(self, __context: Any) -> None:
        for key, entry in self.ports.items():
            if key in ("pull_ports", "ds_ports"):
                if not isinstance(entry, list) or not all(isinstance(v, str) for v in entry):
                    raise ValueError(f"{key} must be a list of pin names")
            elif isinstance(entry, dict):
                width = entry.get("width", 1)
                if not isinstance(width, int) or isinstance(width, bool) or width < 1 or (key != "ds" and width != 1):
                    raise ValueError(f"Invalid port width for {key}: {width!r}")
                if entry.get("name") is not None and not isinstance(entry["name"], str):
                    raise ValueError(f"Invalid port name for {key}")
            elif entry is not None and not isinstance(entry, str):
                raise ValueError(f"Invalid port definition for {key}")

    def has_port_path(self, path: str) -> bool:
        """Check dotted path like 'ports.ds' or 'ports.pull_ports'."""
        if path.startswith("ports."):
            key = path.split(".", 1)[1]
            if key == "ds":
                return bool(self.port_name("ds")) or bool(self.ports.get("ds_ports"))
            val = self.ports.get(key)
            if isinstance(val, dict):
                return bool(val.get("name"))
            return bool(val)
        return False

    def port_name(self, key: str) -> str | None:
        entry = self.ports.get(key)
        if isinstance(entry, dict):
            return entry.get("name")
        if isinstance(entry, str):
            return entry
        return None

    def port_active(self, key: str) -> str:
        entry = self.ports.get(key)
        if isinstance(entry, dict):
            return str(entry.get("active", "high")).lower()
        return "high"

    def port_width(self, key: str) -> int:
        if key == "ds" and self.ports.get("ds_ports"):
            return len(self.ports["ds_ports"])
        entry = self.ports.get(key)
        if isinstance(entry, dict) and "width" in entry:
            return int(entry["width"])
        return 1


class TechConfig(BaseModel):
    """Parsed pad_tech_{asic,fpga}.yaml."""

    source_file: str = ""
    target: Literal["asic", "fpga"] = "asic"
    foundry: str = ""
    process: str = ""
    version: str = "1.2"
    fpga_analog_mode: Literal["stub", "omit"] = "stub"
    bump_cell: str = "BUMP"
    bump_origin_offset: tuple[float, float] = (0.0, 0.0)
    side_orient: dict[str, str] = Field(default_factory=dict)
    ckmux2: StdCellCkmux | None = None
    electrical_enums: dict[str, list[str]] = Field(default_factory=dict)
    phys_cells: dict[str, PhysCellDef] = Field(default_factory=dict)
    fillers: list[str] = Field(default_factory=list)
    io_cells: dict[str, IoCellDef] = Field(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        if len(self.bump_origin_offset) != 2 or not all(math.isfinite(v) for v in self.bump_origin_offset):
            raise ValueError(
                f"Invalid bump_origin_offset: {self.bump_origin_offset!r} (expected two finite numbers [dx, dy])"
            )


class RegFieldDef(BaseModel):
    """Field entry in reg_layout.yaml pad_reg_fields."""

    name: str
    bits: str
    sw: str = "rw"
    hw: str = "r"
    warl_require: str = ""
    rst_from: str = ""
    bind_enum: bool = False


class InMuxRegDef(BaseModel):
    """IN_MUX register layout configuration."""

    base_align: int = 0x100
    name_template: str = "IN_MUX_{signal_upper}"
    field_name: str = "SEL"


class ExternalCsrToolDef(BaseModel):
    """External CSR tool invocation contract."""

    export_format: str = "systemrdl"
    omitted_field_policy: Literal["omit", "ro_zero"] = "omit"
    csr_gen_path: str = ""
    cpuif: str = "apb4-flat"
    targets: str = "rtl,cheader,html,uvm"
    command: str = ""
    core_cfg_port_pattern: str = "cfg_{reg_lower}_{field_lower}"
    csr_hwif_expr: str = "hwif_out.{reg_lower}.{field_lower}.value"


class RegLayoutConfig(BaseModel):
    """Parsed reg_layout.yaml."""

    reg_width: int = 32
    addr_step: int = 4
    pad_reg_fields: list[RegFieldDef] = Field(default_factory=list)
    in_mux_reg: InMuxRegDef = Field(default_factory=InMuxRegDef)
    external_csr_tool: ExternalCsrToolDef = Field(default_factory=ExternalCsrToolDef)


def default_reg_layout() -> RegLayoutConfig:
    """Return the standard v1.2 11-field RegLayoutConfig (used when --reg-layout is omitted)."""
    return RegLayoutConfig(
        reg_width=32,
        addr_step=4,
        pad_reg_fields=[
            RegFieldDef(
                name="FUNC_SEL",
                bits="3:0",
                sw="rw",
                hw="r",
                warl_require="has_mux",
                rst_from="Rst_Func",
                bind_enum=True,
            ),
            RegFieldDef(name="PULL", bits="5:4", sw="rw", hw="r", warl_require="ports.pull_ports", rst_from="Rst_Pull"),
            RegFieldDef(name="DS", bits="8:6", sw="rw", hw="r", warl_require="ports.ds", rst_from="Rst_DS"),
            RegFieldDef(name="SMT", bits="9:9", sw="rw", hw="r", warl_require="ports.smt", rst_from="Rst_SMT"),
            RegFieldDef(name="SR", bits="10:10", sw="rw", hw="r", warl_require="ports.sr", rst_from="Rst_SR"),
            RegFieldDef(
                name="IE_OVR_EN", bits="11:11", sw="rw", hw="r", warl_require="ports.ie", rst_from="Rst_IE_OvrEn"
            ),
            RegFieldDef(
                name="IE_OVR_VAL", bits="12:12", sw="rw", hw="r", warl_require="ports.ie", rst_from="Rst_IE_OvrVal"
            ),
            RegFieldDef(
                name="OE_OVR_EN", bits="13:13", sw="rw", hw="r", warl_require="ports.oe", rst_from="Rst_OE_OvrEn"
            ),
            RegFieldDef(
                name="OE_OVR_VAL", bits="14:14", sw="rw", hw="r", warl_require="ports.oe", rst_from="Rst_OE_OvrVal"
            ),
            RegFieldDef(
                name="ANA_EN", bits="15:15", sw="rw", hw="r", warl_require="is_mixed_ana", rst_from="Rst_Ana_En"
            ),
            RegFieldDef(
                name="SLEEP_MODE", bits="18:16", sw="rw", hw="r", warl_require="has_sleep", rst_from="Sleep_Mode"
            ),
        ],
        in_mux_reg=InMuxRegDef(),
        external_csr_tool=ExternalCsrToolDef(),
    )


class IoBank(BaseModel):
    """Row from Sheet 05_IoBanks."""

    def supply_net(self, role: str) -> str:
        return {
            "io_vdd": self.io_supply_net,
            "io_vss": self.io_ground_net,
            "core_vdd": self.core_supply_net,
            "core_vss": self.core_ground_net,
        }[role]

    io_bank: str
    io_supply_net: str
    io_ground_net: str
    core_supply_net: str
    core_ground_net: str
    nominal_voltage: str
    max_sso_ratio: int | None = None
    vsel_ctrl: str = ""
    row_num: int = 0


class SignalAttr(BaseModel):
    """Row from Sheet 02_SignalAttr (expanded or exact)."""

    signal_name: str
    owner_ip: str = "misc"
    dir: str = "I"
    idle_val: int | None = None
    idle_val_raw: str = ""
    oe_pol: str | None = None
    is_clock: bool = False
    is_od: bool = False
    multi_src_mode: str = "REG_SEL"
    port_style: str = "expand"
    row_num: int = 0


class DftMode(BaseModel):
    """Row from Sheet 03_DftModes."""

    mode_name: str
    priority: int
    enable_expr: str
    unused_pad_policy: str
    force_ana_off: bool = True
    row_num: int = 0


class DftPinMap(BaseModel):
    """Row from Sheet 04_DftPinMap."""

    mode_name: str
    pad_name: str
    dft_role: str
    dft_sig: str = ""
    attr_override: dict[str, str] = Field(default_factory=dict)
    row_num: int = 0


class TimingScenarioEntry(BaseModel):
    """Row from Sheet 06_TimingModes."""

    scenario_name: str
    pad_name: str
    lock_func: str
    lock_inmux_pad: str = ""
    row_num: int = 0


class Pad(BaseModel):
    """Resolved pad object from Sheet 01_PinList."""

    ring_order: int
    row_num: int = 0
    pad_name: str
    pad_kind: str = "DIGITAL"
    ball_no: str = ""
    side: str = "N"
    ring_row: str = "OUTER"
    bump_coord: str = ""
    io_bank: str = ""
    power_domain: str = ""
    csr_group: str = ""
    io_voltage: str = ""
    ext_max_voltage: str = ""
    cell_type: str = ""
    reg_offset: int | None = None
    reg_offset_manual: bool = False
    rst_func_raw: str = ""
    rst_func_idx: int = 0
    rst_pull: str = "NONE"
    rst_ds: str = ""
    rst_smt: int = 0
    rst_smt_raw: str = ""
    rst_sr: str = "SLOW"
    rst_ie: str = "AUTO"
    rst_oe: str = "AUTO"
    sleep_mode: str = "NONE"
    hold_ctrl: str = ""
    iso_ctrl: str = ""
    analog_sig: str = ""
    rst_ana_en: int = 0
    rst_ana_en_raw: str = ""
    strap_sig: str = ""
    diff_pair: str = ""
    pad_role: str = ""
    signal_class: str = "GPIO"
    funcs: dict[int, str] = Field(default_factory=dict)
    # Derived properties
    has_mux: bool = False
    has_func: bool = False
    is_passthrough: bool = False
    has_csr: bool = False
    needs_soft_ret: bool = False
    is_dual_pad_secondary: bool = False
    dft_mappings: list[DftPinMap] = Field(default_factory=list)

    @property
    def is_signal_pad(self) -> bool:
        return self.pad_kind in ("DIGITAL", "ANA_MIXED")

    @property
    def is_analog_only(self) -> bool:
        return self.pad_kind in ("ANA_CELL", "ANA_DIRECT")

    @property
    def is_phys_pad(self) -> bool:
        return self.pad_kind in ("PG", "BREAKER", "CORNER", "POC")

    @property
    def reg_name(self) -> str:
        return self.pad_name.upper()

    @property
    def reg_lower(self) -> str:
        return self.pad_name.lower()

    @property
    def func_entries_sorted(self) -> list[tuple[int, str]]:
        return sorted(self.funcs.items(), key=lambda x: x[0])

    @property
    def active_func_entries(self) -> list[tuple[int, str]]:
        return [(idx, name) for idx, name in self.func_entries_sorted if name and name != "-"]


class InMuxSource(BaseModel):
    """Single source pad feeding a multi-source input signal."""

    sel_idx: int
    pad_name: str
    domain: str
    csr_group: str
    func_idx: int


class InMux(BaseModel):
    """Multi-source input mux definition."""

    signal_name: str
    owner_ip: str
    dir: str
    idle_val: int = 0
    is_clock: bool = False
    multi_src_mode: str = "REG_SEL"
    reg_name: str = ""
    csr_group: str = ""
    domain: str = ""
    reg_offset: int | None = None
    rst_sel_idx: int = 0
    sources: list[InMuxSource] = Field(default_factory=list)


class BankPocNet(BaseModel):
    """POC driver-to-sink closure info for one IO_Bank (and net suffix)."""

    io_bank: str
    driver_cell: str
    net_name: str
    sink_count: int
    driver_side: str = ""
    driver_pin: str = ""
    net_suffix: str = ""


class DomainInfo(BaseModel):
    """Aggregated info for a single Power_Domain."""

    name: str
    core_module: str
    dft_bypass_module: str
    csr_groups: list[str] = Field(default_factory=list)
    pad_count: int = 0
    in_mux_signals: list[str] = Field(default_factory=list)


class ClockPinInfo(BaseModel):
    """Clock pin index for manifest and SDC/PnR integration."""

    signal: str
    dir: str
    dft_mode: str | None = None
    dft_modes: list[str] = Field(default_factory=list)
    pads: list[dict[str, Any]] = Field(default_factory=list)


def check_field_warl(field: RegFieldDef, pad: Pad, tech: TechConfig) -> bool:
    """Single-source-of-truth WARL field eligibility check."""
    if field.name.upper() in ("IE_OVR_EN", "IE_OVR_VAL", "OE_OVR_EN", "OE_OVR_VAL", "ANA_EN") and any(
        dm.dft_role == "MODE_ENTRY" for dm in pad.dft_mappings
    ):
        return False
    req = field.warl_require.strip()
    if not req:
        return True
    if req == "has_mux":
        return pad.has_mux
    if req == "is_mixed_ana":
        return pad.pad_kind == "ANA_MIXED"
    if req == "has_sleep":
        return pad.sleep_mode != "NONE" or bool(pad.hold_ctrl)
    if req.startswith("ports."):
        cell_def = tech.io_cells.get(pad.cell_type)
        return bool(cell_def and cell_def.has_port_path(req))
    return True


def get_reg_field_width(reg_layout: RegLayoutConfig, field_name: str, default: int = 4) -> int:
    """Read configured bit width of a named pad_reg_fields entry safely."""
    target = field_name.upper()
    for f in reg_layout.pad_reg_fields:
        if f.name.upper() == target:
            try:
                msb, lsb = parse_bit_range(f.bits)
            except ValueError:
                return default
            if msb < lsb or lsb < 0:
                return default
            return msb - lsb + 1
    return default


def get_effective_field_width(field: RegFieldDef, pad: Pad, tech: TechConfig) -> int:
    """Compute effective CSR bit width (narrowing DS to cell port_width when applicable)."""
    try:
        msb, lsb = parse_bit_range(field.bits)
    except ValueError:
        return 1
    if msb < lsb or lsb < 0:
        return 1
    width = msb - lsb + 1
    if field.rst_from == "Rst_DS":
        cell_def = tech.io_cells.get(pad.cell_type)
        if cell_def and cell_def.has_port_path("ports.ds"):
            return max(1, min(width, cell_def.port_width("ds")))
    return width


class PinmuxIR(BaseModel):
    """Top-level unified IR model."""

    spec_file: str = ""
    spec_sha256: str = ""
    pkg_variant: str = ""
    input_hashes: dict[str, str] = Field(default_factory=dict)
    global_cfg: GlobalConfig = Field(default_factory=GlobalConfig)
    tech: TechConfig = Field(default_factory=TechConfig)
    csr_tech: TechConfig | None = None
    reg_layout: RegLayoutConfig = Field(default_factory=default_reg_layout)
    io_banks: dict[str, IoBank] = Field(default_factory=dict)
    signal_attrs_raw: list[SignalAttr] = Field(default_factory=list)
    signal_attrs: dict[str, SignalAttr] = Field(default_factory=dict)
    dft_modes: list[DftMode] = Field(default_factory=list)
    dft_pin_maps: list[DftPinMap] = Field(default_factory=list)
    timing_scenarios: list[TimingScenarioEntry] = Field(default_factory=list)
    pads: list[Pad] = Field(default_factory=list)
    in_muxes: dict[str, InMux] = Field(default_factory=dict)
    bank_poc_nets: dict[str, BankPocNet] = Field(default_factory=dict)
    bank_poc_nets_all: dict[str, list[BankPocNet]] = Field(default_factory=dict)
    poc_drivers_raw: dict[tuple[str, str], list[Pad]] = Field(default_factory=dict)
    domains: list[DomainInfo] = Field(default_factory=list)
    clock_pins: list[ClockPinInfo] = Field(default_factory=list)
    has_soft_ret_aon: bool = False
    parse_errors: list[tuple[str, str, str]] = Field(default_factory=list)

    _pad_map: dict[str, Pad] = PrivateAttr(default_factory=dict)

    def model_post_init(self, __context: Any) -> None:
        self._pad_map = {p.pad_name: p for p in self.pads}

    @property
    def effective_csr_tech(self) -> TechConfig:
        return self.csr_tech if self.csr_tech is not None else self.tech

    def get_pad(self, pad_name: str) -> Pad | None:
        if len(self._pad_map) != len(self.pads):
            self._pad_map = {p.pad_name: p for p in self.pads}
        return self._pad_map.get(pad_name)

    def get_csr_groups(self) -> list[str]:
        groups = {p.csr_group for p in self.pads if p.has_csr and p.csr_group}
        groups |= {m.csr_group for m in self.in_muxes.values() if m.multi_src_mode == "REG_SEL" and m.csr_group}
        return sorted(groups)

    def get_domain_pads(self, domain: str) -> list[Pad]:
        if not self.global_cfg.split_by_domain and domain == "ALL":
            return [p for p in self.pads if p.is_signal_pad and not p.is_dual_pad_secondary]
        return [p for p in self.pads if p.is_signal_pad and not p.is_dual_pad_secondary and p.power_domain == domain]

    def get_group_pads(self, csr_group: str) -> list[Pad]:
        return sorted(
            [p for p in self.pads if p.has_csr and p.csr_group == csr_group],
            key=lambda p: (p.reg_offset if p.reg_offset is not None else 0, p.pad_name),
        )

    def get_group_in_muxes(self, csr_group: str) -> list[InMux]:
        return sorted(
            [m for m in self.in_muxes.values() if m.csr_group == csr_group and m.multi_src_mode == "REG_SEL"],
            key=lambda m: (m.reg_offset if m.reg_offset is not None else 0, m.signal_name),
        )

    def get_dft_modes_sorted(self) -> list[DftMode]:
        return sorted(self.dft_modes, key=lambda m: (-m.priority, m.mode_name))

    def get_scenarios(self) -> dict[str, list[TimingScenarioEntry]]:
        out: dict[str, list[TimingScenarioEntry]] = {}
        for entry in self.timing_scenarios:
            out.setdefault(entry.scenario_name, []).append(entry)
        return dict(sorted(out.items()))

    def pad_warl_fields(self, pad: Pad) -> list[tuple[str, int]]:
        """Return list of (field_lower, effective_width) present in CSR for pad."""
        csr_tech = self.effective_csr_tech
        out: list[tuple[str, int]] = []
        for f in self.reg_layout.pad_reg_fields:
            if check_field_warl(f, pad, csr_tech):
                out.append((f.name.lower(), get_effective_field_width(f, pad, csr_tech)))
        return out

    def to_snapshot_dict(self) -> dict[str, Any]:
        """Serialize IR deterministically for pinmux_spec.snapshot.yaml."""
        snap: dict[str, Any] = {
            "spec_sha256": self.spec_sha256,
            "target": self.tech.target,
            "global": self.global_cfg.model_dump(),
            "io_banks": {k: v.model_dump(exclude={"row_num"}) for k, v in sorted(self.io_banks.items())},
            "signal_attrs": {
                k: v.model_dump(exclude={"row_num", "idle_val_raw"}) for k, v in sorted(self.signal_attrs.items())
            },
            "dft_modes": [m.model_dump(exclude={"row_num"}) for m in self.get_dft_modes_sorted()],
            "dft_pin_maps": [
                m.model_dump(exclude={"row_num"})
                for m in sorted(self.dft_pin_maps, key=lambda x: (x.mode_name, x.pad_name))
            ],
            "timing_scenarios": [
                t.model_dump(exclude={"row_num"})
                for t in sorted(self.timing_scenarios, key=lambda x: (x.scenario_name, x.pad_name))
            ],
            "pads": [
                p.model_dump(exclude={"row_num", "dft_mappings", "rst_smt_raw", "rst_ana_en_raw"})
                for p in sorted(self.pads, key=lambda x: (x.ring_order, x.pad_name))
            ],
            "in_muxes": {k: v.model_dump() for k, v in sorted(self.in_muxes.items())},
        }
        if self.pkg_variant:
            snap["pkg_variant"] = self.pkg_variant
        return snap
