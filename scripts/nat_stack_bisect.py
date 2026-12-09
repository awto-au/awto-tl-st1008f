#!/usr/bin/env python3
"""nat_stack_bisect — runtime bisect of the stack-path (normal NAT, zc off) gap on the bench unit (#196).

- One factor at a time on the flashed image: each factor alone against the base, then cumulative, then the base again.
- Point = `nat_bench mode nat` + n x `nat_bench run -P4 --secs 10`; no flashing, no RAM boot; every change is runtime only.
- Base = zc 0 on the shipped image (rxq `l3_net_route 1`, fw4 with flowtable, fq_codel, services, IRQ both CPUs).
- Gate: before every run selwyn load1 must be <= ncpu/4 (the nat_bench uncontrolled threshold); polls, aborts at WAIT_LOAD_S.
- Restore: `restore` (also run on exit/error) undoes each change; a software `reboot` returns the flashed state.
Usage: ./dev.py nat-stack-bisect run [--n 3] [--secs 10] | list | restore | sysctl-diff
Log tmp/logs/nat_stack_bisect.log; result tmp/logs/nat_stack_bisect.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/nat_stack_bisect.log"
OUT = ROOT / "tmp/logs/nat_stack_bisect.json"
# Load poll: selwyn load1 moves over ~tens of s; 5 s poll. Deadline 15 min = a desktop burst, not a hang; expiry aborts naming the load.
WAIT_LOAD_S, POLL_S = 900, 5

P = "/sys/module/rtl838x_eth/parameters"
Q = "/sys/kernel/debug/rteth/rxq"
SERVICES = "st1008f-optics st1008f-metricsd st1008f-sfpwatch st1008f-linkcheck uhttpd collectd luci_statistics lldpd sysntpd rpcd cron sysstat"
# snmpd stays out of SERVICES to keep the #196 measurements comparable; stopping it is path-safe since #214 (nat_bench fw4 include)
IRQ = "$(awk '/eth0/{print +$1}' /proc/interrupts)"
# values from stack_normalize.SYSCTLS that differ on the flashed image (sysctl-diff); old values saved to /tmp/bisect-sysctl.old
SYSCTL = {"kernel.printk": "1 4 1 7", "net.core.bpf_jit_kallsyms": "0", "net.core.rmem_default": "212992",
          "net.core.wmem_default": "212992", "net.ipv4.tcp_ecn": "0", "net.ipv4.tcp_rmem": "4096 131072 4194304",
          "net.ipv4.tcp_wmem": "4096 16384 4194304"}
SYSCTL_APPLY = "; ".join(
    f"echo \"{k} $(cat /proc/sys/{k.replace('.', '/')})\" >> /tmp/bisect-sysctl.old; echo '{v}' > /proc/sys/{k.replace('.', '/')}"
    for k, v in SYSCTL.items())
SYSCTL_REVERT = ("while IFS= read -r l; do k=${l%% *}; v=${l#* }; echo \"$v\" > /proc/sys/$(echo $k | tr . /); done "
                 "< /tmp/bisect-sysctl.old; rm -f /tmp/bisect-sysctl.old")

# name: (apply, revert, after_mode)  after_mode: run after set_mode (set_mode rewrites it)
FACTORS = {
    "rxq_rr": (f"echo rr > {Q}", f"echo 'l3_net_route 1' > {Q}", False),
    "fw_flowrule": ("h=$(nft -a list chain inet fw4 forward | awk '/flow add/{print $NF}'); "
                    "[ -n \"$h\" ] && nft delete rule inet fw4 forward handle $h",
                    "/etc/init.d/firewall reload", False),
    "fw4_min": ("nft delete table inet fw4; nft add table inet minfw; "
                "nft add chain inet minfw forward '{ type filter hook forward priority filter; policy accept; }'",
                "nft delete table inet minfw; /etc/init.d/firewall reload", False),
    "qdisc_noqueue": ("tc qdisc replace dev eth0 root noqueue", "tc qdisc replace dev eth0 root mq", False),
    "services": (f"for s in {SERVICES}; do [ -x /etc/init.d/$s ] && /etc/init.d/$s stop >/dev/null 2>&1; done; "
                 "kill $(pidof logread) 2>/dev/null; true",
                 f"for s in {SERVICES}; do [ -x /etc/init.d/$s ] && /etc/init.d/$s start >/dev/null 2>&1; done; "
                 "/etc/init.d/log restart; true", False),
    "irq_cpu1": (f"echo 2 > /proc/irq/{IRQ}/smp_affinity", f"echo 3 > /proc/irq/{IRQ}/smp_affinity", False),
    "acct_off": ("echo 0 > /proc/sys/net/netfilter/nf_conntrack_acct", "echo 1 > /proc/sys/net/netfilter/nf_conntrack_acct", True),
    "sysctl": (SYSCTL_APPLY, SYSCTL_REVERT, False),
}
CUMULATIVE = ["rxq_rr", "fw4_min", "qdisc_noqueue", "services", "irq_cpu1", "acct_off", "sysctl"]
INDIVIDUAL = ["rxq_rr", "fw_flowrule", "fw4_min", "qdisc_noqueue", "services", "irq_cpu1", "acct_off", "sysctl"]
ZC_ON, ZC_OFF = f"echo 1 > {P}/zc", f"echo 0 > {P}/zc"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def wait_load() -> float:
    limit = (os.cpu_count() or 1) / 4
    t0 = time.time()
    while True:
        load1 = os.getloadavg()[0]
        if load1 <= limit:
            return load1
        if time.time() - t0 > WAIT_LOAD_S:
            raise SystemExit(f"selwyn load1 {load1:.1f} > {limit:.0f} for {WAIT_LOAD_S} s: aborting (limit = ncpu/4)")
        time.sleep(POLL_S)  # condition poll on selwyn load1, not a fixed delay


def wait_path(limit_s: int = 30) -> bool:
    """natlan -> natwan ping through the switch; 1 s per try, 30 s = 3x the longest blip seen (loop probe, #111)."""
    t0 = time.time()
    while time.time() - t0 < limit_s:
        if nb.host_run(["ip", "netns", "exec", nb.NS_LAN, "ping", "-c", "1", "-W", "1", nb.H_WAN], check=False, timeout=10).returncode == 0:
            return True
        time.sleep(1)  # path poll
    log(f"WARN path natlan -> natwan down for {limit_s} s")
    return False


def last_row() -> dict:
    return json.loads(nb.JSONL.read_text().strip().splitlines()[-1])


def point(label: str, active: list[str], n: int, secs: int) -> dict:
    """Apply `active` factors (already applied by caller), set mode nat, run n iperf3 -P4 and summarise."""
    nb.set_mode("nat")
    if any(FACTORS[f][2] for f in active):
        nb.sw("; ".join(FACTORS[f][0] for f in active if FACTORS[f][2]))
    state = nb.sw(f"echo zc=$(cat {P}/zc) acct=$(cat /proc/sys/net/netfilter/nf_conntrack_acct) "
                  f"irq=$(cat /proc/irq/{IRQ}/smp_affinity) qd=$(tc qdisc show dev eth0 | head -1 | cut -d' ' -f2) "
                  "nft=$(nft list tables | tr '\\n' ',')").strip()
    rows = []
    for i in range(n):
        load1 = wait_load()
        args = SimpleNamespace(secs=secs, P=4, reverse=False, udp=None, len=1460, label=f"bisect-{label}-{i}", dst=None)
        wait_path()
        try:
            rc = nb.run(args, local=False)
        except SystemExit as e:  # iperf3 connect failure in a path blip: one retry, logged
            log(f"WARN run {label} #{i} failed ({str(e)[:80]}); retry once")
            wait_path()
            rc = nb.run(args, local=False)
        if rc:
            raise SystemExit(f"nat_bench run failed at {label} #{i}")
        r = last_row()
        r["load1"] = round(load1, 2)
        rows.append(r)
    mb = [r["mbps"] for r in rows]
    res = {"label": label, "active": active, "state": state, "n": n, "mbps": mb,
           "mean": round(sum(mb) / n, 1),
           "softirq_cpu0": round(sum(r["cpu"]["cpu0"]["softirq"] for r in rows) / n, 1),
           "softirq_cpu1": round(sum(r["cpu"]["cpu1"]["softirq"] for r in rows) / n, 1),
           "busy_cpu0": round(sum(r["cpu"]["cpu0"]["busy"] for r in rows) / n, 1),
           "busy_cpu1": round(sum(r["cpu"]["cpu1"]["busy"] for r in rows) / n, 1),
           "retrans": [r.get("retrans") for r in rows], "gen_load1": [r["load1"] for r in rows],
           "uncontrolled": any(r["load1"] > (os.cpu_count() or 1) / 4 for r in rows)}
    log(f"POINT {label}: {mb} mean {res['mean']} softirq cpu0/cpu1 {res['softirq_cpu0']}/{res['softirq_cpu1']} "
        f"busy {res['busy_cpu0']}/{res['busy_cpu1']} load1 {res['gen_load1']} | {state}")
    return res


def apply(name: str) -> None:
    nb.sw(FACTORS[name][0], tmo=60)


def revert(name: str) -> None:
    nb.sw(FACTORS[name][1], check=False, tmo=60)


def restore() -> None:
    log("restore: reverting every factor, zc 1, mode teardown")
    for name in reversed(INDIVIDUAL):
        if name == "fw_flowrule":
            continue  # covered by the firewall reload of fw4_min
        revert(name)
    nb.sw(f"{ZC_ON}; /etc/init.d/firewall reload", check=False, tmo=60)
    nb.teardown()


def run(a) -> int:
    points = []
    nb.setup()
    nb.sw(f"{ZC_OFF}")
    cum: list[str] = []
    try:
        points.append(point("base", [], a.n, a.secs))
        for f in INDIVIDUAL:
            apply(f)
            points.append(point(f"only-{f}", [f], a.n, a.secs))
            revert(f)
            nb.sw("conntrack -F 2>/dev/null; true", check=False)
        for f in CUMULATIVE:
            apply(f)
            cum.append(f)
            points.append(point("cum-" + "+".join(cum), list(cum), a.n, a.secs))
        for f in reversed(CUMULATIVE):
            revert(f)
        points.append(point("base-again", [], a.n, a.secs))
    finally:
        OUT.write_text(json.dumps(points, indent=1))
        restore()
    return 0


def sysctl_diff() -> int:
    import subprocess
    import stack_normalize as sn
    live = subprocess.run(sn.ssh_cmd(nb.SW_IP) + [sn.SNAP_SYSCTL], capture_output=True, text=True, timeout=60).stdout
    cur = dict(line.split(" = ", 1) for line in live.splitlines() if " = " in line)
    for k, v in sn.SYSCTLS:
        if cur.get(k) != v:
            print(f"{k}: live {cur.get(k)!r} stack_normalize {v!r}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--n", type=int, default=3)
    r.add_argument("--secs", type=int, default=10)
    sub.add_parser("list")
    sub.add_parser("restore")
    sub.add_parser("sysctl-diff")
    a = ap.parse_args()
    if a.cmd == "list":
        for k, v in FACTORS.items():
            print(f"{k}: {v[0]}")
        return 0
    if a.cmd == "restore":
        restore()
        return 0
    if a.cmd == "sysctl-diff":
        return sysctl_diff()
    return run(a)


if __name__ == "__main__":
    sys.exit(main())
