#!/usr/bin/env python3
"""build_uboot_mainline — stage uboot-port/ into a pinned mainline U-Boot tree and build stage 0.

- Scaffold (tracked): uboot-port/. Tree: tmp/u-boot-v2026.07 (override: $UBOOT_TREE), tag v2026.07.
- Stages files, patches Kconfig/Makefile hooks idempotently, builds out-of-tree (O=tmp/uboot-mainline-build).
- Outputs copied to tmp/tftp/: uboot-mainline.bin (raw, linked 0x81000000), uboot-mainline.elf,
  uboot-mainline-chain.bin (self-checking jffs2-log slot, 512 KiB default / UBOOT_CHAIN_SLOT, scripts/uboot_chain_layout.py, #105, #155).
- Toolchain: CROSS_COMPILE=mips64-linux-gnu- (GCC, MIPS32 BE via -march=mips32r2 -mabi=32).
- Log: tmp/logs/build_uboot_mainline.log. Build timeout: BUILD_TIMEOUT_S (see constant).

Side build (default files untouched): UBOOT_TREE=tmp/u-boot-dt UBOOT_BUILDDIR=tmp/build-uboot-dt UBOOT_OUT_SUFFIX=-dt

Usage: build_uboot_mainline.py [--clean] [--tree DIR] [--cross PREFIX]
"""

import argparse
import collections
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCAFFOLD = ROOT / "uboot-port"
TREE = Path(os.environ.get("UBOOT_TREE", ROOT / "tmp/u-boot-v2026.07"))
BUILDDIR = Path(os.environ.get("UBOOT_BUILDDIR", ROOT / "tmp/uboot-mainline-build"))
# $UBOOT_OUT_SUFFIX=-dt writes tmp/tftp/uboot-mainline-dt.{bin,elf} + -dt-chain.bin (default: no suffix)
SUFFIX = os.environ.get("UBOOT_OUT_SUFFIX", "")
TFTP = ROOT / "tmp/tftp"
LOG = ROOT / "tmp/logs/build_uboot_mainline.log"
TAG = "v2026.07"
# machine-shared U-Boot store (awto-dan#50) via a gitignored symlink; TREE is its worktree at TAG
STORE = Path(os.environ.get("ST1008F_UBOOT_STORE", ROOT / "tmp/u-boot-store"))
GIT_S = 300  # worktree add of a U-Boot tree / tag fetch: tens of s; 300 s names a hang
DEFCONFIG = "tplink_tl-st1008f_ram_defconfig"
CROSS = "mips64-linux-gnu-"
# Full clean build with net (#80, nice 19, -j30, 2026-10-12): 6 s. x1.25 rounded up = 8 s.
# Applies per make call; on expiry make is killed and logged with elapsed time.
# $UBOOT_BUILD_TIMEOUT_S raises it on a loaded shared box (load 37 -> 19 s).
BUILD_TIMEOUT_S = int(os.environ.get("UBOOT_BUILD_TIMEOUT_S", 8))
TAIL_LINES = 40
sys.path.insert(0, str(ROOT / "scripts"))
import uboot_chain_image  # noqa: E402
# stock bootcmd copies the slot (uboot_chain_layout.SLOT) from flash 0x200000; the image ends before its trailer (#105)
CHAIN_COPY_MAX = uboot_chain_image.TRAILER

# scaffold rel-path -> tree rel-path
FILES = {
    "arch/mips/dts/tplink_tl-st1008f.dts": "arch/mips/dts/tplink_tl-st1008f.dts",
    "include/configs/tplink_tl-st1008f.h": "include/configs/tplink_tl-st1008f.h",
    "configs/" + DEFCONFIG: "configs/" + DEFCONFIG,
    "drivers/gpio/gpio-realtek-otto.c": "drivers/gpio/gpio-realtek-otto.c",
    "drivers/i2c/i2c-rtl9300.c": "drivers/i2c/i2c-rtl9300.c",
    "drivers/spi/spi-realtek-rtl.c": "drivers/spi/spi-realtek-rtl.c",
    # replaces mainline's: its __udivdi3 takes a 32-bit divisor (BE: high word -> trap, #33)
    "arch/mips/lib/udivdi3.c": "arch/mips/lib/udivdi3.c",
}
DIRS = {
    "arch/mips/mach-otto": "arch/mips/mach-otto",
    "board/tplink/tl-st1008f": "board/tplink/tl-st1008f",
}
# repo rel-path -> tree rel-path: OS-independent cores shared with the Linux patches (#83); copied, never edited
SHARED = {
    "shared/rtl930x-nic/rtl930x_nic.h": "board/tplink/tl-st1008f/rtl930x_nic.h",
    "shared/rtl930x-sw/rtl930x_sw.h": "board/tplink/tl-st1008f/rtl930x_sw.h",
    "shared/rtl930x-sw/rtl930x_sw_defaults.h": "board/tplink/tl-st1008f/rtl930x_sw_defaults.h",
    "shared/rtl930x-storm/rtl930x_storm.h": "board/tplink/tl-st1008f/rtl930x_storm.h",
    "shared/rtl930x-sds-rxcal/rtl930x_sds_rxcal.c": "board/tplink/tl-st1008f/rtl930x_sds_rxcal.c",  # #83 #114
    "shared/rtl930x-sds-rxcal/rtl930x_sds_rxcal_defs.h": "board/tplink/tl-st1008f/rtl930x_sds_rxcal_defs.h",
    "shared/rtl930x-sds-rxcal/rtl930x_sds_rxcal_stub.h": "board/tplink/tl-st1008f/rtl930x_sds_rxcal_stub.h",
    "shared/sfp-core/sfp_core.c": "board/tplink/tl-st1008f/sfp_core.c",  # vendored from awto-sfp-core (#181), scripts/sync_sfp_core.py
    "shared/sfp-core/sfp_ddm.c": "board/tplink/tl-st1008f/sfp_ddm.c",
    "shared/sfp-core/sfp_phy.c": "board/tplink/tl-st1008f/sfp_phy.c",
    "shared/sfp-core/sfp_core.h": "board/tplink/tl-st1008f/sfp_core.h",
    "shared/sfp-watch/sfp_watch.h": "board/tplink/tl-st1008f/sfp_watch.h",  # #200, twin of 300-73
}

ARCH_BLOCK = """config ARCH_OTTO
	bool "Support Realtek Otto (RTL83xx/93xx) SoCs"
	select DM
	select DM_SERIAL
	select MIPS_TUNE_34KC
	select OF_CONTROL
	imply CMD_DM

"""

# (file, anchor, text, where): insert `text` before/after `anchor` unless `marker` already present.
HOOKS = [
    ("arch/mips/Kconfig", "config ARCH_JZ47XX\n", ARCH_BLOCK, "before", "config ARCH_OTTO"),
    ("arch/mips/Kconfig", 'source "arch/mips/mach-jz47xx/Kconfig"\n',
     'source "arch/mips/mach-otto/Kconfig"\n', "after", "mach-otto/Kconfig"),
    ("arch/mips/Makefile", "machine-$(CONFIG_ARCH_JZ47XX) += jz47xx\n",
     "machine-$(CONFIG_ARCH_OTTO) += otto\n", "after", "+= otto"),
    ("arch/mips/dts/Makefile", "dtb-$(CONFIG_TARGET_JZ4780_CI20) += ci20.dtb\n",
     "dtb-$(CONFIG_TARGET_TPLINK_TL_ST1008F) += tplink_tl-st1008f.dtb\n", "after", "tplink_tl-st1008f.dtb"),
    ("drivers/gpio/Kconfig", "config MT7621_GPIO\n",
     "config GPIO_REALTEK_OTTO\n\tbool \"Realtek Otto (RTL930x) GPIO\"\n\tdepends on DM_GPIO && ARCH_OTTO\n\n",
     "before", "config GPIO_REALTEK_OTTO"),
    ("drivers/gpio/Makefile", "obj-$(CONFIG_MT7621_GPIO)\t+= mt7621_gpio.o\n",
     "obj-$(CONFIG_GPIO_REALTEK_OTTO)\t+= gpio-realtek-otto.o\n", "after", "gpio-realtek-otto.o"),
    ("drivers/i2c/Kconfig", "config SYS_I2C_MV\n",
     "config SYS_I2C_RTL9300\n\tbool \"Realtek RTL9300 I2C master (SFP cages)\"\n\tdepends on DM_I2C && ARCH_OTTO\n\n",
     "before", "config SYS_I2C_RTL9300"),
    ("drivers/i2c/Makefile", "obj-$(CONFIG_SYS_I2C_MVTWSI) += mvtwsi.o\n",
     "obj-$(CONFIG_SYS_I2C_RTL9300) += i2c-rtl9300.o\n", "after", "i2c-rtl9300.o"),
    ("drivers/spi/Kconfig", "config ATH79_SPI\n",
     "config SPI_REALTEK_RTL\n\tbool \"Realtek RTL83xx/93xx SPI-NOR controller (read-only)\"\n\tdepends on DM_SPI && ARCH_OTTO\n\n",
     "before", "config SPI_REALTEK_RTL"),
    # OpenWrt RTL930x uImages carry Realtek magic 0x93030000 (stock U-Boot's); accept it in bootm
    ("include/image.h", "\treturn (image_get_magic(hdr) == IH_MAGIC);\n",
     "\tif (image_get_magic(hdr) == 0x93030000)\t/* Realtek RTL930x (OpenWrt images) */\n\t\treturn 1;\n",
     "before", "0x93030000"),
    ("drivers/spi/Makefile", "obj-$(CONFIG_ATH79_SPI) += ath79_spi.o\n",
     "obj-$(CONFIG_SPI_REALTEK_RTL) += spi-realtek-rtl.o\n", "after", "spi-realtek-rtl.o"),
]


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def run(cmd, cwd, env=None, timeout=BUILD_TIMEOUT_S):
    """Run cmd, tee output to stdout+LOG; kill after timeout. Returns rc (124 = timeout)."""
    log("run: " + " ".join(map(str, cmd)))
    t0 = time.time()
    tail = collections.deque(maxlen=TAIL_LINES)
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, errors="replace")
    killed = threading.Event()

    def expire():
        killed.set()
        p.kill()

    timer = threading.Timer(timeout, expire)
    timer.start()
    with LOG.open("a") as fh:
        for line in p.stdout:
            sys.stdout.write(line)
            fh.write(line)
            tail.append(line)
    rc = p.wait()
    timer.cancel()
    if killed.is_set():
        log(f"TIMEOUT: {' '.join(map(str, cmd))} exceeded {timeout} s (elapsed {time.time() - t0:.0f} s)")
        return 124
    log(f"exit {rc} ({time.time() - t0:.0f} s)")
    if rc:
        log(f"FAILED; last {len(tail)} lines:")
        for line in tail:
            log("  | " + line.rstrip("\n"))
    return rc


def check_tree() -> None:
    if not (TREE / "Makefile").exists():
        if not (STORE / "objects").exists() and not (STORE / ".git").exists():
            sys.exit(f"missing {TREE} and no U-Boot store at {STORE}: symlink it (docs/UBOOT-MAINLINE.md, awto-dan#50)")
        g = lambda *a: subprocess.run(["git", "-C", str(STORE), *a], capture_output=True, text=True, timeout=GIT_S)
        if g("rev-parse", "--verify", "-q", f"{TAG}^{{commit}}").returncode:
            r = g("fetch", "--no-tags", "origin", f"refs/tags/{TAG}:refs/tags/{TAG}")
            if r.returncode:
                sys.exit(f"fetch {TAG} into the U-Boot store failed: {r.stderr.strip()[:200]}")
        g("worktree", "prune")
        r = g("worktree", "add", "--detach", str(TREE.absolute()), TAG)
        if r.returncode:
            sys.exit(f"worktree add {TREE} {TAG} failed: {r.stderr.strip()[:200]}")
        log(f"{TREE.relative_to(ROOT)}: worktree of the U-Boot store at {TAG}")
    desc = subprocess.run(["git", "describe", "--tags", "--exact-match", "HEAD"], cwd=TREE,
                          capture_output=True, text=True, timeout=10).stdout.strip()
    if desc != TAG:
        sys.exit(f"{TREE} is at {desc or 'unknown'}, expected {TAG}")


def stage() -> None:
    # Tree is a plain mainline checkout; reset tracked files so removed hooks do not linger.
    subprocess.run(["git", "checkout", "--", "."], cwd=TREE, check=True, timeout=60)
    for src, dst in FILES.items():
        d = TREE / dst
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SCAFFOLD / src, d)
        log(f"staged {dst}")
    for src, dst in DIRS.items():
        d = TREE / dst
        if d.is_dir():
            shutil.rmtree(d)
        shutil.copytree(SCAFFOLD / src, d)
        log(f"staged {dst}/")
    for src, dst in SHARED.items():
        shutil.copy2(ROOT / src, TREE / dst)
        log(f"staged {dst} (shared)")
    for rel, anchor, text, where, marker in HOOKS:
        p = TREE / rel
        txt = p.read_text()
        if marker in txt:
            continue
        if anchor not in txt:
            sys.exit(f"ABORT: anchor {anchor!r} not in {rel}: tree is not {TAG}-shaped")
        new = text + anchor if where == "before" else anchor + text
        p.write_text(txt.replace(anchor, new, 1))
        log(f"patched {rel} ({marker})")


def src_stamp() -> str:
    """-st1008f-<last commit touching uboot-port/ or shared/>[-mod]: in the banner, so a flashed build that
    is older than the source shows at boot (uboot_chain_env.py, #130)."""
    paths = ["uboot-port", "shared"]
    h = subprocess.run(["git", "log", "-1", "--format=%h", "--", *paths], cwd=ROOT, capture_output=True,
                       text=True).stdout.strip() or "nogit"
    dirty = subprocess.run(["git", "status", "--porcelain", "--", *paths], cwd=ROOT, capture_output=True,
                           text=True).stdout.strip()
    return f"-st1008f-{h}{'-mod' if dirty else ''}"


def build(cross: str) -> int:
    env = dict(os.environ, CROSS_COMPILE=cross, ARCH="mips", LOCALVERSION=src_stamp())
    log(f"version stamp {env['LOCALVERSION']}")
    o = f"O={BUILDDIR}"
    BUILDDIR.mkdir(parents=True, exist_ok=True)
    if run(["make", o, DEFCONFIG], TREE, env):
        return 1
    rc = run(["make", o, f"-j{os.cpu_count() or 4}"], TREE, env)
    binp = BUILDDIR / "u-boot.bin"
    if rc or not binp.exists():
        log("BUILD FAILED")
        return rc or 1
    size = binp.stat().st_size
    if size > CHAIN_COPY_MAX:
        log(f"BUILD FAILED: u-boot.bin {size} bytes > chain copy {CHAIN_COPY_MAX:#x}")
        return 1
    log(f"size: {size} bytes, {CHAIN_COPY_MAX - size} below the {CHAIN_COPY_MAX:#x} chain slot limit (slot {uboot_chain_image.SLOT:#x}, UBOOT_CHAIN_SLOT)")
    TFTP.mkdir(parents=True, exist_ok=True)
    shutil.copy2(binp, TFTP / f"uboot-mainline{SUFFIX}.bin")
    shutil.copy2(BUILDDIR / "u-boot", TFTP / f"uboot-mainline{SUFFIX}.elf")
    slot = uboot_chain_image.make(binp.read_bytes(), "u-boot " + time.strftime("%Y%m%d-%H%M%S"))
    (TFTP / f"uboot-mainline{SUFFIX}-chain.bin").write_bytes(slot)
    log(f"chain slot: uboot-mainline{SUFFIX}-chain.bin, {uboot_chain_image.check(slot)[1]}")
    log(f"BUILD OK: uboot-mainline{SUFFIX}.bin = {binp.stat().st_size} bytes -> {TFTP}")
    log(f"load: tftpboot 0x81000000 uboot-mainline{SUFFIX}.bin ; go 0x81000000")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", action="store_true", help="remove the build dir first")
    ap.add_argument("--cross", default=CROSS)
    a = ap.parse_args()
    log(f"=== build_uboot_mainline {TAG} cross={a.cross} ===")
    check_tree()
    # host test of the shared RX-cal glue on every lane (0449e61 crash class); ~1 s, cap 60 s
    if subprocess.run([sys.executable, str(ROOT / "scripts/sds_rxcal_host_test.py")], timeout=60).returncode:
        log("FAIL: scripts/sds_rxcal_host_test.py (tmp/logs/sds_rxcal_host_test.log)")
        return 1
    # host test of the shared SFP watch decisions (#200); ~1 s, cap 60 s
    if subprocess.run([sys.executable, str(ROOT / "scripts/sfp_watch_host_test.py")], timeout=60).returncode:
        log("FAIL: scripts/sfp_watch_host_test.py (tmp/logs/sfp_watch_host_test.log)")
        return 1
    if a.clean:
        shutil.rmtree(BUILDDIR, ignore_errors=True)
        log("removed build dir")
    stage()
    return build(a.cross)


if __name__ == "__main__":
    raise SystemExit(main())
