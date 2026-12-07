#!/usr/bin/env python3
"""Per-TX-queue usage of ONE 10G TCP flow (#199): Selwyn (server, sends -R) -> woomera. Changes no setting.

  scripts/retr_queues.py            # dry run: prints plan
  scripts/retr_queues.py --run

- iperf3 -P1 -R 15 s (omit 2 s) on private port 5712, pinned like retr_capture.py.
- Every SAMPLE s: `ethtool -S enp8s0` tx<N>_packets deltas + CPU the iperf3 server's busy thread runs on (ps psr).
- Limits: sample period 0.25 s (resolves queue migration; ethtool -S takes ~5 ms); client ssh = 15 + 2 + 8 s slack.
- Output: tmp/logs/retr_queues-<stamp>.json + tmp/logs/retr_queues.log.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path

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
    handlers=[logging.FileHandler(LOGS / "retr_queues.log"), logging.StreamHandler()],
)
log = logging.getLogger("rq")

WOOMERA, W_IF, S_IF, S_IP, PORT = "192.168.25.41", "enp0s2", "enp8s0", "192.168.25.30", 5712
SECS, OMIT, SLACK, SAMPLE = 15, 2, 8, 0.25
SSH = [
    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
]  # fmt: skip


def _q(kind: str) -> dict[int, int]:
    out = subprocess.run(["ethtool", "-S", S_IF], capture_output=True, text=True, check=True, timeout=5).stdout
    return {int(m.group(1)): int(m.group(2)) for m in re.finditer(rf"^\s*{kind}(\d+)_packets:\s+(\d+)", out, re.M)}


def txq() -> dict[int, int]:
    return _q("tx")


def irq_cpus() -> dict[str, str]:
    """mlx4-<N> IRQ -> effective affinity list (irqbalance may move them)."""
    out = {}
    for ln in Path("/proc/interrupts").read_text().splitlines():
        m = re.search(r"^\s*(\d+):.*mlx4-(\d+)@", ln)
        if m:
            out[m.group(2)] = Path(f"/proc/irq/{m.group(1)}/effective_affinity_list").read_text().strip()
    return out


def busy_cpu(pid: int) -> tuple[int, int] | None:
    """(tid, cpu) of the iperf3 thread with the most CPU time."""
    r = subprocess.run(["ps", "-L", "-o", "tid=,psr=,time=", "-p", str(pid)], capture_output=True, text=True)
    best = None
    for ln in r.stdout.splitlines():
        tid, psr, t = ln.split()
        h, m, s = (int(x) for x in t.split(":"))
        sec = h * 3600 + m * 60 + s
        if best is None or sec >= best[0]:
            best = (sec, int(tid), int(psr))
    return (best[1], best[2]) if best else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--pin", type=int, help="taskset the iperf3 server (sender) to this CPU (process only, no NIC setting)")
    a = ap.parse_args()
    log.info("plan: iperf3 -P1 -R %d s, sample %.2f s, no settings changed", SECS, SAMPLE)
    if not a.run:
        return 0
    subprocess.run(["ping", "-c", "2", "-W", "1", WOOMERA], check=True, capture_output=True)
    srv = subprocess.Popen([*(["taskset", "-c", str(a.pin)] if a.pin is not None else []), "iperf3", "-s", "-1", "-p", str(PORT), "-B", S_IP, "--bind-dev", S_IF],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
    samples: list[dict] = []
    stop = threading.Event()

    def sampler() -> None:
        prev = txq()
        t0 = time.monotonic()
        while not stop.wait(SAMPLE):  # SAMPLE s period: resolves per-0.25 s migration; stops with the run
            cur = txq()
            d = {q: cur[q] - prev[q] for q in cur if cur[q] != prev[q]}
            samples.append({"t": round(time.monotonic() - t0, 2), "q": d, "cpu": busy_cpu(srv.pid)})
            prev = cur

    before, rx_before, irq_before = txq(), _q("rx"), irq_cpus()
    th = threading.Thread(target=sampler)
    th.start()
    try:
        cmd = f"iperf3 -c {S_IP} -p {PORT} -B {WOOMERA} --bind-dev {W_IF} -t {SECS} -J -P 1 -O {OMIT} -R"
        r = subprocess.run([*SSH, f"root@{WOOMERA}", cmd], capture_output=True, text=True, timeout=SECS + OMIT + SLACK)
        j = json.loads(r.stdout)
    finally:
        stop.set()
        th.join()
        srv.kill()
        srv.wait()
    after, rx_after, irq_after = txq(), _q("rx"), irq_cpus()
    rx = {q: rx_after[q] - rx_before[q] for q in rx_after}
    tot = {q: after[q] - before[q] for q in after}
    big = {q: v for q, v in tot.items() if v > 0.01 * sum(tot.values())}
    res = {
        "start": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "mbps": j["end"]["sum_received"]["bits_per_second"] / 1e6,
        "retr": j["end"]["sum_sent"].get("retransmits"),
        "pin": a.pin,
        "rx_packets_per_queue": rx,
        "irq_cpu_before": irq_before,
        "irq_cpu_after": irq_after,
        "tx_packets_per_queue": tot,
        "queues_over_1pct": big,
        "queues_nonzero": sum(1 for v in tot.values() if v),
        "samples": samples,
    }
    # per-interval dominant queue -> number of distinct dominant queues and switches
    dom = [max(s["q"], key=s["q"].get) for s in samples if s["q"] and sum(s["q"].values()) > 1000]
    res["dominant_queue_seq"] = dom
    res["dominant_switches"] = sum(1 for x, y in zip(dom, dom[1:]) if x != y)
    res["cpu_seq"] = [s["cpu"][1] if s["cpu"] else None for s in samples]
    out = LOGS / f"retr_queues-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(res, indent=1))
    log.info("%.0f Mbit/s retr=%s queues>1%%=%s nonzero=%d dominant switches=%d", res["mbps"], res["retr"], big,
             res["queues_nonzero"], res["dominant_switches"])
    log.info("pin=%s rx queues>1%%=%s", a.pin, {q: v for q, v in rx.items() if v > 0.01 * sum(rx.values())})
    log.info("irq cpu before=%s after=%s", irq_before, irq_after)
    log.info("dominant queue per interval: %s", dom)
    log.info("busy-thread CPU per interval: %s", res["cpu_seq"])
    log.info("wrote %s", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
