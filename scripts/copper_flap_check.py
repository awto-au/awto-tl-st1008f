#!/usr/bin/env python3
"""Record ethtool speed/advertised modes of a copper (GLC-T) port, flap it N times, record speed each time (#180).

Wait = ssh poll of carrier, bounded by 30 s per flap (copper AN ~3-5 s, x6 host/PHY margin; expiry is logged as NO LINK).
Log: ./tmp/logs/copper_flap_check.log
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
LOG = REPO / "tmp" / "logs" / "copper_flap_check.log"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2"]
DEADLINE_S = 30


def say(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def ssh(ip, cmd):
    return subprocess.run(SSH + [f"root@{ip}", cmd], capture_output=True, text=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("-n", type=int, default=5)
    ap.add_argument("--ip", default=boards.BENCH_IP)
    a = ap.parse_args()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    p = a.port
    say(f"{p} before:\n" + ssh(a.ip, f"ethtool {p} | grep -E 'Supported link modes|Advertised link modes|Speed|Duplex|Link detected|^\\s+[0-9]+base'"))
    bad = 0
    for i in range(1, a.n + 1):
        ssh(a.ip, f"ip link set {p} down; ip link set {p} up")
        t0 = time.monotonic()
        res = None
        while time.monotonic() - t0 < DEADLINE_S:
            out = ssh(a.ip, f"[ \"$(cat /sys/class/net/{p}/carrier)\" = 1 ] && ethtool {p} | grep -E 'Speed|Duplex'")
            if out:
                res = " ".join(out.split())
                break
        el = time.monotonic() - t0
        if res is None:
            say(f"flap {i}: NO LINK within {DEADLINE_S} s")
            bad += 1
        else:
            ok = "1000Mb/s" in res and "Full" in res
            bad += not ok
            say(f"flap {i}: {'OK' if ok else 'BAD'} after {el:.1f} s: {res}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
