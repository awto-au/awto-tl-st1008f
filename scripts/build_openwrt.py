#!/usr/bin/env python3
"""build_openwrt — local OpenWrt buildroot (main, realtek/rtl930x, TL-ST1008F v2 only) + our kernel work (#73).

- Tree: tmp/openwrt-build (shallow clone of OpenWrt main; `--update` re-pulls). Separate from tmp/openwrt.
- Overlay, re-applied every run on a reset tree (idempotent; reset = git checkout + delete what we added):
  - `--kernel 6.18` (default, step 1): our patches backported to OpenWrt's 6.18 -> patches-6.18/
    (KERNEL_PATCHES: as-is from openwrt/patches/, or rebased copies from openwrt/backport-6.18/kernel/)
    + openwrt/backport-6.18/openwrt-tree.patch (DTS mode-switch + dirmap, kernel config) via `git apply`.
  - `--kernel mainline` (alias `7.3`, step 2): OpenWrt "testing kernel" = our mainline port on the
    kernel_base.py base (Linus tag PIN). <PV> = the base Makefile's
    VERSION.PATCHLEVEL (7.4 for v7.4-rc1): generic/kernel-<PV> (tarball from the base tag via git
    archive), realtek patches-<PV> + files-<PV> (the set scripts/mainline_build_check.py builds),
    generic/pending-<PV> (700/701), rtl930x/config-<PV> (openwrt/kernel-<PV>/), DTS = mainline/ DTS.
- Phases: disk check -> clone -> overlay -> .config -> download -> make; outputs ->
  tmp/tftp/openwrt-ours-initramfs.bin (mainline) / openwrt-ours-6.18-initramfs.bin (Realtek magic, stock bootm)
  + *-std.bin (std magic, mainline U-Boot bootm).
- Disk: aborts below MIN_FREE_GB before each phase and while make runs (log line + #73 comment).
- Everything at nice 19 / ionice idle. Log: tmp/logs/build_openwrt.log (make output: build_openwrt-make.log).

Usage: build_openwrt.py [--kernel 6.18|mainline] [--kernel-only] [--jobs N] [--update] [--no-overlay] [--default-boot]
                        [--prepare-only] [--regen-config] [--no-comment]
"""

import argparse
import collections
import gzip
import lzma
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TREE = Path(os.environ.get("ST1008F_OPENWRT_TREE", ROOT / "tmp/openwrt-build"))  # override: bump on a copy
OWRT_STORE = Path(os.environ.get("ST1008F_OPENWRT_STORE", ROOT / "tmp/openwrt-store"))  # symlink, awto-dan#50
# machine-shared download cache + ccache (awto-dan#50, awto-terminal#77) via gitignored symlinks: no host
# path in this repo; env overrides. Shared with other buildroots: add only, never delete from them.
DL_DIR = Path(os.environ.get("ST1008F_OPENWRT_DL", ROOT / "tmp/openwrt-dl"))
CCACHE_DIR = Path(os.environ.get("ST1008F_CCACHE_DIR", ROOT / "tmp/ccache-openwrt"))
OURS = Path(os.environ.get("ST1008F_PATCH_DIR", ROOT / "openwrt/patches"))
BACKPORT = ROOT / "openwrt/backport-6.18"
BACKPORT_74 = ROOT / "openwrt/backport-7.4"  # --flash: mtdsplit rebased on 7.x (mtdpart.c context)
TFTP = ROOT / "tmp/tftp"
LOG = ROOT / "tmp/logs/build_openwrt.log"
MAKE_LOG = ROOT / "tmp/logs/build_openwrt-make.log"
RT = "target/linux/realtek"
GEN = "target/linux/generic"
DTS_FILE = f"{RT}/dts/rtl9303_tplink_tl-st1008f-v2.dts"
DEVICE = "tplink_tl-st1008f-v2"
OUT_DIR = "bin/targets/realtek/rtl930x"
OUT_INITRAMFS = f"openwrt-realtek-rtl930x-{DEVICE}-initramfs-kernel.bin"
MIN_FREE_GB = 4  # owner limit (#73)
NICE = ["nice", "-n", "19", "ionice", "-c3"]

# --- step 1: 6.18 backports. OpenWrt patch name -> source. Status per patch: docs/OPENWRT-BUILD.md.
KERNEL_PATCHES = {
    "300-04-realtek-rtl930x-enable-dram-prefetch.patch": OURS,
    "300-05-realtek-rtl930x-hpt-freq-from-pll.patch": OURS,
    "300-06-realtek-rtl930x-tplink-mode-switch.patch": OURS,
    "300-16-realtek-rtl930x-tplink-st1008f-leds.patch": OURS,  # #120: per-cage port LED policy (needs 300-06's media pass)
    "300-23-realtek-rtl930x-lx-clock-from-pll.patch": OURS,  # #159: UART/timer clock from the PLL (swcore 608: LX 304); needs 300-05, apply untested on 6.18
    "300-24-watchdog-realtek-otto-clamp-hw-timeout.patch": OURS,  # #159: DT timeout-sec 30 > max 29 s at LX 304
    "300-07-realtek-spi-dirmap-read.patch": BACKPORT / "kernel",
    "300-11-realtek-rteth-tx-ring32-bql-xmit-more.patch": OURS,  # 300-12 builds on it
    "300-12-realtek-rteth-930x-nic-path.patch": OURS,
    "300-13-mips-highmem-lowmem-fast-paths.patch": OURS,
    "300-19-realtek-board-cmdline-once.patch": OURS,  # #122: fw_init_cmdline ran twice (args doubled)
    "300-26-realtek-rtl930x-storm-control-loop-detect.patch": OURS,  # #111
    "300-27-realtek-rteth-select-queue-no-hash.patch": OURS,  # #65
    "300-28-realtek-rteth-rx-descriptor-cached-read.patch": OURS,  # #65
    "300-30-net-phy-aquantia-hwmon-clamp-limits.patch": OURS,  # #124
    "300-37-realtek-tc-flower-tcp-flags.patch": OURS,  # #66
    "300-32-jffs2-skip-erase-of-blank-blocks.patch": OURS,  # #114: first boot after sysupgrade
    "300-33-mtdsplit-uimage-cmdline-match.patch": OURS,  # #117: split only the booted A/B slot
    "300-35-net-pcs-rtl-otto-debugfs-sds.patch": OURS,  # #136, re-ported on the rewritten PCS driver
    "300-36-net-pcs-rtl-otto-clock-sync-retry.patch": OURS,  # #142: SerDes clock sync missed on sw1 first boot
}
TREE_PATCH = Path(os.environ.get("ST1008F_TREE_PATCH", BACKPORT / "openwrt-tree.patch"))  # override: bump on a copy
# --parked: untested candidates from openwrt/patches-parked, 6.18 only; name -> OpenWrt patch dir
PARKED = ROOT / "openwrt/patches-parked"
PARKED_DEST = {
    "727-net-phy-aquantia-sfp-pause-rate-adaptation.patch": GEN + "/hack-6.18",  # #90
    "713-net-mdio-smbus-rollball-poll-bound.patch": RT + "/patches-6.18",  # #90
}

# --- step 2: mainline testing kernel = our port on kernel_base.py, same inputs as scripts/mainline_build_check.py
sys.path.insert(0, str(ROOT / "scripts"))
import kernel_base  # noqa: E402
# read-only inputs, shared with the mainline port build so both stay the same set
from mainline_build_check import (OWRT as OWRT_PIN, OWRT_COMMIT, DSA_DIR, OWRT_FILES, OWRT_FILES_DIR,  # noqa: E402
                                  OWRT_VERBATIM, SHARED_FILES)

BASE = kernel_base.selected()
PV = "7.3"  # VERSION.PATCHLEVEL of BASE, set in main() from the checked-out tree
VER = ""    # OpenWrt LINUX_VERSION: the base Makefile version, e.g. 7.4-rc1
PENDING73 = ["700", "701", "344", "644", "645"]  # generic pending-6.18 nft flowtable patches; apply on the current base (MAINLINE-PORT §8)
# generic hack-6.18 patches OpenWrt packages need on mainline (all apply as-is; status of the rest: docs/OPENWRT-BUILD.md)
HACK73 = ["910", "911", "940"]  # uevent + broadcast_uevent (gpio-button-hotplug); 940: non-empty modules.builtin (kmod packaging)
UP73 = False  # --up
FLASH73 = False  # --flash
# --flash (A/B flash image on the testing kernel, #117): the 6.18 flash pieces on 7.x
#  - mtdsplit: openwrt/backport-7.4 (400) + 300-32/300-33; DTS firmware_a/b = openwrt,uimage, cmdline-match
#  - tree patch subset: platform.sh A/B hook, compat 2.0, IMAGE_SIZE 14848k (DTS/dtsi/config hunks stay 6.18-only)
FLASH_PATCHES = ["300-32-jffs2-skip-erase-of-blank-blocks.patch", "300-33-mtdsplit-uimage-cmdline-match.patch"]
FLASH_TREE_INCLUDE = ["target/linux/realtek/base-files/*", "target/linux/realtek/image/rtl930x.mk"]
FLASH_CFG = """CONFIG_MTD_ROOTFS_ROOT_DEV=y
CONFIG_MTD_SPLIT=y
CONFIG_MTD_SPLIT_SQUASHFS_ROOT=y
CONFIG_MTD_SPLIT_SUPPORT=y
CONFIG_MTD_SPLIT_FIRMWARE=y
CONFIG_MTD_SPLIT_FIRMWARE_NAME="firmware"
CONFIG_MTD_SPLIT_UIMAGE_FW=y
"""  # as OpenWrt's generic + rtl930x config-6.18; config-7.x was regenerated on a tree without mtdsplit
DEBUG73 = False  # --debug
# --debug: allocator/list/net/VM/locking checks, separate from performance images.
# SLUB_DEBUG(_ON) and DEBUG_VM are OpenWrt-owned (config/Config-kernel.in): they must be set in the buildroot .config
DEBUG_OWRT_CFG = """CONFIG_KERNEL_DEBUG_KERNEL=y
CONFIG_KERNEL_KALLSYMS=y
CONFIG_KERNEL_DEBUG_INFO=y
CONFIG_KERNEL_SLUB_DEBUG=y
CONFIG_KERNEL_SLUB_DEBUG_ON=y
CONFIG_KERNEL_DEBUG_VM=y
CONFIG_KERNEL_PROVE_LOCKING=y
CONFIG_KERNEL_DEBUG_ATOMIC_SLEEP=y
CONFIG_KERNEL_SOFTLOCKUP_DETECTOR=y
CONFIG_KERNEL_DETECT_HUNG_TASK=y
CONFIG_KERNEL_WQ_WATCHDOG=y
CONFIG_KERNEL_CC_STACKPROTECTOR_STRONG=y
"""
TAG = ""  # --tag: output name suffix
DEBUG_CFG = """CONFIG_DEBUG_LIST=y
CONFIG_DEBUG_NET=y
CONFIG_PAGE_POOL_STATS=y
CONFIG_PAGE_POISONING=y
CONFIG_DEBUG_SPINLOCK=y
CONFIG_DEBUG_MUTEXES=y
CONFIG_DEBUG_OBJECTS=y
# CONFIG_DEBUG_OBJECTS_SELFTEST is not set
CONFIG_DEBUG_OBJECTS_FREE=y
CONFIG_DEBUG_OBJECTS_TIMERS=y
CONFIG_DEBUG_OBJECTS_WORK=y
CONFIG_DEBUG_OBJECTS_RCU_HEAD=y
CONFIG_DEBUG_OBJECTS_PERCPU_COUNTER=y
CONFIG_DEBUG_OBJECTS_ENABLE_DEFAULT=1
"""  # MIPS has no KASAN, KFENCE or DEBUG_PAGEALLOC (arch/mips/Kconfig)


def config73() -> Path:
    return ROOT / f"openwrt/kernel-{PV}/config-{PV}"


def set_base() -> None:
    global PV, VER
    kernel_base.checkout(BASE)
    PV, full = kernel_base.kernel_version(BASE)
    VER = full
# Port symbols config-<PV> must keep (drivers the mainline port boots with; mainline/st1008f-v2.config)
PORT73 = """CONFIG_HIGHMEM=y
CONFIG_PREEMPT_VOLUNTARY=y
# CONFIG_PREEMPT is not set
CONFIG_SMP=y
CONFIG_MIPS_MT_SMP=y
CONFIG_NR_CPUS=2
CONFIG_MIPS_RAW_APPENDED_DTB=y
CONFIG_GPIO_REALTEK_OTTO=y
CONFIG_PINCTRL_SINGLE=y
CONFIG_GPIO_PCA953X=y
CONFIG_I2C_RTL9300=y
CONFIG_I2C_GPIO=y
CONFIG_MFD_SYSCON=y
CONFIG_MIPS_PLATFORM_DEVICES=y
CONFIG_TPLINK_ST1008F_MODE_SWITCH=y
CONFIG_REALTEK_OTTO_WDT=y
CONFIG_SPI_MEM=y
CONFIG_MTD_SPI_NOR=y
CONFIG_MTD_OF_PARTS=y
CONFIG_NVMEM_LAYOUTS=y
CONFIG_NVMEM_LAYOUT_U_BOOT_ENV=y
CONFIG_NET_RTL838X=y
CONFIG_NET_DSA=y
CONFIG_NET_DSA_RTL83XX=y
CONFIG_NET_DSA_TAG_RTL_OTTO=y
CONFIG_REALTEK_OTTO_TABLE=y
CONFIG_PCS_RTL_OTTO=y
CONFIG_FWNODE_PCS=y
CONFIG_MDIO_REALTEK_OTTO=y
CONFIG_MDIO_REALTEK_OTTO_SERDES=y
# CONFIG_MDIO_REALTEK_RTL9300 is not set
CONFIG_PHYLINK=y
CONFIG_SFP=y
CONFIG_I2C_SMBUS=y
CONFIG_MDIO_SMBUS=y
CONFIG_THERMAL_OF=y
CONFIG_REALTEK_THERMAL=y
CONFIG_MIPS_CMDLINE_DTB_EXTEND=y
# CONFIG_MIPS_CMDLINE_FROM_DTB is not set
CONFIG_MEMTEST=y
CONFIG_SRAM=y
CONFIG_ST1008F_SRAM_BENCH=y
CONFIG_DMADEVICES=y
CONFIG_RTL9300_GDMA=y
CONFIG_DETECT_HUNG_TASK=y
"""  # DETECT_HUNG_TASK: #237 (OpenWrt's KERNEL_DETECT_HUNG_TASK in STALL_CFG decides; kept here for --regen-config); DTB_EXTEND: U-Boot bootargs (st1008f.mode, #73) appended to DT bootargs; MEMTEST + SRAM + SRAM_BENCH (depends on SRAM): selftest (#108); RTL9300_GDMA: 300-41, selects DMA_ENGINE (#62)

NF_BUILTIN = ["nfnetlink", "nf-conntrack", "nf-nat", "nf-flow", "nf-reject", "nf-reject6", "nf-log",
              "nft-core", "nft-nat", "nft-offload", "nft-fib",
              "sched-core", "sched-flower"]  # firewall4 + nat-bench (docs/NAT-OPS.md); tc flower offload (#66)

SEED = f"""CONFIG_TARGET_realtek=y
CONFIG_TARGET_realtek_rtl930x=y
CONFIG_TARGET_realtek_rtl930x_DEVICE_{DEVICE}=y
CONFIG_TARGET_ROOTFS_INITRAMFS=y
CONFIG_AUTOREMOVE=y
CONFIG_PACKAGE_ip-full=y
CONFIG_PACKAGE_ip-bridge=y
CONFIG_PACKAGE_tcpdump=y
CONFIG_PACKAGE_ss=y
CONFIG_PACKAGE_strace=y
CONFIG_PACKAGE_gdbserver=y
CONFIG_PACKAGE_kmod-pktgen=y
CONFIG_PACKAGE_iperf3=y
CONFIG_PACKAGE_tc-full=y
CONFIG_PACKAGE_kmod-netconsole=y
CONFIG_PACKAGE_ethtool-full=y
CONFIG_PACKAGE_lldpd=y
CONFIG_PACKAGE_dnsmasq=y
CONFIG_PACKAGE_odhcpd-ipv6only=y
CONFIG_PACKAGE_kmod-nf-nathelper=y
CONFIG_PACKAGE_kmod-nf-nathelper-h323=y
CONFIG_PACKAGE_kmod-nf-nathelper-pptp=y
CONFIG_PACKAGE_kmod-nf-nathelper-sip=y
CONFIG_PACKAGE_ustp=y
CONFIG_KERNEL_DYNAMIC_DEBUG=y
CONFIG_KERNEL_PERF_EVENTS=y
CONFIG_KERNEL_KALLSYMS=y
CONFIG_KERNEL_PROFILING=y
"""  # dyndbg: pr_debug/dev_dbg switchable at runtime (#125); OpenWrt's KERNEL_* overrides the target config
CLEAN_OFF = ("CONFIG_KERNEL_DYNAMIC_DEBUG", "CONFIG_KERNEL_PERF_EVENTS", "CONFIG_KERNEL_KALLSYMS",
             "CONFIG_KERNEL_PROFILING")  # --clean drops these seed lines: upstream defaults (off); NAT-STACK-TESTS.md
CLEAN = False  # --clean
# ustp: RSTP for bridge `switch` (owner 2026-12-12, #114); uci in openwrt/default-boot 90-st1008f-defaults
# perf + kallsyms in the kernel for PC sampling (#148); no perf apk: apk rejects its raw 7.4-rc1 version and the unpacked image passes bootm's 32 MiB limit; scripts/build_perf.py
# + nat-bench switch-side tools (docs/NAT-OPS.md): a RAM boot cannot apk-add matching kmods
# st1008f-selftest (#108, every image): /dev/mem + devmem (register reads), unxz/xzcat (CPU test), taskset
SELFTEST_CFG = """CONFIG_KERNEL_DEVMEM=y
CONFIG_BUSYBOX_CUSTOM=y
CONFIG_BUSYBOX_CONFIG_DEVMEM=y
CONFIG_BUSYBOX_CONFIG_UNXZ=y
CONFIG_BUSYBOX_CONFIG_XZCAT=y
CONFIG_BUSYBOX_CONFIG_TASKSET=y
CONFIG_BUSYBOX_CONFIG_SETSID=y
"""
# every image (#237): hung-task detector; panics via /etc/sysctl.d/11-st1008f-panic.conf (docs/hardware.md#watchdog)
STALL_CFG = "CONFIG_KERNEL_DETECT_HUNG_TASK=y\n"
STALL_KCONFIG = ["CONFIG_DETECT_HUNG_TASK=y"]  # checked in the built kernel's .config

# Timeouts. Basis: this host (30 threads), -j8, nice 19; measured values in docs/OPENWRT-BUILD.md.
# Shared dev box (awto-dan#53): primary guard = STALL_S without an output line; T_* = overall backstop,
# 3x the measured cold worst case where measured, else the stated estimate. Expiry kills make, logs elapsed.
STALL_S = 60
T_DEFCONFIG = 60       # defconfig incl. package-metadata scan: 9 s first run, 1 s after; ~1 min names a hang
T_DOWNLOAD = 600       # ~0.43 GB dl/ (first run); 600 s = 0.7 MB/s floor, names a stuck mirror
T_WORLD = 4200         # first full build (tools 7 + toolchain 8 + packages/kernel/images ~8 min) ~1400 s x3
T_KERNEL = 1200        # backstop only (a loaded shared box runs past 3x the unloaded time); STALL_S is the guard
T_GIT = 300            # shallow clone/fetch of OpenWrt main: ~10 s; 300 s names a stuck remote
T_FEEDS = 600          # first feeds update = full clones of packages + luci (~0.4 GB) at >= 1 MB/s; later runs seconds
DISK_POLL_S = 30       # free-space check while make runs: >4 GB cannot go in 30 s at -j8


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def free_gb() -> float:
    s = os.statvfs(ROOT)
    return s.f_bavail * s.f_frsize / 1e9


def disk_abort(phase: str, gb: float, comment: bool) -> None:
    msg = f"build_openwrt: aborted during/before `{phase}`: {gb:.1f} GB free < {MIN_FREE_GB} GB limit"
    log("ABORT: " + msg)
    if comment:
        subprocess.run(["gh", "issue", "comment", "73", "-R", "awto-au/awto-tl-st1008f", "-b", msg],
                       timeout=30, check=False)  # one API call; 30 s names a hung gh


def disk_check(phase: str, comment: bool) -> None:
    gb = free_gb()
    log(f"disk: {gb:.1f} GB free before {phase}")
    if gb < MIN_FREE_GB:
        disk_abort(phase, gb, comment)
        sys.exit(3)


# Feeds in every image (#129): what sw1 carried as apk installs. Built in, the kmods match our kernel and
# both A/B slots carry them (per-slot overlays would lose apk installs on the other slot, #117).
FEEDS = {  # name -> (url, commit); pinned 2026-12-10 for OpenWrt main a16b5d82d7; move with OWRT_COMMIT
    "packages": ("https://git.openwrt.org/feed/packages.git", "9f4a0dc15ad787f6ab4e9ab3d51bf8edee9b8857"),
    "luci": ("https://git.openwrt.org/project/luci.git", "26137045e85716b06bc19d75acf1a2b3cd26ac05"),
}
FEED_PKGS = ["luci", "luci-app-statistics", "luci-app-snmpd", "luci-app-lldpd", "luci-app-package-manager",
             "collectd-mod-cpu", "collectd-mod-interface", "collectd-mod-load", "collectd-mod-memory",
             "collectd-mod-network", "collectd-mod-rrdtool", "collectd-mod-thermal",
             # diagnostics: PHY/MDIO + I2C register access (SFP EEPROM, PCA9534), net + system tracing
             "phytool", "mdio-tools", "i2c-tools", "mtr-nojson", "conntrack", "iputils-arping", "iputils-tracepath", "iftop",
             "nload", "socat", "htop", "lsof", "sysstat", "nano", "hexedit", "jq", "tmux", "pv", "iperf3"]


def feeds() -> int:
    (TREE / "feeds.conf").write_text("".join(f"src-git {n} {u}^{c}\n" for n, (u, c) in FEEDS.items()))
    rc = run(["./scripts/feeds", "update", "-a"], T_FEEDS)
    if rc:
        return rc
    rc = run(["./scripts/feeds", "install", *FEED_PKGS], T_FEEDS)
    if not rc:
        log(f"feeds: {', '.join(f'{n}@{c[:8]}' for n, (_, c) in FEEDS.items())}; installed {len(FEED_PKGS)} packages")
    return rc


def run(cmd: list, timeout: float, cwd: Path = TREE, comment: bool = True) -> int:
    """Run under nice/ionice; output -> MAKE_LOG (+ tail into LOG on failure). 124 = timeout, 3 = disk."""
    if cmd[0] == "make":
        cmd = [cmd[0], "V=s", *cmd[1:]]
    cmd = NICE + [str(c) for c in cmd]
    log("run: " + " ".join(cmd))
    t0 = time.time()
    tail = collections.deque(maxlen=60)
    # kernel tools (perf) build host rust/mypy tests otherwise: not installed/needed here
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         errors="replace", start_new_session=True,
                         env={**os.environ, "NO_RUST": "1", "NO_MYPY": "1"})
    why = []

    def expire():
        why.append("timeout")
        os.killpg(p.pid, 9)

    last = [time.time(), ""]

    def group_cpu_ticks() -> int:
        """utime+stime of every live process in make's process group (silent steps like the xz'd cpio still use CPU)."""
        ticks = 0
        for d in Path("/proc").iterdir():
            if d.name.isdigit():
                try:
                    f = (d / "stat").read_text().rsplit(")", 1)[1].split()
                except OSError:
                    continue
                if int(f[2]) == p.pid:  # field 5 = pgrp (session leader = make)
                    ticks += int(f[11]) + int(f[12])
        return ticks

    cpu = [group_cpu_ticks()]

    def stall_watch():
        while p.poll() is None:
            if (t := group_cpu_ticks()) != cpu[0]:
                cpu[0] = t
                last[0] = max(last[0], time.time() - STALL_S / 2)  # CPU progress counts as liveness, output still preferred
            if time.time() - last[0] > STALL_S:
                why.append("stall")
                log(f"STALL: no output and no CPU progress for {STALL_S} s, "
                    f"last line: {last[1].rstrip()[:160]!r}, loadavg {os.getloadavg()[0]:.1f}")
                os.killpg(p.pid, 9)
                return
            time.sleep(5)

    def disk_watch():
        while p.poll() is None:
            if (gb := free_gb()) < MIN_FREE_GB:
                why.append("disk")
                os.killpg(p.pid, 9)
                disk_abort(" ".join(cmd[5:])[:80], gb, comment)
                return
            time.sleep(DISK_POLL_S)

    timer = threading.Timer(timeout, expire)
    timer.start()
    threading.Thread(target=disk_watch, daemon=True).start()
    threading.Thread(target=stall_watch, daemon=True).start()
    with MAKE_LOG.open("a") as fh:
        for line in p.stdout:
            last[0], last[1] = time.time(), line
            fh.write(line)
            fh.flush()
            tail.append(line)
    rc = p.wait()
    timer.cancel()
    if why:
        log(f"KILLED ({why[0]}): limit {timeout} s, elapsed {time.time() - t0:.0f} s: {' '.join(cmd[5:])}")
        return 3 if why[0] == "disk" else 124
    log(f"exit {rc} ({time.time() - t0:.0f} s)")
    if rc:
        for line in tail:
            log("  | " + line.rstrip("\n"))
    return rc


def du_gb(p: Path) -> float:
    r = subprocess.run(["du", "-sb", str(p.resolve())], capture_output=True, text=True, timeout=300)  # ~1 M files
    return int(r.stdout.split()[0]) / 1e9 if r.returncode == 0 else -1


def git(*args, cwd=TREE, timeout=60) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          timeout=timeout).stdout.strip()


def clone(update: bool) -> None:
    """TREE = detached worktree of the machine-shared OpenWrt store (awto-dan#50) at OWRT_COMMIT; --update moves
    it to the store's freshly fetched origin/main (full fetch: never --depth into a shared store)."""
    if not (TREE / ".git").exists():
        if not (OWRT_STORE / ".git").exists() and not (OWRT_STORE / "objects").exists():
            sys.exit(f"no OpenWrt store at {OWRT_STORE}: symlink it (docs/OPENWRT-BUILD-OPS.md, awto-dan#50)")
        run(["git", "-C", str(OWRT_STORE), "worktree", "prune"], T_GIT, cwd=ROOT)
        if run(["git", "-C", str(OWRT_STORE), "cat-file", "-e", f"{OWRT_COMMIT}^{{commit}}"], T_GIT, cwd=ROOT) and \
                run(["git", "-C", str(OWRT_STORE), "fetch", "origin", "main"], T_GIT, cwd=ROOT):
            sys.exit("fetch of OpenWrt main into the store failed")
        if run(["git", "-C", str(OWRT_STORE), "worktree", "add", "--detach", str(TREE.absolute()), OWRT_COMMIT],
               T_GIT, cwd=ROOT):
            sys.exit("worktree add failed")
    elif update:
        reset_overlay()
        if run(["git", "fetch", "origin", "main"], T_GIT) or run(["git", "reset", "--hard", "FETCH_HEAD"], 60):
            sys.exit("update failed")
    elif not git("rev-parse", "HEAD").startswith(OWRT_COMMIT):  # default build = the pin, not whatever the tree was left at
        reset_overlay()
        if run(["git", "reset", "--hard", OWRT_COMMIT], 60):
            sys.exit(f"reset to pin {OWRT_COMMIT} failed")
    log(f"OpenWrt main @ {git('log', '-1', '--format=%H %cI %s')}")


def reset_overlay() -> None:
    """Tracked target/linux back to git; untracked files we add there deleted (no other untracked content)."""
    git("checkout", "--", "target/linux", "include/image.mk")
    git("clean", "-fdq", "--", "target/linux")


def overlay_618(parked: list[str]) -> None:
    for name in parked:
        if name not in PARKED_DEST:
            sys.exit(f"--parked {name}: not in PARKED_DEST ({', '.join(PARKED_DEST)})")
        shutil.copy2(PARKED / name, TREE / PARKED_DEST[name] / name)
        log(f"overlay: {PARKED_DEST[name]}/{name} (parked, untested)")
    for name, src in KERNEL_PATCHES.items():
        shutil.copy2(src / name, TREE / RT / "patches-6.18" / name)
        log(f"overlay: {RT}/patches-6.18/{name} (from {src.relative_to(ROOT)})")
    # 300-26 includes the storm core shared with U-Boot; files-6.18 lands in the kernel tree before patches
    hdr = TREE / RT / "files-6.18" / DSA_DIR / "rtl930x_storm.h"
    shutil.copy2(ROOT / "shared/rtl930x-storm/rtl930x_storm.h", hdr)
    log(f"overlay: {hdr.relative_to(TREE)} (from shared/rtl930x-storm)")
    r = subprocess.run(["git", "apply", "--whitespace=nowarn", str(TREE_PATCH)], cwd=TREE,
                       capture_output=True, text=True, timeout=30)
    if r.returncode:
        log(r.stderr)
        sys.exit(f"{TREE_PATCH.relative_to(ROOT)} does not apply to this OpenWrt main")
    log(f"overlay: {TREE_PATCH.relative_to(ROOT)} applied")


def tarball_73() -> None:
    """dl/linux-<VER>.tar.gz (-rc) or .tar.xz (anything else: include/kernel.mk LINUX_SOURCE) from the local
    BASE tag (OpenWrt would fetch it); hash skip."""
    xz = "-rc" not in VER
    dst = DL_DIR / f"linux-{VER}.tar.{'xz' if xz else 'gz'}"  # next: unique name; rc: = git archive of the tag
    if dst.exists():
        return
    dst.parent.mkdir(exist_ok=True)
    tmp = dst.with_suffix(".part")
    with tmp.open("wb") as fh:
        p = subprocess.Popen(["git", "archive", f"--prefix=linux-{VER}/", "--format=tar", BASE],
                             cwd=kernel_base.REPO, stdout=subprocess.PIPE)
        # xz preset 0: fast (~1.5 GB stream); the tarball is a local build input, size does not matter
        out = lzma.LZMAFile(fh, "wb", preset=0) if xz else gzip.GzipFile(fileobj=fh, mode="wb", compresslevel=6,
                                                                          mtime=0)
        with out:
            shutil.copyfileobj(p.stdout, out, 1 << 20)
        if p.wait(timeout=600):  # ~1.5 GB tar stream; gzip -6 / xz -0 at ~100 MB/s
            sys.exit(f"git archive of {BASE} failed")
    tmp.rename(dst)
    log(f"overlay: shared dl {dst.name} {dst.stat().st_size} B from {kernel_base.REPO.relative_to(ROOT)} {BASE}")


def flash_dts(dts: str) -> str:
    """Writable u-boot-env (fw_setenv, #80/#86)/jffs2-cfg (config slots, #118)/jffs2-log/bootstate/firmware_a/b; firmware_a/b = openwrt,uimage with the slot match (300-33)."""
    match = {"firmware_a": '"!st1008f.slot=b"', "firmware_b": '"st1008f.slot=b"'}
    n = 0

    def edit(m: re.Match) -> str:
        nonlocal n
        blk, label = m[0], m[1]
        if label not in ("u-boot-env", "jffs2-cfg", "jffs2-log", "bootstate", *match):
            return blk
        n += 1
        blk = re.sub(r"\n\t*read-only;", "", blk)
        if label in match:
            blk = blk.replace(f'label = "{label}";', f'compatible = "openwrt,uimage", "denx,uimage";\n'
                              f'\t\t\t\tlabel = "{label}";\n\t\t\t\topenwrt,ih-magic = <0x93030000>;\n'
                              f'\t\t\t\topenwrt,cmdline-match = {match[label]};')
        return blk
    out = re.sub(r"\t\t\tpartition@\w+ \{.*?label = \"([\w-]+)\";.*?\n\t\t\t\};", edit, dts, flags=re.S)
    if n != 6:
        sys.exit(f"flash_dts: expected 6 partitions in mainline/tplink-tl-st1008f-v2.dts, edited {n}")
    return out


def mdio_netlink_version() -> None:
    """Out-of-tree kmod version = kernel version + PKG_VERSION = "7.4_rc3.1.3.2": invalid for apk (as perf).
    Runs after feeds(): a fresh tree has no feed Makefile before."""
    mn = TREE / "feeds/packages/kernel/mdio-netlink/Makefile"
    if mn.exists() and "VERSION:=$(PKG_VERSION)" not in mn.read_text():
        mn.write_text(mn.read_text().replace("  DEPENDS:=+kmod-libphy\n",
                                             "  DEPENDS:=+kmod-libphy\n  VERSION:=$(PKG_VERSION)-r$(PKG_RELEASE)\n"))


def ustp_patches() -> None:
    """openwrt/ustp/patches -> package/network/services/ustp/patches (#114: our kernel has no brport bpdu_filter)."""
    dst = TREE / "package/network/services/ustp/patches"
    dst.mkdir(exist_ok=True)
    for p in sorted((ROOT / "openwrt/ustp/patches").glob("*.patch")):
        shutil.copy2(p, dst)
        log(f"ustp: {p.name}")


def overlay_73() -> None:
    pin = git("rev-parse", "HEAD", cwd=OWRT_PIN)
    if pin != OWRT_COMMIT:
        sys.exit(f"tmp/openwrt is at {pin}; the mainline port's files/patches are against {OWRT_COMMIT}")
    (TREE / GEN / f"kernel-{PV}").write_text(
        f"LINUX_VERSION-{PV} = {VER[len(PV):]}\nLINUX_KERNEL_HASH-{VER} = skip\n")
    mk = TREE / RT / "Makefile"
    mk.write_text(mk.read_text().replace("KERNEL_PATCHVER:=6.18\n",
                                         f"KERNEL_PATCHVER:=6.18\nKERNEL_TESTING_PATCHVER:={PV}\n"))
    pdir = TREE / RT / f"patches-{PV}"
    pdir.mkdir()
    for n in OWRT_VERBATIM:
        shutil.copy2(next((OWRT_PIN / "patches-6.18").glob(f"{n}-*.patch")), pdir)
    for p in kernel_base.patches(BASE):
        shutil.copy2(p, pdir)
    if FLASH73:
        for n in FLASH_PATCHES:
            shutil.copy2(OURS / n, pdir)
    fdir = TREE / RT / f"files-{PV}"
    for rel in OWRT_FILES:
        src, dst = OWRT_FILES_DIR / rel, fdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst)
    for rel, src in SHARED_FILES.items():  # shared with U-Boot (#83); 300-20 includes it
        shutil.copy2(src, fdir / rel)
    # 420: ROOT_DEV = mtd "rootfs" (CONFIG_MTD_ROOTFS_ROOT_DEV); without it a 7.x flash boot has no root device (#120)
    for kind, names in (("pending", PENDING73), ("hack", HACK73 + (["420"] if FLASH73 else []))):
        gdir = TREE / GEN / f"{kind}-{PV}"
        gdir.mkdir()
        for n in names:
            shutil.copy2(next((TREE / GEN / f"{kind}-6.18").glob(f"{n}-*.patch")), gdir)
        if FLASH73 and kind == "pending":
            shutil.copy2(BACKPORT_74 / "400-mtd-mtdsplit-support.patch", gdir)
    cfg73 = config73()
    if cfg73.exists():
        cfg = cfg73.read_text()
        if FLASH73:
            cfg = override(cfg, FLASH_CFG)
        if UP73:  # one VPE, as `./dev.py build-kernel --up`
            cfg = override(cfg, (ROOT / "mainline/st1008f-v2-up.config").read_text())
        (TREE / RT / f"rtl930x/config-{PV}").write_text(cfg)
        if missing := [ln for ln in PORT73.splitlines() if ln.startswith("CONFIG_") and ln not in cfg73.read_text().splitlines()]:
            log(f"WARN: config-{PV} lacks PORT73 lines {missing}: run with --regen-config")
    # 7.x dtc dropped the graph_child_address check: `-Wno-graph_child_address` is a FATAL ERROR there
    im = TREE / "include/image.mk"
    im.write_text(im.read_text().replace("  -Wno-graph_child_address \\\n", ""))
    # 7.x folded mdio-bus into libphy: no mdio-bus.ko, so kmod-libphy (pulled in by kmod-mdio-netlink for
    # mdio-tools) fails to package with "mdio-bus.ko is missing"
    nd = TREE / "package/kernel/linux/modules/netdevices.mk"
    nd.write_text(nd.read_text().replace(
        "FILES:=$(LINUX_DIR)/drivers/net/phy/libphy.ko \\\n    $(LINUX_DIR)/drivers/net/phy/mdio-bus.ko\n"
        "  AUTOLOAD:=$(call AutoLoad,15,libphy mdio-bus,1)",
        "FILES:=$(LINUX_DIR)/drivers/net/phy/libphy.ko\n  AUTOLOAD:=$(call AutoLoad,15,libphy,1)"))
    # mainline DTS: 1-cell interrupts + mainline rtl930x.dtsi (OpenWrt's dtsi in the same dir would shadow it)
    dts = (ROOT / "mainline/tplink-tl-st1008f-v2.dts").read_text()
    dts = dts.replace('#include "rtl930x.dtsi"', '#include "realtek/rtl930x.dtsi"')
    if FLASH73:
        dts = flash_dts(dts)
    (TREE / DTS_FILE).write_text(dts)
    if FLASH73:
        args = [f"--include={i}" for i in FLASH_TREE_INCLUDE]
        r = subprocess.run(["git", "apply", "--whitespace=nowarn", *args, str(TREE_PATCH)], cwd=TREE,
                           capture_output=True, text=True, timeout=30)
        if r.returncode:
            log(r.stderr)
            sys.exit(f"{TREE_PATCH.relative_to(ROOT)} (A/B subset) does not apply to this OpenWrt main")
        log(f"overlay: --flash: {TREE_PATCH.relative_to(ROOT)} subset {FLASH_TREE_INCLUDE}")
    tarball_73()
    log(f"overlay: {BASE} testing kernel {VER}: {len(list(pdir.iterdir()))} patches, files-{PV} ({len(OWRT_FILES)} paths), "
        f"pending-{PV} {PENDING73}, hack-{PV} {HACK73}, config-{PV} {'from ' + str(cfg73.relative_to(ROOT)) if cfg73.exists() else 'MISSING'}")


def override(cfg: str, frag: str) -> str:
    """cfg with every symbol set in frag replaced (or added) by frag's line."""
    sym = re.compile(r"^(?:# )?(CONFIG_\w+)[= ]")
    new = {m[1]: ln for ln in frag.splitlines() if (m := sym.match(ln.strip()))}
    out = [ln for ln in cfg.splitlines() if not ((m := sym.match(ln)) and m[1] in new)]
    return "\n".join(out + list(new.values())) + "\n"


def overlay(kernel: str, none: bool, parked: list[str]) -> None:
    reset_overlay()
    if none:
        log("overlay: none (--no-overlay): stock OpenWrt main")
    else:
        if parked and kernel == "mainline":
            sys.exit("--parked is for --kernel 6.18 only")
        overlay_73() if kernel == "mainline" else overlay_618(parked)
    if DEBUG73:
        cfg = TREE / RT / f"rtl930x/config-{PV if kernel == 'mainline' else '6.18'}"
        cfg.write_text(override(cfg.read_text(), DEBUG_CFG))
        log(f"debug: allocator/list/net/VM/locking checks in {cfg.relative_to(TREE)}")


DEFAULT_BOOT = ROOT / "openwrt/default-boot"
LINKCHECK = ROOT / "openwrt/linkcheck/files"
SNMP_PASS_OVERLAY = ROOT / "tmp/snmp-pass/overlay"


def selftest_files(dst: Path, strict: bool = False) -> None:
    """st1008f-selftest helper + CPU test data (scripts/build_selftest.py) into files/ (#108).
    strict (after the toolchain exists, before world): no helper = hard fail (#163: devmem on KSEG1 resets the SoC)."""
    import build_selftest
    tcs = sorted(TREE.glob("staging_dir/toolchain-mips_24kc_*_musl/bin"))
    try:
        out = build_selftest.build(str(tcs[-1]) if tcs else None)
    except SystemExit as e:  # config time of a first build: no toolchain yet; rebuilt strict before world
        if strict:
            sys.exit(f"FAIL selftest: st1008f-stx not built ({e}); refusing an image without it (#163)")
        log(f"WARN selftest: helper not built ({e}); image gets st1008f-selftest without st1008f-stx")
        return
    shutil.copytree(out, dst, dirs_exist_ok=True)
    log(f"selftest: files/ += {out.relative_to(ROOT)}")


GRO_HOTPLUG = """#!/bin/sh
# fraglist GRO on the CPU port and the user ports: +35 % IPv4 NAT with the flowtable (docs/history/NAT-HISTORY.md)
[ "$ACTION" = ifup ] || exit 0
for d in eth0 /sys/class/net/lan*; do ethtool -K "${d##*/}" rx-gro-list on 2>/dev/null; done
"""


NETCONSOLE_HOTPLUG = """#!/bin/sh
# kernel log (oops, panic text) over UDP to the dev host, for units with no console (#144; scripts/stress_trace.py)
[ "$ACTION" = ifup ] && [ "$INTERFACE" = lan ] || exit 0
grep -q '^netconsole ' /proc/modules || insmod netconsole netconsole=@/switch.1,6666@192.168.25.30/ 2>/dev/null
"""


def nat_tuning_files(dst: Path) -> None:
    nc = dst / "etc/hotplug.d/iface/60-st1008f-netconsole"
    nc.parent.mkdir(parents=True, exist_ok=True)
    nc.write_text(NETCONSOLE_HOTPLUG)
    nc.chmod(0o755)
    log("files/etc/hotplug.d/iface/60-st1008f-netconsole (netconsole to the dev host :6666)")
    hp = dst / "etc/hotplug.d/iface/50-st1008f-gro"
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text(GRO_HOTPLUG)
    hp.chmod(0o755)
    log("files/etc/hotplug.d/iface/50-st1008f-gro (rx-gro-list on, eth0 + lan*)")


RC_STAMP = """# boot stamps -> /tmp/st1008f-boot.log: start/end of every init script, read by ./dev.py boot-timeline (#114)
_st1008f_stamp() { echo "rc: ${initscript##*/} $action $1 $(cut -d' ' -f1 /proc/uptime)" >> /tmp/st1008f-boot.log; }
_st1008f_stamp start
trap '_st1008f_stamp end' EXIT
"""


def rc_common_stamps(dst: Path) -> None:
    """files/etc/rc.common = the buildroot's base-files rc.common + a kmsg stamp at start and exit."""
    src = TREE / "package/base-files/files/etc/rc.common"
    text = src.read_text()
    anchor = "shift 2\n"
    if anchor not in text:
        sys.exit(f"rc.common: anchor {anchor!r} not found in {src}")
    out = dst / "etc/rc.common"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text.replace(anchor, anchor + RC_STAMP, 1))
    log("rc.common: files/ += base-files rc.common + boot stamps to /tmp/st1008f-boot.log (#114)")


# Init scripts moved after network (S20): procd runs them one at a time, so anything before S20 delays
# the bridge (#114). (name, source glob in the buildroot, START). The image postinst recreates rc.d
# links from START, so the staged init.d copy (files/ overlay) is what moves them.
AFTER_NETWORK = [
    # RAM-boot host-key generation 7-21 s (sw2, 2026-10-13)
    ("dropbear", "package/network/services/dropbear/files/dropbear.init", 21),
    # fw4 start 1.4-2.1 s; only a lan zone (accept) on a switch, so nothing to protect before the bridge
    ("firewall", "build_dir/target-*/firewall4-*/root/etc/init.d/firewall", 21),
]


# Installed, no rc.d link at image build (default dhcp config serves lan; router profile = #215).
# IPKG_INSTROOT is set only while the image is built: on the box `/etc/init.d/<n> enable` still works.
BUILD_OFF = [
    ("dnsmasq", "package/network/services/dnsmasq/files/dnsmasq.init"),
    ("odhcpd", "package/network/services/odhcpd/files/odhcpd.init"),
]


def init_build_off(dst: Path) -> None:
    for name, glob in BUILD_OFF:
        src = TREE / glob
        text = src.read_text()
        text, n = re.subn(r"^(START|STOP)=(\d+)$", r'[ -n "$IPKG_INSTROOT" ] || \1=\2', text, flags=re.M)
        if not n:
            sys.exit(f"{name}: no START= in {src}")
        out = dst / "etc/init.d" / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        out.chmod(0o755)
        log(f"{name}: files/ += init without rc.d link at build (#215)")


def router_profile_files(dst: Path) -> None:
    """Registry-derived hosts.uci + domain.uci next to the shipped profile files (opt-in, #215)."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import router_profile_render as rpr
    n = rpr.render_to(dst / "usr/share/st1008f-router", os.environ.get("IP_REGISTRY", rpr.D.DEFAULT_REGISTRY))
    log(f"router profile: files/ += hosts.uci ({n} reservations) + domain.uci; applied only by st1008f-router-profile")


def init_after_network(dst: Path) -> None:
    for name, glob, start in AFTER_NETWORK:
        # the unpacked source is gone after a clean tree reset: the packaged copy (.pkgdir) is the same file
        srcs = sorted(TREE.glob(glob)) or sorted(TREE.glob(glob.replace("/root/", "/.pkgdir/*/")))
        if not srcs:  # firewall4 is unpacked by the first build; the next build moves it
            log(f"WARN {name}: {glob} not in the buildroot yet; START unchanged this build")
            continue
        text = srcs[-1].read_text()
        m = re.search(r"\nSTART=(\d+)\n", text)
        if not m:
            sys.exit(f"{name}: no START= in {srcs[-1]}")
        out = dst / "etc/init.d" / name
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text.replace(m.group(0), f"\nSTART={start}\n", 1))
        out.chmod(0o755)
        log(f"{name}: files/ += init with START={start} (was {m[1]}; after network, #114)")


def default_boot_files(on: bool) -> str:
    """--default-boot: openwrt/default-boot/files -> buildroot files/ (image overlay) + diffconfig lines.
    Without it files/ holds only openwrt/linkcheck/files: images never carry a stale overlay."""
    dst = TREE / "files"
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(LINKCHECK, dst, symlinks=True)  # every image: live-link check before bridging (#97)
    log(f"linkcheck: files/ from {LINKCHECK.relative_to(ROOT)}")
    if SNMP_PASS_OVERLAY.is_dir():  # Rust snmpd helper, staged by scripts/build_snmp_pass.py (#79)
        shutil.copytree(SNMP_PASS_OVERLAY, dst, symlinks=True, dirs_exist_ok=True)
        log(f"snmp-pass: files/ + {SNMP_PASS_OVERLAY.relative_to(ROOT)}")
    else:
        log("snmp-pass: overlay missing (run scripts/build_snmp_pass.py): image has no st1008f-snmp-pass binary")
    rc_common_stamps(dst)
    init_after_network(dst)
    init_build_off(dst)
    router_profile_files(dst)
    selftest_files(dst)
    nat_tuning_files(dst)
    if not on:
        return ""
    shutil.copytree(DEFAULT_BOOT / "files", dst, symlinks=True, dirs_exist_ok=True)
    log(f"default-boot: files/ ({sum(1 for _ in dst.rglob('*'))} paths) + diffconfig")
    return "".join(ln + "\n" for ln in (DEFAULT_BOOT / "diffconfig").read_text().splitlines()
                   if ln.startswith("CONFIG_"))


def shared_config() -> str:
    """DEVEL=y is required: DOWNLOAD_FOLDER / CCACHE / CCACHE_DIR are `if DEVEL` and defconfig drops them."""
    for d in (DL_DIR, CCACHE_DIR):
        if not d.is_dir():
            sys.exit(f"{d.relative_to(ROOT) if d.is_relative_to(ROOT) else d}: missing; symlink it to the shared "
                     "dir (docs/OPENWRT-BUILD-OPS.md, awto-dan#50)")
    return (f'CONFIG_DEVEL=y\nCONFIG_DOWNLOAD_FOLDER="{DL_DIR.absolute()}"\nCONFIG_CCACHE=y\n'
            f'CONFIG_CCACHE_DIR="{CCACHE_DIR.absolute()}"\n')


def config(kernel: str, dboot: str = "") -> int:
    # 7.3+: PREEMPT_NONE needs ARCH_NO_PREEMPT; OpenWrt's default KERNEL_PREEMPT_NONE would leave full
    # PREEMPT. Voluntary = the model the mainline port boots with (mainline/st1008f-v2.config).
    extra = "CONFIG_TESTING_KERNEL=y\nCONFIG_KERNEL_PREEMPT_VOLUNTARY=y\n" if kernel == "mainline" else ""
    if kernel == "mainline":  # 7.3 image has no /lib/modules/<7.3 release>: firewall + NAT built in (=y), NAT bench
        extra += "".join(f"CONFIG_PACKAGE_kmod-{k}=y\n" for k in NF_BUILTIN)
    if DEBUG73:
        extra += DEBUG_OWRT_CFG
    extra += SELFTEST_CFG + STALL_CFG + dboot +"".join(f"CONFIG_PACKAGE_{p}=y\n" for p in FEED_PKGS) + shared_config()
    seed = SEED
    if CLEAN:
        seed = "".join(ln + "\n" for ln in SEED.splitlines() if ln.split("=")[0] not in CLEAN_OFF)
        log(f"CLEAN profile: seed without {', '.join(s[7:] for s in CLEAN_OFF)} (upstream defaults)")
    (TREE / ".config").write_text(seed + extra)
    rc = run(["make", "defconfig"], T_DEFCONFIG)
    if rc:
        return rc
    cfg = (TREE / ".config").read_text()
    want = [f"CONFIG_TARGET_realtek_rtl930x_DEVICE_{DEVICE}=y"] + extra.split()
    if miss := [w for w in want if w not in cfg]:
        log(f"FAIL: defconfig dropped {miss}")
        return 1
    return 0


def kernel_dir() -> Path | None:
    """OpenWrt's prepared tree for VER (after --prepare-only), else None."""
    dirs = [d for d in (TREE / "build_dir").glob(f"target-*/linux-realtek_rtl930x/linux-{VER}") if d.is_dir()]
    return dirs[0] if dirs else None


def regen_config_73() -> int:
    """config-<PV> = OpenWrt generic+rtl930x config-6.18 + PORT73, olddefconfig'd in the patched base tree.
    Tree: OpenWrt's prepared linux-<VER> if present (in-tree, its toolchain), else the kernel_base tree
    with the mainline_build_check series (same Kconfig: PENDING73/HACK73 add no symbols; O=, host cross)."""
    merged = subprocess.run([str(TREE / "scripts/kconfig.pl"), "+", str(TREE / GEN / "config-6.18"),
                             str(TREE / RT / "rtl930x/config-6.18")], capture_output=True, text=True,
                            check=True, timeout=30).stdout  # local text merge, <1 s
    out = ROOT / f"tmp/config-{VER}-regen"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    (out / ".config").write_text(merged + PORT73)
    if ldir := kernel_dir():
        cc = sorted((TREE / "staging_dir").glob("toolchain-*/bin/*-openwrt-linux-musl-gcc"))
        cross = str(cc[-1])[:-3] if cc else ""
        # in-tree (OpenWrt builds there, O= is refused); KCONFIG_CONFIG keeps the tree's own .config untouched
        cmd = ["env", f"STAGING_DIR={TREE / 'staging_dir'}", "make", "-C", ldir, "ARCH=mips",
               f"CROSS_COMPILE={cross}", f"KCONFIG_CONFIG={out / '.config'}", "olddefconfig"]
    else:
        import mainline_build_check
        ldir = kernel_base.checkout(BASE)
        mainline_build_check.apply_patches(ldir)
        cmd = ["make", "-C", ldir, "ARCH=mips", "CROSS_COMPILE=mips64-linux-gnu-", f"O={out}", "olddefconfig"]
    log(f"regen config-{PV} in {ldir}")
    if rc := run(cmd, 60):  # ~5 s
        return rc
    got = dict(re.findall(r"^(CONFIG_\w+)=(.*)$", (out / ".config").read_text(), re.M))
    bad = [ln for ln in PORT73.splitlines() if (m := re.match(r"(CONFIG_\w+)=(.*)", ln)) and got.get(m[1]) != m[2]]
    if bad:
        log(f"FAIL: port symbols dropped by olddefconfig: {bad}")
        return 1
    keep = [ln for ln in (out / ".config").read_text().splitlines()
            if ln.startswith(("CONFIG_", "# CONFIG_")) and not re.match(
                r"#? ?CONFIG_(CC_|GCC_|CLANG_|LD_|AS_|RUSTC_|PAHOLE_|TOOLS_SUPPORT|INITRAMFS_|LLD_|ARCH_CC_|ARCH_USERFLAGS)", ln)]
    # symbols olddefconfig dropped for unmet deps that kmod overrides enable later (NF_TABLES=m ->
    # NF_TABLES_IPV4=y): keep OpenWrt's 6.18 line, as OpenWrt's raw config files do
    sym = re.compile(r"^(?:# )?(CONFIG_\w+)[= ]")
    have = {m[1] for ln in keep if (m := sym.match(ln))}
    # not for choice members: 7.3 PREEMPT_NONE needs ARCH_NO_PREEMPT; its 6.18 "=y" is invalid there
    keep += [ln for ln in merged.splitlines()
             if (m := sym.match(ln)) and m[1] not in have and not m[1].startswith("CONFIG_PREEMPT")]
    cfg73 = config73()
    cfg73.parent.mkdir(parents=True, exist_ok=True)
    cfg73.write_text("\n".join(sorted(set(keep), key=lambda s: s.lstrip("# "))) + "\n")
    shutil.rmtree(out, ignore_errors=True)
    log(f"config-{PV} ({BASE}): {len(keep)} lines -> {cfg73.relative_to(ROOT)}")
    return 0




def prune() -> None:
    """Drop tools/toolchain build dirs once installed: their stamps live in staging_dir (~5.5 GB, #73 disk)."""
    for bdir, stamp in [("host", "staging_dir/host/stamp/.tools_compile_*"),
                        ("toolchain-*", "staging_dir/toolchain-*/stamp/.gcc_final_installed")]:
        if not list(TREE.glob(stamp)):
            continue
        for d in (TREE / "build_dir").glob(bdir):
            shutil.rmtree(d, ignore_errors=True)
            log(f"pruned build_dir/{d.name}")


def outputs(kernel: str) -> int:
    init = TREE / OUT_DIR / OUT_INITRAMFS
    if not init.exists():
        log(f"FAIL: no {init.relative_to(TREE)}")
        return 1
    TFTP.mkdir(parents=True, exist_ok=True)
    # openwrt-ours = mainline (default-boot RAM test, docs/DEFAULT-BOOT.md); openwrt-ours-6.18 = step 1
    name = "openwrt-ours" + ("" if kernel == "mainline" else "-6.18") + ("-debug" if DEBUG73 else "") + TAG
    if FLASH73:
        name = f"openwrt-{PV}{TAG}"  # A/B flash image: tmp/openwrt-<PV>-sysupgrade.bin
        if DEBUG73:
            name += "-debug"
    built = list((TREE / "build_dir").glob(f"target-*/linux-realtek_rtl930x/linux-{VER if kernel == 'mainline' else '6.18.*'}/.config"))
    if len(built) != 1 or not set(STALL_KCONFIG) <= set(built[0].read_text().splitlines()):
        log(f"FAIL: built kernel config {built}: stall detectors missing (#237): {STALL_KCONFIG}")
        return 1
    if DEBUG73:
        version = VER if kernel == "mainline" else "6.18.*"
        kernels = list((TREE / "build_dir").glob(f"target-*/linux-realtek_rtl930x/linux-{version}/.config"))
        if len(kernels) != 1:
            log(f"FAIL: expected one built debug kernel config, found {kernels}")
            return 1
        kconfig = kernels[0]
        required = (DEBUG_CFG + DEBUG_OWRT_CFG.replace("CONFIG_KERNEL_", "CONFIG_")).splitlines()
        # Page-pool statistics are not a corruption check and depend on OpenWrt's package selection.
        required = [line for line in required if "CC_STACKPROTECTOR" not in line and "PAGE_POOL_STATS" not in line]
        required += ["CONFIG_STACKPROTECTOR_STRONG=y", "CONFIG_LOCKDEP=y"]
        missing = [line for line in required if line not in kconfig.read_text().splitlines()]
        if missing:
            log(f"FAIL: debug kernel dropped required checks: {missing}")
            return 1
        log("debug: PAGE_POOL_STATS=" + ("y" if "CONFIG_PAGE_POOL_STATS=y" in kconfig.read_text().splitlines() else "n"))
        debug_dir = TFTP.parent / "debug" / name
        debug_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(kconfig, debug_dir / "kernel.config")
        shutil.copy2(TREE / ".config", debug_dir / "openwrt.config")
        for image in ("vmlinux", "vmlinux-initramfs"):
            shutil.copy2(kconfig.parent.parent / f"{image}.debug", debug_dir / image)
        log(f"debug: verified {len(required)} checks; configs and unstripped kernels in {debug_dir.relative_to(ROOT)}")
    for su in sorted((TREE / OUT_DIR).glob("*sysupgrade.bin")):  # A/B image, compat 2.0
        shutil.copy2(su, TFTP.parent / f"{name}-sysupgrade.bin")
        log(f"sysupgrade: tmp/{name}-sysupgrade.bin {su.stat().st_size} B")
    dst = TFTP / f"{name}-initramfs.bin"
    shutil.copy2(init, dst)
    rc = subprocess.run([sys.executable, str(ROOT / "scripts/uimage_std_magic.py"), str(dst),
                         str(TFTP / f"{name}-initramfs-std.bin")], timeout=10).returncode  # <1 s
    for f in sorted((TREE / OUT_DIR).glob(f"*{DEVICE}*")):
        log(f"output: {f.name} {f.stat().st_size} B")
    log(f"tftp: {dst.name} (Realtek magic) + {name}-initramfs-std.bin (std magic)")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--kernel", choices=["6.18", "mainline", "7.3"], default="6.18",
                    help="6.18 = OpenWrt kernel + backports (step 1); mainline = our port on the kernel_base.py "
                         "base (step 2; `7.3` = old name, same thing)")
    ap.add_argument("--parked", nargs="+", default=[], metavar="PATCH",
                    help="also apply these openwrt/patches-parked/ patches (untested candidates; 6.18)")
    ap.add_argument("--kernel-only", action="store_true",
                    help="re-patch + rebuild the kernel and images only (needs one full build first)")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--update", action="store_true", help="fetch the newest OpenWrt main first")
    ap.add_argument("--prepare-only", action="store_true",
                    help="stop after the kernel tree is unpacked + patched (patch rebase work)")
    ap.add_argument("--regen-config", action="store_true",
                    help="mainline: rebuild openwrt/kernel-<PV>/config-<PV>, then stop (buildroot left untouched)")
    ap.add_argument("--up", action="store_true", help="mainline: one VPE (merge mainline/st1008f-v2-up.config)")
    ap.add_argument("--flash", action="store_true",
                    help="mainline: A/B flash image layer (mtdsplit, uimage slots, compat 2.0, 14.5 MiB slots); "
                         "output tmp/openwrt-<PV>[tag]-sysupgrade.bin")
    ap.add_argument("--debug", action="store_true",
                    help="6.18 or mainline: allocator/list/net/VM checks, lockdep, atomic-sleep checks, "
                         "lockup detectors and strong stack protection; separate -debug images and saved vmlinux")
    ap.add_argument("--clean", action="store_true",
                    help="clean profile: seed omits KERNEL_DYNAMIC_DEBUG / PERF_EVENTS / KALLSYMS / PROFILING "
                         "(upstream defaults); output tag gets -clean")
    ap.add_argument("--tag", default="", help="suffix for the output names (keeps known-good tftp images)")
    ap.add_argument("--no-overlay", action="store_true", help="stock OpenWrt main (baseline / rebase base)")
    ap.add_argument("--no-comment", action="store_true", help="no #73 comment on a disk abort")
    ap.add_argument("--default-boot", action="store_true",
                    help="image with openwrt/default-boot files/ + diffconfig (modes, DHCP + fallback, bootok)")
    a = ap.parse_args()
    if a.kernel == "7.3":
        a.kernel = "mainline"
    if a.debug and a.clean:
        ap.error("--debug and --clean are incompatible")
    comment = not a.no_comment
    global UP73, DEBUG73, TAG, FLASH73, CLEAN
    CLEAN = a.clean
    FLASH73 = a.flash
    if a.flash and a.kernel != "mainline":
        sys.exit("--flash is for --kernel mainline (6.18 always builds the A/B layer)")
    UP73 = a.up
    DEBUG73 = a.debug
    TAG = a.tag + ("-clean" if a.clean and not a.tag.endswith("-clean") else "")
    t0 = time.time()
    if a.kernel == "mainline":
        set_base()
    log(f"=== build_openwrt kernel {a.kernel}{f' {BASE} ({VER})' if a.kernel == 'mainline' else ''}"
        f"{' UP' if a.up else ''} {'kernel-only' if a.kernel_only else 'full'} -j{a.jobs} ===")
    if a.regen_config:
        if a.kernel != "mainline":
            sys.exit("--regen-config needs --kernel mainline")
        return regen_config_73()
    disk_check("clone", comment)
    clone(a.update)
    overlay(a.kernel, a.no_overlay, a.parked)
    if feeds():
        return 1
    if a.kernel == "mainline":
        mdio_netlink_version()
    ustp_patches()
    disk_check("config", comment)
    if config(a.kernel, default_boot_files(a.default_boot)):
        return 1
    j = f"-j{a.jobs}"
    if a.prepare_only:
        disk_check("prepare", comment)
        rc = run(["make", j, "tools/install", "toolchain/install", "target/linux/clean",
                  "target/linux/prepare"], T_WORLD, comment=comment)
        prune()
        return rc
    if not a.kernel_only:
        disk_check("download", comment)
        if run(["make", j, "download"], T_DOWNLOAD, comment=comment):
            return 1
        if run(["make", j, "tools/install", "toolchain/install"], T_WORLD, comment=comment):
            return 1
        selftest_files(TREE / "files", strict=True)  # toolchain exists now; files/ is read by world
        disk_check("world", comment)
        rc = run(["make", j, "world"], T_WORLD, comment=comment)
        if rc:
            return 1
        prune()
    else:
        disk_check("kernel", comment)
        if run(["make", j, "target/linux/clean", "target/linux/compile", "target/linux/install"], T_KERNEL,
               comment=comment):
            return 1
    rc = outputs(a.kernel)
    log(f"done in {time.time() - t0:.0f} s; tree {du_gb(TREE):.1f} GB; {free_gb():.1f} GB free")
    return rc


if __name__ == "__main__":
    sys.exit(main())
