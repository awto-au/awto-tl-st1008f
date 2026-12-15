#!/usr/bin/env python3
"""Build the RTL8127 V3-descriptor r8169 out-of-tree against the running kernel (#250).

- Source: tools/r8169-rtl8127/*.patch applied to the Linux v7.3 r8169 sources (worktree from the shared store).
- Output: tmp/r8169-v3/r8169_v3.ko (module + pci_driver name r8169_v3, loads next to stock r8169; bind 07:00.0 only via driver_override, see r8169_v3_test.py). Never loads anything.
- Log: tmp/logs/r8169_v3_build.log. Fails on any compiler warning.
"""
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           cwd=Path(__file__).resolve().parent, check=True).stdout.strip())
STORE = Path("/mnt/1tnvme/git-mirrors/linux")
WT = ROOT / "tmp/linux-v7.3"
OUT = ROOT / "tmp/r8169-v3"
LOG = ROOT / "tmp/logs/r8169_v3_build.log"
SRC = "drivers/net/ethernet/realtek"
FILES = ["r8169_main.c", "r8169_firmware.c", "r8169_firmware.h", "r8169_phy_config.c", "r8169_leds.c", "r8169.h"]
MAKEFILE = """obj-m += r8169_v3.o
r8169_v3-y := r8169_main.o r8169_firmware.o r8169_phy_config.o r8169_leds.o
KDIR ?= /lib/modules/$(shell uname -r)/build
all:
\t$(MAKE) -C $(KDIR) M=$(CURDIR) modules
"""


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    with LOG.open("a") as fh:
        fh.write(f"$ {' '.join(map(str, cmd))}\n{r.stdout}{r.stderr}")
    return r


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("")
    if not WT.exists():
        if run(["git", "-C", str(STORE), "worktree", "add", "--detach", str(WT), "v7.3"]).returncode:
            raise SystemExit("worktree add failed, see log")
    if "--keep" not in sys.argv:   # --keep: build the worktree as edited
        run(["git", "-C", str(WT), "checkout", "--", SRC])
        pats = sorted((ROOT / "tools/r8169-rtl8127").glob("0*.patch"))
        if "--exp" in sys.argv:    # + module-param experiment build (tools/r8169-rtl8127/exp/), bisect only
            pats += sorted((ROOT / "tools/r8169-rtl8127/exp").glob("0*.patch"))
        for p in pats:
            if run(["git", "-C", str(WT), "apply", str(p)]).returncode:
                raise SystemExit(f"patch failed: {p.name}")
    for a in sys.argv:             # --txdesc N: TX ring size N (default 256)
        if a.startswith("--txdesc="):
            f = WT / SRC / "r8169_main.c"
            f.write_text(f.read_text().replace("#define NUM_TX_DESC\t256", f"#define NUM_TX_DESC\t{a.split('=')[1]}"))
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    for f in FILES:
        shutil.copy(WT / SRC / f, OUT / f)
    (OUT / "Makefile").write_text(MAKEFILE)
    r = run(["make", "-C", str(OUT)], timeout=300)
    warns = [l for l in (r.stdout + r.stderr).splitlines() if "warning" in l.lower()]
    print(f"make rc={r.returncode} warnings={len(warns)} ko={(OUT / 'r8169_v3.ko').exists()}")
    return 0 if r.returncode == 0 and not warns else 1


if __name__ == "__main__":
    sys.exit(main())
