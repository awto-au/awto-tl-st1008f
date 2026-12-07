#!/usr/bin/env python3
"""glct_1000basex_linux - Linux step of the GLC-T 1000BASE-X test over the console (#188, docs/GLCT-1000BASEX.md).

- Run after `ramload uboot-mainline --then openwrt-ours-glct` (300-57 image); console only (mgmt ssh may be STP-blocked).
- Reads: ethtool lan2, dmesg (interface mode), 60 s ping6 ff02::1 on lan2 taken out of the bridge, then lan2 DOWN
  and the PHY regs 0 1 4 5 9 17 20 25 27 as 1-byte SMBus pairs (glct_probe.py method; never read raw while attached).
- Read-only on the module (no PHY write). Log: tmp/logs/glct_1000basex_linux.log
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import st1008_ramload as rl  # noqa: E402

LOG = Path(__file__).resolve().parent.parent / "tmp/logs/glct_1000basex_linux.log"
P = rl.OW_PROMPT
DEV_SCRIPT = r"""
I="i2cget -f -y 1 0x56"
pb(){ n=0; while [ $n -lt 5 ]; do
v=$($I $1 b 2>/dev/null) && { echo $v; return 0; }
n=$((n+1)); done; return 1; }
pr(){ h=$(pb $1) && l=$(pb $1) || { echo ERR; return 1; }
printf 'reg %s 0x%02x%02x\n' $1 $h $l; }
for r in 0 1 4 5 9 17 20 25 27; do pr $r; done
"""


def out(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sh(con, cmd: str, cap: float = 5) -> str:
    _, new = con.run(cmd, P, cap, cmd[:40])
    out(f"> {cmd}\n{new.replace(chr(13), '').strip()}")
    return new


def main() -> int:
    con = rl.Console()
    sh(con, "ethtool -m lan2 | grep -E 'Vendor (SN|PN)'")
    sh(con, "ethtool lan2 | grep -E 'Speed|Duplex|Link det|Port'")
    sh(con, "dmesg | grep -E 'lan2|sfp-p2|lost' | grep -v switch:")
    sh(con, "ip link set lan2 nomaster")
    sh(con, "ip addr add fe80::1/64 dev lan2 scope link nodad")
    sh(con, "ping6 -c 60 -I lan2 ff02::1 > /tmp/p6 2>&1", 90)
    sh(con, "grep -c 'bytes from' /tmp/p6; tail -3 /tmp/p6")
    sh(con, "ethtool lan2 | grep -E 'Speed|Link det'")
    sh(con, "ip -s link show lan2")
    sh(con, "dmesg | grep -E 'lan2' | tail -4")
    con.ow_script("/tmp/g.sh", DEV_SCRIPT, "phy reader")
    sh(con, "ip link set lan2 down")
    sh(con, "sh /tmp/g.sh", 30)
    sh(con, "ip link set lan2 up")
    return 0


if __name__ == "__main__":
    sys.exit(main())
