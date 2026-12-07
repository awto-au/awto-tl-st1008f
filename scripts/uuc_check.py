#!/usr/bin/env python3
"""uuc_check: unknown-unicast frames must not reach eth0 on the bench unit (10658eef27, #204).

- Sends N frames to an unlearned unicast MAC out of a host NIC (default enp7s0f0 -> sw2 lan8), reads sw2 eth0 rx packets before/after over ssh.
- Control: same window with no frames. PASS when burst delta - idle delta < N/10.
- Needs `sudo -n` on the host. Log: tmp/logs/uuc_check.log.
"""
from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from boards import BENCH_IP  # noqa: E402

LOG = ROOT / "tmp/logs/uuc_check.log"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def rx(ip: str) -> int:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", f"root@{ip}", "cat /sys/class/net/eth0/statistics/rx_packets"],
                       capture_output=True, text=True, timeout=15)  # one ssh round trip, < 1 s
    return int(r.stdout.strip())


def burst(iface: str, n: int, dst: str) -> None:
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
    s.bind((iface, 0))
    src = open(f"/sys/class/net/{iface}/address").read().strip()
    mac = lambda m: bytes(int(x, 16) for x in m.split(":"))  # noqa: E731
    frame = mac(dst) + mac(src) + b"\x88\xb5" + bytes(64)
    for _ in range(n):
        s.send(frame)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--iface", default="enp7s0f0")
    ap.add_argument("--ip", default=BENCH_IP)
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--dst", default="02:de:ad:00:00:01")
    ap.add_argument("--child", action="store_true", help="internal: run as root, send the burst")
    a = ap.parse_args()
    if a.child:
        burst(a.iface, a.n, a.dst)
        return 0
    t0 = rx(a.ip)
    time.sleep(1)  # idle window = the burst's length order (500 frames < 0.1 s + ssh)
    t1 = rx(a.ip)
    subprocess.run(["sudo", "-n", sys.executable, "-I", __file__, "--child", "--iface", a.iface, "--n", str(a.n), "--dst", a.dst],
                   check=True, timeout=20)  # raw send of 500 x 78 B < 0.1 s
    t2 = rx(a.ip)
    idle, sent = t1 - t0, t2 - t1
    ok = sent - idle < a.n // 10
    log(f"uuc_check {a.iface}->{a.ip}: {a.n} frames to {a.dst}; eth0 rx idle window +{idle}, burst window +{sent}: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
