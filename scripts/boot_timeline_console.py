#!/usr/bin/env python3
"""boot_timeline_console — per-stage boot timeline mined from the console logs (#114). No hardware.

- Source: logs/serial/st1008-console.ts.log (every line `[ ms]` since the stock U-Boot banner).
  A boot segment starts where the ms counter falls back (stock banner at ~0).
- Stages = first line matching each milestone; table = time of each milestone (s since power-on/reset)
  and the gap to the previous one. Gaps >= --gap flagged.
- Kind: plain (no ESC, window ran out), oneshot (window request / hold), sysupgrade (previous segment
  ended in a sysupgrade reboot), other.
- `--last N` newest complete boots per kind (default 4); `--kind K` filter; `--csv`; `--markdown`.
- Ours-U-Boot-only boots (RAM boots via ramload) are marked kind ramload (no stock `Starting application`).
Log: tmp/logs/boot_timeline.log
"""
from __future__ import annotations

import argparse
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONSOLE = ROOT / "logs/serial/st1008-console.ts.log"
LOG = ROOT / "tmp/logs/boot_timeline.log"
LINE = re.compile(r"^\[\s*(\d+) ms\] ?(.*)$")
KTS = re.compile(r"^\[\s*(\d+\.\d+)\] (.*)$")

# (key, regex on the text after the console stamp); first match after the previous stage wins
STAGES = [
    ("stock_up", r"^U-Boot 2011\.12"),
    ("stock_handoff", r"## Starting application at 0x81000000"),
    ("ours_banner", r"^U-Boot 2026\."),
    ("ours_mode", r"^Mode: "),
    ("swdefaults", r"^rtk: switch defaults"),
    ("netwin_done", r"^netwin: "),
    ("autoboot_win", r"^Autoboot in \d+ s"),
    ("turbo_start", r"^bootsel: "),
    ("turbo_ok", r"^clocks: turbo OK"),
    ("bootm", r"## Booting kernel from"),
    ("lzma_done", r"Uncompressing Kernel Image"),
    ("kernel_start", r"^Starting kernel"),
    ("k_init", r"Run /sbin/init as init process"),
    ("k_preinit", r"init: - preinit -"),
    ("k_failsafe_msg", r"Press the \[f\] key"),
    ("k_procd_early", r"procd: - early -"),
    ("k_procd_init", r"procd: - init -"),
    ("linkcheck", r"linkcheck verdict"),
    ("k_net_start", r"lan\d: configuring for inband"),
    ("k_first_link", r"lan\d: Link is Up"),
    ("k_first_fwd", r"entered forwarding state"),
    ("selftest", r"st1008f-selftest: (PASS|FAIL)"),
]
# stages that are not strictly ordered with the chain above (can be missing); ordering is by ms anyway
ORDER_FREE = {"selftest", "linkcheck", "k_first_fwd", "k_first_link"}

LABEL = {
    "stock_up": "stock U-Boot banner",
    "stock_handoff": "stock: CRC + hand-off to ours",
    "ours_banner": "ours: banner",
    "ours_mode": "ours: Mode line",
    "swdefaults": "ours: switch defaults + storm",
    "netwin_done": "ours: netwin scan result",
    "autoboot_win": "ours: Autoboot window opens",
    "turbo_start": "ours: window over, bootsel",
    "turbo_ok": "ours: turbo clocks set",
    "bootm": "ours: bootm starts",
    "lzma_done": "ours: image verified, LZMA starts",
    "kernel_start": "kernel entered",
    "k_init": "kernel: /sbin/init",
    "k_preinit": "init: preinit starts",
    "k_failsafe_msg": "preinit: failsafe key window",
    "k_procd_early": "procd early",
    "k_procd_init": "procd init (rc.d)",
    "k_net_start": "netifd: first port configured",
    "k_first_link": "first lanN Link Up",
    "linkcheck": "linkcheck verdict",
    "k_first_fwd": "first port forwarding",
    "selftest": "selftest result",
}


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")


def segments(path: Path):
    """Yield (index, [(ms, text)]) per boot segment."""
    segs, cur, prev = [], [], 0
    with path.open(errors="replace") as f:
        for ln in f:
            m = LINE.match(ln.rstrip("\n"))
            if not m:
                continue
            ms = int(m.group(1))
            if ms < prev - 1000 and cur:
                segs.append(cur)
                cur = []
            prev = ms
            cur.append((ms, m.group(2)))
    if cur:
        segs.append(cur)
    return segs


def analyse(seg, prev_seg, prev2=None):
    t: dict[str, int] = {}
    kts: dict[str, float] = {}
    for key, rx in STAGES:
        r = re.compile(rx)
        for ms, text in seg:
            k = KTS.match(text)
            body = k.group(2) if k else text
            if r.search(body):
                t[key] = ms
                if k:
                    kts[key] = float(k.group(1))
                break
    # per-segment facts
    txt = "\n".join(x[1] for x in seg)
    prev_tail = "\n".join(x[1] for x in ((prev2 or [])[-400:] + (prev_seg or [])[-400:]))
    win = None
    m = re.search(r"Autoboot in (\d+) s", txt)
    if m:
        win = int(m.group(1))
    m = re.search(r"netwin: .*", txt)
    netwin = m.group(0)[:90] if m else ""
    if "Starting application at 0x81000000" not in txt:
        kind = "ramload" if "U-Boot 2026" in txt else "other"
    elif "Appending jffs2 data" in prev_tail:
        kind = "sysupgrade"
    elif win in (1, 2) and not netwin:  # power-up window 2 s, 1 s from owner 2026-12-12 (#114)
        kind = "plain"
    else:
        kind = "oneshot"
    return dict(t=t, kts=kts, win=win, netwin=netwin, kind=kind, n=len(seg),
                end=seg[-1][0] if seg else 0)


def table(rows, gap):
    keys = [k for k, _ in STAGES]
    out = []
    out.append("| stage | " + " | ".join(r["id"] for r in rows) + " | median gap |")
    out.append("|---|" + "---|" * (len(rows) + 1))
    prevs = [None] * len(rows)
    for k in keys:
        cells, gaps = [], []
        for i, r in enumerate(rows):
            v = r["t"].get(k)
            if v is None:
                cells.append("-")
                continue
            g = None if prevs[i] is None else v - prevs[i]
            prevs[i] = v
            cells.append(f"{v / 1000:.1f}" + (f" (+{g / 1000:.1f})" if g is not None else ""))
            if g is not None:
                gaps.append(g / 1000)
        if not any(c != "-" for c in cells):
            continue
        med = statistics.median(gaps) if gaps else 0
        flag = " **" if med >= gap else ""
        out.append(f"| {LABEL[k]} | " + " | ".join(cells) + f" | {med:.1f}{flag} |")
    return "\n".join(out)


def summary(complete, kinds, last):
    """One table: median time (s since stock reset) per stage per kind."""
    sel = {kd: [r for r in complete if r["kind"] == kd][-last:] for kd in kinds}
    sel = {k: v for k, v in sel.items() if v}
    out = ["| stage | " + " | ".join(f"{k} (n={len(v)})" for k, v in sel.items()) + " |",
           "|---|" + "---|" * len(sel)]
    for k, _ in STAGES:
        cells, prevs = [], {}
        for kd, rows in sel.items():
            vals = [r["t"][k] for r in rows if k in r["t"]]
            cells.append(f"{statistics.median(vals) / 1000:.1f}" if vals else "-")
        if any(c != "-" for c in cells):
            out.append(f"| {LABEL[k]} | " + " | ".join(cells) + " |")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--console", default=str(CONSOLE))
    ap.add_argument("--last", type=int, default=4, help="newest N complete boots per kind")
    ap.add_argument("--kind", help="plain|oneshot|sysupgrade|ramload")
    ap.add_argument("--gap", type=float, default=2.0, help="flag stages whose median gap >= S seconds")
    ap.add_argument("--summary", action="store_true", help="one median table, all kinds")
    ap.add_argument("--scan", action="store_true", help="list every segment with kind/window, no table")
    a = ap.parse_args()
    segs = segments(Path(a.console))
    info = [analyse(s, segs[i - 1] if i else None, segs[i - 2] if i > 1 else None) for i, s in enumerate(segs)]
    for i, r in enumerate(info):
        r["id"] = f"#{i}"
    log(f"== {len(segs)} segments in {a.console}")
    if a.scan:
        for r in info[-60:]:
            print(r["id"], r["kind"], "win", r["win"], "kernel", r["t"].get("kernel_start"), "fwd", r["t"].get("k_first_fwd"), r["netwin"])
        return 0
    complete = [r for r in info if "kernel_start" in r["t"] and "ours_banner" in r["t"]]
    if a.summary:
        txt = summary(complete, ["plain", "sysupgrade", "oneshot", "ramload"], a.last)
        print(txt)
        log(txt)
        return 0
    kinds = [a.kind] if a.kind else ["plain", "oneshot", "sysupgrade", "ramload"]
    for kd in kinds:
        rows = [r for r in complete if r["kind"] == kd][-a.last:]
        if not rows:
            continue
        head = f"### {kd}: boots {', '.join(r['id'] for r in rows)} (seconds since stock reset; +gap)"
        body = table(rows, a.gap)
        wins = ", ".join(f"{r['id']}: window {r['win']} s, {r['netwin']}" for r in rows)
        txt = f"{head}\n{body}\n- {wins}\n"
        print(txt)
        log(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
