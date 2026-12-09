#!/usr/bin/env python3
"""pie_trap_diag — why a PIE `action trap` on routed UDP is not delivered (#66). Bench unit only.

- Needs `NAT_SW_PORT=lan8 scripts/nat_bench.py setup` + `mode route` done first.
- Per case (no rule / trap rule): 20 datagrams natlan -> natwan; on the switch: tcpdump -e on switch.991, switch.992, lan8,
  nstat IP/UDP deltas, softnet_stat, `ip -s link` of switch.991/992.
- Log tmp/logs/pie_trap_diag.log.
Usage: NAT_SW_PORT=lan8 scripts/pie_trap_diag.py [N]
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402
import pie_order_probe as po  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/pie_trap_diag.log"
PORT = nb.SW_PORT
CAP = "/tmp/diag"


def log(msg):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}\n")
    print(msg, flush=True)


SNAP = ("cat /proc/net/snmp /proc/net/netstat; for i in switch.991 switch.992 " + PORT + " eth0; do "
        "echo \"DEV $i $(cat /sys/class/net/$i/statistics/rx_packets) $(cat /sys/class/net/$i/statistics/tx_packets) "
        "$(cat /sys/class/net/$i/statistics/rx_dropped) $(cat /sys/class/net/$i/statistics/tx_dropped)\"; done")


def parse(txt):
    d, hdr = {}, {}
    for line in txt.splitlines():
        f = line.split()
        if not f:
            continue
        if f[0] == "DEV":
            d[f"{f[1]} rx/tx/rxdrop/txdrop"] = tuple(int(x) for x in f[2:])
        elif f[0] in hdr and f[1].lstrip("-").isdigit():
            for k, v in zip(hdr.pop(f[0]), f[1:]):
                d[f[0] + k] = int(v)
        elif f[0].endswith(":"):
            hdr[f[0]] = f[1:]
    return d


def run_case(name, rules, n):
    nb.sw(f"tc qdisc del dev {PORT} clsact 2>/dev/null; tc qdisc add dev {PORT} clsact", check=False)
    for i, r in enumerate(rules, 1):
        nb.sw(f"tc filter add dev {PORT} ingress prio {i} protocol ip flower skip_sw ip_proto udp dst_ip {po.WANIP}/32 {r}")
    nb.sw(f"rm -f {CAP}*; for i in switch.991 switch.992 {PORT}; do "
          f"setsid tcpdump -U -e -n -c 6 -i $i -w {CAP}-$i.pcap udp port 5301 >/dev/null 2>&1 < /dev/null & done; true", check=False)
    before = parse(nb.sw(SNAP, check=False))
    got = po.send(n)
    after = parse(nb.sw(SNAP, check=False))
    pk = nb.sw(f"for i in switch.991 switch.992 {PORT}; do echo \"-- pcap $i\"; tcpdump -e -n -v -r {CAP}-$i.pcap 2>&1 | head -4; done; "
               f"pkill tcpdump; tc -s filter show dev {PORT} ingress | grep -E 'filter protocol|Sent hardware'", check=False)
    delta = {k: (tuple(a - b for a, b in zip(v, before[k])) if isinstance(v, tuple) else v - before[k])
             for k, v in after.items() if k in before and v != before[k]}
    keep = {k: v for k, v in delta.items() if "DEV" in k or "rx/tx" in k or any(x in k for x in (
        "InReceives", "InAddrErrors", "InHdrErrors", "ForwDatagrams", "InDiscards", "OutNoRoutes", "InDelivers",
        "OutRequests", "OutDestUnreachs", "InNoRoutes", "UdpIn", "UdpNoPorts", "InCsumErrors", "OutTransmits"))}
    log(f"=== case {name}: delivered {got}/{n}\ndeltas: {keep}\n{pk}")
    nb.sw(f"tc qdisc del dev {PORT} clsact", check=False)


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    run_case("no rule", [], n)
    run_case("trap only", ["dst_port 5301 action trap"], n)
    run_case("trap prio1 + drop prio2 (as pie_order_probe)", ["dst_port 5301 action trap", "action drop"], n)
    run_case("drop prio1 dst-only + nothing", ["action drop"], n)


if __name__ == "__main__":
    import policy_ctl  # PIE must be empty: st1008f-policy dst-0/8 off for the run, restored after
    with policy_ctl.classes_off(nb.sw, ["dst-0/8"]):
        main()
