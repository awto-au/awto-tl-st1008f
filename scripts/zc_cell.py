#!/usr/bin/env python3
"""zc_cell: one nat-ft cell and one zc-forward cell, TCP -P 4 fwd + rev, on the booted bench unit (#204 sw2 image check).

- nat-ft = `nat_bench mode nat-ft`, zc 0. zc = same mode + the static rule pair (stack_compare.zc_params tcp=True), zc 1.
- Prints Mbit/s and the zc counter deltas; always sets zc 0 + sport_add 0 and tears the bench down. Log tmp/logs/zc_cell.log.
- Usage: NAT_SW_PORT=lan8 zc_cell.py [--secs 15] (bench unit only; run after a RAM boot with mgmt up)
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402
import zc_bench as zb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/zc_cell.log"


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def nbrun(*args, tmo=300):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/nat_bench.py"), *args], capture_output=True, text=True, timeout=tmo, cwd=ROOT)
    return r.returncode, r.stdout + r.stderr


def cell(label, secs, rev, zc_on):
    nb.sw(f"echo {1 if zc_on else 0} > {zb.P}/zc")
    z0 = zb.zc()
    rc, out = nbrun("run", "--secs", str(secs), "-P", "4", *(["--reverse"] if rev else []), tmo=secs + 120)
    z1 = zb.zc()
    res = [ln for ln in out.splitlines() if "RESULT" in ln]
    m = re.search(r"RESULT [^:]*: ([\d.]+) Mbit/s", res[-1]) if res else None
    d = {k: z1[k] - z0[k] for k in z1 if k in z0 and k.startswith("zc_") and k != "zc_flows"}
    log(f"{label} {'rev' if rev else 'fwd'}: rc {rc}, {m[1] if m else '?'} Mbit/s, zc delta {d}, zc_flows {z1.get('zc_flows')}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--secs", type=int, default=15)
    a = ap.parse_args()
    nbrun("setup", tmo=120)
    nbrun("mode", "nat-ft")
    P = zb.P
    try:
        for rev in (False, True):
            cell("nat-ft", a.secs, rev, False)
        nb.sw(f"echo {zb.NATWAN_MAC} > {P}/zc_dmac; echo 992 > {P}/zc_vid; echo 5201 > {P}/zc_dport; echo 1 > {P}/zc_ring; "
              "echo 'l3_net_route 1' > /sys/kernel/debug/rteth/rxq")
        nb.sw(f"echo 0 > {P}/zc; echo 10,99,2,1 > {P}/zc_sip; echo 1000 > {P}/zc_sport_add")
        nb.sw(f"echo 2,153,0,0,9,145 > {P}/zc_rmac; echo 991 > {P}/zc_rvid; echo 10,99,1,2 > {P}/zc_rip")
        for rev in (False, True):
            cell("zc", a.secs, rev, True)
    finally:
        nb.sw(f"echo 0 > {P}/zc; echo 0 > {P}/zc_sport_add", check=False)
        nbrun("teardown", tmo=60)


if __name__ == "__main__":
    main()
