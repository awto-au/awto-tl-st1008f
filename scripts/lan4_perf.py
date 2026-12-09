#!/usr/bin/env python3
"""lan4_perf: sw2 lan4 (10GBASE-T SFP module, AQR113C) <-> selwyn enp6s0 iperf3, ASIC-switched via lan8 generator NIC (#210).

- Host side: macvlan on enp6s0 and enp7s0 (parents keep their addresses), each in its own netns, one fresh /24, VLAN 1 untagged (no nat_bench SVIs).
- iperf3 -P4 10 s forward then reverse, one run each. Before/after: ethtool lan4, ethtool -S lan4 (CRC, ParserErrors, MacDiscards), CPU rx counters
  (eth0, switch.1), dmesg `aqr_gen1_read_status` / `-145` counts, host load1. Teardown always runs; no host bridge. Log tmp/logs/lan4_perf.log.
- Sleep-free: iperf3 server runs with -1 (one test) and `-s -D`; client --connect-timeout bounds start.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from boards import BENCH_IP  # noqa: E402

LOG = ROOT / "tmp/logs/lan4_perf.log"
A, B, NA, NB, IA, IB = "enp6s0", "enp7s0", "perf4a", "perf4b", "10.77.0.1/24", "10.77.0.2/24"
SECS = 10
CLIENT_LIMIT_S = SECS + 15  # 10 s test + connect + reverse setup


def log(m):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {m}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def sh(cmd, tmo=20, check=True):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=tmo)
    if check and r.returncode:
        raise SystemExit(f"rc {r.returncode}: {cmd}: {r.stderr.strip()}")
    return r.stdout


def sw(cmd):
    return sh(f"ssh -o BatchMode=yes root@{BENCH_IP} '{cmd}'")


def snap(tag):
    d = {
        "load1": sh("cut -d' ' -f1 /proc/loadavg").strip(),
        "ethtool": " ".join(l.strip() for l in sw("ethtool lan4").splitlines() if any(k in l for k in ("Speed:", "Link detected", "Duplex"))),
        "stats": " ".join(sw("ethtool -S lan4 | grep -E \"rx_PktsFlexibleOctetsCRCSet[01]|ParserErrors|rx_MacDiscards|rx_CRCAlign\"").split()),
        "cpu_rx": sw("cat /sys/class/net/eth0/statistics/rx_packets /sys/class/net/switch.1/statistics/rx_packets").split(),
        "dmesg_aqr": sw("dmesg | grep -c aqr_gen1_read_status; true").strip(),
        "dmesg_145": sw("dmesg | grep aqr_gen1_read_status | grep -c -- -145; true").strip(),
        "stp": sw("bridge link | grep -E \"lan4|lan8\"").replace("\n", " | ")[:300],
    }
    log(f"{tag}: {json.dumps(d)}")
    return d


def main():
    log(f"enp6s0 MAC learned on lan4: {sw('bridge fdb show br switch | grep -E \"lan4|lan8\" | grep -E \"1c:86:0b:3a:96:ba|00:02:c9:56:ff:e2\"').strip()}")
    before = snap("before")
    res = {}
    try:
        for ns, dev, ip in ((NA, A, IA), (NB, B, IB)):
            sh(f"sudo -n ip netns add {ns}")
            sh(f"sudo -n ip link add link {dev} name pf{ns[-1]} type macvlan mode bridge && sudo -n ip link set pf{ns[-1]} netns {ns}")
            sh(f"sudo -n ip -n {ns} addr add {ip} dev pf{ns[-1]} && sudo -n ip -n {ns} link set pf{ns[-1]} up && sudo -n ip -n {ns} link set lo up")
        sh(f"sudo -n ip netns exec {NA} iperf3 -s -D -1 -p 5301 --logfile /tmp/perf4a.log")
        for name, rev in (("fwd (enp7s0 -> lan4 NIC)", ""), ("rev", "-R")):
            if name == "rev":  # -1 server exits after one test
                sh(f"sudo -n ip netns exec {NA} iperf3 -s -D -1 -p 5301 --logfile /tmp/perf4a.log")
            out = sh(f"sudo -n ip netns exec {NB} iperf3 -c 10.77.0.1 -p 5301 -P4 -t {SECS} {rev} --connect-timeout 5000 -J", tmo=CLIENT_LIMIT_S, check=False)
            try:
                j = json.loads(out)
                e = j["end"]
                res[name] = {"sent_Mbps": round(e["sum_sent"]["bits_per_second"] / 1e6), "recv_Mbps": round(e["sum_received"]["bits_per_second"] / 1e6),
                             "retransmits": e["sum_sent"].get("retransmits")}
            except Exception as ex:  # noqa: BLE001
                res[name] = {"error": str(ex), "out": out[:200]}
            log(f"{name}: {res[name]} load1 {sh('cut -d\" \" -f1 /proc/loadavg').strip()}")
    finally:
        for ns in (NA, NB):
            sh(f"sudo -n ip netns del {ns}", check=False)
        sh("pkill -u $USER -f 'iperf3 -s -D -1 -p 5301'", check=False)
    after = snap("after")
    cpu = [int(a) - int(b) for a, b in zip(after["cpu_rx"], before["cpu_rx"])]
    log(f"cpu rx delta (eth0, switch.1) during run: {cpu}")
    log(f"netns left: {sh('ip netns list').strip() or 'none'}; macvlan left: {sh('ip -br link | grep -c pf[ab]; true').strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
