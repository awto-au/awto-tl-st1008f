#!/usr/bin/env python3
"""Compile rtl838x_eth.c from a private copy of the driver with the flags of an existing kernel build, no tree edit.

- Flags = `.rtl838x_eth.o.cmd` of the out dir (default tmp/build-mips-<kernel_base.PIN>, 7.4 config); source + header
  come from <srcdir> (holds rtl838x_eth.c/.h), so a concurrent build of the shared tree is untouched.
- Prints warnings/errors; exit 0 = object built. Log: tmp/logs/rteth_objcheck.log

    python3 scripts/rteth_objcheck.py <srcdir> [--out tmp/build-mips-v7.4-rc4]
"""
import argparse
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

import kernel_base

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/rteth_objcheck.log"
REL = "drivers/net/ethernet/realtek/rtl838x_eth"
BUILD_TIMEOUT = 120  # one driver object ~15 s on this box; x1.25 rounded up to a stall-safe 120 s


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("srcdir", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / f"tmp/build-mips-{kernel_base.PIN}")
    a = ap.parse_args()
    cmd = (a.out / f"{Path(REL).parent}/.{Path(REL).name}.o.cmd").read_text().splitlines()[0].split(":=", 1)[1]
    argv = shlex.split(cmd)
    argv = [x for x in argv if not x.startswith(("-Wp,-MMD", "-MD"))]
    src = argv[-1]
    obj = a.srcdir / "rtl838x_eth.o"
    argv[argv.index("-o") + 1] = str(obj)
    argv[-1] = str(a.srcdir / "rtl838x_eth.c")
    argv.insert(1, f"-I{a.srcdir}")
    t0 = time.time()
    try:
        r = subprocess.run(argv, cwd=a.out, capture_output=True, text=True, timeout=BUILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        sys.exit(f"compile of {src}: no result after {BUILD_TIMEOUT} s (limit)")
    diag = [ln for ln in r.stderr.splitlines() if re.search(r"(warning|error):", ln)]
    msg = f"rc {r.returncode}, {len(diag)} warnings/errors, {time.time() - t0:.0f} s, srcdir {a.srcdir}"
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}\n" + "\n".join(diag) + "\n")
    print("\n".join(diag))
    print(msg)
    return r.returncode


if __name__ == "__main__":
    raise SystemExit(main())
