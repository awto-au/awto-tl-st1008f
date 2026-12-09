#!/usr/bin/env python3
"""optics_cpu_bench — CPU ticks (USER_HZ 100) of metricsd, optics reader and one full SNMP walk on a switch (#79).

- Idle window: WINDOW_S s with no walk -> metricsd/optics-reader ticks/s.
- Walk: snmp_pass_walk.py over all roots; delta of utime+stime+cutime+cstime over snmpd + st1008f-snmp-pass helpers.
- Log: tmp/logs/optics_cpu_bench.log. Community never printed (snmp_pass_walk handles it).
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/optics_cpu_bench.log"
WINDOW_S = 30  # idle sampling window: long enough for >=15 reader passes at the 2 s period
SSH_S = 10  # one /proc scan over ssh on the SoC: <1 s expected

SCAN = r'''for p in /proc/[0-9]*; do read -r l < $p/stat 2>/dev/null || continue; c=$(cat $p/cmdline 2>/dev/null | tr '\0' ' ')
case "$c" in *st1008f-metricsd*|*st1008f-optics*|*snmpd*|*st1008f-snmp-pass*) set -- ${l##*) }
echo "${p#/proc/}|$c|$(( ${12} + ${13} + ${14} + ${15} ))";; esac; done'''


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def scan(ip):
    out = subprocess.run(["ssh", f"root@{ip}", SCAN], capture_output=True, text=True, timeout=SSH_S).stdout
    d = {}
    for ln in out.splitlines():
        f = ln.split("|")
        if len(f) != 3 or not f[0].isdigit() or not f[2].isdigit():
            continue  # the scan's own multi-line shell cmdline
        pid, cmd, t = f
        d[pid] = (cmd.strip(), int(t))
    return d


def group(d):
    g = {"metricsd": 0, "optics": 0, "snmp": 0}
    for cmd, t in d.values():
        k = "metricsd" if "metricsd" in cmd else "optics" if "st1008f-optics" in cmd else "snmp"
        g[k] += t
    return g


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ip", default=BENCH_IP)
    ap.add_argument("--label", default="run")
    a = ap.parse_args()
    s0 = group(scan(a.ip))
    time.sleep(WINDOW_S)
    s1 = group(scan(a.ip))
    log(f"{a.label} idle {WINDOW_S}s: metricsd {(s1['metricsd']-s0['metricsd'])/WINDOW_S:.2f} ticks/s, "
        f"optics-reader {(s1['optics']-s0['optics'])/WINDOW_S:.2f} ticks/s, snmp {(s1['snmp']-s0['snmp'])/WINDOW_S:.2f} ticks/s")
    time.sleep(6)  # > snmp-pass TTL 5 s so the walk rebuilds the table
    w0 = group(scan(a.ip))
    t = time.monotonic()
    subprocess.run([sys.executable, str(ROOT / "scripts/snmp_pass_walk.py"), "--ip", a.ip, "--limit", "30"], capture_output=True, timeout=300)
    dt = time.monotonic() - t
    w1 = group(scan(a.ip))
    log(f"{a.label} full walk {dt:.1f}s wall: snmp+helpers {w1['snmp']-w0['snmp']} ticks ({(w1['snmp']-w0['snmp'])/100:.2f} s CPU), "
        f"metricsd+reader during walk {w1['metricsd']-w0['metricsd']+w1['optics']-w0['optics']} ticks")


if __name__ == "__main__":
    main()
