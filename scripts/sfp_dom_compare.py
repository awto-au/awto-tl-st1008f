#!/usr/bin/env python3
"""Read-only: per cage, compare kernel (ethtool -m hex) EEPROM bytes against
single-byte i2cdump reads (bus N = lan(N+1)). Reports A0/A2 byte diffs.
Usage: scripts/sfp_dom_compare.py <ip> [<ip>...]   Log: tmp/logs/sfp_dom_compare.log
"""
import re, subprocess, sys

LOG = "tmp/logs/sfp_dom_compare.log"


def out(s):
    print(s)
    with open(LOG, "a") as f:
        f.write(s + "\n")


def ssh(ip, cmd):
    # 60 s: 2 x 256 byte-mode reads per cage over ssh, worst case ~10 s
    return subprocess.run(["ssh", "-o", "BatchMode=yes", f"root@{ip}", cmd],
                          capture_output=True, text=True, timeout=60).stdout


def i2c(ip, bus, addr):
    t = ssh(ip, f"i2cdump -y {bus} {addr} b")
    d = []
    for l in t.splitlines()[1:]:
        m = re.match(r"[0-9a-f]{2}: ((?:[0-9a-f]{2}|XX) +){16}", l)
        if m:
            d += l.split(":")[1].split("   ")[0].split()[:16]
    return d


def eth(ip, lan):
    t = ssh(ip, f"ethtool -m {lan} hex on")
    d = []
    for l in t.splitlines():
        m = re.match(r"0x[0-9a-f]{4}:\s+((?:[0-9a-f]{2} ?)+)", l)
        if m:
            d += m.group(1).split()
    return d


for ip in sys.argv[1:]:
    for n in range(8):
        k = eth(ip, f"lan{n+1}")
        if len(k) < 256:
            out(f"{ip} lan{n+1}: no module / no ethtool data")
            continue
        for name, addr, off in (("A0", "0x50", 0), ("A2", "0x51", 256)):
            r = i2c(ip, n, addr)
            kk = k[off:off + 256]
            if len(r) < 256 or "XX" in r:
                out(f"{ip} lan{n+1} {name}: i2cdump unreadable")
                continue
            diff = [i for i in range(256) if kk[i] != r[i]] if len(kk) == 256 else []
            # realtime A2 96-105 legitimately drifts
            if name == "A2":
                diff = [i for i in diff if not 96 <= i <= 105]
            ob = sum(1 for i in diff if int(kk[i], 16) ^ int(r[i], 16) == 0x80)
            out(f"{ip} lan{n+1} {name}: {len(diff)} byte diffs (excl A2 96-105), "
                f"{ob} are bit7 only; first: " +
                ", ".join(f"{i}:{r[i]}->{kk[i]}" for i in diff[:6]))
