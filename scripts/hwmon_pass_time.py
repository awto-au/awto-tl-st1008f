#!/usr/bin/env python3
"""Wall time of one pass over all SFP hwmon input/alarm values on the box (#79).

- Timed on the box with /proc/uptime (10 ms resolution), N passes; first pass after idle is cold (cache expired).
- Pass = cat of every *_input file (--all: every attribute) under hwmon dirs named sfp_* / smbussfp*.
- Log: tmp/logs/hwmon_pass_time.log
"""
import argparse
import logging
import subprocess
import sys
import time

REMOTE = r'''
for i in $(seq 1 %d); do
  a=$(cut -d' ' -f1 /proc/uptime)
  for h in /sys/class/hwmon/hwmon*; do
    case "$(cat $h/name)" in sfp_*|smbussfp*) cat $h/temp*_%s $h/in*_%s $h/curr*_%s $h/power*_%s >/dev/null 2>&1;; esac
  done
  b=$(cut -d' ' -f1 /proc/uptime)
  echo "$a $b"
  sleep %d
done
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.25.56")
    ap.add_argument("-n", type=int, default=6)
    ap.add_argument("--gap", type=int, default=2, help="idle seconds between passes; > 1 s cache window so each pass is cold")
    ap.add_argument("--all", action="store_true", help="read every attribute, not only *_input")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("tmp/logs/hwmon_pass_time.log")])
    g = "*" if a.all else "input"
    cmd = REMOTE % (a.n, g, g, g, g, a.gap)
    out = subprocess.run(["ssh", "-o", "ConnectTimeout=5", f"root@{a.ip}", cmd], capture_output=True, text=True,
                         timeout=a.n * (a.gap + 4) + 20)
    if out.returncode:
        logging.error("ssh rc %d: %s", out.returncode, out.stderr.strip())
        return 1
    ts = []
    for line in out.stdout.split("\n"):
        p = line.split()
        if len(p) == 2:
            ts.append(float(p[1]) - float(p[0]))
    logging.info("%s passes (s): %s", a.ip, " ".join("%.2f" % t for t in ts))
    logging.info("min %.2f  median %.2f  max %.2f", min(ts), sorted(ts)[len(ts) // 2], max(ts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
