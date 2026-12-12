#!/usr/bin/env python3
"""CPU cost of the #235 pollers on the box: /proc/stat busy ticks over a window, poll off vs on.

Usage: counter_poll_cost.py --ip A.B.C.D [--window 30] [--rounds 2]
Switches debugfs realtek_otto_stats/mac_err_poll (and glb_irq with --glb); leaves both as found.
Log: tmp/logs/counter_poll_cost.log
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           cwd=Path(__file__).parent).stdout.strip())
LOG = ROOT / "tmp/logs/counter_poll_cost.log"
D = "/sys/kernel/debug/realtek_otto_stats"
# jiffies (USER_HZ 100) busy = all but idle+iowait, summed over both VPEs; window = wall seconds
REMOTE = ('read -r _ a b c i w x y z _ < /proc/stat; sleep {w}; read -r _ a2 b2 c2 i2 w2 x2 y2 z2 _ < /proc/stat; '
          'echo $(( (a2+b2+c2+x2+y2+z2) - (a+b+c+x+y+z) ))')


def log(msg):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")
    print(msg)


def ssh(ip, cmd, timeout):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", f"root@{ip}", cmd], capture_output=True, text=True, timeout=timeout)
    return r.stdout.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", required=True)
    ap.add_argument("--window", type=int, default=30)
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--glb", action="store_true", help="also toggle glb_irq with the poll")
    a = ap.parse_args()
    files = ["mac_err_poll"] + (["glb_irq"] if a.glb else [])
    prev = ssh(a.ip, f"cat {D}/mac_err_poll", 20)
    res = {0: [], 1: []}
    try:
        for r in range(a.rounds):
            for state in (0, 1):
                ssh(a.ip, "; ".join(f"echo {state} > {D}/{f}" for f in files), 20)
                ssh(a.ip, "sleep 3", 20)  # settle
                ticks = int(ssh(a.ip, REMOTE.format(w=a.window), a.window + 30))
                res[state].append(ticks)
                log(f"round {r} poll {state}: {ticks} busy ticks / {a.window} s = {ticks / a.window:.2f} ticks/s")
    finally:
        ssh(a.ip, f"echo {prev} > {D}/mac_err_poll" + (f"; echo 0 > {D}/glb_irq" if a.glb else ""), 20)
    for s in (0, 1):
        log(f"poll {s}: mean {sum(res[s]) / len(res[s]) / a.window:.2f} ticks/s over {res[s]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
