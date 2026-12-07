#!/usr/bin/env python3
"""patch_survey — apply the whole series to the kernel base and report each patch's result (OpenWrt bump, #185).

- Resets/copies like mainline_build_check.apply_patches, then applies EVERY patch (a failure does not stop it).
- Per patch: clean | offset | fuzz | REJECT; rejects stay as .rej in the tree for patch_rebase.py.
- Env overrides for a bump on copies: ST1008F_OWRT_PIN_TREE, ST1008F_OWRT_COMMIT, ST1008F_PATCH_DIR, ST1008F_LINUX_TREE.
- Log: tmp/logs/patch_survey.log
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import kernel_base
import mainline_build_check as mbc

LOG = kernel_base.ROOT / "tmp/logs/patch_survey.log"


def survey() -> int:
    if (c := mbc.owrt_commit()) != mbc.OWRT_COMMIT:
        sys.exit(f"pin tree at {c or '?'}, expected {mbc.OWRT_COMMIT}")
    tree = kernel_base.checkout()
    series = mbc.PATCHES
    mbc.apply_patches(tree, upto=series[0].name)  # reset + copy only, returns before the first patch
    rows = []
    for p in series:
        r = subprocess.run(["patch", "-p1", "--forward", "--batch", "-i", str(p)], cwd=tree,
                           capture_output=True, text=True, timeout=60)
        out = r.stdout + r.stderr
        if r.returncode or "FAILED" in out:
            st = "REJECT " + ",".join(re.findall(r"(\d+) out of \d+ hunks? FAILED", out)) + " hunks"
        elif "fuzz" in out:
            st = "fuzz"
        elif "offset" in out:
            st = "offset"
        else:
            st = "clean"
        rows.append((p.name, st))
        print(f"{p.name}: {st}")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("".join(f"{n}\t{s}\n" for n, s in rows))
    return 1 if any(s.startswith("REJECT") for _, s in rows) else 0


if __name__ == "__main__":
    sys.exit(survey())
