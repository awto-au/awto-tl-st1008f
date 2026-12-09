#!/usr/bin/env python3
"""lan4_nat_perf: lan4 10G perf via nat_bench, enp6s0 as only NIC (#210). Log tmp/logs/lan4_nat_perf.log."""
import subprocess, sys, time, re
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/lan4_nat_perf.log"
SW = "root@192.168.25.56"

def log(m):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {m}\n")
    print(m, flush=True)

def run(cmd, tmo=120):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=tmo, cwd=ROOT)
    return (r.stdout + r.stderr).strip()

def snap(tag):
    log(f"--- {tag} load1/ncpu: {open('/proc/loadavg').read().split()[0]}/16")
    log("host " + run("ethtool enp6s0 | grep -E 'Speed|Link detected'").replace("\n", " ") + " " + run("ip -br link show enp6s0 | cat; ip -o link show enp6s0 | grep -o 'mtu [0-9]*'"))
    log("sw2 " + run(f"ssh {SW} \"ethtool lan4 | grep -E 'Speed|Link detected'; ethtool -S lan4 | grep -E 'rx_PktsFlexibleOctetsCRCSet[01]|ParserErrors|rx_MacDiscards'; dmesg | grep -c aqr_gen1_read_status; ip link show lan4 | grep -o 'mtu [0-9]*'\"").replace("\n", " | "))

if __name__ == "__main__":
    snap(sys.argv[1])
