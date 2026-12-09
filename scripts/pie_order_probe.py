#!/usr/bin/env python3
"""pie_order_probe — PIE rule order on the bench port: trap rule above/below a drop rule (#66).

- nat-bench setup; UDP datagrams natlan -> natwan (dst port 5301) enter sw2 on NAT_SW_PORT; flower rules on that port's ingress.
- Case A: prio 1 = trap (udp dst natwan, dport 5301), prio 2 = drop (udp dst natwan). Case B: prio 1 = drop, prio 2 = trap.
- Per case: 100 datagrams of 1000 B (SHA-256 trailer, scripts/c158_zc_peer.py); delivered count + per-rule hardware counters.
  Delivered = trap rule won; 0 = drop won.
- `mode route` first (nft accept for the test SVIs); a no-rule baseline case precedes A/B.
- Rules are removed afterwards (clsact deleted) and the bench torn down. Log tmp/logs/pie_order_probe.log. Bench unit only.
Usage: NAT_SW_PORT=lan8 scripts/pie_order_probe.py
"""
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/pie_order_probe.log"
PEER = ROOT / "scripts/c158_zc_peer.py"
WANIP = "10.99.2.2"


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def nbrun(*args, tmo=120):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/nat_bench.py"), *args], capture_output=True, text=True, timeout=tmo, cwd=ROOT)
    return r.returncode, r.stdout + r.stderr


def ns(netns, *cmd):
    return ["sudo", "-n", "ip", "netns", "exec", netns, *cmd]


def send(n):
    """n datagrams natlan -> natwan:5301; receiver gives up after 3 s idle (peer TMO), result = datagrams delivered."""
    rx = subprocess.Popen(ns(nb.NS_WAN, sys.executable, str(PEER), "recv-udp", "-", str(n), "1000"), stdout=subprocess.PIPE, text=True)
    rx.stdout.readline()
    subprocess.run(ns(nb.NS_LAN, sys.executable, str(PEER), "send-udp", WANIP, str(n), "1000"), capture_output=True, text=True, timeout=60)
    return json.loads(rx.communicate(timeout=30)[0].strip().splitlines()[-1])["good"]


def main():
    port = nb.SW_PORT if hasattr(nb, "SW_PORT") else "lan8"
    nbrun("setup", tmo=120)
    nbrun("mode", "route", tmo=60)  # fw4 forward policy drops switch.99x otherwise: even the no-rule baseline gets 0 (#66)
    try:
        nb.sw(f"tc qdisc del dev {port} clsact 2>/dev/null; true", check=False)
        log(f"case baseline (no rule): delivered {send(100)}/100")
        for case, (a1, a2) in {"A trap prio1, drop prio2": ("trap", "drop"), "B drop prio1, trap prio2": ("drop", "trap")}.items():
            nb.sw(f"tc qdisc del dev {port} clsact 2>/dev/null; tc qdisc add dev {port} clsact", check=False)
            m = f"protocol ip flower skip_sw ip_proto udp dst_ip {WANIP}/32"
            nb.sw(f"tc filter add dev {port} ingress prio 1 {m} dst_port 5301 action {a1} && "
                  f"tc filter add dev {port} ingress prio 2 {m} action {a2}")
            got = send(100)
            st = nb.sw(f"tc -s filter show dev {port} ingress | grep -E 'filter|in_hw|Sent'", check=False)
            log(f"case {case}: delivered {got}/100; counters:\n{st}")
    finally:
        nb.sw(f"tc qdisc del dev {port} clsact", check=False)
        nbrun("teardown", tmo=60)


if __name__ == "__main__":
    import policy_ctl  # PIE must be empty: st1008f-policy dst-0/8 off for the run, restored after
    with policy_ctl.classes_off(nb.sw, ["dst-0/8"]):
        main()
