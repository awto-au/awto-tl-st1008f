#!/usr/bin/env python3
"""Cross-build the awto-omada Rust agent for the switch (mips_24kc musl, soft-float) and stage the overlay.

Compiler: the OpenWrt tree's toolchain (read only). Rust: nightly + `-Zbuild-std` (mips-unknown-linux-musl is tier 3).
Output: tmp/omada-agent/overlay/ = openwrt/omada-agent/files + usr/sbin/omada-agent + capability JSON; size report vs the slot.
Does not build or flash an image; build_openwrt.py does not pick the overlay up yet (docs/MANAGED-FEATURES.md, Omada).
Env: ST1008F_OPENWRT_TREE (as build_openwrt.py), AWTO_OMADA_REPO (default: sibling ../awto-omada).
Log: tmp/logs/build_omada_agent.log
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/build_omada_agent.log"
OUT = ROOT / "tmp/omada-agent"
TREE = Path(os.environ.get("ST1008F_OPENWRT_TREE", ROOT / "tmp/openwrt-build"))
OMADA = Path(os.environ.get("AWTO_OMADA_REPO", ROOT.parent / "awto-omada"))
TARGET = "mips-unknown-linux-musl"
SLOT_BYTES = 14848 * 1024  # firmware_a/b IMAGE_SIZE 14848k (DEFAULT-BOOT.md#ab-slots)
OVERLAY_SRC = ROOT / "openwrt/omada-agent/files"


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")
    print(msg)


def main() -> int:
    stg = TREE / "staging_dir"
    tcs = sorted(stg.glob("toolchain-mips_24kc_*_musl/bin"))
    if not tcs:
        sys.exit(f"no mips_24kc musl toolchain under {stg}")
    tc = tcs[0]
    if not (OMADA / "agent/Cargo.toml").is_file():
        sys.exit(f"{OMADA}: awto-omada checkout not found (AWTO_OMADA_REPO)")
    env = {**os.environ, "STAGING_DIR": str(stg),
           "CC_mips_unknown_linux_musl": str(tc / "mips-openwrt-linux-gcc"),
           "AR_mips_unknown_linux_musl": str(tc / "mips-openwrt-linux-ar"),
           "CARGO_TARGET_MIPS_UNKNOWN_LINUX_MUSL_LINKER": str(tc / "mips-openwrt-linux-gcc"),
           "CFLAGS_mips_unknown_linux_musl": "-Os -march=24kc -msoft-float"}
    cmd = ["nice", "-n", "19", "cargo", "+nightly", "build", "--manifest-path", str(OMADA / "agent/Cargo.toml"),
           "--release", "--target", TARGET, "-Zbuild-std=std,panic_abort"]
    log("+ " + " ".join(cmd))
    with LOG.open("a") as f:
        rc = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.STDOUT).returncode
    if rc:
        sys.exit(f"cargo failed ({rc}), see {LOG}")
    binary = OMADA / "agent/target" / TARGET / "release/omada-agent"
    ov = OUT / "overlay"
    shutil.rmtree(ov, ignore_errors=True)
    shutil.copytree(OVERLAY_SRC, ov, symlinks=True)
    (ov / "usr/sbin").mkdir(parents=True, exist_ok=True)
    shutil.copy2(binary, ov / "usr/sbin/omada-agent")
    cap = ov / "usr/share/omada-agent/tl-st1008f.json"
    cap.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(OMADA / "agent/capabilities/tl-st1008f.json", cap)
    (ov / "etc/config/st1008f-omada").chmod(0o600)  # may hold the Device Account
    xz = subprocess.run(["xz", "-9e", "-c", str(binary)], capture_output=True, check=True).stdout
    sysup = sorted((ROOT / "tmp").glob("openwrt-*-sysupgrade.bin"), key=lambda p: p.stat().st_mtime)
    log(f"binary {binary.stat().st_size} B, xz -9e {len(xz)} B (squashfs xz estimate), slot {SLOT_BYTES} B")
    if sysup:
        s = sysup[-1].stat().st_size
        log(f"latest image {sysup[-1].name} {s} B -> headroom {SLOT_BYTES - s} B; with agent (uncompressed worst case) {SLOT_BYTES - s - binary.stat().st_size} B")
    log(f"overlay staged: {ov.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
