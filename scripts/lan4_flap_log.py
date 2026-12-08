#!/usr/bin/env python3
"""Sample sw2-lan4 link/temp every 2 s for N seconds, then dump dmesg lines (#207). Read-only.

Usage: scripts/lan4_flap_log.py <seconds> <label>   -> tmp/logs/lan4_flap_<label>.log
2 s = ~1/5 of the shortest observed flap period (10 s); ssh is multiplexed so a sample is ~50 ms.
"""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
SAMPLE = (
    "echo T=$(cat /sys/class/hwmon/hwmon8/temp1_input) "
    "L4=$(cat /sys/class/net/lan4/carrier) L2=$(cat /sys/class/net/lan2/carrier) "
    "UP=$(cut -d' ' -f1 /proc/uptime)"
)


def main() -> None:
    secs = int(sys.argv[1])
    label = sys.argv[2]
    log = REPO / "tmp" / "logs" / f"lan4_flap_{label}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ControlMaster=auto", "-o", "ControlPersist=60",
           "-o", f"ControlPath={REPO}/tmp/ssh-cm-%h", f"root@{boards.SW2_IP}"]
    end = time.time() + secs
    with log.open("w") as f:
        # dmesg offset marker so the later dump can be cut to this window
        f.write(subprocess.run(ssh + [SAMPLE], capture_output=True, text=True, timeout=10).stdout)
        while time.time() < end:
            r = subprocess.run(ssh + [SAMPLE], capture_output=True, text=True, timeout=10)
            f.write(r.stdout or f"ssh-fail {r.stderr}\n")
            f.flush()
            time.sleep(2)
        d = subprocess.run(ssh + ["dmesg | grep -E 'lan4|lan2|sfp-p4|SerDes|stp|switch: port'"],
                           capture_output=True, text=True, timeout=20)
        f.write("--- dmesg\n" + d.stdout)


main()
