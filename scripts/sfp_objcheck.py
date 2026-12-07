#!/usr/bin/env python3
"""Compile sfp.c, sfp-bus.c, marvell.c, phylink.c from a patched tree with the flags of an existing kernel build.

- Flags = `.<name>.o.cmd` of the out dir (default /home/dan/st1008f-scratch/build-mips-bump35f-rc6, 7.4-rc6
  config); the source-tree path inside the flags is rewritten to <tree>, objects go to tmp/sfp-objcheck/.
  The shared tmp/linux-v7.4 and the out dir are untouched.
- Prints warnings/errors; exit 0 = all objects built with 0 warnings. Log: tmp/logs/sfp_objcheck.log

    python3 scripts/sfp_objcheck.py tmp/linux-sfp-rc6 [--out DIR]
"""
import argparse
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/sfp_objcheck.log"
OBJDIR = ROOT / "tmp/sfp-objcheck"
DEFAULT_OUT = Path("/home/dan/st1008f-scratch/build-mips-bump35f-rc6")
FILES = ["drivers/net/phy/sfp.c", "drivers/net/phy/sfp-bus.c", "drivers/net/phy/marvell.c", "drivers/net/phy/phylink.c"]
BUILD_TIMEOUT = 60  # one phy object ~5-10 s on this box (stall-safe 60 s)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tree", type=Path)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    a = ap.parse_args()
    tree = a.tree.resolve()
    OBJDIR.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    total, rc_all = 0, 0
    for rel in FILES:
        p = Path(rel)
        cmdf = a.out / p.parent / f".{p.stem}.o.cmd"
        line = cmdf.read_text().splitlines()[0].split(":=", 1)[1]
        argv = [x for x in shlex.split(line) if not x.startswith(("-Wp,-MMD", "-MD"))]
        old = re.search(r"-I(\S+)/arch/mips/include\b", line)[1]
        argv = [x.replace(old, str(tree)) for x in argv]
        argv[argv.index("-o") + 1] = str(OBJDIR / f"{p.stem}.o")
        argv[-1] = str(tree / rel)
        t0 = time.time()
        try:
            r = subprocess.run(argv, cwd=a.out, capture_output=True, text=True, timeout=BUILD_TIMEOUT)
        except subprocess.TimeoutExpired:
            sys.exit(f"compile of {rel}: no result after {BUILD_TIMEOUT} s (limit)")
        diag = [ln for ln in r.stderr.splitlines() if re.search(r"(warning|error):", ln)]
        msg = f"{rel}: rc {r.returncode}, {len(diag)} warnings/errors, {time.time() - t0:.0f} s, tree {tree}"
        with LOG.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}\n" + "\n".join(diag) + "\n")
        print("\n".join(diag))
        print(msg)
        total += len(diag)
        rc_all |= r.returncode
    return 1 if (rc_all or total) else 0


if __name__ == "__main__":
    raise SystemExit(main())
