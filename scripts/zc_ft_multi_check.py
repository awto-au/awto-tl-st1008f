#!/usr/bin/env python3
"""zc_ft_multi_check: flowtable `flags offload` with several lan devices + link-mode snapshot on the booted unit (#205).

- Per lan port: link, speed, Supported/Advertised/partner modes (ethtool). Flags the 10/100/half modes still advertised.
- Loads a scratch nft table with one flowtable over every lan port that exists, `flags offload`; prints the nft error
  (EBUSY before the fix), then deletes the table. Logs `zc_flows` from the rteth debugfs.
- Usage: zc_ft_multi_check.py [--ip A.B.C.D] (default boards.BENCH_IP; bench unit only). Log tmp/logs/zc_ft_multi_check.log
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

LOG = Path(__file__).resolve().parent.parent / "tmp/logs/zc_ft_multi_check.log"
OLD = ("10baseT", "100baseT", "Half")
SSH_CAP_S = 20  # one ssh command: ethtool/nft answer in < 1 s; 20 s = link lost -> fail


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sh(ip, cmd):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CAP_S}", f"root@{ip}", cmd],
                       capture_output=True, text=True, check=False)
    return r.returncode, (r.stdout + r.stderr).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default=boards.BENCH_IP)
    a = ap.parse_args()
    _, ports = sh(a.ip, "ls /sys/class/net | grep '^lan'")
    ports = ports.split()
    log(f"unit {a.ip} ports {' '.join(ports)}")
    bad = 0
    for p in ports:
        _, out = sh(a.ip, f"ethtool {p}")
        sec = {}
        cur = None
        for ln in out.splitlines():
            m = re.match(r"\s*(Supported link modes|Advertised link modes|Link partner advertised link modes):(.*)", ln)
            if m:
                cur = m.group(1)
                sec[cur] = m.group(2)
            elif cur and re.match(r"\s{8,}\S", ln):
                sec[cur] += " " + ln.strip()
            else:
                cur = None
        spd = re.search(r"Speed: (\S+)", out)
        link = re.search(r"Link detected: (\w+)", out)
        log(f"{p} link={link and link.group(1)} speed={spd and spd.group(1)}")
        for k, v in sec.items():
            log(f"  {k}: {v.strip()}")
        for k in ("Supported link modes", "Advertised link modes"):
            if any(o in sec.get(k, "") for o in OLD):
                bad += 1
                log(f"  FAIL {p}: {k} still has 10/100/half")
    devs = ", ".join(ports)
    rules = f"table inet zcmulti {{\n flowtable ft {{\n hook ingress priority 0\n devices = {{ {devs} }}\n flags offload\n }}\n}}"
    rc, out = sh(a.ip, f"printf '{rules}\\n' > /tmp/zcmulti.nft; nft -f /tmp/zcmulti.nft; echo rc=$?")
    log(f"nft flowtable flags offload over {len(ports)} devices: {out}")
    ok = out.endswith("rc=0")
    sh(a.ip, "nft delete table inet zcmulti; rm -f /tmp/zcmulti.nft")
    _, zc = sh(a.ip, "grep zc_ /sys/kernel/debug/rteth/rxq")
    log(f"rteth zc counters: {zc.replace(chr(10), ' ')}")
    log(f"RESULT nft_load={'OK' if ok else 'FAIL'} old_modes_advertised={bad}")
    return 0 if ok and not bad else 1


if __name__ == "__main__":
    sys.exit(main())
