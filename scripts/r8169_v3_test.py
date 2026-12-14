#!/usr/bin/env python3
"""r8169_v3_test — #250: selwyn RTL8127 IPv6 TCP TX cap, stock vs patched r8169 (V3 descriptor).

- Needs nat_bench lan1 setup (NAT_SW_PORT=lan1: setup, mode route, v6-setup, v4-setup), run by this script.
- Phase `features`: stock driver, `tx-tcp6-segmentation off` v6 run (restored after).
- Phase `module [--ko PATH]`: rmmod r8169 (07:00.0 only), insmod PATH (default tmp/r8169-v3/r8169.ko),
  redo nat_bench setup, run matrix (v4/v6, P1/P4, reverse), then ALWAYS rmmod + modprobe stock r8169 and verify.
- Never touches enp5s0. Log: tmp/logs/r8169_v3_test.log
"""
import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("NAT_SW_PORT", "lan1")
import nat_bench as n  # noqa: E402
import v6_tcp_isolate as v  # noqa: E402

ROOT = n.ROOT
NIC = n.HOST_NIC
PCI = "0000:07:00.0"
DEFAULT_KO = ROOT / "tmp/r8169-v3/r8169.ko"
log = v.log


def sh(*cmd: str, check: bool = True, timeout: int = 60) -> str:
    r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(cmd)}: {r.stderr.strip()[-300:]}")
    return r.stdout + r.stderr


def nb_all() -> None:
    # switch lan1 carrier lags our PHY by several s after a reload: retry setup, 45 s = ~5x observed
    t0 = time.time()
    while True:
        if nb("setup") == 0 or time.time() - t0 > 45:
            break
        time.sleep(3)
    nb("mode", "route"); nb("v6-setup"); nb("v4-setup")


def nb(*args: str) -> int:
    # nat_bench setup is idempotent; ~5 s each, 240 s = worst case 48x
    r = subprocess.run([sys.executable, str(ROOT / "scripts/nat_bench.py"), *args], capture_output=True, text=True,
                       timeout=240, env={**os.environ, "NAT_SW_PORT": "lan1"})
    log(f"nat_bench {' '.join(args)} rc={r.returncode}")
    if r.returncode:
        log("  " + (r.stdout + r.stderr).strip()[-400:].replace("\n", " | "))
    return r.returncode


def wait_nic(what: str, limit_s: int = 20) -> None:
    # PHY autoneg + link up after probe: ~3-5 s for 10GBASE-T; 20 s = 4x
    t0 = time.time()
    while time.time() - t0 < limit_s:
        out = subprocess.run(["ethtool", NIC], capture_output=True, text=True).stdout
        if "Speed: 10000Mb/s" in out and "Link detected: yes" in out:
            log(f"{what}: {NIC} 10G link up after {time.time() - t0:.1f}s")
            return
        time.sleep(1)
    raise RuntimeError(f"{what}: {NIC} no 10G link within {limit_s}s")


def pci_reset() -> None:
    # FLR of 07:00.0 only: registers set by a previous driver (e.g. MAC OCP 0xEB58 V3 bit) persist across rmmod
    sh("sh", "-c", f"echo 1 > /sys/bus/pci/devices/{PCI}/reset")
    time.sleep(1)  # FLR completion is 100 ms per PCIe spec; 10x for the PHY/firmware


def matrix() -> None:
    log(sh("ethtool", "-i", NIC).replace("\n", " | "))
    log(sh("ethtool", "-k", NIC).replace("\n", " ; ")[:600])
    for ver in (True, False):
        v.run(f"{'v6' if ver else 'v4'} P1", ver)
        v.run(f"{'v6' if ver else 'v4'} P4", ver, streams=4)
    v.run("v6 P1 reverse", reverse=True)
    v.run("v4 P1 reverse", False, reverse=True)
    v.ethtool_k("tx-tcp6-segmentation", "off", "tx-tcp6-segmentation off")
    v.ethtool_k("sg", "off", "sg off")
    v.ethtool_k("sg", "off", "sg off", v6=False)


def restore_stock() -> None:
    log("restore: stock r8169")
    sh("rmmod", "r8127", check=False)
    sh("rmmod", "r8169", check=False)
    pci_reset()
    sh("modprobe", "r8169")
    wait_nic("restore")
    log(sh("ethtool", "-i", NIC).replace("\n", " | "))
    sh("ip", "addr", "show", NIC, check=False)
    nb_all()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["features", "module", "reset", "stock"])
    ap.add_argument("--ko", default=str(DEFAULT_KO))
    ap.add_argument("--mod", default="r8169", help="module name of --ko (r8127 for the vendor driver)")
    a = ap.parse_args()
    log(f"=== r8169_v3_test {a.phase} ===")
    if a.phase == "reset":
        restore_stock()
        return 0
    nb_all()
    if a.phase == "stock":
        matrix()
        return 0
    if a.phase == "features":
        log(sh("ethtool", "-i", NIC).replace("\n", " | "))
        v.run("v6 baseline P1")
        v.ethtool_k("tx-tcp6-segmentation", "off", "tx-tcp6-segmentation off")
        v.ethtool_k("tso", "off", "tso off")
        v.ethtool_k("sg", "off", "sg off")
        return 0
    try:
        sh("rmmod", "r8169")
        pci_reset()
        sh("insmod", a.ko)
        wait_nic("patched")
        taint = Path(f"/sys/module/{a.mod}/taint").read_text().strip()
        log(f"loaded {a.ko}, taint={taint!r} (O = out-of-tree)")
        if "O" not in taint:
            raise RuntimeError("patched module not loaded")
        nb_all()
        matrix()
    except BaseException as e:  # noqa: BLE001  (SystemExit from helpers too)
        log(f"ERROR: {e}")
        return 1
    finally:
        restore_stock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
