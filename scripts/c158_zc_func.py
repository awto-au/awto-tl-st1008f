#!/usr/bin/env python3
"""c158_zc_func — #158 zc fast path functional checks: flowtable-fed cell, ICMP, fragments, new flows under load (docs/NAT.md).

- nat-bench setup + `mode nat-hw` (flowtable `flags offload` feeds zc, no static rule pair), zc=1.
- Cells: TCP P4 fwd/rev (flowtable-fed rate); ping 56/1400/4000 B natlan -> natwan; UDP 4000 B (IPv4 fragments) 100 datagrams;
  300 new TCP connections of 4 KiB while a TCP P4 run is carrying traffic through zc. Payloads carry a SHA-256 trailer.
- Counters: zc_fwd/zc_miss/zc_busy/zc_flowtable_fwd deltas per cell; dmesg oops/busy count. Teardown always.
- `--v6`: routed IPv6 (on-link fd99:1::2 -> fd99:2::2, trapped to the CPU), one run per cell: `mode route` zc=0 (stack) then
  `mode route-hw` zc=1 (flowtable offload feeds zc): TCP P4 fwd/rev, ping6 56/1400/4000 B (ICMPv6 + fragments); zc deltas per cell.
- Log tmp/logs/c158_zc_func.log. Bench unit only: NAT_SW_PORT=lan8 scripts/c158_zc_func.py [--secs 15] [--v6]
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402
import zc_bench as zb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/c158_zc_func.log"
PEER = ROOT / "scripts/c158_zc_peer.py"
LANIP, WANIP = "10.99.1.2", "10.99.2.2"
WANIP6 = nb.V6[nb.WAN_VID][1]


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def nbrun(*args, tmo=300):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/nat_bench.py"), *args], capture_output=True, text=True, timeout=tmo, cwd=ROOT)
    return r.returncode, r.stdout + r.stderr


def ns(netns, *cmd):
    return ["sudo", "-n", "ip", "netns", "exec", netns, *cmd]


def delta(z0, z1):
    return {k: z1[k] - z0[k] for k in ("zc_fwd", "zc_miss", "zc_busy", "zc_flowtable_fwd") if k in z0 and k in z1}


def ping(size, count, six=False):
    r = subprocess.run(ns(nb.NS_LAN, "ping", *(["-6"] if six else []), "-n", "-c", str(count), "-i", "0.2", "-s", str(size), WANIP6 if six else WANIP),
                       capture_output=True, text=True, timeout=count + 30)
    m = re.search(r"(\d+) received, ([\d.]+)% packet loss", r.stdout)
    return f"rx {m[1]}/{count}, loss {m[2]}%" if m else r.stdout[-200:]


def peer_pair(kind, n, size):
    rx = subprocess.Popen(ns(nb.NS_WAN, sys.executable, str(PEER), f"recv-{kind}", "-", str(n), str(size)), stdout=subprocess.PIPE, text=True)
    rx.stdout.readline()  # READY
    tx = subprocess.run(ns(nb.NS_LAN, sys.executable, str(PEER), f"send-{kind}", WANIP, str(n), str(size)), capture_output=True, text=True, timeout=120)
    out = rx.communicate(timeout=30)[0]
    return json.loads(out.strip().splitlines()[-1]), tx.stdout.strip().splitlines()[-1:]


def v6_cells(secs, zc_on):
    nb.sw(f"echo {int(zc_on)} > {zb.P}/zc")
    log(f"v6 cells: {'zc=1, flowtable offload' if zc_on else 'zc=0, stack'}; zc/ft: {nb.sw('cat ' + zb.P + '/zc').strip()}")
    for rev in (False, True):
        z0 = zb.zc()
        rc, out = nbrun("v6-run", "--onlink", "--secs", str(secs), "-P", "4", *(["--reverse"] if rev else []), tmo=secs + 120)
        res = [ln for ln in out.splitlines() if "RESULT" in ln]
        log(f"v6 TCP P4 {'rev' if rev else 'fwd'} {secs}s: {res[-1][:220] if res else out[-200:]}; zc delta {delta(z0, zb.zc())}; zc_flows {zb.zc().get('zc_flows')}")
    for size in (56, 1400, 4000):
        z0 = zb.zc()
        log(f"v6 ping -s {size} x10: {ping(size, 10, True)}; zc delta {delta(z0, zb.zc())}")


def main_v6(secs):
    nbrun("setup", tmo=120)
    nbrun("v6-setup", tmo=60)
    try:
        nbrun("mode", "route")
        v6_cells(secs, False)
        nbrun("mode", "route-hw")
        log(f"gen load {nb.gen_load()}")
        dm0 = nb.sw("dmesg | grep -ci 'ring.*busy\\|oops\\|BUG:'", check=False).strip()
        v6_cells(secs, True)
        log(f"dmesg oops/busy lines: before {dm0} after {nb.sw('dmesg | grep -ci \"ring.*busy\\|oops\\|BUG:\"', check=False).strip()}")
    finally:
        nb.sw(f"echo 1 > {zb.P}/zc", check=False)
        nbrun("teardown", tmo=60)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--secs", type=int, default=15)
    ap.add_argument("--v6", action="store_true", help="routed IPv6 cells instead of the IPv4 NAT set")
    a = ap.parse_args()
    if a.v6:
        return main_v6(a.secs)
    nbrun("setup", tmo=120)
    nbrun("mode", "nat-hw")
    try:
        nb.sw(f"echo 1 > {zb.P}/zc")
        log(f"gen load {nb.gen_load()}; zc/ft: {nb.sw('cat ' + zb.P + '/zc')}".replace("\n", " "))
        dm0 = nb.sw("dmesg | grep -ci 'ring.*busy\\|oops\\|BUG:'", check=False).strip()
        for rev in (False, True):
            z0 = zb.zc()
            rc, out = nbrun("run", "--secs", str(a.secs), "-P", "4", *(["--reverse"] if rev else []), tmo=a.secs + 120)
            res = [ln for ln in out.splitlines() if "RESULT" in ln]
            log(f"flowtable-fed TCP P4 {'rev' if rev else 'fwd'} {a.secs}s: {res[-1][:220] if res else out[-200:]}; zc delta {delta(z0, zb.zc())}; zc_flows {zb.zc().get('zc_flows')}")
        for size in (56, 1400, 4000):
            z0 = zb.zc()
            log(f"ping -s {size} x10: {ping(size, 10)}; zc delta {delta(z0, zb.zc())}")
        z0 = zb.zc()
        log(f"UDP 4000 B (fragments) x100: {peer_pair('udp', 100, 4000)}; zc delta {delta(z0, zb.zc())}")
        z0 = zb.zc()
        bulk = subprocess.Popen([sys.executable, str(ROOT / "scripts/nat_bench.py"), "run", "--secs", str(a.secs), "-P", "4"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=ROOT)
        log(f"300 new TCP flows x4 KiB during TCP P4: {peer_pair('tcp', 300, 4096)}; zc delta {delta(z0, zb.zc())}")
        bo = bulk.communicate(timeout=a.secs + 120)[0]
        res = [ln for ln in bo.splitlines() if "RESULT" in ln]
        log(f"  concurrent bulk: {res[-1][:220] if res else bo[-200:]}")
        log(f"dmesg oops/busy lines: before {dm0} after {nb.sw('dmesg | grep -ci \"ring.*busy\\|oops\\|BUG:\"', check=False).strip()}; pending {nb.sw('grep -E tx[01]_pending /sys/kernel/debug/rteth/rxq').strip()}")
    finally:
        nb.sw(f"echo 1 > {zb.P}/zc", check=False)
        nbrun("teardown", tmo=60)


if __name__ == "__main__":
    main()
