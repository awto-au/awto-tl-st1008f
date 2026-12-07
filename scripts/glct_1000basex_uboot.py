#!/usr/bin/env python3
"""glct_1000basex_uboot - U-Boot step of the GLC-T 1000BASE-X test (#188, docs/GLCT-1000BASEX.md).

- Run after `ST1008F_UBOOT_BIN=uboot-mainline-glct.bin ./dev.py ramload uboot-mainline --cage 8` (sw2, our -glct side build).
- Lights the GLC-T cage (+ cage 8 for TFTP), host SerDes = `rtk 10g <port> fiber1g`; NEVER `rtk sfp N phy init`.
- Reads: sfp mode, PHY regs (0 1 4 5 9 0x11 0x19 0x1b), `rtk port`, `rtk sds status`, repeated for --polls rounds.
- Read-only on flash. Log: tmp/logs/glct_1000basex_uboot.log (+ console log).
"""
import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402
import st1008_ramload as rl  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/glct_1000basex_uboot.log"
PROMPT = r"st1008f-mainline # "
CAGE_PORT = rl.CAGE_PORT


def out(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def cmd(con, text: str, cap: float = 3.0) -> str:
    _, new = con.run(text, PROMPT, cap, text)
    body = new.replace("\r", "")
    out(f"> {text}\n{body.strip()}")
    return body


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cage", type=int, default=2, help="GLC-T cage (default 2 = sw2 lan2)")
    ap.add_argument("--polls", type=int, default=4, help="read rounds after fiber1g (~1 s apart by console time)")
    ap.add_argument("--emulate-poweron", action="store_true",
                    help="no real power cycle possible: write reg 27 = 0x9088, soft reset, then reg 4 = 0x0c01 and "
                         "reg 0 = 0x0140 (power-on values, docs/UBOOT-MAINLINE.md); NOT a true power-on state")
    ap.add_argument("--strap-reload", action="store_true",
                    help="write reg 0x1b nibble 9 + soft reset: module back to its power-on (strap) config first")
    ap.add_argument("--no-network-on", action="store_true", help="ours `rtk network on` already done this boot")
    a = ap.parse_args()
    port = CAGE_PORT[a.cage - 1]
    con = rl.Console()
    # guard: refuse unless this is the bench unit (sw2) and the module is the expected one
    body = cmd(con, f"rtk sfp {a.cage}", 5)
    if "MTC106627" not in body:
        out("STOP: cage module is not sn MTC106627 (positions move); no write done")
        return 3
    cmd(con, f"rtk sfp {a.cage} mode")
    mask = 0xFF & ~(1 << (a.cage - 1)) & ~(1 << 7)  # GLC-T cage + cage 8 lit (copper ignores TX-disable anyway)
    cmd(con, f"rtk i2c write 8 1 0x{mask:02x}; rtk i2c write 8 3 0; rtk i2c read 8 1")
    cmd(con, f"rtk port enable {port}")
    cmd(con, f"rtk sfp {a.cage} phy")  # state left by the previous Linux boot
    if a.strap_reload:
        # nibble 9 is unsupported: the soft reset reloads the strap config = power-on state (docs/GLCT-PROBE.md)
        cmd(con, f"rtk sfp {a.cage} phy 0x1b 0x9089")
        cmd(con, f"rtk sfp {a.cage} phy 0x00 0x9140")
        cmd(con, f"rtk sfp {a.cage} phy")
        cmd(con, f"rtk sfp {a.cage} phy 0x1b")
    if a.emulate_poweron:
        for reg, val in (("0x1b", "0x9088"), ("0x00", "0x9140"), ("0x04", "0x0c01"), ("0x00", "0x0140")):
            cmd(con, f"rtk sfp {a.cage} phy {reg} {val}")
        cmd(con, f"rtk sfp {a.cage} phy")
    if not a.no_network_on:
        cmd(con, "rtk network on", 15)  # ours: per-module media; -glct picks 1000BASE-X, no PHY init
    cmd(con, f"rtk 10g {port} fiber1g", 5)  # host SerDes -> 1000BASE-X (explicit, as the task says)
    for i in range(a.polls):
        out(f"--- poll {i + 1}/{a.polls}")
        for reg in ("0x00", "0x01", "0x04", "0x05", "0x09", "0x11", "0x19", "0x1b"):
            cmd(con, f"rtk sfp {a.cage} phy {reg}")
        cmd(con, "rtk port")
        cmd(con, f"rtk sds status {a.cage}", 3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
