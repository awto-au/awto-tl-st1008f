#!/usr/bin/env python3
"""console_stats — timings mined from the console log of the boots normal work produces (no test loops).

    python3 scripts/console_stats.py reboot [--last N]   # Linux `reboot` sent -> stock U-Boot banner, s
    python3 scripts/console_stats.py shutdown [--last N] # procd `- shutdown -` -> `reboot: Restarting system`, s

- reboot: from the daemon's `[TX hh:mm:ss] 'reboot\\r'` marker to the next stock banner, timed by the
  first daemon timestamp after the banner (`[TX hh:mm:ss] <policy> ...` or `[daemon] ... <ISO time>`);
  resolution 1 s. Reboots where the flow gave up and power-cycled (a `[daemon] open` before the banner)
  are counted separately: their banner times the relay, not the reboot. Sizes restart_board's SOFT_S (scripts/st1008_ramload.py).
- shutdown: kernel timestamps, same boot (no `Linux version` between). Sizes the shutdown watchdog deadline
  (st1008f-shutdown-wdt, docs/hardware.md#watchdog).
- Log: tmp/logs/console_stats.log
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/console_stats.log"
CONSOLE = ROOT / "logs/serial/st1008-console.log"
TX = re.compile(r"^\[TX (\d\d:\d\d:\d\d)\]")
DAEMON_T = re.compile(r"^\[daemon\] .* (\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d))")
STOCK = "U-Boot 2011.12"
WINDOW = 400  # lines after a reboot to look for the banner: a reboot prints ~60-150 lines before it


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def secs(hms: str) -> int:
    t = datetime.strptime(hms, "%H:%M:%S")
    return t.hour * 3600 + t.minute * 60 + t.second


def reboot_times(lines: list[str]) -> tuple[list[int], int]:
    out, cut = [], 0
    for i, ln in enumerate(lines):
        m = TX.match(ln)
        if not m or "'reboot\\\\r'" not in ln and "'reboot -f\\\\r'" not in ln:
            continue
        t0 = secs(m[1])
        banner = None
        for j in range(i + 1, min(i + WINDOW, len(lines))):
            if STOCK in lines[j]:
                banner = j
                break
            if "relay" in lines[j] or lines[j].startswith("[daemon] open"):
                break  # the flow restarted the daemon for a relay power cycle: not a software reboot
        if banner is None:
            cut += 1
            continue
        for k in range(banner, min(banner + 60, len(lines))):
            t = TX.match(lines[k]) or DAEMON_T.match(lines[k])
            if t:
                dt = secs(t[1] if TX.match(lines[k]) else t[2]) - t0
                out.append(dt % 86400)
                break
    return out, cut


KTS = r"\[\s*(\d+\.\d+)\] "
SHUT = re.compile(KTS + r"procd: - shutdown -")
RESTART = re.compile(KTS + r"reboot: Restarting system")
SLOW_S = 18.0  # shutdowns listed by console line: above the 2026-12 p90 (16 s), for review


def shutdown_times(lines: list[str]) -> tuple[list[float], int]:
    """(durations s, shutdowns with no restart line before the next boot: hung / reset / power cut)."""
    out, cut, t0, i0 = [], 0, None, 0
    for i, ln in enumerate(lines):
        if m := SHUT.search(ln):
            cut += t0 is not None
            t0, i0 = float(m[1]), i
        elif t0 is not None and (m := RESTART.search(ln)):
            out.append(round(float(m[1]) - t0, 1))
            if out[-1] > SLOW_S:
                log(f"  slow shutdown {out[-1]} s at console line {i0 + 1}")
            t0 = None
        elif t0 is not None and "Linux version" in ln:
            cut += 1
            t0 = None
    return out, cut


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("metric", choices=["reboot", "shutdown"])
    ap.add_argument("--last", type=int, default=0, help="only the last N reboots")
    a = ap.parse_args()
    lines = CONSOLE.read_text(errors="replace").splitlines()
    if a.metric == "shutdown":
        v, cut = shutdown_times(lines)
        v = v[-a.last:] if a.last else v
        if not v:
            log("shutdown: none in the console log")
            return 1
        s = sorted(v)
        log(f"shutdown -> restart (kernel time): n {len(s)}, min {s[0]} s, median {s[len(s) // 2]} s, "
            f"p90 {s[int(len(s) * 0.9)]} s, max {s[-1]} s; last 10: {v[-10:]}; no restart line: {cut}")
        return 0
    v, cut = reboot_times(lines)
    if a.last:
        v = v[-a.last:]
    if not v:
        log("reboot: no timed reboots in the console log")
        return 1
    s = sorted(v)
    log(f"reboot -> stock banner (+<=1 s to the next daemon stamp): n {len(s)}, min {s[0]} s, "
        f"median {s[len(s) // 2]} s, max {s[-1]} s; last 10: {v[-10:]}; no banner before a relay: {cut}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
