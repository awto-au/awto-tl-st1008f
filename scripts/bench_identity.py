#!/usr/bin/env python3
"""bench_identity — which ST1008F unit is on the serial console (and is each unit who boards.py says it is).

- Per unit (mgmt IP from boards.py): read eth0 base MAC over ssh and compare with the boards.py table.
- Console owner: write `<0>bench-id-probe <unit> <nonce>` to the unit's /dev/kmsg; the unit whose marker shows in
  the console log is the one on the serial line. Read-only otherwise: no reboot, no console input.
- Exit 0 = console unit == boards.BENCH_UNIT and MACs match; 1 = mismatch; 2 = marker not seen.
- Log: tmp/logs/bench_identity.log
"""
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/bench_identity.log"
CONSOLE_LOG = ROOT / "logs/serial/st1008-console.ts.log"
UNITS = {"sw1": (boards.SW1_IP, boards.SW1_MAC), "sw2": (boards.SW2_IP, boards.SW2_MAC)}
SSH = ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
# Console daemon flushes the log within ~2 s (seen 2026-12-07); 3x = 6 s, then report 'not seen'.
SEEN_LIMIT_S = 6.0


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ssh(ip, cmd):
    r = subprocess.run(SSH + [f"root@{ip}", cmd], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stdout.strip()


def seen(marker):
    try:
        return marker in CONSOLE_LOG.read_text(errors="replace")
    except OSError:
        return False


def main():
    nonce = uuid.uuid4().hex[:8]
    owner = None
    ok = True
    for unit, (ip, mac) in UNITS.items():
        rc, got = ssh(ip, "cat /sys/class/net/eth0/address")
        if rc != 0:
            log(f"{unit} {ip}: ssh failed (rc {rc}); not probed")
            continue
        match = got.lower() == mac.lower()
        ok &= match
        log(f"{unit} {ip}: eth0 {got} {'matches' if match else 'DIFFERS from'} boards.py {mac}")
        marker = f"bench-id-probe {unit} {nonce}"
        ssh(ip, f"echo '<0>{marker}' > /dev/kmsg")
        t0 = time.monotonic()
        while time.monotonic() - t0 < SEEN_LIMIT_S and not seen(marker):
            time.sleep(0.5)  # polling the log flush: expected <= 2 s, limit SEEN_LIMIT_S
        if seen(marker):
            owner = unit
            log(f"{unit}: marker seen on the serial console after {time.monotonic() - t0:.1f} s")
        else:
            log(f"{unit}: marker NOT seen within {SEEN_LIMIT_S:.0f} s (not on the serial line)")
    if owner is None:
        log("RESULT: no unit's marker reached the console (console daemon down, or the serial line is on neither)")
        return 2
    verdict = "matches" if owner == boards.BENCH_UNIT else "DIFFERS from"
    log(f"RESULT: serial console = {owner}; boards.BENCH_UNIT = {boards.BENCH_UNIT} ({verdict}); MACs {'ok' if ok else 'MISMATCH'}")
    return 0 if owner == boards.BENCH_UNIT and ok else 1


if __name__ == "__main__":
    sys.exit(main())
