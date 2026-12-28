"""Unified SystemVerilog simulator helper supporting OSS and commercial simulators."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

SUPPORTED_SIMS = ("iverilog", "verilator", "xrun", "vcs", "questa")


def detect_sim(preferred: str = "auto") -> str | None:
    """Resolve simulator binary from explicit arg, PINMUX_SIM env var, or PATH auto-detection."""
    choice = preferred if preferred != "auto" else os.environ.get("PINMUX_SIM", "auto").strip().lower()
    if choice in SUPPORTED_SIMS:
        exe = "vsim" if choice == "questa" else choice
        return choice if shutil.which(exe) else None
    for sim in SUPPORTED_SIMS:
        exe = "vsim" if sim == "questa" else sim
        if shutil.which(exe):
            return sim
    return None


def run_sv_sim(
    sv_files: list[Path | str],
    top_module: str,
    work_dir: Path,
    *,
    sim: str = "auto",
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Compile and run a SystemVerilog testbench on OSS or commercial simulators."""
    resolved = detect_sim(sim)
    if resolved is None:
        raise RuntimeError(f"No supported simulator found (requested={sim!r})")
    files = [str(f) for f in sv_files]
    work_dir.mkdir(parents=True, exist_ok=True)

    if resolved == "iverilog":
        vvp = work_dir / f"{top_module}.vvp"
        comp = subprocess.run(
            ["iverilog", "-g2012", "-s", top_module, "-o", str(vvp), *files],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if comp.returncode != 0:
            return comp
        return subprocess.run(["vvp", str(vvp)], capture_output=True, text=True, timeout=timeout)

    if resolved == "verilator":
        obj = work_dir / f"obj_dir_{top_module}"
        shutil.rmtree(obj, ignore_errors=True)
        comp = subprocess.run(
            [
                "verilator",
                "--binary",
                "--timing",
                "--top-module",
                top_module,
                "-Wno-PINMISSING",
                "-Wno-TIMESCALEMOD",
                "-Wno-DECLFILENAME",
                "-Wno-MULTITOP",
                "--Mdir",
                str(obj),
                *files,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if comp.returncode != 0:
            return comp
        return subprocess.run([str(obj / f"V{top_module}")], capture_output=True, text=True, timeout=timeout)

    if resolved == "xrun":
        return subprocess.run(
            ["xrun", "-64bit", "-sv", "-q", "-timescale", "1ns/1ps", "-top", top_module, *files],
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    if resolved == "vcs":
        simv = work_dir / f"simv_{top_module}"
        comp = subprocess.run(
            ["vcs", "-sverilog", "-timescale=1ns/1ps", "-top", top_module, "-o", str(simv), *files],
            cwd=work_dir,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if comp.returncode != 0:
            return comp
        return subprocess.run([str(simv)], cwd=work_dir, capture_output=True, text=True, timeout=timeout)

    # questa / vsim
    shutil.rmtree(work_dir / "work", ignore_errors=True)
    vlib = subprocess.run(["vlib", "work"], cwd=work_dir, capture_output=True, text=True, timeout=timeout)
    if vlib.returncode != 0:
        return vlib
    comp = subprocess.run(["vlog", "-sv", *files], cwd=work_dir, capture_output=True, text=True, timeout=timeout)
    if comp.returncode != 0:
        return comp
    return subprocess.run(
        ["vsim", "-c", "-do", "run -all; quit -f", top_module],
        cwd=work_dir,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
