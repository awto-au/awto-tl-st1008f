#!/usr/bin/env python3
"""r8169_v3_dump — #250: dump PCIe config space + ethtool state of enp7s0 under stock r8169 and vendor r8127, then diff.

- Loads the vendor module (per-device unbind/bind of 07:00.0, FLR), always restores stock r8169 in `finally`. Only 07:00.0.
- Output: tmp/dump/<tag>/*.txt and tmp/dump/diff.txt. Log: tmp/logs/r8169_v3_dump.log
"""
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r8169_v3_test as t  # noqa: E402

OUT = t.ROOT / "tmp/dump"
VENDOR_KO = t.ROOT / "tmp/r8127/openwrt-rtl8127-7dc1fa8/r8127.ko"


def dump(tag: str) -> None:
    d = OUT / tag
    d.mkdir(parents=True, exist_ok=True)
    cmds = {
        "lspci.txt": ["lspci", "-vvv", "-s", "07:00.0"],
        "lspci_hex.txt": ["lspci", "-xxxx", "-s", "07:00.0"],
        "ethtool_c.txt": ["ethtool", "-c", t.NIC],
        "ethtool_g.txt": ["ethtool", "-g", t.NIC],
        "ethtool_k.txt": ["ethtool", "-k", t.NIC],
        "ethtool_a.txt": ["ethtool", "-a", t.NIC],
        "ethtool_eee.txt": ["ethtool", "--show-eee", t.NIC],
        "ethtool_regs.txt": ["ethtool", "-d", t.NIC],
        "ethtool_S.txt": ["ethtool", "-S", t.NIC],
    }
    for name, cmd in cmds.items():
        r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=30)
        (d / name).write_text(r.stdout + r.stderr)
    r = subprocess.run(["sudo", "-n", "sh", "-c", f"cat /sys/class/net/{t.NIC}/device/{{irq,msi_irqs/*}} 2>&1; grep -H . /sys/class/net/{t.NIC}/queues/*/* 2>/dev/null | head -40; cat /proc/interrupts | grep -i {t.NIC}"], capture_output=True, text=True)
    (d / "queues_irq.txt").write_text(r.stdout)
    t.log(f"dumped {tag}")


def main() -> int:
    dump("stock")
    try:
        t.swap_in("r8127", str(VENDOR_KO))
        t.wait_nic("vendor")
        dump("vendor")
    except BaseException as e:  # noqa: BLE001
        t.log(f"ERROR: {e}")
        return 1
    finally:
        t.restore_stock()
    (OUT / "diff.txt").write_text(subprocess.run(["diff", "-ru", str(OUT / "stock"), str(OUT / "vendor")], capture_output=True, text=True).stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
