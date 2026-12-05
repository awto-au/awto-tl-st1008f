#!/usr/bin/env python3
"""Fetch the previous boot's pstore records (ramoops in the bootrec area, #120 #186) over SSH.

- Kernel decodes them into /sys/fs/pstore: console-ramoops-0 (console tail) and dmesg-ramoops-N (panic/oops dumps).
- Saved per file to tmp/logs/pstore-<ip>-<YYYYMMDD-HHMMSS>/; summary in tmp/logs/ramlog_read.log.
- Records survive a warm reboot only; a power cut clears the RAM.
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

from boards import BENCH_IP

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/ramlog_read.log"
PSTORE = "/sys/fs/pstore"
# ssh: LAN answer <1 ms, 62 KiB of text; ConnectTimeout 3 s, whole call 10 s, then fail with the command named
SSH = ["ssh", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes"]
CALL_S = 10


def log(msg: str) -> None:
    print(msg)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")


def ssh(ip: str, cmd: str) -> str:
    try:
        r = subprocess.run(SSH + [f"root@{ip}", cmd], capture_output=True, text=True, timeout=CALL_S)
    except subprocess.TimeoutExpired:
        sys.exit(f"ssh {ip} '{cmd}': no answer in {CALL_S} s")
    if r.returncode:
        sys.exit(f"ssh {ip} '{cmd}': rc={r.returncode}: {r.stderr.strip()}")
    return r.stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ip", default=BENCH_IP)
    a = ap.parse_args()
    names = ssh(a.ip, f"ls {PSTORE}").split()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if not names:
        log(f"{stamp} {a.ip}: {PSTORE} empty (no warm reboot since the last power-up, or records cleared)")
        return 1
    out = ROOT / f"tmp/logs/pstore-{a.ip}-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True)
    for n in names:
        text = ssh(a.ip, f"cat {PSTORE}/{n}")
        (out / n).write_text(text)
        log(f"{stamp} {a.ip}: {n} {len(text)} B -> {out.relative_to(ROOT)}/{n}")
    oops = [n for n in names if n.startswith("dmesg-")]
    log(f"{stamp} {a.ip}: {len(names)} records, {len(oops)} panic/oops dumps" + (f": {' '.join(oops)}" if oops else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
