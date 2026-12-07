#!/usr/bin/env python3
"""glct_boot_trace — boot-time trace of the GLC-T module PHYs on the bench unit (#188).

- install: overlay init script (START=11, before netifd): dynamic debug for sfp.c, i2c-rtl9300,
  mdio-i2c, pcs-rtl-otto; polls lan1/lan2 88E1111 reg 27 + reg 0 from PHY attach to 60 s uptime,
  one line per change -> /tmp/glct-boot.log. Every later boot traces passively.
- collect: fetch trace + dmesg, merge by uptime -> tmp/logs/glct_boot_trace-<ts>.log, verdict line.
- remove: delete the init script, debug off at next boot.
Usage: glct_boot_trace.py install|collect|remove [--ip IP]   Log: tmp/logs/glct_boot_trace.log
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/glct_boot_trace.log"
INIT = "/etc/init.d/st1008f-glct-trace"
SSH_S = 20  # one ssh command on the LAN: ~1 s; 20 s = a stalled box, not a slow one

DEVICE_INIT = r"""#!/bin/sh /etc/rc.common
# #188 boot trace (scripts/glct_boot_trace.py): debug prints + GLC-T PHY mode poll to 60 s uptime
START=11

boot() {
	c=/sys/kernel/debug/dynamic_debug/control
	for f in sfp.c i2c-rtl9300.c mdio-i2c.c pcs-rtl-otto.c; do echo "file $f +pt" > $c 2>/dev/null; done
	up() { cut -d' ' -f1 /proc/uptime; }
	poll() {	# one port; reads only once its own PHY is attached (an unattached port's ioctl stalls)
		last=""
		while :; do
			u=$(up); [ "${u%.*}" -ge 60 ] && break
			[ -e /sys/class/net/$1/phydev ] || { sleep 1; continue; }
			s="$1 $(phytool read $1/22/27 2>&1 | tr -d '\n') $(phytool read $1/22/0 2>&1 | tr -d '\n')"
			[ "$s" = "$last" ] || echo "$(up) $s"
			last=$s
		done
	}
	( poll lan1 & poll lan2 & wait
	  echo "$(up) done"
	  for f in sfp.c i2c-rtl9300.c mdio-i2c.c pcs-rtl-otto.c; do echo "file $f -p" > $c 2>/dev/null; done
	) > /tmp/glct-boot.log 2>&1 &
}
"""


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ssh(ip: str, cmd: str, stdin: str | None = None) -> str:
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", f"root@{ip}", cmd],
                           input=stdin, capture_output=True, text=True, timeout=SSH_S)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"FAIL: ssh {ip} '{cmd[:40]}' exceeded {SSH_S} s")
    if r.returncode:
        raise SystemExit(f"FAIL: ssh {ip} rc {r.returncode}: {r.stderr.strip()[-300:]}")
    return r.stdout


def install(ip: str) -> None:
    ssh(ip, f"cat > {INIT} && chmod +x {INIT} && {INIT} enable", DEVICE_INIT)
    log(f"installed {INIT} on {ip} (enabled; traces every boot until remove)")


def remove(ip: str) -> None:
    ssh(ip, f"[ -e {INIT} ] && {INIT} disable; rm -f {INIT}")
    log(f"removed {INIT} from {ip}")


KEEP = re.compile(r"sfp-p[12]|sfp p[12]|lan[12]|SerDes [23]\b|88E1111|i2c|mdio|PLL|phy\.c|returned")


def collect(ip: str) -> int:
    trace = ssh(ip, "cat /tmp/glct-boot.log 2>/dev/null; echo ===; dmesg")
    poll, dmesg = trace.split("===\n", 1)
    rows = []
    for line in poll.splitlines():
        m = re.match(r"(\d+\.\d+)\s+(.*)", line)
        if m:
            rows.append((float(m[1]), "poll  " + m[2]))
    for line in dmesg.splitlines():
        m = re.match(r"\[\s*(\d+\.\d+)\]\s+(.*)", line)
        if m and float(m[1]) < 62 and KEEP.search(m[2]):
            rows.append((float(m[1]), "kern  " + m[2]))
    rows.sort()
    out = ROOT / f"tmp/logs/glct_boot_trace-{time.strftime('%Y%m%d-%H%M%S')}.log"
    out.write_text("".join(f"{t:10.3f} {s}\n" for t, s in rows))
    lost = [t for t, s in rows if s.startswith("poll") and re.search(r"lan[12] 0x(9088|ffff)", s)]
    lost_kern = [t for t, s in rows if "lost SGMII" in s]
    verdict = "FAULT" if lost or lost_kern else ("clean" if rows else "no trace")
    log(f"collect {ip}: {len(rows)} rows -> {out.relative_to(ROOT)}; {verdict}"
        + (f" ({'/'.join(sorted({m[0] for _, s in rows if 'lost' in s or '0x9088' in s or '0xffff' in s for m in [re.search(r'lan[12]|sfp-p[12]', s)] if m}))} lost at {min(lost + lost_kern):.3f} s)" if verdict == "FAULT" else ""))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("action", choices=["install", "collect", "remove"])
    ap.add_argument("--ip", default=boards.BENCH_IP)
    a = ap.parse_args()
    if a.action == "install":
        install(a.ip)
        return 0
    if a.action == "remove":
        remove(a.ip)
        return 0
    return collect(a.ip)


if __name__ == "__main__":
    sys.exit(main())
