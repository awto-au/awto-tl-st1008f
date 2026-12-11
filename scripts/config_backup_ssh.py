#!/usr/bin/env python3
"""config_backup_ssh: config backup of a running flash OpenWrt over SSH, read-only on the unit.

- `sysupgrade -b` tarball -> private/sysupgrade-backup/<ip>-<ts>.tar.gz (gitignored), same place as openwrt_sysupgrade_ssh.
- Also records slot state, cfgslot status and the tarball member list (docs/DEFAULT-BOOT.md#ab-slots, #config-slots-118).
- Log: tmp/logs/config_backup_ssh.log
"""
import argparse
import hashlib
import io
import subprocess
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/config_backup_ssh.log"
SSH = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
CMD_S = 30  # sysupgrade -b ~2-5 s on the 1 GHz MIPS (openwrt_sysupgrade_ssh.CMD_S), x6


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def run(ip, cmd):
    r = subprocess.run([*SSH, f"root@{ip}", cmd], capture_output=True, timeout=CMD_S)
    if r.returncode:
        raise SystemExit(f"FAIL ssh {cmd!r}: rc {r.returncode} {r.stderr.decode(errors='replace')[:200]}")
    return r.stdout


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", required=True)
    a = ap.parse_args()
    for c in ("st1008f-slot", "st1008f-cfgslot status", ". /etc/openwrt_release; echo $DISTRIB_REVISION"):
        for ln in run(a.ip, c).decode(errors="replace").splitlines():
            log(f"  [{c.split(';')[0][:24]}] {ln}")
    run(a.ip, "sysupgrade -b /tmp/cfg.tar.gz")
    data = run(a.ip, "cat /tmp/cfg.tar.gz")
    if len(data) < 1024:
        raise SystemExit(f"FAIL: backup too small ({len(data)} B)")
    out = ROOT / f"private/sysupgrade-backup/{a.ip}-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    names = tarfile.open(fileobj=io.BytesIO(data)).getnames()
    log(f"backup {len(data)} B sha256 {hashlib.sha256(data).hexdigest()[:16]} members {len(names)} -> {out.relative_to(ROOT)}")
    log("  members: " + " ".join(n for n in names if "/config/" in n or "keep.d" in n or "cfgslot" in n))


main()
