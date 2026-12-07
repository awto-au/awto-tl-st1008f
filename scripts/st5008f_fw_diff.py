#!/usr/bin/env python3
"""Compare two extracted ST5008F firmware trees (from st5008f_fw_extract.py), offline.

Usage: st5008f_fw_diff.py <old_dir> <new_dir>   (both under private/china/)
Per file: size, and symmetric difference of printable strings (len>=6). Log: tmp/logs/st5008f_fw_diff.log
"""
import re, subprocess, sys
from pathlib import Path

R = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                        cwd=Path(__file__).parent).stdout.strip())
LOG = R / "tmp/logs/st5008f_fw_diff.log"
LOG.parent.mkdir(parents=True, exist_ok=True)
lf = LOG.open("w")


def log(m=""):
    print(m)
    lf.write(m + "\n")


STR = re.compile(rb"[A-Za-z][A-Za-z0-9_%:.,/ -]{7,}")
NODE = re.compile(rb"node64(_\d+)?")


def strs(p):
    return {NODE.sub(b"node64", x) for x in STR.findall(p.read_bytes())}


def main():
    old, new = Path(sys.argv[1]), Path(sys.argv[2])
    for sub in ("rootfs", "initramfs"):
        names = sorted(str(p.relative_to(old / sub)) for p in (old / sub).rglob("*") if p.is_file() and not p.is_symlink())
        for n in names:
            a, b = old / sub / n, new / sub / n
            if not b.exists():
                log(f"REMOVED {sub}/{n}")
                continue
            da, db = a.read_bytes(), b.read_bytes()
            if da == db:
                continue
            sa, sb = strs(a), strs(b)
            gone, added = sorted(sa - sb), sorted(sb - sa)
            log(f"DIFF {sub}/{n} size {len(da)} -> {len(db)} strings -{len(gone)} +{len(added)}")
            if sys.argv[3:] and any(k in n for k in sys.argv[3:]):
                for s in gone[:200]:
                    log("   - " + s.decode())
                for s in added[:200]:
                    log("   + " + s.decode())
        for p in (new / sub).rglob("*"):
            if p.is_file() and not (old / sub / p.relative_to(new / sub)).exists():
                log(f"ADDED {sub}/{p.relative_to(new / sub)}")


main()
