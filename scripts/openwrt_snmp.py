#!/usr/bin/env python3
"""openwrt_snmp — SNMP v2c on a running OpenWrt switch, house communities (same read string as the Omada site).

- `apk update`, `apk add snmpd luci-app-snmpd`; uci: read community = secrets `omada.snmp_community`,
  write (`private`) = `omada.snmp_write_community`; both limited to 192.168.25.0/24, IPv6 com2sec off.
- `--pass-helper dry-run|on`: st1008f-snmp-pass-config (docs/SNMP-MIB-COMPARE.md); default off.
- Verifies from the host with `snmpget` (sysName, ifNumber). Log: tmp/logs/openwrt_snmp.log
"""

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/openwrt_snmp.log"
SECRETS = Path.home() / ".config/awto/secrets.yaml"
SSH_S = 5      # LAN dropbear connect ~1 s; x5
APK_S = 240    # index fetch ~8 s + snmpd/libnetsnmp ~1.5 MB + luci app; ~1-3 min worst on this MIPS; x1.25
LAN = "192.168.25.0/24"
CONFIG = r"""uci -q delete snmpd.public6
uci -q delete snmpd.private6
uci set snmpd.public.community="%(comm)s"
uci set snmpd.public.source='%(lan)s'
uci set snmpd.private.community="%(wcomm)s"
uci set snmpd.private.source='%(lan)s'
uci set snmpd.@system[0].sysName="$(uci -q get system.@system[0].hostname)"
uci set snmpd.@system[0].sysLocation='office bench'
uci commit snmpd
/etc/init.d/snmpd enable
/etc/init.d/snmpd restart
"""


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def community(key: str = "snmp_community") -> str:
    m = re.search(rf'^\s+{key}:\s*"?([^"\n]+)"?\s*$', SECRETS.read_text(), re.M)
    if not m:
        raise SystemExit(f"FAIL: omada.{key} missing in secrets")
    return m.group(1)


def ssh(ip: str, cmd: str, limit: int, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["ssh", "-o", f"ConnectTimeout={SSH_S}", "-o", "BatchMode=yes",
                           "-o", "StrictHostKeyChecking=accept-new", f"root@{ip}", cmd],
                          input=stdin, capture_output=True, text=True, timeout=limit)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ip", default=BENCH_IP)
    ap.add_argument("--pass-helper", choices=("off", "dry-run", "on"), default="off",
                    help="register st1008f-snmp-pass in snmpd (#79); default off until the sw2 walk passes")
    a = ap.parse_args()
    comm = community()
    for name, cmd, limit in (("apk update", "apk update 2>&1 | tail -1", 120),
                             ("apk add", "apk add snmpd luci-app-snmpd 2>&1 | tail -2", APK_S)):
        r = ssh(a.ip, cmd, limit)
        log(f"{name}: rc {r.returncode}: {(r.stdout + r.stderr).strip()}")
        if r.returncode:
            return 1
    r = ssh(a.ip, "sh -s", 30, stdin=CONFIG % {"comm": comm, "wcomm": community("snmp_write_community"), "lan": LAN})  # snmpd restart ~1 s; 30 s names a hang
    log(f"configure: rc {r.returncode} {r.stderr.strip()}")
    if r.returncode:
        return 1
    if a.pass_helper != "off":
        r = ssh(a.ip, f"/usr/sbin/st1008f-snmp-pass-config {a.pass_helper}", 30)  # uci x32 + one snmpd restart ~1 s; 30 s names a hang
        log(f"pass-helper {a.pass_helper}: rc {r.returncode} {(r.stdout + r.stderr).strip()[-400:]}")
        if r.returncode:
            return 1
    # snmpd binds within ~1 s of restart; 3 tries x 1 s; community from ~/.snmp/snmp.conf (omada.py snmp --enable)
    for _ in range(3):
        p = subprocess.run(["snmpget", "-t", "1", "-r", "0", "-Oqv", a.ip,  # v2c + community: ~/.snmp/snmp.conf
                            "SNMPv2-MIB::sysName.0", "IF-MIB::ifNumber.0"], capture_output=True, text=True)
        if p.returncode == 0:
            log(f"PASS: snmpget {a.ip}: sysName/ifNumber = {p.stdout.split()}")
            return 0
        time.sleep(1)
    log(f"FAIL: snmpget {a.ip}: {p.stderr.strip()}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
