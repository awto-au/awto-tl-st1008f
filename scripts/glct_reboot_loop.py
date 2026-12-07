#!/usr/bin/env python3
"""glct_reboot_loop — N flash-OpenWrt reboots on the bench unit, trace collected after each (#197). Bench unit only.

- Per boot: `reboot` over ssh, wait down then up, wait uptime >= 66 s (trace ends at 60 s), run glct_boot_trace collect.
- Caps: down 30 s, up 150 s (flash boot to ssh ~45 s x 3), per step. Expiry = stop, rc 3. Log tmp/logs/glct_reboot_loop.log.
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/glct_reboot_loop.log"
SSH = ["ssh", "-q", "-o", "ConnectTimeout=3", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", f"root@{BENCH_IP}"]


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ssh(cmd, tmo=8):
    try:
        r = subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=tmo)
        return r.returncode, r.stdout
    except subprocess.TimeoutExpired:
        return 124, ""


def wait(pred, limit, what):
    t0 = time.time()
    while time.time() - t0 < limit:
        if pred():
            return time.time() - t0
        time.sleep(1)  # poll period 1 s: boot events are tens of seconds
    log(f"TIMEOUT {what} after {limit} s")
    return None


NUDGED = [False]


def nudge_lan8():
    """After a Linux reboot the host 10G NIC stays link-down until lan8 is bounced on the console (2026-12-07)."""
    subprocess.run([sys.executable, str(ROOT / "scripts/switch_console.py"), "send", "ip link set lan8 down; ip link set lan8 up", "--secs", "3"],
                   capture_output=True, timeout=20)
    log("nudge: lan8 bounced over the console")


def uptime():
    rc, out = ssh("cut -d. -f1 /proc/uptime", 6)
    return int(out.strip()) if rc == 0 and out.strip().isdigit() else None


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-n", type=int, default=7)
    a = ap.parse_args()
    for i in range(1, a.n + 1):
        ssh("reboot", 8)
        if wait(lambda: uptime() is None, 30, "down") is None:
            return 3
        NUDGED[0] = False
        t_dn = time.time()

        def up():
            if uptime() is not None:
                return True
            if not NUDGED[0] and time.time() - t_dn > 75:  # flash boot to ports ~60 s; link-down NIC after that = needs the bounce
                NUDGED[0] = True
                nudge_lan8()
            return False
        if wait(up, 190, "up") is None:
            return 3
        if wait(lambda: (uptime() or 0) >= 66, 90, "uptime 66 s") is None:
            return 3
        r = subprocess.run([sys.executable, str(ROOT / "scripts/glct_boot_trace.py"), "collect"], capture_output=True, text=True, timeout=60)
        m = re.search(r"collect .*", r.stdout + r.stderr)
        log(f"boot {i}/{a.n}: {m[0] if m else (r.stdout + r.stderr)[-200:]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
