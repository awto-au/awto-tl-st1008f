#!/usr/bin/env python3
"""Cross-build the Rust snmpd helper openwrt/snmp-pass for the switch (mips_24kc musl, soft-float) and stage its overlay.

Same recipe as build_omada_agent.py: OpenWrt tree toolchain (read only), nightly + `-Zbuild-std` (mips-unknown-linux-musl is tier 3).
Output: tmp/snmp-pass/overlay/usr/libexec/st1008f-snmp-pass (+ the registrar scripts from openwrt/linkcheck/files). Builds no image;
build_openwrt.py copies the overlay into files/ when present. Host tests first: `cargo test` (x86) via scripts/test_snmp_pass.py.
Env: ST1008F_OPENWRT_TREE (as build_openwrt.py). Log: tmp/logs/build_snmp_pass.log
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/build_snmp_pass.log"
OUT = ROOT / "tmp/snmp-pass"
CRATE = ROOT / "openwrt/snmp-pass"
TREE = Path(os.environ.get("ST1008F_OPENWRT_TREE", ROOT / "tmp/openwrt-build"))
TARGET = "mips-unknown-linux-musl"
NAME = "st1008f-snmp-pass"


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")
    print(msg)


def main() -> int:
    stg = TREE / "staging_dir"
    tcs = sorted(stg.glob("toolchain-mips_24kc_*_musl/bin"))
    if not tcs:
        sys.exit(f"no mips_24kc musl toolchain under {stg} (ST1008F_OPENWRT_TREE)")
    gcc = tcs[0] / "mips-openwrt-linux-gcc"
    env = {**os.environ, "STAGING_DIR": str(stg),
           "CC_mips_unknown_linux_musl": str(gcc),
           "AR_mips_unknown_linux_musl": str(tcs[0] / "mips-openwrt-linux-ar"),
           "CARGO_TARGET_MIPS_UNKNOWN_LINUX_MUSL_LINKER": str(gcc)}
    cmd = ["nice", "-n", "19", "cargo", "+nightly", "build", "--manifest-path", str(CRATE / "Cargo.toml"),
           "--release", "--target", TARGET, "-Zbuild-std=std,panic_abort"]
    log("+ " + " ".join(cmd))
    with LOG.open("a") as f:
        rc = subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.STDOUT).returncode
    if rc:
        sys.exit(f"cargo failed ({rc}), see {LOG}")
    binary = CRATE / "target" / TARGET / "release" / NAME
    dst = OUT / "overlay/usr/libexec" / NAME
    shutil.rmtree(OUT / "overlay", ignore_errors=True)
    dst.parent.mkdir(parents=True)
    shutil.copy2(binary, dst)
    dst.chmod(0o755)
    xz = subprocess.run(["xz", "-9e", "-c", str(binary)], capture_output=True, check=True).stdout
    log(f"binary {binary.stat().st_size} B, xz -9e {len(xz)} B -> {dst.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
