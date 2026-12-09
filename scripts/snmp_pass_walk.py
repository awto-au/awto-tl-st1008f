#!/usr/bin/env python3
"""snmp_pass_walk — walk every st1008f-snmp-pass subtree on a switch, time it, save output (#79).

- Community = secrets `omada.snmp_community`, never printed or logged.
- Output: tmp/logs/snmpwalk/<ip>/<root>.txt (community-free), summary in tmp/logs/snmp_pass_walk.log.
- Limit per walk: WALK_S (stated below); expiry = FAIL line naming the root and the limit.
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402
from openwrt_snmp import community  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/snmp_pass_walk.log"
WALK_S = 5  # worst measured walk 3.81 s (.17 bridge+FDB, 344 rows, 2026-12-09) x1.25; see docs/SNMP-MIB-COMPARE.md
ROOTS = ["1.3.6.1.2.1.99", "1.3.6.1.2.1.47.1.1.1", "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.2.1.31.1.1.1.10",
         "1.3.6.1.2.1.2.2.1.14", "1.3.6.1.2.1.2.2.1.19", "1.3.6.1.2.1.17", "1.3.6.1.2.1.16.1.1",
         "1.2.840.10006.300.43.1", "1.0.8802.1.1.2"]


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ip", default=BENCH_IP)
    ap.add_argument("--limit", type=int, default=WALK_S)
    ap.add_argument("roots", nargs="*", default=ROOTS)
    a = ap.parse_args()
    comm = community()
    out = ROOT / "tmp/logs/snmpwalk" / a.ip
    out.mkdir(parents=True, exist_ok=True)
    rc = 0
    for r in a.roots:
        t0 = time.monotonic()
        try:
            p = subprocess.run(["snmpwalk", "-v2c", "-c", comm, "-On", "-t", "5", "-r", "0", a.ip, r],
                               capture_output=True, text=True, timeout=a.limit)
        except subprocess.TimeoutExpired:
            log(f"FAIL {r}: no end of walk within {a.limit} s")
            rc = 1
            continue
        dt = time.monotonic() - t0
        (out / f"{r}.txt").write_text(p.stdout)
        log(f"{r}: rc {p.returncode} {len(p.stdout.splitlines())} lines {dt:.2f} s {p.stderr.strip()[:120]}")
        rc |= p.returncode != 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
