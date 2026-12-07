#!/usr/bin/env python3
"""Sender (Selwyn) CPU cost of net.core.txq_reselection_ms 1000 vs 0 during 10G TCP (#199).

  scripts/retr_cpu_ab.py          # dry run: prints plan
  scripts/retr_cpu_ab.py --run

- Order 1000, 0, 1000, 0; per block iperf3 -P1 -R and -P2 -R, 3 x 15 s (omit 2 s), like retr_capture.py.
- CPU window = t0+3.5 s .. t0+16 s after the client ssh starts (inside the 15 s measured part; ssh connect < 1 s).
- Per window: /proc/stat per-core deltas, iperf3 server threads + ksoftirqd utime/stime, enp8s0 tx_bytes.
- Limits: window sampling by wall clock; each client ssh 15 + 2 + 8 s slack; idle baseline 3 s per block.
- Ends with the sysctl set to FINAL (0, owner's persistent setting) and read back.
- Output: tmp/logs/retr_cpu_ab-<stamp>.json + tmp/logs/retr_cpu_ab.log.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retr_capture as rc  # noqa: E402  (constants + sh helper; its logger writes tmp/logs/retr_capture.log)

LOGS = rc.LOGS
log = logging.getLogger("cpuab")
log.addHandler(logging.FileHandler(LOGS / "retr_cpu_ab.log"))
log.setLevel(logging.INFO)
KEY = "net.core.txq_reselection_ms"
FINAL = "0"
ORDER = ("1000", "0", "1000", "0")
WIN_START, WIN_END = 3.5, 16.0
TCK = os.sysconf("SC_CLK_TCK")
NCPU = os.cpu_count() or 1


def sysctl_get() -> str:
    return subprocess.run(["sysctl", "-n", KEY], capture_output=True, text=True, check=True).stdout.strip()


def sysctl_set(v: str) -> None:
    subprocess.run(["sudo", "-n", "sysctl", "-w", f"{KEY}={v}"], check=True, capture_output=True)
    assert sysctl_get() == v, "sysctl readback mismatch"
    log.info("%s = %s", KEY, v)


def proc_stat() -> dict[str, list[int]]:
    out = {}
    for ln in Path("/proc/stat").read_text().splitlines():
        if ln.startswith("cpu"):
            f = ln.split()
            out[f[0]] = [int(x) for x in f[1:9]]  # user nice system idle iowait irq softirq steal
    return out


def task_ticks(pid: int) -> dict[str, int]:
    """utime+stime ticks per thread name:tid of a process."""
    out = {}
    for t in Path(f"/proc/{pid}/task").iterdir():
        try:
            f = (t / "stat").read_text().rsplit(")", 1)[1].split()
            out[t.name] = int(f[11]) + int(f[12])
        except (OSError, IndexError):
            pass
    return out


def ksoftirqd_ticks() -> int:
    tot = 0
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                if (p / "comm").read_text().startswith("ksoftirqd/"):
                    f = (p / "stat").read_text().rsplit(")", 1)[1].split()
                    tot += int(f[11]) + int(f[12])
            except OSError:
                pass
    return tot


def txb() -> int:
    return int(Path(f"/sys/class/net/{rc.S_IF}/statistics/tx_bytes").read_text())


def snap(pid: int | None) -> dict:
    return {"t": time.monotonic(), "stat": proc_stat(), "ks": ksoftirqd_ticks(), "tx": txb(),
            "task": task_ticks(pid) if pid else {}}


def cpu_report(a: dict, b: dict) -> dict:
    dt = b["t"] - a["t"]
    names = ("usr", "nice", "sys", "idle", "iow", "irq", "soft", "steal")

    def pct(cpu: str) -> dict:
        d = [y - x for x, y in zip(a["stat"][cpu], b["stat"][cpu])]
        tot = sum(d) or 1
        r = {n: 100 * v / tot for n, v in zip(names, d)}
        r["busy"] = 100 - r["idle"] - r["iow"]
        return r

    allc = pct("cpu")
    cores = {c: pct(c) for c in a["stat"] if c != "cpu"}
    worst = max(cores, key=lambda c: cores[c]["busy"])
    gb = (b["tx"] - a["tx"]) / 1e9
    gbit_s = (b["tx"] - a["tx"]) * 8 / dt / 1e9
    busy_core_s = allc["busy"] / 100 * NCPU * dt
    th = {k: (b["task"].get(k, 0) - a["task"].get(k, 0)) / TCK / dt * 100 for k in b["task"]}
    top_tid = max(th, key=th.get) if th else None
    return {
        "dt": dt, "gbit_s": gbit_s, "busy_pct": allc["busy"], "usr_pct": allc["usr"], "sys_pct": allc["sys"],
        "soft_pct": allc["soft"], "irq_pct": allc["irq"], "busiest_core": worst, "busiest_pct": cores[worst]["busy"],
        "busiest_soft_pct": cores[worst]["soft"], "iperf_thread_pct": th.get(top_tid, 0) if top_tid else None,
        "iperf_threads_sum_pct": sum(th.values()), "ksoftirqd_pct": (b["ks"] - a["ks"]) / TCK / dt * 100,
        "cpu_s_per_GB": busy_core_s / gb if gb else None, "core_pct_per_gbit": allc["busy"] * NCPU / gbit_s if gbit_s else None,
    }


def one_run(parallel: int) -> dict:
    srv = subprocess.Popen(["iperf3", "-s", "-1", "-p", str(rc.PORT), "-B", rc.S_IP, "--bind-dev", rc.S_IF],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    snaps: dict[str, dict] = {}
    t0 = time.monotonic()

    def sampler() -> None:
        for key, at in (("a", WIN_START), ("b", WIN_END)):
            threading.Event().wait(max(0.0, t0 + at - time.monotonic()))
            snaps[key] = snap(srv.pid)

    th = threading.Thread(target=sampler)
    th.start()
    try:
        cmd = f"iperf3 -c {rc.S_IP} -p {rc.PORT} -B {rc.WOOMERA} --bind-dev {rc.W_IF} -t {rc.SECS} -J -P {parallel} -O {rc.OMIT} -R"
        j = json.loads(rc.sh(rc.WOOMERA, cmd, rc.SECS + rc.OMIT + rc.SLACK))
    finally:
        th.join()
        srv.kill()
        srv.wait()
    e = j["end"]
    r = cpu_report(snaps["a"], snaps["b"])
    r.update(mbps=e["sum_received"]["bits_per_second"] / 1e6, retr=e["sum_sent"].get("retransmits"),
             cpu_woomera=e["cpu_utilization_percent"]["host_total"], P=parallel)
    return r


def idle_baseline() -> dict:
    a = snap(None)
    threading.Event().wait(3.0)  # 3 s idle reference per block: background load on Selwyn
    return cpu_report(a, snap(None))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    orig = sysctl_get()
    log.info("original %s; order %s; final %s; %d CPUs", orig, ORDER, FINAL, NCPU)
    if not a.run:
        return 0
    subprocess.run(["ping", "-c", "2", "-W", "1", rc.WOOMERA], check=True, capture_output=True)
    assert Path(f"/sys/class/net/{rc.S_IF}/carrier").read_text().strip() == "1", "enp8s0 no carrier"
    res = {"start": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "ncpu": NCPU, "orig": orig, "blocks": []}
    out = LOGS / f"retr_cpu_ab-{time.strftime('%Y%m%d-%H%M%S')}.json"
    try:
        for i, v in enumerate(ORDER):
            sysctl_set(v)
            blk = {"idx": i, "val": v, "idle": idle_baseline(), "runs": []}
            res["blocks"].append(blk)
            for p in (1, 2):
                for n in range(a.runs):
                    r = one_run(p)
                    blk["runs"].append(r)
                    log.info("blk%d val=%s P%d run%d %.0f Mbit/s retr=%s busy=%.1f%% max=%s %.1f%% soft=%.1f%% iperf=%.0f%% ksoftirqd=%.1f%% wcpu=%.1f",
                             i, v, p, n + 1, r["mbps"], r["retr"], r["busy_pct"], r["busiest_core"], r["busiest_pct"],
                             r["soft_pct"], r["iperf_thread_pct"] or 0, r["ksoftirqd_pct"], r["cpu_woomera"])
                    out.write_text(json.dumps(res, indent=1))
    finally:
        sysctl_set(FINAL)
        res["final_readback"] = sysctl_get()
        out.write_text(json.dumps(res, indent=1))
        log.info("final readback %s; wrote %s", res["final_readback"], out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
