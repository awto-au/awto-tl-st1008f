#!/usr/bin/env python3
"""cabling_matrix — compact connection list for sw1/sw2 from the last cabling_map.py scan (few lines, not the full map).

- Default: reads awto-terminal's tmp/cabling/map-latest.md (no network). `--scan` runs cabling_map.py first (LLDP + FDB + Omada + probe, read-only).
- Output: one line per cabled port (unit-lanN, speed, far end), unit-to-unit edges de-duplicated, ports that are up with no known partner flagged '?',
  and the change lines of the scan. `--stp` adds each unit's bridge port state (read-only ssh).
- Log: tmp/logs/cabling_matrix.log
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TERMINAL = Path("/mnt/2tb/git/awto-terminal")
MAP = TERMINAL / "tmp/cabling/map-latest.md"
LOG = ROOT / "tmp/logs/cabling_matrix.log"
SSH = ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null"]
UNIT_OF = {"st1008f-1": "sw1", "st1008f-2": "sw2"}


def log(msg):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(msg + "\n")
    print(msg)


def far_end(partner):
    """Short name of what is on the other end, from the map's partner text."""
    m = re.match(r"LLDP (st1008f-\d) (lan\d)", partner)
    if m:
        return f"{UNIT_OF[m.group(1)]}-{m.group(2)}", "unit"
    m = re.match(r"LLDP Switch (\S+) Port(\d+)", partner)
    if m:
        return f"house-switch port {m.group(2)}", "house"
    m = re.match(r"LLDP (EAP\d+\w*)", partner)
    if m:
        return m.group(1), "ap"
    hosts = re.findall(r"= (\S+) (\w+)(?: (\d+G))?", partner)
    for name, iface, spd in hosts:
        if name not in ("-", "?") and not name.startswith(("02-", "18-60")):
            return f"{name.split('-', 1)[0]}-{iface}" if name.startswith(("woomera", "selwyn")) else f"{name} {iface}", "host"
    return "?", "unknown"


def parse(text):
    unit, rows, changes = None, [], []
    for ln in text.splitlines():
        ln = re.sub(r"^\S+T\S+ ", "", ln)  # strip the log timestamp if present
        m = re.match(r"## (sw\d) ", ln)
        if m:
            unit = m.group(1)
            continue
        m = re.match(r"\| (lan\d) \| ([^|]*)\| ([^|]*)\| ([^|]*)\| (.*) \|$", ln)
        if m and unit:
            rows.append((unit, m.group(1), m.group(2).strip(), m.group(3).strip(), m.group(5)))
        if ln.startswith("- CHANGED") or ln.startswith("- (Omada") or ln.startswith("- two-way"):
            changes.append(ln[2:])
    return rows, changes


def stp(unit_ip):
    r = subprocess.run(SSH + [f"root@{unit_ip}", "bridge link | grep -E 'lan[0-9]'"], capture_output=True, text=True, timeout=20)
    out = {}
    for ln in r.stdout.splitlines():
        m = re.search(r"(lan\d)@\S+:.*state (\w+)", ln)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def hosts():
    """MAC -> 'name ip' from awto-terminal's hosts.csv (ip,mac,vendor,name)."""
    out = {}
    try:
        for ln in (TERMINAL / "network/hosts.csv").read_text().splitlines():
            f = ln.split(",")
            if len(f) >= 4 and ":" in f[1]:
                out[f[1].lower()] = f"{f[3]} {f[0]}"
    except OSError:
        pass
    return out


def asic_fdb(unit_ip, port):
    """MACs learned in the ASIC FDB ('self' entries), which cabling_map.py's bridge-FDB read does not list."""
    r = subprocess.run(SSH + [f"root@{unit_ip}", f"bridge fdb show | grep 'dev {port} ' | grep -v permanent"],
                       capture_output=True, text=True, timeout=20)
    return sorted({ln.split()[0].lower() for ln in r.stdout.splitlines() if ln.split()})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true", help="run cabling_map.py first")
    ap.add_argument("--stp", action="store_true", help="add bridge port states (ssh, read-only)")
    a = ap.parse_args()
    if a.scan:
        subprocess.run([sys.executable, str(TERMINAL / "scripts/cabling_map.py")], capture_output=True, text=True, cwd=str(TERMINAL))
    if not MAP.exists():
        sys.exit(f"no map at {MAP}: run with --scan")
    rows, changes = parse(MAP.read_text())
    states = {"sw1": stp(boards.SW1_IP), "sw2": stp(boards.SW2_IP)} if a.stp else {}
    log(f"# connections (map {MAP.stat().st_mtime and __import__('time').strftime('%Y-%m-%dT%H:%M', __import__('time').localtime(MAP.stat().st_mtime))})")
    edges = set()
    for unit, port, link, module, partner in rows:
        up = link.startswith("up")
        far, kind = far_end(partner) if up else ("-", "down")
        spd = link.replace("up ", "") + "M" if up else "down"
        st = f" stp={states[unit].get(port, '?')}" if states else ""
        mod = module.split(" ")[0] if module != "(none seen)" else "no module"
        log(f"{unit}-{port:<5} {spd:<7} {mod:<12} -> {far}{st}")
        if kind == "unit":
            edges.add(tuple(sorted((f"{unit}-{port}", far))))
    log("# unit-to-unit links: " + (", ".join(f"{x} <-> {y}" for x, y in sorted(edges)) or "none"))
    unk = [(u, p) for u, p, link, _, partner in rows if link.startswith("up") and far_end(partner)[1] == "unknown"]
    log("# up but no partner learned: " + (", ".join(f"{u}-{p}" for u, p in unk) or "none"))
    ips, names = {"sw1": boards.SW1_IP, "sw2": boards.SW2_IP}, hosts()
    for u, p in unk:  # second look: ASIC FDB entries the map does not read
        macs = asic_fdb(ips[u], p)
        log(f"#   {u}-{p} ASIC FDB: " + (", ".join(f"{m} = {names.get(m, '?')}" for m in macs) or "nothing learned"))
    for c in changes:
        log("# " + c)


if __name__ == "__main__":
    main()
