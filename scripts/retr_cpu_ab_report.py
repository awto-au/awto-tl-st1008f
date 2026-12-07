#!/usr/bin/env python3
"""Summarise tmp/logs/retr_cpu_ab-*.json (newest, or argv[1]) per block and -P: mean (min-max) over the runs (#199)."""

from __future__ import annotations

import json
import statistics as st
import sys
from pathlib import Path

LOGS = Path(__file__).resolve().parent.parent / "tmp" / "logs"
KEYS = [("mbps", "Mbit/s", 0), ("retr", "retr", 0), ("busy_pct", "busy%", 2), ("busiest_pct", "max core%", 1),
        ("soft_pct", "soft%", 2), ("sys_pct", "sys%", 2), ("iperf_thread_pct", "iperf thr%", 1),
        ("ksoftirqd_pct", "ksoftirqd%", 2), ("cpu_s_per_GB", "cpu-s/GB", 3), ("core_pct_per_gbit", "core%/Gbit/s", 2),
        ("cpu_woomera", "woomera%", 1)]


def main() -> int:
    f = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted(LOGS.glob("retr_cpu_ab-*.json"))[-1]
    d = json.loads(f.read_text())
    print(f"{f.name} ncpu={d['ncpu']} final={d.get('final_readback')}")
    for p in (1, 2):
        print(f"\n-P{p}")
        print("blk val  idle%  " + "  ".join(k[1] for k in KEYS))
        for b in d["blocks"]:
            rs = [r for r in b["runs"] if r["P"] == p]
            cells = []
            for k, _, nd in KEYS:
                v = [r[k] for r in rs if r[k] is not None]
                cells.append(f"{st.mean(v):.{nd}f} ({min(v):.{nd}f}-{max(v):.{nd}f})")
            print(f"{b['idx']}  {b['val']:>4}  {b['idle']['busy_pct']:.2f}  " + "  ".join(cells))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
