#!/usr/bin/env python3
"""spi_linux_ladder — fastest SPI-NOR clock Linux reads correctly (#50). Read-only on the flash.

- Per step: `ramload uboot-mainline --then <image> --spi D:CODE` (our U-Boot sets SFCR D / NOR code,
  then bootm's the RAM OpenWrt: no flash filesystem mounted, nothing written), then at the shell
  `md5sum /dev/mtdblockN` of the 29 MiB `firmware` partition through Linux's SPI driver.
- First step = stock SPI (baseline md5). Each later step must match; the ladder stops after the first
  failing step. Time per read = Linux flash throughput.
- Per step, per read mode (runtime sysfs params of spi_realtek_rtl, absent ones skipped): `pio13` = dirmap 0 +
  fastread 0 (spi-nor's 13h), `pio0c` = dirmap 0 + fastread 1 (0Ch + dummy, patch 300-59), `win` = dirmap 2.
  Tests per mode: md5 of all firmware mtdblocks (29 MiB), md5 of 4 MiB read as 65536 x 64 B and of 1.3 MB as
  102400 x 13 B from the mtd char device (one flash command each, like JFFS2 node reads; odd tails).
- After the last step a baseline-clock step is re-run (restore + recheck). `--dry-run` prints the plan.
- Log: tmp/logs/spi_linux_ladder.log
"""

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from st1008_ramload import OW_PROMPT, ROOT, Console  # noqa: E402

INITRAMFS_PROMPT = r"st1008f-linux # "  # mainline-kernel initramfs shell

LOG = ROOT / "tmp/logs/spi_linux_ladder.log"
STEPS = ["2:6", "1:6", "0:6", "0:5", "0:4", "0:3"]  # 25.5, 38.3, 76.6, 87.5, 102.1, 122.5 MHz
# (name, dirmap, fastread); expectation per docs/SPI-LINUX.md: pio13 fails first, win/pio0c last
MODES = {"pio13": (0, 0), "pio0c": (0, 1), "win": (2, 1)}
P = "/sys/module/spi_realtek_rtl/parameters"
# (label, dd args) one flash command per dd read on /dev/mtdN
# read from the end of firmware_b (14.5 MiB = 15204352 B), where the slot's JFFS2 overlay lives
SMALL = {"s64": "bs=64 skip=172032 count=64k", "s13": "bs=13 skip=1060000 count=100k"}


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def mhz(step: str) -> float:
    d, code = (int(x) for x in step.split(":"))
    return 2450 / (2 * (code + 2)) / (2 * (d + 1))


def read_modes(con: Console, modes: list[str], prompt: str) -> dict[str, str]:
    """{test@mode: md5}, times logged. Timeouts: md5 29 MiB at the 1 MB/s floor = 31 s; small reads
    65536/100000 commands x ~150 us (syscall + 4 words PIO) x1.25 = 12 / 19 s, plus 4 MiB / 1.3 MB at the floor."""
    con.run("dmesg -n 1", prompt, 1, "quiet", checked=True)
    mt = con.run("cat /proc/mtd", prompt, 2, "mtd")[1]
    fw = re.findall(r'mtd(\d+): \S+ \S+ "firmware(?:_[ab])?"', mt)  # one partition (flat) or both A/B slots
    n = fw[-1]  # small reads: last firmware partition (slot b)
    res: dict[str, str] = {}
    for mode in modes:
        dm, fr = MODES[mode]
        con.run(f"cd {P}", prompt, 1, "cd params")  # OpenWrt console lines <= 64 chars
        for name, val in (("dirmap", dm), ("fastread", fr)):
            out = con.run(f"echo {val} >{name}; cat {name}", prompt, 2, f"{name}={val}")[1]
            if "No such file" in out:
                log(f"skip {mode}: parameter {name} absent")
                break
        else:
            con.run("cd /dev", prompt, 1, "cd")  # OpenWrt console lines <= 64 chars
            for test, cmd, cap in [("full", "cat " + " ".join(f"mtdblock{x}" for x in fw) + "|md5sum", 45)] + [
                    (k, f"dd if=mtd{n} {v} 2>&-|md5sum", 25 if k == "s64" else 30) for k, v in SMALL.items()]:
                con.run("echo 3 >/proc/sys/vm/drop_caches", prompt, 2, "drop caches")  # block reads re-hit flash
                t = time.monotonic()
                out = con.run(cmd, r"\n([0-9a-f]{32})\s" + r"[\s\S]*?" + prompt, cap, f"{test}@{mode}")[1]
                res[f"{test}@{mode}"] = re.search(r"\n([0-9a-f]{32})\s", out).group(1)
                log(f"  {mode} {test}: {time.monotonic() - t:.1f}s")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("steps", nargs="*", default=STEPS, help="D:CODE, first = baseline")
    ap.add_argument("--modes", default=",".join(MODES), help="read modes in order (default all)")
    ap.add_argument("--image", default="mainline-kernel", help="--then image; needs the spi_realtek_rtl params "
                    "(300-07; fastread = 300-59, in the series). Default: plain 7.4 initramfs")
    ap.add_argument("--gate", default="pio0c,win", help="modes whose mismatch stops the ladder (pio13 = the "
                    "unfixed 13h path, expected to fail first)")
    ap.add_argument("--ramload-arg", action="append", default=[], metavar="ARG",
                    help="extra st1008_ramload.py argument per step (repeat), e.g. --ramload-arg=--cage "
                         "--ramload-arg=8 --ramload-arg=--pre --ramload-arg='turbo cpu=1325,...'")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, touch no hardware")
    a = ap.parse_args()
    modes = a.modes.split(",")
    steps = list(a.steps) + [a.steps[0]]  # last = restore + recheck at the baseline clock
    if a.dry_run:
        for k, step in enumerate(steps):
            tag = "baseline" if k == 0 else "restore" if k == len(steps) - 1 else "test"
            print(f"{tag} {step} ({mhz(step):.1f} MHz): ramload uboot-mainline --then {a.image} --spi {step}; "
                  f"modes {modes}; tests full + {list(SMALL)}")
        return 0
    ref: dict[str, str] = {}
    for k, step in enumerate(steps):
        # a harness failure (console glitch, e.g. a garbled tftp size line) gets one retry; a mismatch none
        for attempt in (1, 2):
            r = subprocess.run([sys.executable, str(ROOT / "scripts/st1008_ramload.py"), "uboot-mainline",
                                "--then", a.image, "--spi", step, *a.ramload_arg], timeout=180)  # boot ~70 s; x2.5 slack
            try:
                res = read_modes(Console(), modes, OW_PROMPT if a.image.startswith("openwrt") else INITRAMFS_PROMPT)
                break
            except SystemExit as e:
                log(f"{'RETRY' if attempt == 1 else 'FAIL'} {step} ({mhz(step):.1f} MHz): boot rc "
                    f"{r.returncode}, {str(e)[:160]}")
        else:
            return 1
        if not res:
            log(f"FAIL {step}: no mode ran (spi_realtek_rtl parameters absent: kernel without 300-07)")
            return 1
        bad = []
        for key, h in res.items():
            if k == 0:
                ref.setdefault(key.split("@")[0], h)  # first mode's md5 = reference for that test
            if h != ref[key.split("@")[0]]:
                bad.append(key)
        gate_bad = [b for b in bad if b.split("@")[1] in a.gate.split(",")]
        log(f"{'baseline' if k == 0 and not bad else 'PASS' if not bad else 'FAIL' if gate_bad else 'PASS(gate)'} {step} ({mhz(step):.1f} MHz): "
            f"{len(res)} tests, mismatches {bad or 'none'}")
        if gate_bad:
            return 1  # a gate mode failed; pio13 failing alone only documents cause 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
