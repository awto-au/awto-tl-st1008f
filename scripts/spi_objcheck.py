#!/usr/bin/env python3
"""Compile spi-realtek-rtl.c from a private copy of the driver with the flags of an existing kernel build, no tree edit.

- Flags = `.spi-realtek-rtl.o.cmd` of the out dir (default tmp/build-mips-<kernel_base.PIN>, 7.4 config); source
  comes from <srcdir> (holds spi-realtek-rtl.c), so a concurrent build of the shared tree is untouched.
- Prints warnings/errors; exit 0 = object built. Log: tmp/logs/spi_objcheck.log

    python3 scripts/spi_objcheck.py <srcdir> [--out tmp/build-mips-v7.4-rc4]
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
LOG = ROOT / "tmp/logs/spi_objcheck.log"
REL = "drivers/spi/spi-realtek-rtl"
BUILD_TIMEOUT = 60  # one small driver object ~5 s on this box; stall-safe 60 s


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("srcdir", type=Path)
    ap.add_argument("--out", type=Path, default=ROOT / f"tmp/build-mips-{kernel_base.PIN}")
    a = ap.parse_args()
    a.srcdir = a.srcdir.resolve()
    cmd = (a.out / f"{Path(REL).parent}/.{Path(REL).name}.o.cmd").read_text().splitlines()[0].split(":=", 1)[1]
    argv = shlex.split(cmd)
    argv = [x for x in argv if not x.startswith(("-Wp,-MMD", "-MD"))]
    src = argv[-1]
    obj = a.srcdir / "spi-realtek-rtl.o"
    argv[argv.index("-o") + 1] = str(obj)
    argv[-1] = str(a.srcdir / "spi-realtek-rtl.c")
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
