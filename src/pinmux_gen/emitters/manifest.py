"""Top-level integration contract emitter: pinmux_manifest.yaml (v1.4 schema)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .. import __version__
from ..elaborator import ElaboratedDesign, ensure_elaborated
from ..ir import PinmuxIR
from ..publication import SNAPSHOT, source_digest
from ..utils import sha256_file, signal_to_port_base, to_sv_ident, write_text_file
from .sdc import SDC_DIALECTS, SDC_STRIP_MARKERS, SDC_SUBST_VARS
from .upf import UPF_STRIP_MARKERS, UPF_SUBST_VARS, collect_upf_contract

_BUS_IDX_RE = re.compile(r"^([A-Za-z0-9_]+)\[(\d+)\]$")


def _ip_ports_for_signal(sig_name: str, direction: str, port_style: str) -> list[str]:
    if port_style == "pack":
        m = _BUS_IDX_RE.match(sig_name)
        if m:
            base = f"pin_{to_sv_ident(m.group(1))}"
            idx = m.group(2)
            if direction == "O":
                return [f"{base}_o[{idx}]"]
            if direction == "I":
                return [f"{base}_i[{idx}]"]
            return [f"{base}_o[{idx}]", f"{base}_i[{idx}]", f"{base}_oe[{idx}]"]
    base = signal_to_port_base(sig_name)
    if direction == "O":
        return [f"{base}_o"]
    if direction == "I":
        return [f"{base}_i"]
    return [f"{base}_o", f"{base}_i", f"{base}_oe"]


def emit_manifest(
    target: ElaboratedDesign | PinmuxIR,
    out_dir: str | Path,
    *,
    active_targets: set[str] | None = None,
    rtl_files: list[Path] | None = None,
    csr_rdl_files: dict[str, Path] | None = None,
    pnr_files: list[Path] | None = None,
    sdc_artifacts: dict[str, Any] | None = None,
    upf_file: Path | None = None,
    verify_artifacts: dict[str, Any] | None = None,
    pkg_pcb_files: list[Path] | None = None,
    html_file: Path | None = None,
    wrappers_artifacts: dict[str, Any] | None = None,
    sw_artifacts: dict[str, str] | None = None,
) -> Path:
    """Emit out/manifest/pinmux_manifest.yaml matching spec.md §9 (only real generated artifacts)."""
    design = ensure_elaborated(target)
    ir = design.ir
    out_root = Path(out_dir)
    out_root_res = out_root.resolve()
    path = out_root / design.symbols.artifact_paths["manifest"]
    path.parent.mkdir(parents=True, exist_ok=True)

    def _rel(f: Path) -> str:
        return f.resolve().relative_to(out_root_res).as_posix()

    signal_to_pads: dict[str, Any] = {}
    for sig_name in sorted(ir.signal_attrs.keys()):
        attr = ir.signal_attrs[sig_name]
        ip_ports = _ip_ports_for_signal(sig_name, attr.dir, attr.port_style)

        mappings: list[dict[str, Any]] = []
        for p in ir.pads:
            if not p.is_signal_pad:
                continue
            for f_idx, f_sig in p.active_func_entries:
                if f_sig == sig_name:
                    mappings.append(
                        {
                            "pad_name": p.pad_name,
                            "domain": p.power_domain,
                            "csr_group": p.csr_group,
                            "func_idx": f_idx,
                            "io_bank": p.io_bank,
                        }
                    )
        if not mappings:
            continue
        entry: dict[str, Any] = {
            "owner_ip": attr.owner_ip,
            "dir": attr.dir,
            "ip_ports": ip_ports,
            "is_clock": attr.is_clock,
            "is_od": attr.is_od,
        }
        if attr.idle_val is not None:
            entry["idle_val"] = attr.idle_val
        if sig_name in ir.in_muxes:
            im = ir.in_muxes[sig_name]
            if im.multi_src_mode == "REG_SEL":
                entry["in_mux_reg"] = im.reg_name
            else:
                entry["in_mux_mode"] = im.multi_src_mode
        entry["mappings"] = mappings
        signal_to_pads[sig_name] = entry

    analog_connections: list[dict[str, Any]] = []
    for p in ir.pads:
        if p.pad_kind in ("ANA_DIRECT", "ANA_MIXED", "ANA_CELL") and not p.is_dual_pad_secondary:
            rp_a = design.pad_by_name[p.pad_name]
            ac: dict[str, Any] = {
                "pad_name": p.pad_name,
                "pad_kind": p.pad_kind,
                "analog_sig": p.analog_sig,
                "io_bank": p.io_bank,
            }
            if p.diff_pair:
                ac["diff_pair"] = p.diff_pair
            if rp_a.dual_pad_partner:
                ac["dual_pad_partner"] = rp_a.dual_pad_partner
            if p.pad_kind == "ANA_MIXED":
                ac["ana_en_domain"] = p.power_domain
                ac["rst_ana_en"] = p.rst_ana_en
            analog_connections.append(ac)

    targets = (
        active_targets
        if active_targets is not None
        else {"rtl", "csr", "pnr", "sdc", "upf", "verify", "pkg_pcb", "html", "wrappers", "sw"}
    )
    artifacts: dict[str, Any] = {}

    if "rtl" in targets and rtl_files:
        artifacts["rtl"] = [_rel(f) for f in sorted(rtl_files)]

    if "csr" in targets and csr_rdl_files:
        artifacts["csr_rdl"] = {grp: f"csr/{rpath.name}" for grp, rpath in sorted(csr_rdl_files.items())}

    if "sdc" in targets and sdc_artifacts:
        artifacts["sdc"] = {
            "hier_prefix_var": "PINMUX_HIER_PREFIX",
            "padring_inst_var": "PINMUX_PADRING_INST",
            "subst_vars": dict(SDC_SUBST_VARS),
            "strip_markers": dict(SDC_STRIP_MARKERS),
            "dialects": list(SDC_DIALECTS),
            **sdc_artifacts,
        }

    if "upf" in targets and upf_file is not None:
        artifacts["upf"] = {
            "fragment": _rel(upf_file),
            "version": ir.global_cfg.upf_version,
            "hier_prefix_var": UPF_SUBST_VARS["hier_prefix"],
            "padring_inst_var": UPF_SUBST_VARS["padring_inst"],
            "skip_phy_ports_var": UPF_SUBST_VARS["skip_phy_ports"],
            "subst_vars": dict(UPF_SUBST_VARS),
            "strip_markers": {k: list(v) for k, v in UPF_STRIP_MARKERS.items()},
        }

    if "pnr" in targets and pnr_files:
        pnr_map: dict[str, str] = {}
        for f in sorted(pnr_files):
            rel = _rel(f)
            if f.name in ("chip.io", "innovus_bump.tcl"):
                pnr_map["innovus"] = rel
            elif f.name == "innovus_check.tcl":
                pnr_map["required_innovus_check"] = rel
            elif f.name == "icc2_io_place.tcl":
                pnr_map["icc2"] = rel
            elif f.name == "pinmux_preserve_snps.tcl":
                pnr_map["preserve_snps"] = rel
            elif f.name == "pinmux_preserve_cdns.tcl":
                pnr_map["preserve_cdns"] = rel
        artifacts["pnr"] = pnr_map

    if "verify" in targets and verify_artifacts:
        artifacts["verify"] = verify_artifacts

    if "pkg_pcb" in targets and pkg_pcb_files:
        artifacts["pkg_pcb"] = [_rel(f) for f in sorted(pkg_pcb_files)]

    if "html" in targets and html_file is not None:
        artifacts["html"] = {"viewer": _rel(html_file)}

    if "wrappers" in targets and wrappers_artifacts:
        artifacts["wrappers"] = wrappers_artifacts

    if "sw" in targets and sw_artifacts:
        artifacts["sw"] = sw_artifacts

    meta: dict[str, Any] = {
        "chip_name": ir.global_cfg.chip_name,
        "target": ir.tech.target,
        "pkg_style": ir.global_cfg.pkg_style,
        "tech_file": ir.tech.source_file,
        "spec_sha256": ir.spec_sha256,
        "generated_by": f"pinmux_gen v{__version__}",
    }
    if ir.csr_tech is not None:
        meta["csr_tech_file"] = ir.csr_tech.source_file
    if ir.pkg_variant:
        meta["pkg_variant"] = ir.pkg_variant

    has_aon_stage = "rtl:ret_aon" in design.symbols.artifact_paths
    padring_info: dict[str, Any] = {
        "top_module": f"padring_{ir.tech.target}",
        "inst_name": ir.global_cfg.padring_inst,
        "split_by_side": ir.global_cfg.split_by_side,
        "pg_in_rtl": ir.global_cfg.pg_in_rtl,
        "dft_bypass_mode": ir.global_cfg.dft_bypass_gen,
        "has_soft_ret_aon": ir.has_soft_ret_aon,
        "has_aon_stage": has_aon_stage,
        "aon_stage": {
            "required": has_aon_stage,
            "module": "pinmux_ret_aon" if has_aon_stage else None,
            "sequence": ["hold", "settle", "save", "settle", "isolate", "power_off"],
            "power_domain": "always_on",
            "control_fields": ["o", "oe", "ie", "od_en", "virt_od_en", "ana_en", "pull", "ds", "smt", "sr"],
            "connections": {
                rp.pad_name: {
                    "save": rp.save_port,
                    "isolate": rp.iso_signal,
                    "emulate_rte": rp.emulate_rte,
                    "hold_input": rp.hold_port_name,
                    "aon_hold_input": rp.reg_lower + "_in_hold_en" if rp.has_hw_hold else rp.hold_port_name,
                    "aon_hold_output": rp.reg_lower + "_out_hold_en" if (rp.has_hw_hold or rp.emulate_rte) else None,
                    "from_dft": rp.reg_lower + "_pad_*",
                    "to_aon": rp.reg_lower + "_in_*",
                    "from_aon": rp.reg_lower + "_out_*",
                    "to_padring": rp.reg_lower + "_pad_*",
                }
                for rp in design.pads
                if rp.needs_aon_stage
            },
        },
        "soft_ret_pads": [p.pad_name for p in ir.pads if p.needs_soft_ret],
    }
    is_fpga = ir.tech.target == "fpga"
    vsel_signals = sorted(
        {
            rp.vsel_signal
            for p in ir.pads
            for rp in (design.pad_by_name[p.pad_name],)
            if rp.vsel_signal
            and not rp.is_dual_pad_secondary
            and rp.effective_module
            and not (p.pad_kind == "ANA_CELL" and is_fpga and ir.tech.fpga_analog_mode == "omit")
        }
    )
    if vsel_signals:
        padring_info["vsel_signals"] = vsel_signals
    if ir.global_cfg.split_by_side:
        padring_info["active_sides"] = list(design.active_padring_sides)
    padring_info["bank_poc_nets"] = {
        k: {
            "driver_cell": v.driver_cell,
            "net_name": v.net_name,
            "sink_count": v.sink_count,
        }
        for k, v in sorted(ir.bank_poc_nets.items())
    }
    padring_info["bank_poc_nets_all"] = {
        k: [
            {
                "driver_cell": b.driver_cell,
                "net_name": b.net_name,
                "sink_count": b.sink_count,
            }
            for b in blist
        ]
        for k, blist in sorted(ir.bank_poc_nets_all.items())
    }

    managed_files: list[Path] = []
    if "rtl" in targets:
        for f in rtl_files or []:
            managed_files.append(f)
    if "csr" in targets:
        for f in (csr_rdl_files or {}).values():
            managed_files.append(f)
    if "pnr" in targets:
        for f in pnr_files or []:
            managed_files.append(f)
    if "sdc" in targets and sdc_artifacts:
        for key in ("func_base", "exceptions"):
            rel = sdc_artifacts.get(key)
            if isinstance(rel, str):
                managed_files.append(out_root / rel)
        for sub in ("dft_modes", "scenarios"):
            for rel in (sdc_artifacts.get(sub) or {}).values():
                if isinstance(rel, str):
                    managed_files.append(out_root / rel)
    if "upf" in targets and upf_file is not None:
        managed_files.append(upf_file)
    if "verify" in targets and verify_artifacts:
        for key in (
            "formal_func",
            "safety_assertions",
            "smoke_tb",
            "jg_conn",
            "jg_conn_map",
            "jg_fpv",
            "jg_superlint",
        ):
            rel = verify_artifacts.get(key)
            if isinstance(rel, str):
                managed_files.append(out_root / rel)
        for rel in (verify_artifacts.get("formal_dft") or {}).values():
            if isinstance(rel, str):
                managed_files.append(out_root / rel)
    if "pkg_pcb" in targets:
        for f in pkg_pcb_files or []:
            managed_files.append(f)
    if "html" in targets and html_file is not None:
        managed_files.append(html_file)
    if "wrappers" in targets and wrappers_artifacts:
        ref_rel = wrappers_artifacts.get("ref_top")
        if isinstance(ref_rel, str):
            managed_files.append(out_root / ref_rel)
        for rel in (wrappers_artifacts.get("domain_wrappers") or {}).values():
            if isinstance(rel, str):
                managed_files.append(out_root / rel)
    if "sw" in targets and sw_artifacts:
        for rel in sw_artifacts.values():
            if isinstance(rel, str):
                managed_files.append(out_root / rel)
    snap_path = out_root / SNAPSHOT
    if snap_path.is_file() and not snap_path.is_symlink():
        managed_files.append(snap_path)

    provenance_artifacts: dict[str, str] = {}
    for f in managed_files:
        if f.is_file() and not f.is_symlink():
            provenance_artifacts[_rel(f)] = sha256_file(f)
    provenance_artifacts = dict(sorted(provenance_artifacts.items()))

    scenario_selections: dict[str, Any] = {
        sc_name: {
            "pads": {
                pname: {
                    "signal": psel.signal,
                    "func_idx": psel.func_idx,
                    "dir": psel.dir,
                    "is_clock": psel.is_clock,
                    "owner_ip": psel.owner_ip,
                }
                for pname, psel in sc_sel.pads.items()
            },
            "in_muxes": dict(sc_sel.in_muxes),
        }
        for sc_name, sc_sel in design.scenario_selections.items()
    }

    data: dict[str, Any] = {
        "schema_version": "1.4",
        "meta": meta,
        "provenance": {
            "inputs": ir.input_hashes,
            "generator_sha256": source_digest(),
            "artifacts": provenance_artifacts,
        },
        "domains": [d.model_dump() for d in ir.domains],
        "padring": padring_info,
        "clock_pins": [cp.model_dump() for cp in ir.clock_pins],
        "signal_to_pads": signal_to_pads,
        "analog_connections": analog_connections,
        "upf_contract": collect_upf_contract(design, _ir=ir),
        "scenario_selections": scenario_selections,
        "artifacts": artifacts,
    }

    content = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    write_text_file(path, content)
    return path
