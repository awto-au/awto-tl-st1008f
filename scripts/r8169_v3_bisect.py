#!/usr/bin/env python3
"""r8169_v3_bisect — #250: which vendor-vs-mainline difference removes the RTL8127 v6 TCP SG cap.

- Needs the exp build: `r8169_v3_build.py --exp` (module params v3, exp, tso_size, tso_segs).
- Per point: set params, link down/up (hw_start reruns), nat_bench setup, v6 P1 x3 + v4 P1 x1, ethtool -S delta of the first v6 run.
- Params: v3=0 = stock behaviour (legacy descriptors, 0xEB58 cleared). exp bits: 1 TDFNR 0x57=0x10, 2 0xE052 bit3 clear, 4 0xE0C0=0x4400, 8 0xE0C0=0x4000.
- Always restores stock r8169 in finally. Log: tmp/logs/v6_tcp_isolate.log (and result lines `POINT`).
"""
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r8169_v3_test as t  # noqa: E402

REPS = 3
P = "/sys/module/r8169_v3/parameters"

# label, params, runtime ethtool/setpci commands (applied after relink, reverted by next relink/reload)
POINTS = [
    ("stock-equivalent (v3=0)", dict(v3=0, exp=0), []),
    ("stock-equivalent again", dict(v3=0, exp=0), []),
    ("V3 patch (v3=1)", dict(v3=1, exp=0), []),
    ("v3=0 TDFNR=0x10", dict(v3=0, exp=1), []),
    ("v3=0 E052 bit3 clear", dict(v3=0, exp=2), []),
    ("v3=0 E0C0=0x4400", dict(v3=0, exp=4), []),
    ("v3=0 E0C0=0x4000", dict(v3=0, exp=8), []),
    ("v3=1 TDFNR+E052+E0C0=0x4400", dict(v3=1, exp=7), []),
    ("v3=0 tso 256000/256", dict(v3=0, exp=0, tso_size=256000, tso_segs=256), []),
    ("v3=1 tso 256000/256", dict(v3=1, exp=0, tso_size=256000, tso_segs=256), []),
    ("v3=0 eee off", dict(v3=0, exp=0), [["ethtool", "--set-eee", t.NIC, "eee", "off"]]),
    ("v3=0 tx-lpi 19", dict(v3=0, exp=0), [["ethtool", "--set-eee", t.NIC, "tx-lpi", "on", "tx-timer", "19"]]),
    ("v3=0 coalesce rx-usecs 0 tx-usecs 0 frames 1", dict(v3=0, exp=0), [["ethtool", "-C", t.NIC, "rx-usecs", "0", "rx-frames", "1", "tx-usecs", "0", "tx-frames", "1"]]),
]
DEFAULTS = dict(v3=1, exp=0, tso_size=0, tso_segs=0)


def stats() -> dict:
    out = t.sh("ethtool", "-S", t.NIC)
    return {k.strip(): int(v) for k, v in (l.split(":") for l in out.splitlines() if ":" in l and l.split(":")[1].strip().isdigit())}


def point(label: str, params: dict, cmds: list) -> None:
    full = {**DEFAULTS, **params}
    for k, v in full.items():
        t.sh("sh", "-c", f"echo {v} > {P}/{k}")
    t.sh("ip", "link", "set", t.NIC, "down")
    time.sleep(1)   # let the driver close; 1 s = 10x observed close time
    t.sh("ip", "link", "set", t.NIC, "up")
    t.wait_nic(label)
    for c in cmds:
        t.sh(*c, check=False)
    t.nb_all()
    t.v.sh  # noqa: B018
    first = None
    res = []
    for i in range(REPS):
        s0 = stats()
        res.append(t.v.run(f"[{label}] v6 P1 #{i + 1}"))
        if first is None:
            s1 = stats()
            first = {k: s1[k] - s0.get(k, 0) for k in s1 if s1[k] != s0.get(k, 0) and not k.endswith("packets") and "octets" not in k}
    v4 = t.v.run(f"[{label}] v4 P1", False)
    t.log(f"POINT {label}: v6 {' '.join(f'{r:.0f}' for r in res)} | v4 {v4:.0f} | stats delta (1st run) {first}")


def main() -> int:
    only = sys.argv[1:]
    t.nb_all()
    try:
        t.swap_in("r8169_v3", str(t.DEFAULT_KO), "v3=0")
        t.wait_nic("exp build")
        for label, params, cmds in POINTS:
            if only and not any(o in label for o in only):
                continue
            point(label, params, cmds)
    except BaseException as e:  # noqa: BLE001
        t.log(f"ERROR: {e!r}")
        return 1
    finally:
        t.restore_stock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
