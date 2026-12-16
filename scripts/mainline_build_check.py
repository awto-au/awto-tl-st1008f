#!/usr/bin/env python3
"""Build the mainline ST1008F v2 kernel: Linus's latest tag (kernel_base.py) + forward-ported OpenWrt realtek drivers (#16).

Needs: the kernel_base.py tree (PIN tag -> tmp/linux-vX.Y, checked out on demand), tmp/openwrt at OWRT_COMMIT, mips big-endian cross gcc
(default mips64-linux-gnu-, -mabi=32). Log: tmp/logs/mainline_build_check.log
Derived tree state, rebuilt each run (patched files reset via git, copied/created files deleted):
- OWRT_VERBATIM patches-6.18, OWRT_FILES from files-6.18, then kernel_base.patches() (ours and
  forward-ports, 300-04..). Status of every OpenWrt patch/file: docs/MAINLINE-PORT.md.
- DTS + dts Makefile line; allnoconfig + mainline/st1008f-v2.config (MT SMP, both VPEs: default)
  (+ st1008f-v2-up.config with --up, + st1008f-v2-nohighmem.config with --no-highmem,
  + st1008f-v2-latency.config with --latency) + generated
  initramfs fragment (mainline_initramfs.py); olddefconfig; fail if a fragment option did not
  survive (a later fragment wins); build vmlinux + dtb at nice 19, -j8 max.
- Out dir: tmp/build-mips-<tag>[-nohighmem][-up][-lat][-bench] (out_dir(); dev.py build-kernel uses the same).
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import kernel_base
import mainline_initramfs

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/mainline_build_check.log"
DTS = "tplink-tl-st1008f-v2"
OWRT = Path(os.environ.get("ST1008F_OWRT_PIN_TREE", ROOT / "tmp/openwrt")) / "target/linux/realtek"  # override: bump on a copy
OWRT_FILES_DIR = OWRT / "files-6.18"
# OpenWrt commit the verbatim patches/files and our forward-ports are taken against (#16).
OWRT_COMMIT = os.environ.get("ST1008F_OWRT_COMMIT") or "a16b5d82d74cb7571ddfdc268a23258461ab13c4"  # main 2026-12-10 (#204); was 35f268a4d4, dee2ff6a77 (#185)
# Applied verbatim from OpenWrt realtek patches-6.18; status of every patch: docs/MAINLINE-PORT.md.
OWRT_VERBATIM = ["300-01", "300-02", "300-03", "330", "331", "712", "714", "718", "722"]
# Copied verbatim from files-6.18; 7.3 API fixes on top are in openwrt/patches/300-10.
DSA_DIR = "drivers/net/dsa/" + ("rtl_otto" if (OWRT_FILES_DIR / "drivers/net/dsa/rtl_otto").is_dir() else "rtl83xx")  # renamed upstream c59fd6191a
OWRT_FILES = [
    "arch/mips/include/asm/mach-rtl-otto",
    DSA_DIR,
    "drivers/net/ethernet/realtek/rtl838x_eth.c",
    "drivers/net/ethernet/realtek/rtl838x_eth.h",
    "drivers/net/mdio/mdio-realtek-otto.c",
    "drivers/net/mdio/mdio-realtek-otto-serdes.c",
    "drivers/net/pcs/pcs-rtl-otto.c",
    "drivers/soc/realtek",
    "drivers/thermal/realtek-thermal.c",
    "include/linux/soc/realtek/otto_common.h",
    "include/linux/soc/realtek/otto_table.h",
    "net/dsa/tag_rtl_otto.c",
]
# tree rel-path -> repo source: OS-independent cores shared with U-Boot (#83); copied before the patches
SHARED_FILES = {
    "drivers/net/ethernet/realtek/rtl930x_nic.h": ROOT / "shared/rtl930x-nic/rtl930x_nic.h",
    f"{DSA_DIR}/rtl930x_storm.h": ROOT / "shared/rtl930x-storm/rtl930x_storm.h",  # 300-26
    "drivers/net/phy/sfp_watch.h": ROOT / "shared/sfp-watch/sfp_watch.h",  # 300-73, #200
}
OWRT_GENERIC_PENDING = ["344", "644"]  # 644: DSA port_vlan_protocol hook (not in v7.4-rc1) used by rtl83xx dsa.c; 344: csum_partial maddu: realtek 309 moved to generic pending-6.18 (OpenWrt 818516b)
PATCHES = [*(next((OWRT / "patches-6.18").glob(f"{n}-*.patch")) for n in OWRT_VERBATIM),
           *(next((OWRT.parent / "generic/pending-6.18").glob(f"{n}-*.patch")) for n in OWRT_GENERIC_PENDING),
           *kernel_base.patches()]


def owrt_commit():
    r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=OWRT, capture_output=True, text=True)
    return r.stdout.strip()


def owrt_copied():
    """Tree-relative paths of every file OWRT_FILES copies."""
    out = set()
    for rel in OWRT_FILES:
        src = OWRT_FILES_DIR / rel
        for f in [src] if src.is_file() else src.rglob("*"):
            if f.is_file():
                out.add(str(f.relative_to(OWRT_FILES_DIR)))
    return out


def apply_patches(tree, upto=None, skip=()):
    """Derived state: reset every file the series touches to git, then copy + apply it all fresh.
    upto: stop before the first patch whose name starts with it (patch_rebase.py)."""
    touched, created = set(), set()
    for p in PATCHES:
        lines = p.read_text().splitlines()
        for prev, ln in zip(lines, lines[1:]):
            if ln.startswith("+++ b/"):
                (created if prev.startswith("--- /dev/null") else touched).add(
                    ln[6:].split("\t")[0].strip())
    copied = owrt_copied() | set(SHARED_FILES)
    for f in created | copied:  # not in git: delete so the copy/patch re-creates them
        (tree / f).unlink(missing_ok=True)
    if run(["git", "checkout", "--", *sorted(touched - copied - created)], tree):
        sys.exit("git checkout of the patched files failed, see log")
    for f in touched | created:
        for suf in (".rej", ".orig"):
            (tree / (f + suf)).unlink(missing_ok=True)
    for rel in OWRT_FILES:
        src, dst = OWRT_FILES_DIR / rel, tree / rel
        if src.is_dir():
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    for rel, src in SHARED_FILES.items():
        shutil.copy2(src, tree / rel)
    for p in PATCHES:
        if upto and p.name.startswith(upto):
            return
        if any(p.name.startswith(k) for k in skip):  # --skip: A/B bisects (#107)
            print(f"skip {p.name}")
            continue
        if run(["patch", "-p1", "--forward", "--batch", "-i", str(p)], tree):
            sys.exit(f"{p.name} does not apply, see log")


def check_fragments(config: Path, fragments: list[Path]) -> list[str]:
    """Fragment lines olddefconfig dropped or changed (unmet depends, typos); a later fragment wins."""
    have = {}
    for ln in config.read_text().splitlines():
        if m := re.fullmatch(r"(CONFIG_\w+)=(.*)", ln):
            have[m.group(1)] = m.group(2)
    want = {}
    for frag in fragments:
        for ln in frag.read_text().splitlines():
            if m := re.fullmatch(r"(CONFIG_\w+)=(.*)", ln.strip()):
                want[m.group(1)] = (m.group(2), ln.strip())
            elif m := re.fullmatch(r"# (CONFIG_\w+) is not set", ln.strip()):
                want[m.group(1)] = (None, ln.strip())
    return [f"{ln}  (got {have.get(k, 'not set')})" for k, (v, ln) in want.items() if have.get(k) != v]


# compiler-flag variants for A/B builds (#27); config-only variants are mainline/st1008f-v2-<name>.config
VARIANT_KCFLAGS = {"tune34kc": "-mtune=34kc", "tune24kc": "-mtune=24kc"}


def out_dir(no_highmem: bool, up: bool, lat: bool = False, bench: bool = False, clean: bool = False,
            owrt: bool = False, owrt_bb: bool = False, variant: str = "") -> Path:
    return ROOT / (f"tmp/build-mips-{kernel_base.selected()}"
                   + ("-nohighmem" if no_highmem else "") + ("-up" if up else "") + ("-lat" if lat else "")
                   + ("-bench" if bench else "") + ("-clean" if clean else "") + ("-owrt3" if owrt_bb else "-owrt" if owrt else "")
                   + (f"-{variant}" if variant else ""))


def run(cmd, cwd):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    with LOG.open("a") as f:
        f.write(f"[{stamp}] $ {' '.join(map(str, cmd))}\n")
        f.flush()
        r = subprocess.run(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT)
        f.write(f"[exit {r.returncode}]\n")
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tree", default=None, help="default: kernel_base tree (checked out on demand)")
    ap.add_argument("--cross", default="mips64-linux-gnu-")
    ap.add_argument("--jobs", default="8", help="owner: at most 8, keep host cores free")
    ap.add_argument("--dtb-only", action="store_true")
    ap.add_argument("--apply-only", action="store_true", help="copy + patch the tree, no config/build")
    ap.add_argument("--out", default=None, help="default: out_dir() from the flags")
    ap.add_argument("--variant", default="",
                    help="A/B variant NAME (#27): own out dir, merges mainline/st1008f-v2-NAME.config last if present, "
                         "KCFLAGS from VARIANT_KCFLAGS")
    ap.add_argument("--up", action="store_true", help="merge mainline/st1008f-v2-up.config (one VPE; A/B, #16)")
    ap.add_argument("--no-highmem", action="store_true",
                    help="merge mainline/st1008f-v2-nohighmem.config (256 MiB reference, #27)")
    ap.add_argument("--latency", action="store_true",
                    help="merge mainline/st1008f-v2-latency.config (irqsoff/timerlat tracers; not for benches, #73)")
    ap.add_argument("--bench", action="store_true",
                    help="merge mainline/st1008f-v2-bench.config (MODULES, DMA_ENGINE) + bench initramfs (PLAIN-KERNEL-TESTS.md)")
    ap.add_argument("--clean", action="store_true",
                    help="merge mainline/st1008f-v2-clean.config last: no tracing/profiling, options aligned to the OpenWrt image (NAT-STACK-TESTS.md)")
    ap.add_argument("--owrt-userland", action="store_true",
                    help="initramfs tools (nft, ip, tc, ethtool, dropbear, musl) from the OpenWrt buildroot + fw4 ruleset + "
                         "mainline/st1008f-v2-clean-fw4.config; needs --bench (NAT-STACK-TESTS.md)")
    ap.add_argument("--owrt-busybox", action="store_true",
                    help="--owrt-userland + BusyBox and applet links from the OpenWrt buildroot, minimal init, no 24.10.7 files (C-clean3)")
    ap.add_argument("--skip", action="append", default=[], metavar="PREFIX",
                    help="leave out patches whose name starts with PREFIX (A/B bisect, e.g. 300-21)")
    ap.add_argument("--w1", action="store_true",
                    help="after the build, rebuild the objects our openwrt/patches touch with W=1; warnings fail")
    a = ap.parse_args()
    a.owrt_userland = a.owrt_userland or a.owrt_busybox
    if a.owrt_userland and not a.bench:
        sys.exit("--owrt-userland needs --bench")
    a.out = a.out or str(out_dir(a.no_highmem, a.up, a.latency, a.bench, a.clean, a.owrt_userland, a.owrt_busybox, a.variant))
    os.nice(19)  # owner: builds yield to interactive host work
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("")
    tree, out = Path(a.tree) if a.tree else kernel_base.checkout(), Path(a.out)
    print(f"kernel base {kernel_base.selected()}: {tree.relative_to(ROOT) if tree.is_relative_to(ROOT) else tree}")
    if (c := owrt_commit()) != OWRT_COMMIT:
        sys.exit(f"tmp/openwrt is at {c or '?'}; patches are against {OWRT_COMMIT}")

    apply_patches(tree, skip=a.skip)
    if a.apply_only:
        return
    dts_dir = tree / "arch/mips/boot/dts/realtek"
    (dts_dir / f"{DTS}.dts").write_text((ROOT / f"mainline/{DTS}.dts").read_text())
    mk = dts_dir / "Makefile"
    line = f"dtb-$(CONFIG_MACH_REALTEK_RTL)\t+= {DTS}.dtb\n"
    if line not in mk.read_text():
        mk.write_text(mk.read_text() + line)

    base = ["make", "-C", str(tree), "ARCH=mips", f"CROSS_COMPILE={a.cross}", f"O={out}"]
    if a.variant in VARIANT_KCFLAGS:
        base.append(f"KCFLAGS={VARIANT_KCFLAGS[a.variant]}")
    if run(base + ["allnoconfig"], tree):
        sys.exit("allnoconfig failed, see log")
    frags = [ROOT / "mainline/st1008f-v2.config",
             *([ROOT / "mainline/st1008f-v2-up.config"] if a.up else []),
             *([ROOT / "mainline/st1008f-v2-nohighmem.config"] if a.no_highmem else []),
             *([ROOT / "mainline/st1008f-v2-latency.config"] if a.latency else []),
             *([ROOT / "mainline/st1008f-v2-bench.config"] if a.bench else []),
             *([ROOT / "mainline/st1008f-v2-clean.config"] if a.clean else []),
             *([ROOT / "mainline/st1008f-v2-clean-fw4.config"] if a.owrt_userland else []),
             *([ROOT / f"mainline/st1008f-v2-{a.variant}.config"] if a.variant and (ROOT / f"mainline/st1008f-v2-{a.variant}.config").exists() else []),
             mainline_initramfs.build(bench=a.bench or None, owrt=a.owrt_userland, owrt_bb=a.owrt_busybox)]
    merge = tree / "scripts/kconfig/merge_config.sh"
    if run([str(merge), "-m", "-O", str(out), str(out / ".config"), *map(str, frags)], tree):
        sys.exit("merge_config failed, see log")
    if run(base + ["olddefconfig"], tree):
        sys.exit("olddefconfig failed, see log")
    if bad := check_fragments(out / ".config", frags):
        sys.exit("fragment options dropped by olddefconfig:\n  " + "\n  ".join(bad))
    ny = sum(1 for ln in (out / ".config").read_text().splitlines() if ln.endswith("=y"))
    print(f"config: {ny} =y (allnoconfig + fragments)")
    targets = [f"realtek/{DTS}.dtb"] if a.dtb_only else ["vmlinux", f"realtek/{DTS}.dtb"]
    rc = run(base + [f"-j{a.jobs}", *targets], tree)
    nwarn = LOG.read_text(errors="replace").count("warning:")
    print("build", "OK" if rc == 0 else f"FAILED ({rc})", f"- {nwarn} warning lines - log:", LOG)
    if rc == 0 and a.w1:
        rc = w1_check(base, tree, out, a.jobs)
    sys.exit(rc)


def w1_check(base, tree, out, jobs):
    """Rebuild the objects of every .c our openwrt/patches series touches with W=1; any warning fails."""
    srcs = sorted({ln[6:].split("\t")[0].strip() for p in kernel_base.patches()
                   for ln in p.read_text().splitlines() if ln.startswith("+++ b/") and ln.split("\t")[0].endswith(".c")})
    objs = [s[:-2] + ".o" for s in srcs if (out / (s[:-2] + ".o")).exists()]
    start = len(LOG.read_text(errors="replace"))
    rc = run(base + [f"-j{jobs}", "W=1", *objs], tree)
    warn = [ln for ln in LOG.read_text(errors="replace")[start:].splitlines() if "warning:" in ln]
    for ln in warn:
        print("  W=1:", ln.replace(str(tree) + "/", ""))
    print(f"W=1: {len(objs)} objects of our patches ({len(srcs) - len(objs)} .c not built in this config), "
          f"{len(warn)} warnings, make rc {rc}")
    return rc or (1 if warn else 0)


if __name__ == "__main__":
    main()
