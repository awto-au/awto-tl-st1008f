#!/usr/bin/env python3
"""A/B of net.core.txq_reselection_ms 1000 vs 0 on Selwyn (#199); restores the original value in finally.

  scripts/retr_resel_ab.py --run     # without --run: prints plan

- Per value: retr_queues.py (-P1 -R 15 s) then retr_capture.py --var baseline (-P2 -R, 3 x 15 s).
- Order 1000, 0, 1000: the last block checks drift. Each child bounded by its own limits; here 5 min per child (3 x ~25 s + snapshots).
- Output: tmp/logs/retr_resel_ab.log; children write their own json in tmp/logs.
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOGS = HERE.parent / "tmp" / "logs"
LOGS.mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                    handlers=[logging.FileHandler(LOGS / "retr_resel_ab.log"), logging.StreamHandler()])
log = logging.getLogger("ab")
KEY = "net.core.txq_reselection_ms"


def sysctl_get() -> str:
    return subprocess.run(["sysctl", "-n", KEY], capture_output=True, text=True, check=True).stdout.strip()


def sysctl_set(v: str) -> None:
    subprocess.run(["sudo", "-n", "sysctl", "-w", f"{KEY}={v}"], check=True, capture_output=True)
    assert sysctl_get() == v, "sysctl readback mismatch"
    log.info("%s = %s", KEY, v)


def child(*args: str) -> None:
    r = subprocess.run([sys.executable, str(HERE / args[0]), *args[1:]], capture_output=True, text=True, timeout=300)
    log.info("%s rc=%d\n%s", args, r.returncode, (r.stdout + r.stderr)[-1500:])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true")
    a = ap.parse_args()
    orig = sysctl_get()
    log.info("original %s; plan 1000, 0, 1000", orig)
    if not a.run:
        return 0
    try:
        for v in ("1000", "0", "1000"):
            sysctl_set(v)
            child("retr_queues.py", "--run")
            child("retr_capture.py", "--var", "baseline", "--run")
    finally:
        sysctl_set(orig)
        log.info("restored, readback %s", sysctl_get())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
