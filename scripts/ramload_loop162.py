#!/usr/bin/env python3
"""ramload_loop162 — N plain-kernel ramloads at the 608 profile, rc + WARN count per boot (#162). Bench unit only.

- Same --pre lines as retest_options boot --core 608; adds --stock-clocks. Log tmp/logs/ramload_loop162.log.
- Per-boot cap 150 s (retest_options: boot ~32-40 s x ~4; expiry = rc 124).
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/ramload_loop162.log"
RLOG = ROOT / "tmp/logs/st1008_ramload.log"
WARN = "boot-done line missed on the console"


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-n", type=int, default=10)
    ap.add_argument("--cpu", type=int, default=1325)
    ap.add_argument("--kernel", default="mainline-7.4-rc3-clean.bin", help="plain kernel in tmp/tftp (no rc4 plain build exists)")
    ap.add_argument("--cage", default="8", help="TFTP/mgmt cage; 8 = Selwyn enp8s0 (cage 1 has no cable since 2026-12-07)")
    a = ap.parse_args()
    pre = ["--pre", f"turbo cpu={a.cpu},ddr=662,lx=306,sram=500",
           "--pre", "mw.l 0xbb00e220 0x36826; mw.l 0xbb00e214 0x478; mw.l 0xbb00e200 0x0001c0ff; mw.l 0xbb00e200 0x4001c0ff"]
    cmd = ["./dev.py", "ramload", "uboot-mainline", "--stock-clocks", "--then", "mainline-kernel", "--kernel", a.kernel, "--cage", a.cage, "--mgmt"] + pre
    rcs, warns = [], 0
    for i in range(1, a.n + 1):
        start = RLOG.stat().st_size if RLOG.exists() else 0
        t0 = time.time()
        try:
            rc = subprocess.run(cmd, capture_output=True, text=True, timeout=150, cwd=ROOT).returncode
        except subprocess.TimeoutExpired:
            rc = 124
        with RLOG.open("rb") as fh:
            fh.seek(start)
            w = fh.read().decode(errors="replace").count(WARN) if RLOG.exists() else 0
        warns += w
        rcs.append(rc)
        log(f"boot {i}/{a.n} rc {rc} WARN-missed {w} in {time.time() - t0:.0f} s")
        if rc not in (0, 1, 2):
            log("non-zero ramload rc: continuing only if the board answers; check manually if rc 124/11/12")
    log(f"SUMMARY rcs {rcs} WARN total {warns}")


if __name__ == "__main__":
    sys.exit(main())
