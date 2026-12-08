#!/usr/bin/env python3
"""boot_ab — controlled A/B of boot time, SPI 25.5 (A) vs fast (B), same image/U-Boot, sw2 (#50, #114).

- `run [--n 3]`: per round A then B; condition = `st1008f_turbo` env (A adds spi=25) set via
  `./dev.py uboot-chain-env turbo set --ssh`; software `reboot`; stages from the console ts log
  (ms since stock banner); Linux stages via boot_timeline. Saves tmp/boot-ab/boots.json.
- `table`: median / min / max per stage and condition from the saved json.
- Gate before each reboot: uptime >= GATE_S so every boot starts from the same state.
- Log: tmp/logs/boot_ab.log
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TS_LOG = ROOT / "logs/serial/st1008-console.ts.log"
OUT = ROOT / "tmp/boot-ab"
LOG = ROOT / "tmp/logs/boot_ab.log"
IP = "192.168.25.56"
assert BENCH_IP == IP, "boot_ab runs on sw2 only"
B_PROFILE = "cpu=1325,ddr=662,sram=500,swcore=608"
PROFILES = {"A": B_PROFILE + ",spi=25", "B": B_PROFILE}
GATE_S = 150   # uptime before the reboot; one fixed state per boot (a boot is ~60 s to bridge up, x2.5)
STALL_S = 60   # no new ts-log byte for 60 s while booting = hung (CLAUDE.md host-process stall rule)
BOOT_MAX_S = 180  # 3x the ~60 s boot to bridge up
MARKS = [  # (name, regex) first match after the stock banner
    ("our_uboot", r"U-Boot 2026\."),
    ("load_kernel", r"Booting kernel from Legacy Image"),
    ("uncompress", r"Uncompressing Kernel Image"),
    ("start_kernel", r"Starting kernel \.\.\."),
    ("init", r"Run /sbin/init as init process"),
    ("procd", r"procd: - init -"),
    ("first_lan_up", r"\blan\d+: Link is Up"),
    ("bridge_up", r"switch: port \d+\(lan\d+\) entered forwarding state"),
]
STAGES = [  # (stage, from, to); from None = stock banner (0)
    ("stock U-Boot -> our U-Boot", None, "our_uboot"),
    ("our U-Boot -> kernel start (autoboot, clocks, load, uncompress)", "our_uboot", "start_kernel"),
    ("  kernel read+verify (flash)", "load_kernel", "uncompress"),
    ("  uncompress", "uncompress", "start_kernel"),
    ("kernel start -> init", "start_kernel", "init"),
    ("init -> procd init", "init", "procd"),
    ("init -> first lan up", "init", "first_lan_up"),
    ("init -> bridge up", "init", "bridge_up"),
    ("stock banner -> bridge up (total)", None, "bridge_up"),
]


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def ssh(cmd: str, t: float = 15) -> str:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{IP}", cmd],
                       capture_output=True, text=True, timeout=t)
    return r.stdout


def uptime() -> float:
    return float(ssh("cat /proc/uptime").split()[0])


def wait_ssh(deadline_s: float) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < deadline_s:
        try:
            if ssh("true", 6) is not None and ssh("echo ok", 6).strip() == "ok":
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(1)
    raise SystemExit(f"FAIL ssh not up in {deadline_s} s")


def set_cond(cond: str) -> None:
    r = subprocess.run(["./dev.py", "uboot-chain-env", "turbo", "set", PROFILES[cond], "--ssh", "--ip", IP],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    log(f"set {cond}: {PROFILES[cond]} rc={r.returncode}")
    if r.returncode:
        raise SystemExit(f"FAIL set cond {cond}: {r.stdout[-300:]}")


def parse_boot(lines: list[str]) -> dict:
    """lines of one boot (from the stock banner); ms per mark."""
    res: dict = {}
    for ln in lines:
        m = re.match(r"\[\s*(\d+) ms\] (.*)", ln)
        if not m:
            continue
        ms, txt = int(m.group(1)), m.group(2)
        for name, rx in MARKS:
            if name not in res and re.search(rx, txt):
                res[name] = ms
        if (s := re.search(r"turbo OK = .*spi (\d+) MHz", txt)):
            res["spi_mhz"] = int(s.group(1))
    return res


def boot_once(cond: str, label: str) -> dict:
    wait_t = time.monotonic()
    while (up := uptime()) < GATE_S:
        time.sleep(2)
    set_cond(cond)
    mark = TS_LOG.stat().st_size
    log(f"reboot {label} (uptime {up:.0f} s)")
    t_reboot = time.monotonic()
    try:
        ssh("reboot", 8)
    except subprocess.TimeoutExpired:
        pass
    last_size, last_growth = mark, time.monotonic()
    seg: list[str] = []
    while True:
        time.sleep(1)
        now = time.monotonic()
        size = TS_LOG.stat().st_size
        if size != last_size:
            last_size, last_growth = size, now
        with TS_LOG.open("rb") as f:
            f.seek(mark)
            txt = f.read().decode("utf-8", "replace")
        seg = txt.splitlines()
        if any("entered forwarding state" in ln for ln in seg):
            break
        if now - last_growth > STALL_S or now - t_reboot > BOOT_MAX_S:
            raise SystemExit(f"FAIL {label}: boot stalled; last line {seg[-1:]!r}")
    idx = max((i for i, ln in enumerate(seg) if "U-Boot 2011.12" in ln), default=None)
    if idx is None:
        raise SystemExit(f"FAIL {label}: no stock banner after the mark")
    res = parse_boot(seg[idx:])
    res.update(cond=cond, label=label)
    wait_ssh(60)
    res["host_ssh_s"] = round(time.monotonic() - t_reboot, 1)
    subprocess.run(["./dev.py", "boot-timeline", "run", "--ip", IP, "--label", label],
                   cwd=ROOT, capture_output=True, text=True, timeout=60)
    log(f"{label}: " + " ".join(f"{k}={v}" for k, v in res.items()))
    (OUT / f"{label}.ts.txt").write_text("\n".join(seg[idx:]) + "\n")
    return res


def bulk_read(label: str) -> dict:
    """md5 of firmware_a + firmware_b (29 MiB) with a cold page cache; seconds."""
    ssh("echo 3 > /proc/sys/vm/drop_caches", 10)
    t0 = time.monotonic()
    out = ssh("md5sum /dev/mtdblock6 /dev/mtdblock7", 90)
    dt = round(time.monotonic() - t0, 2)
    log(f"bulk {label}: {dt} s {out.split()[::2]}")
    return {"label": label, "s": dt, "md5": out.split()[::2], "fastread": ssh("cat /sys/module/spi_realtek_rtl/parameters/fastread").strip()}


def cmd_run(n: int) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    boots, bulks = [], []
    for i in range(1, n + 1):
        for cond in "AB":
            boots.append(boot_once(cond, f"ab-{cond}{i}"))
            if i == n:
                bulks.append({**bulk_read(f"{cond}"), "cond": cond})
            (OUT / "boots.json").write_text(json.dumps({"boots": boots, "bulk": bulks}, indent=1))


def cmd_table() -> None:
    d = json.loads((OUT / "boots.json").read_text())
    print(f"{'stage':64s} {'A med':>8} {'A min-max':>13} {'B med':>8} {'B min-max':>13} {'delta s':>8} {'%':>6}")
    for name, a, b in STAGES:
        vals = {}
        for c in "AB":
            vals[c] = [((x[b] - (x[a] if a else 0)) / 1000) for x in d["boots"] if x["cond"] == c and b in x and (a is None or a in x)]
        if not all(vals.values()):
            continue
        ma, mb = statistics.median(vals["A"]), statistics.median(vals["B"])
        print(f"{name:64s} {ma:8.2f} {min(vals['A']):6.2f}-{max(vals['A']):5.2f} {mb:8.2f} {min(vals['B']):6.2f}-{max(vals['B']):5.2f} "
              f"{mb - ma:8.2f} {100 * (mb - ma) / ma:6.1f}")
    for c in "AB":
        print(c, "spi_mhz", [x.get("spi_mhz") for x in d["boots"] if x["cond"] == c],
              "host_ssh_s", [x.get("host_ssh_s") for x in d["boots"] if x["cond"] == c])
    print("bulk", d.get("bulk"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run", "table"])
    ap.add_argument("--n", type=int, default=3)
    a = ap.parse_args()
    cmd_run(a.n) if a.mode == "run" else cmd_table()
