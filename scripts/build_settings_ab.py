#!/usr/bin/env python3
"""build_settings_ab - kernel build-setting A/B driver for #27 (docs/BUILD-SETTINGS.md).

- `build NAME ...`: ./dev.py build-kernel per variant, image kept as tmp/tftp/ab27-NAME.bin.
- `bench NAME ...`: per image: `nic-bench boot --netboot` (ssh reboot, no UART/relay) at the clock picks,
  BogoMIPS check, `nic-bench run --tag ab27-NAME --runs N` (one run per point, sweep rule).
- Log: tmp/logs/build_settings_ab.log. Stall timeout: no output for 60 s = hung (kill, log last line);
  overall cap per step = 3x its measured cold worst case (build 900 s, boot 300 s, run 600 s).
"""
from __future__ import annotations

import argparse
import os
import select
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/build_settings_ab.log"
sys.path.insert(0, str(ROOT / "scripts"))
import kernel_base  # noqa: E402

PORTUP = "1 192.168.25.56/24"  # baked into /init: no console flow follows a netboot (boards.BENCH_IP)
PICKS = "--pre|turbo cpu=1350,ddr=662,lx=306,sram=500"  # bench clock picks (docs/CLOCKS.md)
BUILDS = {  # name -> build-kernel args
    "profile": ["--bench"],
    "clean": ["--bench", "--clean"],
    "hz250": ["--bench", "--clean", "--variant", "hz250"],
    "up": ["--bench", "--clean", "--up"],
    "nohighmem": ["--bench", "--clean", "--no-highmem"],
    "tune34kc": ["--bench", "--clean", "--variant", "tune34kc"],
    "tune24kc": ["--bench", "--clean", "--variant", "tune24kc"],
    "os": ["--bench", "--clean", "--variant", "os"],
}


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def run(cmd: list[str], cap: float, env: dict | None = None, watch: Path | None = None, stall: float = 60) -> tuple[int, str]:
    """Run with a 60 s stall timeout and an overall cap; returns (rc, output). `watch` = a log file whose growth counts as output."""
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
    t0 = last = time.monotonic()
    out, lastline = [], ""
    while p.poll() is None:
        if select.select([p.stdout], [], [], 5)[0]:
            ln = p.stdout.readline()
            if ln:
                last = time.monotonic()
                lastline = ln.rstrip()
                out.append(ln)
                print(ln, end="", flush=True)
        now = time.monotonic()
        if watch and watch.exists() and time.time() - watch.stat().st_mtime < 60:
            last = now
        if now - last > stall or now - t0 > cap:
            p.kill()
            log(f"TIMEOUT {' '.join(cmd)}: silence {now - last:.0f} s (limit {stall:.0f}), elapsed {now - t0:.0f} s "
                f"(cap {cap:.0f}), last line: {lastline}")
            return 124, "".join(out)
    out.append(p.stdout.read())
    print(out[-1], end="")
    return p.returncode, "".join(out)


def image() -> Path:
    return ROOT / f"tmp/tftp/mainline-{kernel_base.selected()[1:]}.bin"


def build(names: list[str]) -> int:
    for n in names:
        log(f"build {n}: {BUILDS[n]}")
        rc, _ = run([str(ROOT / "dev.py"), "build-kernel", *BUILDS[n]], 900, env=dict(os.environ, ST1008F_CHAIN_PORTUP=PORTUP),
                     watch=ROOT / "tmp/logs/mainline_build_check.log")  # cold build ~5 min measured at -j8
        if rc:
            log(f"build {n} failed rc={rc}")
            return rc
        base = kernel_base.selected()[1:]
        suffix = "-" + n if n in ("hz250", "tune34kc", "tune24kc", "os") else ""
        src = ROOT / f"tmp/tftp/mainline-{base}{'' if n == 'profile' else '-clean'}{suffix}.bin"
        shutil.copy(src, ROOT / f"tmp/tftp/ab27-{n}.bin")
        subprocess.run([sys.executable, str(ROOT / "scripts/uimage_std_magic.py"), str(src), str(ROOT / f"tmp/tftp/ab27-{n}-std.bin")],
                       check=True, timeout=30)  # header rewrite of 5 MB: < 1 s; 30 s names a hang
        log(f"build {n}: ab27-{n}.bin {src.stat().st_size} B")
    return 0


def bench(names: list[str], runs: int) -> int:
    env = dict(os.environ, ST1008F_RAMLOAD_EXTRA=PICKS)
    for n in names:
        log(f"bench {n}: boot (netboot)")
        rc, _ = run([str(ROOT / "dev.py"), "nic-bench", "boot", "--netboot", f"ab27-{n}-std.bin"], 330, env,
                     stall=100)  # netboot is silent ~70 s after the ssh reboot (peer link-up + STP, uboot_netboot.py PROMPT_CAP_S 90)
         # cap: see nic_path_bench.boot
        if rc:
            log(f"bench {n}: boot rc={rc}")
            return rc
        import nat_bench
        log(f"bench {n}: " + " ".join(nat_bench.sw("grep -i bogomips /proc/cpuinfo; uname -r; grep -c processor /proc/cpuinfo", tmo=10).split()))  # 664=1000 MHz, ~899=1350 MHz
        rc, out = run([str(ROOT / "dev.py"), "nic-bench", "run", "--tag", f"ab27-{n}", "--runs", str(runs)], 600, env)
        if rc:
            log(f"bench {n}: run rc={rc}")
            return rc
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "bench"])
    ap.add_argument("names", nargs="+")
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    return build(a.names) if a.cmd == "build" else bench(a.names, a.runs)


if __name__ == "__main__":
    sys.exit(main())
