#!/usr/bin/env python3
"""N software reboots of the bench unit; per boot print the selftest 'result: sfp' line (#162).

Wait = ssh poll paced by ssh ConnectTimeout=2 (LAN RTT <1 ms; 2 s covers a SYN retry),
bounded by a 150 s deadline per boot (cold boot to selftest summary ~45 s, x3 host-process rule).
Log: ./tmp/logs/selftest_reboot_check.log
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
LOG = REPO / "tmp" / "logs" / "selftest_reboot_check.log"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=2", "-o", "StrictHostKeyChecking=no"]
DEADLINE_S = 150


def say(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def ssh(ip, cmd):
    r = subprocess.run(SSH + [f"root@{ip}", cmd], capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--ip", default=boards.BENCH_IP)
    a = ap.parse_args()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    fails = 0
    for i in range(1, a.n + 1):
        _, old = ssh(a.ip, "cat /proc/sys/kernel/random/boot_id")
        say(f"boot {i}: old boot_id {old}; rebooting")
        ssh(a.ip, "reboot")
        t0 = time.monotonic()
        line = None
        while time.monotonic() - t0 < DEADLINE_S:
            rc, out = ssh(a.ip, "b=$(cat /proc/sys/kernel/random/boot_id); echo $b; "
                          "[ -s /tmp/st1008f-selftest.summary ] && grep '^result: sfp' /tmp/st1008f-selftest.log")
            parts = out.splitlines()
            if rc == 0 and len(parts) >= 2 and parts[0] != old:
                line = parts[1]
                break
        el = time.monotonic() - t0
        if line is None:
            say(f"boot {i}: FAIL no sfp result within {DEADLINE_S} s (elapsed {el:.0f} s)")
            fails += 1
        else:
            ok = " PASS " in line
            fails += not ok
            say(f"boot {i}: {'PASS' if ok else 'FAIL'} after {el:.0f} s: {line}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
