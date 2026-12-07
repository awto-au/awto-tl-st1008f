#!/usr/bin/env python3
"""glct_boot_stats — per-boot lan1/lan2 GLC-T outcome from the console log, passive (#188).

- One row per Linux boot: kernel build line, module in cage 1/2, lan1 PHY attach, lan2 configure,
  lan1 link-up time (or none before the next boot), "lost SGMII" / PHY-halt lines.
Usage: glct_boot_stats.py [--last N]   Log: tmp/logs/glct_boot_stats.log
"""

from __future__ import annotations

import argparse
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONSOLE = ROOT / "logs/serial/st1008-console.log"
LOG = ROOT / "tmp/logs/glct_boot_stats.log"
TS = re.compile(rb"^\[\s*(\d+\.\d+)\]\s")


def boots(path: Path):
    cur = None
    wall = "?"	# last host stamp seen ("[TX HH:MM:SS]" from switch_console): boots carry no wall time
    with path.open("rb") as fh:
        for n, line in enumerate(fh, 1):
            tx = re.search(rb"\[TX (\d\d:\d\d:\d\d)\]", line)
            if tx:
                wall = tx[1].decode()
            if b"] Linux version" in line:
                if cur:
                    yield cur
                cur = {"build": f"line {n} after TX {wall}", "p1": "-", "p2": "-", "attach": None,
                       "lan1cfg": None, "lan2cfg": None, "up": None, "lost": [], "halt": False, "end": 0.0}
                continue
            if not cur:
                continue
            m = TS.match(line)
            t = float(m[1]) if m else None
            if t is not None:
                cur["end"] = max(cur["end"], t)
            sn = re.search(rb"sfp sfp-p([12]): module .* sn (\S+)", line)
            if sn:	# lines cut by console input can lack the serial
                cur["p" + sn[1].decode()] = sn[2].decode()
            elif b"lan1: PHY [smbus:sfp-p1" in line and cur["attach"] is None:
                cur["attach"] = t
            elif b"lan1: configuring for" in line and cur["lan1cfg"] is None:
                cur["lan1cfg"] = t
            elif b"lan2: configuring for" in line and cur["lan2cfg"] is None:
                cur["lan2cfg"] = t
            elif b"lan1: Link is Up" in line and cur["up"] is None:
                cur["up"] = t
            elif re.search(rb"sfp-p[12]:16: host mode", line) and t is not None:
                cur["lost"].append((re.search(rb"sfp-p([12])", line)[1].decode(), t))
            elif b"phy_check_link_status" in line and b"returned" in line:
                cur["halt"] = True
    if cur:
        yield cur


def fmt(v):
    return f"{v:7.2f}" if v is not None else "      -"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--last", type=int, default=40)
    a = ap.parse_args()
    rows = [b for b in boots(CONSOLE) if b["p1"] != "-" and b["attach"] is not None]
    out = [f"{'boot':28} {'p1':11} {'p2':11} lan1cfg attach lan2cfg lan1up    end  lost"]
    for b in rows[-a.last:]:
        lost = ",".join(f"p{p}@{t:.1f}" for p, t in b["lost"]) + (" HALT" if b["halt"] else "")
        out.append(f"{b['build']:28} {b['p1']:11} {b['p2']:11} {fmt(b['lan1cfg'])} {fmt(b['attach'])} {fmt(b['lan2cfg'])}"
                   f" {fmt(b['up'])} {b['end']:6.0f}  {lost}")
    gl = [b for b in rows if b["p1"].startswith("MTC")]
    judged = [b for b in gl if b["end"] - b["attach"] >= 30]	# link-up takes 2-4 s after attach
    nolink = [b for b in judged if b["up"] is None]
    out.append(f"boots with a GLC-T in cage 1, lan1 attached, >= 30 s after attach: {len(judged)}; "
               f"lan1 never up: {len(nolink)}")
    text = "\n".join(out)
    print(text)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(f"== {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n{text}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
