#!/usr/bin/env python3
"""lan8_carrier_repro — host NIC carrier vs sw2 lan8 over software reboots (#203 part 2).

- Per reboot: `ssh reboot` on sw2, timestamp every host `ip monitor link dev <nic>` event (read-only),
  then after the boot read sw2 lan8 state and map the kernel `lan8: Link is Up` line to host time.
- Output per reboot: host carrier at +5/+15/+30/+60 s, host up time, sw2 lan8 up time, lag.
- Stuck (host carrier 0 at the end while sw2 lan8 up): diagnostics from both sides, then lan8 down/up
  on sw2 and the recovery time. Host config is never changed.
- No sleep: waits are `select` on the monitor pipe with a bounded timeout.
- Log: tmp/logs/lan8_carrier_repro.log; JSON: tmp/lan8-repro/runs.json
"""
from __future__ import annotations

import argparse
import json
import re
import select
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/lan8_carrier_repro.log"
OUT = ROOT / "tmp/lan8-repro/runs.json"
IP = "192.168.25.56"
assert BENCH_IP == IP, "runs on sw2 only"
OFFSETS = (5, 15, 30, 60)
WATCH_S = 90      # reboot + boot to bridge up is ~46-60 s (docs/boot A/B, #50); 1.5x
RECOVER_S = 20    # after lan8 down/up on sw2: ConnectX-3 follow time was 7-9 s in the 12-boot log; 2x


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def ssh(cmd: str, t: float = 15) -> str:
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{IP}", cmd],
                           capture_output=True, text=True, timeout=t)
        return r.stdout
    except subprocess.TimeoutExpired:
        return ""


def host(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=20).stdout


def carrier(nic: str) -> int:
    try:
        return int(Path(f"/sys/class/net/{nic}/carrier").read_text())
    except (OSError, ValueError):
        return 0


def watch(mon: subprocess.Popen, nic: str, until: float, events: list) -> None:
    """collect link events until `until` (time.time()); select timeout = remaining time."""
    while (rem := until - time.time()) > 0:
        r, _, _ = select.select([mon.stdout], [], [], rem)
        if not r:
            return
        ln = mon.stdout.readline()
        if not ln:
            return
        m = re.search(r"state (UP|DOWN)", ln)
        flags = re.search(r"<([^>]*)>", ln)
        if m and flags:
            events.append((time.time(), "NO-CARRIER" not in flags.group(1) and "LOWER_UP" in flags.group(1)))


def state_at(events: list, t0: float, start: int, off: float) -> int:
    s = start
    for t, up in events:
        if t - t0 <= off:
            s = int(up)
    return s


def sw2_lan8() -> dict:
    up = float(ssh("cat /proc/uptime").split()[0] or 0)
    t_now = time.time()
    dm = ssh("dmesg | grep -E 'lan8: Link is|SerDes 9 configured|lan8: configuring'")
    lines = []
    for ln in dm.splitlines():
        m = re.match(r"\[\s*([\d.]+)\] (.*)", ln)
        if m:
            lines.append((t_now - up + float(m.group(1)), m.group(2)))
    return {"uptime": up, "lines": lines,
            "state": ssh("cat /sys/kernel/debug/sfp-p8/state | grep -E 'Main state|rx_los|tx_fault|tx_disable'"),
            "oper": ssh("cat /sys/class/net/lan8/operstate /sys/class/net/lan8/carrier").split()}


def one(nic: str, label: str, gate_s: int) -> dict:
    up = float(ssh("cat /proc/uptime").split()[0] or 0)
    if up < gate_s:
        raise SystemExit(f"FAIL gate: sw2 uptime {up:.0f} s < {gate_s} s (sw2 not settled; rerun)")
    mon = subprocess.Popen(["ip", "monitor", "link", "dev", nic], stdout=subprocess.PIPE, text=True)
    start = carrier(nic)
    events: list = []
    t0 = time.time()
    log(f"reboot {label} (sw2 uptime {up:.0f} s, host {nic} carrier {start})")
    ssh("reboot", 8)
    watch(mon, nic, t0 + WATCH_S, events)
    end = carrier(nic)
    res = {"label": label, "t0": t0, "start": start, "end": end,
           "carrier_at": {f"+{o}s": state_at(events, t0, start, o) for o in OFFSETS},
           "events_s": [(round(t - t0, 1), int(u)) for t, u in events]}
    s = sw2_lan8()
    res["sw2"] = {"oper": s["oper"], "state": s["state"].replace("\n", " ; "),
                  "lines_s": [(round(t - t0, 1), x) for t, x in s["lines"]]}
    ups = [t - t0 for t, u in events if u]
    res["host_up_s"] = round(ups[-1], 1) if ups else None
    lan8_up = [t - t0 for t, x in s["lines"] if "Link is Up" in x]
    res["sw2_lan8_up_s"] = [round(x, 1) for x in lan8_up]
    if res["host_up_s"] and lan8_up:
        res["lag_s"] = round(res["host_up_s"] - lan8_up[-1], 1)
    if not end and s["oper"][:1] == ["up"]:
        res["stuck"] = True
        res["host_ethtool"] = host(["ethtool", nic])
        res["host_stats"] = host(["ethtool", "-S", nic])
        res["sw2_ethtool_lan8"] = ssh("ethtool lan8; ethtool -m lan8 | grep -iE 'rx|tx|signal' | head -8")
        t1 = time.time()
        ssh("ip link set lan8 down; ip link set lan8 up", 10)
        ev2: list = []
        watch(mon, nic, t1 + RECOVER_S, ev2)
        res["recover_events_s"] = [(round(t - t1, 1), int(u)) for t, u in ev2]
        res["recovered"] = bool(carrier(nic))
    mon.terminate()
    log(f"{label}: " + json.dumps({k: v for k, v in res.items() if k not in ("host_ethtool", "host_stats", "sw2_ethtool_lan8")}))
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nic", default="enp7s0")
    ap.add_argument("-n", type=int, default=4)
    ap.add_argument("--gate", type=int, default=60, help="min sw2 uptime before each reboot (s)")
    a = ap.parse_args()
    runs = []
    for i in range(1, a.n + 1):
        runs.append(one(a.nic, f"lan8-{i}", a.gate))
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(runs, indent=1))
    log("done")


if __name__ == "__main__":
    main()
