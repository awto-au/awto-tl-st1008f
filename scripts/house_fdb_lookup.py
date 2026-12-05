#!/usr/bin/env python3
"""Which house-switch port learned a MAC: BRIDGE-MIB dot1dTpFdbPort over SNMP v2c (read-only).

- Default switches: SG2008P .200 and SG2048P .230 (Omada devices). Community: secrets omada.snmp_community.
- Use: find what moved when an ST1008F port loses its partner (LLDP neighbour MAC -> house port).
- `python3 scripts/house_fdb_lookup.py <mac> [<mac>...] [--switch IP ...]`; log tmp/logs/house_fdb_lookup.log.
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/house_fdb_lookup.log"
FDB_PORT = "1.3.6.1.2.1.17.4.3.1.2"  # dot1dTpFdbPort, index = MAC as 6 decimal octets
IFNAME = "1.3.6.1.2.1.31.1.1.1.1"     # ifName
BASEPORT_IFINDEX = "1.3.6.1.2.1.17.1.4.1.2"  # dot1dBasePortIfIndex
# snmpget/walk per request: LAN round trip ~ms; 1 s x 1 retry then fail (logged by snmp tools)
SNMP_OPTS = ["-v2c", "-t", "1", "-r", "1", "-Oqn"]


def log(msg: str) -> None:
    print(msg)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(msg + "\n")


def walk(ip: str, comm: str, oid: str) -> dict[str, str]:
    r = subprocess.run(["snmpwalk", *SNMP_OPTS, "-c", comm, ip, oid], capture_output=True, text=True)
    if r.returncode:
        log(f"{ip}: snmpwalk {oid} failed: {r.stderr.strip()}")
    out = {}
    for line in r.stdout.splitlines():
        k, _, v = line.partition(" ")
        out[k.lstrip(".")[len(oid) + 1:]] = v.strip().strip('"')
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("macs", nargs="+")
    ap.add_argument("--switch", action="append", default=None)
    a = ap.parse_args()
    comm = yaml.safe_load(open(os.path.expanduser("~/.config/awto/secrets.yaml")))["omada"]["snmp_community"]
    for ip in a.switch or ["192.168.25.200", "192.168.25.230"]:
        fdb = walk(ip, comm, FDB_PORT)
        base = walk(ip, comm, BASEPORT_IFINDEX)
        names = walk(ip, comm, IFNAME)
        log(f"{ip}: {len(fdb)} FDB entries")
        for mac in a.macs:
            idx = ".".join(str(int(b, 16)) for b in mac.replace("-", ":").split(":"))
            port = fdb.get(idx)
            name = names.get(base.get(port, ""), "?") if port else None
            log(f"{ip}: {mac} -> " + (f"bridge port {port} ({name})" if port else "not learned"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
