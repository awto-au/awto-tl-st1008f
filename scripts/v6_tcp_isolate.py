#!/usr/bin/env python3
"""v6_tcp_isolate — one-factor sweep of the IPv6-TCP ~3.33 Gbit cap on the selwyn NIC -> sw2 lan1 -> ASIC route path (#250).

- Needs the nat_bench router-on-a-stick up on lan1: NAT_SW_PORT=lan1 nat_bench.py setup; mode route; v6-setup; v4-setup.
  Ingress lan1 VLAN 991, egress lan1 VLAN 992, both far prefixes ASIC-routed (hw_forward rows), selwyn as sender and sink.
- Each case: one 6 s iperf3 TCP run (P1) with ONE selwyn-side knob changed; knob reverted after the case (finally).
  Knobs: NIC offloads (sg, tso, gso, gro, rx, tx, vlan offloads), flow label, congestion control, MTU, TSQ limit.
- Log: tmp/logs/v6_tcp_isolate.log
"""

import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as n  # noqa: E402

LOG = n.ROOT / "tmp/logs/v6_tcp_isolate.log"
NIC = n.HOST_NIC
SECS = 6   # 2 s omit + 6 s run; iperf3 settles in < 1 s (cwnd < 1 s at 1.8 ms RTT)


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sh(*cmd: str) -> str:
    r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=15)
    if r.returncode:
        raise SystemExit(f"FAIL: {' '.join(cmd)}: {r.stderr.strip()[-200:]}")
    return r.stdout


def run(label: str, v6: bool = True, streams: int = 1, reverse: bool = False) -> float:
    dst, src = (n.V6[n.WAN_VID][3], n.V6[n.LAN_VID][3]) if v6 else (n.V4[n.WAN_VID][3], n.V4[n.LAN_VID][3])
    r = n.iperf(n.NS_WAN, dst, n.NS_LAN, SECS, streams, reverse, None, None, ipv6=v6, src_ip=src)
    mbit = r["end"]["sum_received"]["bits_per_second"] / 1e6
    log(f"{label}: {mbit:.0f} Mbit/s (retrans {r['end']['streams'][0]['sender'].get('retransmits')})")
    return mbit


def ethtool_k(feat: str, on: str, label: str, v6: bool = True) -> None:
    try:
        sh("ethtool", "-K", NIC, feat, on)
        run(f"{'v6' if v6 else 'v4'} {label}", v6)
    finally:
        sh("ethtool", "-K", NIC, feat, "on")


def ns_sysctl(ns: str, kv: str, label: str, restore: str) -> None:
    try:
        sh("ip", "netns", "exec", ns, "sysctl", "-q", "-w", kv)
        run(f"v6 {label}")
    finally:
        sh("ip", "netns", "exec", ns, "sysctl", "-q", "-w", restore)


def main() -> int:
    log("=== v6_tcp_isolate (selwyn NIC -> sw2 lan1 VLAN 991 -> ASIC route -> lan1 VLAN 992 -> selwyn)")
    log(sh("ethtool", "-i", NIC).replace("\n", " | "))
    for v6 in (True, False):
        run(f"{'v6' if v6 else 'v4'} baseline P1", v6)
    run("v6 baseline P4", streams=4)
    run("v6 baseline P1 reverse", reverse=True)
    for feat in ("sg", "tso", "gso", "gro", "rx", "tx", "rxvlan", "txvlan"):
        ethtool_k(feat, "off", f"{feat} off")
    ethtool_k("sg", "off", "sg off", v6=False)
    ns_sysctl(n.NS_LAN, "net.ipv6.auto_flowlabels=0", "flowlabel off", "net.ipv6.auto_flowlabels=1")
    ns_sysctl(n.NS_LAN, "net.ipv4.tcp_limit_output_bytes=16777216", "tsq 16M", "net.ipv4.tcp_limit_output_bytes=1048576")
    for cc in ("bbr", "reno"):
        ns_sysctl(n.NS_LAN, f"net.ipv4.tcp_congestion_control={cc}", f"cc {cc}", "net.ipv4.tcp_congestion_control=cubic")
    return 0


if __name__ == "__main__":
    sys.exit(main())
