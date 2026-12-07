#!/usr/bin/env python3
"""10G reverse-TCP retransmit capture (#199): counters before/after every run, one variable at a time.

  scripts/retr_capture.py --var baseline            # dry run: prints plan only
  scripts/retr_capture.py --var baseline --run
  vars: baseline selwyn-pause-off selwyn-tso-off selwyn-tx1 selwyn-fq woomera-rings-max woomera-rxq1 sw2-pause-on

- Path: Selwyn enp8s0 (server, sends with -R) -> sw2 lan8 -> lan6 -> woomera enp0s2 (client, receives).
- Each run = iperf3 -P2 -R, 15 s (omit 2 s), pinned -B <nic ip> --bind-dev <nic>; snapshots around each run.
- A variable is applied before the runs and restored in finally (original values read first).
- Limits: client ssh = 15 + 2 omit + 8 slack s (iperf3 connects < 1 s on a LAN); snapshot ssh 30 s (ethtool -S on mips).
- Output: tmp/logs/retr_capture-<var>-<stamp>.json + log tmp/logs/retr_capture.log.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

REPO = Path(
    subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True, cwd=Path(__file__).parent
    ).stdout.strip()
)
LOGS = REPO / "tmp" / "logs"
LOGS.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    handlers=[logging.FileHandler(LOGS / "retr_capture.log"), logging.StreamHandler()],
)
log = logging.getLogger("retr")

WOOMERA = "192.168.25.41"
W_IF = "enp0s2"
S_IF = "enp8s0"
S_IP = "192.168.25.30"
SW2 = boards.SW2_IP
PORT = 5712  # private; iperf-matrix uses 5711
SECS, OMIT, SLACK = 15, 2, 8
SSH = [
    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
]  # fmt: skip
VARS = ["baseline", "selwyn-pause-off", "selwyn-tso-off", "selwyn-tx1", "selwyn-fq", "woomera-rings-max", "woomera-rxq1", "sw2-pause-on"]


def sh(host: str | None, cmd: str, limit: int = 30) -> str:
    argv = ["bash", "-c", cmd] if host is None else [*SSH, f"root@{host}", cmd]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=limit)
    if r.returncode:
        raise RuntimeError(f"{host or 'selwyn'} rc={r.returncode} {cmd!r}: {r.stderr[-200:]}")
    return r.stdout


def kv(text: str, prefix: str) -> dict[str, int]:
    """'name: 12' (ethtool -S) or 'name 12 0.0' (nstat) lines -> {prefix+name: value}."""
    out = {}
    for ln in text.splitlines():
        m = re.match(r"\s*([A-Za-z0-9_.\[\]]+):?\s+(-?\d+)\b", ln)
        if m:
            out[prefix + m.group(1)] = int(m.group(2))
    return out


def softnet(text: str, prefix: str) -> dict[str, int]:
    """/proc/net/softnet_stat: col0 processed, col1 dropped, col2 time_squeeze, summed over cpus."""
    out = {prefix + k: 0 for k in ("processed", "dropped", "time_squeeze")}
    for ln in text.split("\n"):
        c = ln.split()
        if len(c) >= 3:
            for k, i in (("processed", 0), ("dropped", 1), ("time_squeeze", 2)):
                out[prefix + k] += int(c[i], 16)
    return out


def ip_stats(text: str, prefix: str) -> dict[str, int]:
    """`ip -s link` RX/TX rows -> bytes packets errors dropped (+ missed/carrier cols are positional)."""
    out, d = {}, None
    for ln in text.splitlines():
        if ln.strip().startswith("RX:"):
            d = "rx"
        elif ln.strip().startswith("TX:"):
            d = "tx"
        elif d and re.match(r"\s*\d+", ln):
            v = [int(x) for x in ln.split()]
            names = ["bytes", "packets", "errors", "dropped", "missed" if d == "rx" else "carrier", "mcast" if d == "rx" else "collsns"]
            out.update({f"{prefix}ip_{d}_{n}": x for n, x in zip(names, v)})
            d = None
    return out


def snapshot() -> dict[str, int]:
    s: dict[str, int] = {}
    s.update(kv(sh(WOOMERA, f"ethtool -S {W_IF}"), "w.eth."))
    s.update(kv(sh(WOOMERA, "nstat -az"), "w.nstat."))
    s.update(softnet(sh(WOOMERA, "cat /proc/net/softnet_stat"), "w.softnet."))
    s.update(ip_stats(sh(WOOMERA, f"ip -s link show {W_IF}"), "w."))
    s.update(kv(sh(None, f"ethtool -S {S_IF}"), "s.eth."))
    s.update(kv(sh(None, "nstat -az"), "s.nstat."))
    s.update(softnet(sh(None, "cat /proc/net/softnet_stat"), "s.softnet."))
    s.update(ip_stats(sh(None, f"ip -s link show {S_IF}"), "s."))
    tc = sh(None, f"tc -s qdisc show dev {S_IF}")
    for key in ("dropped", "overlimits", "requeues"):
        s[f"s.tc.{key}"] = sum(int(x) for x in re.findall(rf"{key} (\d+)", tc))
    for lan in ("lan6", "lan8"):
        s.update(kv(sh(SW2, f"ethtool -S {lan}", 40), f"sw2.{lan}."))
    return s


def wait_up(ip: str, tries: int = 15) -> None:
    """NIC reset (ethtool -L) drops the link; ping -W 1 x 15 = 15 s bound (renegotiation is a few s), then fail."""
    for _ in range(tries):
        if subprocess.run(["ping", "-c", "1", "-W", "1", ip], capture_output=True).returncode == 0:
            return
    raise RuntimeError(f"{ip} unreachable after {tries} s")


def delta(a: dict, b: dict) -> dict:
    return {k: b[k] - a.get(k, 0) for k in b if b[k] != a.get(k, 0)}


def run_iperf() -> dict:
    srv = subprocess.Popen(
        ["iperf3", "-s", "-1", "-p", str(PORT), "-B", S_IP, "--bind-dev", S_IF],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        cmd = f"iperf3 -c {S_IP} -p {PORT} -B {boards_w_ip()} --bind-dev {W_IF} -t {SECS} -J -P 2 -O {OMIT} -R"
        j = json.loads(sh(WOOMERA, cmd, SECS + OMIT + SLACK))
    finally:
        srv.kill()
        srv.wait()
    e = j["end"]
    return {
        "mbps": e["sum_received"]["bits_per_second"] / 1e6,
        "retr": e["sum_sent"].get("retransmits"),
        "cpu_woomera": e["cpu_utilization_percent"]["host_total"],
    }


def boards_w_ip() -> str:
    return WOOMERA


# variable -> (apply cmds [(host, cmd)], restore cmds, read-original fn)
def plan_var(var: str) -> tuple[list, list]:
    if var == "baseline":
        return [], []
    if var == "selwyn-pause-off":
        return [(None, f"sudo -n ethtool -A {S_IF} rx off tx off")], [(None, f"sudo -n ethtool -A {S_IF} rx on tx on")]
    if var == "selwyn-tso-off":
        return [(None, f"sudo -n ethtool -K {S_IF} tso off gso off")], [(None, f"sudo -n ethtool -K {S_IF} tso on gso on")]
    if var == "selwyn-tx1":  # one TX queue: flow cannot spread over queues (XPS follows the CPU)
        return [(None, f"sudo -n ethtool -L {S_IF} tx 1")], [(None, f"sudo -n ethtool -L {S_IF} tx 16")]
    if var == "selwyn-fq":
        return (
            [(None, f"sudo -n tc qdisc replace dev {S_IF} root fq")],
            [(None, f"sudo -n tc qdisc replace dev {S_IF} root mq")],
        )
    if var == "woomera-rings-max":
        return [(WOOMERA, f"ethtool -G {W_IF} rx 1024 tx 1024")], [(WOOMERA, f"ethtool -G {W_IF} rx 1024 tx 1024")]
    if var == "woomera-rxq1":
        return [(WOOMERA, f"ethtool -L {W_IF} rx 1 tx 1")], [(WOOMERA, f"ethtool -L {W_IF} rx 4 tx 4")]
    if var == "sw2-pause-on":
        return (
            [(SW2, "ethtool -A lan6 autoneg off rx on tx on; ethtool -A lan8 autoneg off rx on tx on")],
            [(SW2, "ethtool -A lan6 autoneg on rx off tx off; ethtool -A lan8 autoneg on rx off tx off")],
        )
    raise SystemExit(f"unknown var {var}")


def state() -> dict:
    """Settings that a variable might change; recorded in the result to prove restore."""
    return {
        "selwyn_pause": sh(None, f"ethtool -a {S_IF}").split("\n", 1)[1],
        "selwyn_tso": re.findall(r"tcp-segmentation-offload: (\w+)", sh(None, f"ethtool -k {S_IF}"))[0],
        "selwyn_channels": sh(None, f"ethtool -l {S_IF}").split("Current")[1],
        "selwyn_qdisc_root": sh(None, f"tc qdisc show dev {S_IF}").splitlines()[0],
        "woomera_pause": sh(WOOMERA, f"ethtool -a {W_IF}").split("\n", 1)[1],
        "woomera_channels": sh(WOOMERA, f"ethtool -l {W_IF}").split("Current")[1],
        "woomera_rings": sh(WOOMERA, f"ethtool -g {W_IF}").split("Current")[1],
        "sw2_lan6_pause": sh(SW2, "ethtool -a lan6").split("\n", 1)[1],
        "sw2_lan8_pause": sh(SW2, "ethtool -a lan8").split("\n", 1)[1],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--var", choices=VARS, required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--run", action="store_true", help="execute (default: dry run, print plan)")
    a = ap.parse_args()
    apply, restore = plan_var(a.var)
    log.info("var=%s runs=%d x %d s -P2 -R; apply=%s restore=%s", a.var, a.runs, SECS, apply, restore)
    if not a.run:
        log.info("dry run: nothing executed (add --run)")
        return 0
    for ip, n in ((WOOMERA, "woomera"), (SW2, "sw2")):
        subprocess.run(["ping", "-c", "2", "-W", "1", ip], check=True, capture_output=True)
        log.info("%s answers ping", n)
    before_state = state()
    log.info("state before: %s", json.dumps(before_state))
    result = {"var": a.var, "start": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "state_before": before_state, "runs": []}
    try:
        for host, cmd in apply:
            log.info("apply on %s: %s", host or "selwyn", cmd)
            sh(host, cmd)
        wait_up(WOOMERA)
        result["state_applied"] = state()
        for i in range(a.runs):
            b = snapshot()
            r = run_iperf()
            e = snapshot()
            r["delta"] = delta(b, e)
            result["runs"].append(r)
            log.info("run %d: %.0f Mbit/s retr=%s cpu=%s", i + 1, r["mbps"], r["retr"], r["cpu_woomera"])
            log.info("run %d moved counters: %s", i + 1, json.dumps({k: v for k, v in r["delta"].items() if re.search(r"drop|discard|err|miss|squeeze|retrans|loss|overlimit|requeue|nobuf|no_buf|pause|fifo|OutOfOrder|Prune|Collapse|Backlog|TCPLoss|DSACK|SACK", k, re.I)}))
    finally:
        for host, cmd in restore:
            log.info("restore on %s: %s", host or "selwyn", cmd)
            try:
                sh(host, cmd)
            except Exception as ex:  # noqa: BLE001
                log.error("RESTORE FAILED %s: %s", cmd, ex)
        if restore:
            wait_up(WOOMERA)
        result["state_after_restore"] = state()
        result["restored_ok"] = {k: v == before_state[k] for k, v in result["state_after_restore"].items()}
        log.info("restored: %s", result["restored_ok"])
        out = LOGS / f"retr_capture-{a.var}-{time.strftime('%Y%m%d-%H%M%S')}.json"
        out.write_text(json.dumps(result, indent=1))
        log.info("wrote %s", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
