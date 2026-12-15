#!/usr/bin/env python3
"""r8169_v3_test — #250: selwyn RTL8127 IPv6 TCP TX cap, stock vs patched r8169 (V3 descriptor).

- Needs nat_bench lan1 setup (NAT_SW_PORT=lan1: setup, mode route, v6-setup, v4-setup), run by this script.
- Phase `features`: stock driver, `tx-tcp6-segmentation off` v6 run (restored after).
- Phase `module [--ko PATH]`: unbind 07:00.0 from r8169, bind it to the variant module (driver_override; default
  tmp/r8169-v3/r8169_v3.ko), redo nat_bench setup, run matrix, then ALWAYS restore stock r8169 on 07:00.0 and verify.
- NEVER rmmod/insmod-replace r8169 (it also drives enp5s0 05:00.0, house LAN): per-device unbind/bind only.
  Every swap checks enp5s0 (192.168.25.33, UP) before and after; if gone it rebinds 05:00.0 and aborts.
- Log: tmp/logs/v6_tcp_isolate.log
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
DEFAULT_KO = ROOT / "tmp/r8169-v3/r8169_v3.ko"
HOUSE_PCI = "0000:05:00.0"   # onboard RTL8125B, enp5s0: never touched
HOUSE_NIC, HOUSE_IP = "enp5s0", "192.168.25.33"
SYS = "/sys/bus/pci"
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


def guard(what: str) -> None:
    out = subprocess.run(["ip", "-br", "addr", "show", HOUSE_NIC], capture_output=True, text=True).stdout
    if "UP" in out and HOUSE_IP in out:
        return
    sh("sh", "-c", f"echo {HOUSE_PCI} > {SYS}/drivers/r8169/bind", check=False)
    raise RuntimeError(f"GUARD: {HOUSE_NIC} not UP with {HOUSE_IP} after/before {what}; rebound {HOUSE_PCI}")


def pci_w(path: str, val: str) -> None:
    if HOUSE_PCI in path or val.strip() == HOUSE_PCI and "driver_override" in path:
        raise RuntimeError(f"refusing to touch {HOUSE_PCI}: {path}")
    sh("sh", "-c", f"echo '{val}' > {path}", check=False)


def bound_driver() -> str:
    p = Path(f"{SYS}/devices/{PCI}/driver")
    return p.resolve().name if p.exists() else ""


def unbind() -> None:
    d = bound_driver()
    if d:
        pci_w(f"{SYS}/drivers/{d}/unbind", PCI)


def swap_in(mod: str, ko: str, params: str = "") -> None:
    """Move 07:00.0 (only) from its driver to module `mod` loaded from `ko`."""
    guard(f"swap_in {mod} (before)")
    loaded = Path(f"/sys/module/{mod}").exists()
    pci_w(f"{SYS}/devices/{PCI}/driver_override", mod)
    unbind()
    pci_reset()
    if not loaded:
        sh("insmod", ko, *params.split())
    deadline = time.time() + 10   # probe is synchronous with insmod/bind; 10 s = >10x
    while bound_driver() != mod and time.time() < deadline:
        pci_w(f"{SYS}/drivers/{mod}/bind", PCI)
        time.sleep(1)
    if bound_driver() != mod:
        raise RuntimeError(f"{PCI} not bound to {mod}")
    guard(f"swap_in {mod} (after)")


def restore_stock() -> None:
    log("restore: stock r8169 on 07:00.0 only")
    guard("restore (before)")
    exp = DEFAULT_KO
    if exp.exists() and "v3:" in subprocess.run(["modinfo", "-F", "parm", str(exp)], capture_output=True, text=True).stdout:
        # exp build bound with v3=0 clears sticky MAC OCP 0xEB58 (V3 TX descriptor mode)
        if Path("/sys/module/r8169_v3").exists():
            sh("sh", "-c", "echo 0 > /sys/module/r8169_v3/parameters/v3", check=False)
        unbind()
        pci_w(f"{SYS}/devices/{PCI}/driver_override", "r8169_v3")
        if not Path("/sys/module/r8169_v3").exists():
            sh("insmod", str(exp), "v3=0", check=False)
        pci_w(f"{SYS}/drivers/r8169_v3/bind", PCI)
        time.sleep(3)  # hw_start runs at open (~1 s); 3 s = 3x
    unbind()
    pci_reset()
    pci_w(f"{SYS}/devices/{PCI}/driver_override", "\n")
    pci_w(f"{SYS}/drivers_probe", PCI)
    for m in ("r8169_v3", "r8127"):   # variant modules only drive 07:00.0 here
        if Path(f"/sys/module/{m}").exists():
            sh("rmmod", m, check=False)
    wait_nic("restore")
    log(f"bound driver {bound_driver()}: " + sh("ethtool", "-i", NIC).replace("\n", " | "))
    guard("restore (after)")
    nb_all()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["features", "module", "reset", "stock"])
    ap.add_argument("--ko", default=str(DEFAULT_KO))
    ap.add_argument("--mod", default="r8169_v3", help="module name of --ko (r8127 for the vendor driver)")
    ap.add_argument("--params", default="", help="module parameters, e.g. tx_no_close_enable=0")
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
        swap_in(a.mod, a.ko, a.params)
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
