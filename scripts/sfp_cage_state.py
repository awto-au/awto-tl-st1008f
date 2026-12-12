#!/usr/bin/env python3
"""Read-only snapshot of one cage: SerDes register dump, AQR113C MMD state, carrier (#243).

./scripts/sfp_cage_state.py --ip 192.168.25.56 --cage 4 [--label X]
Cage N = lanN = SerDes N+1. Output tmp/logs/sfp_cage_state-<label>.log (also stdout).
"""
import argparse
import os
import subprocess
import sys
import time

REPO = os.environ.get("ST1008F_REPO") or subprocess.run(
    ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
    cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
SSH_T = 20  # one ssh round trip incl. 12 SerDes page dump (~1 s) x 20

# AQR113C regs worth a diff: (devad, reg, name)
MMD = [(7, 0xc800, "AN vendor status (speed code)"), (7, 0x0001, "AN status"),
       (7, 0xc810, "AN vendor 0xc810"), (4, 0xe812, "PHY XS IF status"),
       (4, 0x0001, "PHY XS status"), (3, 0x0001, "PCS status"),
       (1, 0x0001, "PMA status"), (30, 0xc831, "VEND1 0xc831"),
       (30, 0x0310, "VEND1 rate adapt 100M")]


def ssh(ip, cmd):
    r = subprocess.run(["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", f"root@{ip}", cmd],
                       capture_output=True, text=True, timeout=SSH_T)
    return r.stdout + r.stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", required=True)
    ap.add_argument("--cage", type=int, required=True)
    ap.add_argument("--label", default="")
    ap.add_argument("--samples", type=int, default=10)
    a = ap.parse_args()
    lan, sds = f"lan{a.cage}", a.cage + 1
    label = a.label or f"{a.ip}-{lan}-{time.strftime('%Y%m%d-%H%M%S')}"
    os.makedirs(f"{REPO}/tmp/logs", exist_ok=True)
    out = open(f"{REPO}/tmp/logs/sfp_cage_state-{label}.log", "w")

    def p(s=""):
        print(s)
        out.write(s + "\n")

    p(f"# {a.ip} {lan} SerDes {sds} {time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
    p(ssh(a.ip, f"ethtool {lan} | grep -i 'speed\\|link detected\\|advertised link' -A1; "
                f"echo carrier_changes=$(cat /sys/class/net/{lan}/carrier_changes) "
                f"operstate=$(cat /sys/class/net/{lan}/operstate)"))
    p(ssh(a.ip, "dmesg | grep -i 'SerDes %d \\|sfp-p%d\\|%s' | tail -12" % (sds, a.cage, lan)))
    bus = f"smbus:sfp-p{a.cage}"
    p("## AQR MMD samples (0.5 s apart)")
    for dev, reg, name in MMD:
        vals = ssh(a.ip, f"for i in $(seq {a.samples}); do mdio {bus} mmd 17:{dev} raw {reg:#x}; "
                         f"usleep 500000 2>/dev/null || sleep 1; done").split()
        p(f"{dev}.{reg:#06x} {name}: {' '.join(vals)}")
    p("## SerDes registers")
    p(ssh(a.ip, f"cat /sys/kernel/debug/realtek_otto_serdes/serdes.{sds}/registers"))
    p(ssh(a.ip, f"cat /sys/kernel/debug/realtek_otto_serdes/serdes.{sds}/rx_cal_stats; "
                f"echo link {sds} > /sys/kernel/debug/rtl-otto-pcs/sds; cat /sys/kernel/debug/rtl-otto-pcs/sds"))
    out.close()


if __name__ == "__main__":
    sys.exit(main())
