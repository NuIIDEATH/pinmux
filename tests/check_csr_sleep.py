"""Run after generating the repository demo with --run-csr, e.g. python -m tests.check_csr_sleep out [--sim auto|verilator|xrun]."""

import argparse
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from tests._stubs import STUBS_SV


def check(out: Path, sim: str = "auto") -> None:
    rtl = out.resolve() / "rtl"
    csr = out.resolve() / "csr/pinmux_csr_main_ns/rtl"
    if sim == "auto":
        if shutil.which("verilator"):
            sim = "verilator"
        elif shutil.which("xrun"):
            sim = "xrun"
        else:
            raise SystemExit("No supported simulator found on PATH (need verilator or xrun)")
    elif shutil.which(sim) is None:
        raise SystemExit(f"Requested simulator '{sim}' not found on PATH")
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        stub = work / "io.sv"
        stub.write_text(STUBS_SV, encoding="utf-8")
        # PeakRDL writes distinct packed struct members in separate processes.
        # Verify single writers per member before applying the file-local waiver.
        model = csr / "pinmux_csr_main_ns.sv"
        writes = re.findall(r"^\s*(field_(?:combo|storage)\.[\w.]+)\s*<?=\s", model.read_text(encoding="utf-8"), re.M)
        if not writes or any(writes.count(w) != (2 if w.startswith("field_storage.") else 1) for w in set(writes)):
            raise SystemExit("Unexpected PeakRDL field assignments")
        sv_files = [
            str(csr / "pinmux_csr_main_ns_pkg.sv"),
            str(model),
            str(stub),
            *map(str, sorted(rtl.glob("*.sv"))),
            str(Path(__file__).with_name("csr_sleep_tb.sv")),
        ]
        if sim == "xrun":
            result = subprocess.run(
                ["xrun", "-64bit", "-sv", "-q", "-timescale", "1ns/1ps", "-top", "csr_sleep_tb", *sv_files],
                cwd=work,
                capture_output=True,
                text=True,
                timeout=60,
            )
        else:
            waiver = work / "peakrdl.vlt"
            waiver.write_text(f'`verilator_config\nlint_off -rule MULTIDRIVEN -file "{model}"\n', encoding="utf-8")
            subprocess.run(
                [
                    "verilator",
                    "--binary",
                    "--timing",
                    "--top-module",
                    "csr_sleep_tb",
                    "-Wno-PINMISSING",
                    "-Wno-TIMESCALEMOD",
                    "--Mdir",
                    str(work / "obj"),
                    str(waiver),
                    *sv_files,
                ],
                check=True,
            )
            result = subprocess.run([str(work / "obj/Vcsr_sleep_tb")], capture_output=True, text=True, timeout=20)
        print(result.stdout, result.stderr)
        if result.returncode or "CSR_SLEEP_PASS" not in result.stdout:
            raise SystemExit("CSR sleep check failed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Run PeakRDL CSR + sleep/wake retention simulation.")
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--sim", choices=("auto", "verilator", "xrun"), default="auto")
    ns = ap.parse_args()
    check(ns.out_dir, sim=ns.sim)
