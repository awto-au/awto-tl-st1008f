#!/usr/bin/env python3
"""svc_stop_path_repro — stop a service on the bench unit while pinging natlan -> natwan; snapshot switch state before/during/after (#214).

Usage: ./scripts/svc_stop_path_repro.py <init-script-name|killall:<proc>> [--watch 45] [--start]
Needs `nat_bench.py setup` + `mode nat` first. Log tmp/logs/svc_stop_path_repro.log, snapshots tmp/logs/svc_stop_<tag>_<phase>.txt
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/svc_stop_path_repro.log"
SNAP = ("echo '## logread'; logread | tail -40; echo '## ip -s link'; ip -s link; echo '## fdb'; bridge fdb show; "
        "echo '## route'; ip route; ip rule; echo '## nft'; nft list ruleset; echo '## ubus'; ubus call network.interface dump; "
        "echo '## ps'; ps; echo '## procd'; ubus call service list; echo '## arp'; ip neigh")


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ping1() -> bool:
    return nb.host_run(["ip", "netns", "exec", nb.NS_LAN, "ping", "-c", "1", "-W", "1", nb.H_WAN], check=False, timeout=10).returncode == 0


def snap(tag: str, phase: str) -> None:
    out = nb.sw(SNAP, check=False, tmo=40)  # ssh + ~10 small reads; 40 s = 2x SSH_TMO_S for the big nft/ubus dumps
    (ROOT / f"tmp/logs/svc_stop_{tag}_{phase}.txt").write_text(out)
    log(f"snapshot {phase}: {len(out)} bytes")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("target")
    ap.add_argument("--watch", type=int, default=45, help="s to watch the path after the stop; 45 = 1.5x the 30 s outage seen")
    ap.add_argument("--start", action="store_true", help="after the watch, start the service again and watch again")
    a = ap.parse_args()
    tag = a.target.replace(":", "_")
    cmd = f"killall {a.target[8:]}" if a.target.startswith("killall:") else f"/etc/init.d/{a.target} stop"
    log(f"path before: {'up' if ping1() else 'DOWN'}")
    snap(tag, "before")
    nb.sw("logger -t repro 'STOP issued'")
    t0 = time.time()
    log(f"run: {cmd}")
    nb.sw(cmd, check=False, tmo=30)
    first_down = up_again = None
    while time.time() - t0 < a.watch:
        ok = ping1()
        t = time.time() - t0
        if not ok and first_down is None:
            first_down = t
            log(f"path DOWN at +{t:.1f}s")
            try:
                snap(tag, "during")
            except SystemExit as e:
                log(f"snapshot during failed: {e}")
        if ok and first_down is not None and up_again is None:
            up_again = t
            log(f"path UP again at +{t:.1f}s")
            break
        if ok:
            time.sleep(0.3)  # ping pacing; ping -W 1 already paces when down
    log(f"result: first_down={first_down} up_again={up_again}")
    snap(tag, "after")
    if a.start:
        t0 = time.time()
        nb.sw(f"/etc/init.d/{a.target} start", check=False, tmo=30)
        bad = 0
        while time.time() - t0 < 15:
            if not ping1():
                bad += 1
            time.sleep(0.3)
        log(f"start: {bad} failed pings in 15 s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
