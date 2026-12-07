#!/usr/bin/env python3
"""Bounce an SFP port and poll an in-module 88E1111 (PHY 22) after link-up (#188).

Shows whether the module resets its PHY (reads 0xffff, then power-on HWCFG 0x9088)
after Linux has written SGMII (0x8084). Uses no sleeps: tight phytool loop, uptime stamps.
"""
import argparse
import pathlib
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
LOG = REPO / "tmp" / "logs" / "glct_reset_probe.log"
# ssh connect 3 s on the LAN; whole run: N phytool reads, each ~10 ms on the box
CALL_S = 60


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.25.56")
    ap.add_argument("--port", default="lan2",
                    help="port, or comma list bounced together (boot-time load: several modules/lasers at once)")
    ap.add_argument("--watch", help="port whose module PHY is polled (default: --port)")
    ap.add_argument("--reads", type=int, default=400)
    ap.add_argument("--hold-s", type=float, default=0.0,
                    help="TX_DISABLE pulse length under test: port held down this long")
    ap.add_argument("--hold-watch", type=int, metavar="I2C_BUS",
                    help="poll the module's reg 27 over SMBus (bus of --port's cage) during --hold-s, on-box")
    ap.add_argument("--eeprom", type=int, default=0,
                    help="EEPROM dumps (ethtool -m hex on, as linkcheck/sfp probe at boot) per port while down")
    a = ap.parse_args()
    p = a.port
    ports = p.split(",")
    w = a.watch or ports[0]
    ssh = ["ssh", "-o", "ConnectTimeout=3", f"root@{a.ip}"]
    if a.hold_watch is not None:	# PHY detached while down: phytool can't read, raw SMBus can (bytes swapped)
        hw = (f"ip link set {p} down; t0=$(cut -d' ' -f1 /proc/uptime); last=; "
              f"while :; do u=$(cut -d' ' -f1 /proc/uptime); "
              f"e=$(awk -v a=$u -v b=$t0 'BEGIN{{printf \"%.2f\", a-b}}'); "
              f"[ ${{e%.*}} -ge {int(a.hold_s)} ] && break; "
              f"v=$(i2cget -f -y {a.hold_watch} 0x56 0x1b w 2>&1); "
              f"[ \"$v\" = \"$last\" ] || echo \"held $e s reg27(swapped) $v\"; last=$v; done; "
              f"ip link set {p} up; echo released")
        subprocess.run(ssh + [hw], timeout=a.hold_s * 1.25 + 10)
        a.hold_s = 0
    pre = "".join(f"ip link set {x} down; " for x in ports)
    pre += "".join(f"ethtool -m {x} hex on > /dev/null; " for x in ports for _ in range(a.eeprom))
    if a.hold_s:
        subprocess.run(ssh + [pre], timeout=CALL_S)
        time.sleep(a.hold_s)  # deliberate: the pulse length is the variable being tested
        pre = ""
    remote = (
        f"{pre}" + "".join(f"ip link set {x} up & " for x in ports) + "i=0; "
        f"while [ $i -lt {a.reads} ]; do "
        f"echo $(cut -d' ' -f1 /proc/uptime) "
        f"$(phytool read {w}/22/27 2>&1) $(phytool read {w}/22/0 2>&1); "
        f"i=$((i+1)); done; dmesg | tail -n 15"
    )
    LOG.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    try:
        r = subprocess.run(ssh + [remote],
                           capture_output=True, text=True, timeout=CALL_S)
        out = r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        out = f"TIMEOUT: ssh probe exceeded {CALL_S} s after {time.monotonic() - t0:.1f} s\n"
    # collapse runs of identical register values: keep first line of each run
    lines, prev, last = [], None, None
    for ln in out.splitlines():
        poll = " " in ln and ln[:1].isdigit()
        key = ln.split(" ", 1)[1] if poll else ln
        if key != prev:
            if last and last is not lines[-1]:
                lines.append(last)  # end of the previous run
            lines.append(ln)
        prev, last = key, (ln if poll else None)
    text = f"== {time.strftime('%Y-%m-%dT%H:%M:%S%z')} {a.ip} bounce {p} watch {w} hold {a.hold_s} s eeprom {a.eeprom}\n" + "\n".join(lines) + "\n"
    with LOG.open("a") as f:
        f.write(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
