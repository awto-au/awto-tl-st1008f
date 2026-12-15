#!/usr/bin/env python3
"""r8169_v3_vendor — #250: Realtek r8127 with one module-parameter changed per load; v6 P1 x3 + v4 P1 each.

- Usage: r8169_v3_vendor.py "" "tx_no_close_enable=0" ...   (each arg = one load; "" = defaults)
- Always restores stock r8169 (V3 bit cleared) in finally. Only 07:00.0. Log: tmp/logs/v6_tcp_isolate.log (POINT lines).
"""
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r8169_v3_test as t  # noqa: E402

KO = t.ROOT / "tmp/r8127/openwrt-rtl8127-7dc1fa8/r8127.ko"


def run(label, v6=True):
    # v6 address / ASIC route need a few s after relink: retry 3x, 5 s apart
    for i in range(3):
        try:
            return t.v.run(label, v6)
        except SystemExit as e:
            t.log(f"retry {i + 1} {label}: {str(e)[:80]}")
            time.sleep(5)
            t.nb_all()
    return t.v.run(label, v6)


def main() -> int:
    t.nb_all()
    try:
        for params in sys.argv[1:] or ["", "tx_no_close_enable=0"]:
            t.unbind()
            if Path("/sys/module/r8127").exists():
                t.sh("rmmod", "r8127")   # variant module only drives 07:00.0
            t.swap_in("r8127", str(KO), params)
            t.wait_nic(f"r8127 {params}")
            t.nb_all()
            res = [run(f"[r8127 {params or 'defaults'}] v6 P1 #{i + 1}") for i in range(3)]
            v4 = run(f"[r8127 {params or 'defaults'}] v4 P1", False)
            t.log(f"POINT r8127 {params or 'defaults'}: v6 {' '.join(f'{r:.0f}' for r in res)} | v4 {v4:.0f}")
    except BaseException as e:  # noqa: BLE001
        t.log(f"ERROR: {e!r}")
        return 1
    finally:
        t.restore_stock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
