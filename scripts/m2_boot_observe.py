#!/usr/bin/env python3
"""Soft-reboot the bench unit through the saved chain and record the M2 boot from the console log (#178). No cabling.

Daemon policy stays `pass` (unattended power-up boot). `--oneshot` writes the M1 network-window request first (#223). Result lines -> tmp/logs/m2_boot_observe.log.
"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402
from st1008_ramload import OW_READY, CONSOLE, Console, log, restart_board  # noqa: E402

# (pattern, cap s, what); caps = measured worst x1.25: stock banner 2.5 s, our banner <1 s more,
# M2 window ~9 s (network on 2.6 s + 6 s), image copy ~9.5 s, kernel to console ~25 s (M1 boot 13.1 s + kernel)
STEPS = (
    (r"U-Boot 2026\.07[^\n]*", 8, "our U-Boot banner"),
    (r"Mode:  (M[123]|invalid)[^\n]*", 3, "Mode line"),
    (r"netwin: [^\n]*", 30, "netwin line (scan: up to 8 cages x 3 s)"),
    (r"bootsel: [^\n]*", 12, "bootsel line (after the 6 s window)"),
    (OW_READY, 60, "OpenWrt console"),
)


def main() -> int:
    if "--oneshot" in sys.argv:  # M1/M3 slider: ask for the network window once (#114), same path as M2 (#223)
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{BENCH_IP}",
                            "devmem 0x0e000014 32 0x4e575251; sync"], capture_output=True, text=True, timeout=10)
        log(f"one-shot window request written (rc {r.returncode})")
    con = Console()
    mark = restart_board(con, policy="pass")  # `reboot` at the OpenWrt prompt; relay only as fallback
    for pat, cap, what in STEPS:
        m, _ = con.expect(pat, cap, mark, what, boot_ok=True)
        log(f"  {m.group(0).strip()[:160]}")
    with CONSOLE.open("rb") as fh:
        fh.seek(mark)
        seg = fh.read().decode(errors="replace")
    out = Path(__file__).resolve().parent.parent / "tmp/logs/m2_boot_observe.boot.txt"
    out.write_text(seg)
    log(f"boot segment -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
