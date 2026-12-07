#!/usr/bin/env python3
"""mib_objects — list module, object names, OIDs and IMPORTS of SMIv2 MIB text files (TP-Link private MIB bundle).

- Usage: mib_objects.py DIR [--modules | --objects | --map]  (default --modules; DIR from /vendors/tp-link/sources/*/extracted/*)
- --map = per module: object count, standard-MIB counterpart (MAP below), what our snmpd serves. Feeds docs/SNMP-MIB-COMPARE.md.
- Regex parser (no smilint): OBJECT-TYPE/IDENTIFIER/IDENTITY, MODULE-IDENTITY, NOTIFICATION-TYPE; parents resolved across files.
Log: tmp/logs/mib_objects.log
"""
import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/mib_objects.log"
BASE = {"enterprises": "1.3.6.1.4.1", "iso": "1", "mgmt": "1.3.6.1.2", "mib-2": "1.3.6.1.2.1", "internet": "1.3.6.1",
        "private": "1.3.6.1.4", "experimental": "1.3.6.1.3", "snmpModules": "1.3.6.1.6.3", "transmission": "1.3.6.1.2.1.10"}
DEF = re.compile(r"^\s*([A-Za-z][\w-]*)\s+(OBJECT-TYPE|OBJECT IDENTIFIER|OBJECT-IDENTITY|MODULE-IDENTITY|NOTIFICATION-TYPE|OBJECT-GROUP)\b", re.M)
ASSIGN = re.compile(r"::=\s*\{\s*([A-Za-z][\w-]*|[\d.]+)\s+([\d]+)\s*\}")
ASSIGN_SPLIT = re.compile(r"::=\s*\{([^}]*)\}")
# module-name prefix -> (standard counterpart, what our snmpd serves, gap)
MAP = [
    ("TPLINK-DDM", "ENTITY-SENSOR-MIB entPhySensor", "helper (.99)", "closed in helper"),
    ("TPLINK-LLDP", "LLDP-MIB, LLDP-EXT-DOT1/DOT3/MED", "lldpd AgentX (config)", "config only"),
    ("TPLINK-L2BRIDGE", "BRIDGE-MIB dot1dTpFdb, Q-BRIDGE dot1qTpFdb", "helper (.17), dynamic table only", "static/filter tables open"),
    ("TPLINK-DOT1Q-VLAN", "Q-BRIDGE dot1qVlan*", "none", "open (dot1qVlanStatic)"),
    ("TPLINK-PORTCONFIG", "IF-MIB ifTable/ifXTable", "net-snmp + helper HC/err cols", "speed/duplex cfg: ethtool"),
    ("TPLINK-SNMPRMON", "RMON-MIB", "none", "open"),
    ("TPLINK-SNMP", "SNMP-TARGET/NOTIFICATION/VACM/USM", "net-snmp", "none"),
    ("TPLINK-SYSMONITOR", "HOST-RESOURCES / UCD", "net-snmp", "none"),
    ("TPLINK-SYSINFO", "SNMPv2-MIB system, ENTITY-MIB", "net-snmp + helper (.47)", "none"),
    ("TPLINK-SPANNING-TREE", "BRIDGE-MIB dot1dStp*", "none (dot1dBase only)", "open"),
    ("TPLINK-LAG", "IEEE8023-LAG-MIB", "none", "open"),
    ("TPLINK-SYSLOG", "SYSLOG-MIB", "none", "skip"),
    ("TPLINK-POWER-OVER-ETHERNET", "POWER-ETHERNET-MIB", "n/a (no PoE)", "none"),
]


def log(msg):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")


def clean(text):
    return re.sub(r"--[^\n]*", "", text)


def parse_file(path):
    text = clean(path.read_text(errors="replace"))
    m = re.search(r"([A-Za-z][\w-]*)\s+DEFINITIONS\s*::=\s*BEGIN", text)
    mod = m.group(1) if m else path.stem
    imports = defaultdict(list)
    im = re.search(r"\bIMPORTS\b(.*?);", text, re.S)
    if im:
        for names, src in re.findall(r"([^;]*?)\bFROM\s+([A-Za-z][\w-]*)", im.group(1), re.S):
            imports[src] += [n.strip() for n in names.split(",") if n.strip()]
    defs = []
    for d in DEF.finditer(text):
        a = ASSIGN_SPLIT.search(text, d.end())
        if not a:
            continue
        parts = a.group(1).split()
        if len(parts) == 2 and parts[1].isdigit():
            defs.append((d.group(1), d.group(2), parts[0], parts[1]))
        elif len(parts) == 1 and parts[0].isdigit():
            defs.append((d.group(1), d.group(2), "", parts[0]))
    return mod, imports, defs


def load(directory):
    mods = {}
    sym = dict(BASE)
    pending = []
    for p in sorted(Path(directory).glob("*.mib")):
        mod, imports, defs = parse_file(p)
        mods[mod] = {"file": p.name, "imports": imports, "objs": []}
        for name, kind, parent, n in defs:
            pending.append((mod, name, kind, parent, n))
    while pending:  # parents may sit in later files: iterate to a fixpoint
        left = []
        for item in pending:
            mod, name, kind, parent, n = item
            base = sym.get(parent, "") if parent else ""
            if parent and not base:
                left.append(item)
                continue
            oid = f"{base}.{n}" if base else n
            sym[name] = oid
            mods[mod]["objs"].append((name, kind, oid))
        if len(left) == len(pending):
            log(f"unresolved {len(left)}: {[x[1] for x in left[:5]]}")
            break
        pending = left
    return mods


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--modules", action="store_true")
    g.add_argument("--objects", action="store_true")
    g.add_argument("--map", action="store_true")
    a = ap.parse_args()
    mods = load(a.dir)
    out = []
    if a.objects:
        for m, v in mods.items():
            for name, kind, oid in v["objs"]:
                out.append(f"{m}\t{kind}\t{name}\t{oid}")
    elif a.map:
        out.append("module | OBJECT-TYPEs | imports (standard) | counterpart | ours")
        for m, v in mods.items():
            n = sum(1 for o in v["objs"] if o[1] == "OBJECT-TYPE")
            std = sorted(s for s in v["imports"] if not s.startswith("TPLINK") and s not in ("SNMPv2-SMI", "SNMPv2-TC", "RFC1155-SMI"))
            hit = next((x for x in MAP if m.upper().startswith(x[0])), None)
            out.append(f"{m} | {n} | {','.join(std) or '-'} | {hit[1] if hit else '-'} | {hit[2] if hit else 'none'}")
    else:
        for m, v in mods.items():
            n = sum(1 for o in v["objs"] if o[1] == "OBJECT-TYPE")
            roots = [o[2] for o in v["objs"] if o[1] == "MODULE-IDENTITY"]
            out.append(f"{m}\t{v['file']}\t{n}\t{roots[0] if roots else '-'}\t{','.join(sorted(v['imports']))}")
    text = "\n".join(out)
    print(text)
    log(f"{a.dir}: {len(mods)} modules, {sum(len(v['objs']) for v in mods.values())} defs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
