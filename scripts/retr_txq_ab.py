#!/usr/bin/env python3
"""Speed + sender CPU of 1 vs 16 TX queues on Selwyn enp8s0 (#199), reuses retr_cpu_ab.py sampling.

  scripts/retr_txq_ab.py                # dry run: prints plan
  scripts/retr_txq_ab.py --run
  scripts/retr_txq_ab.py --report [json]

- Variable: `ethtool -L enp8s0 tx N`, order 16, 1, 16, 1; net.core.txq_reselection_ms stays 0 (asserted).
- Cases per block: TCP -P1/-P4/-P8 -R 15 s x3; UDP -R -b 0 -l 64/1400 -P4/-P8 10 s x3 (omit 2 s). Selwyn sends.
- CPU window = t0+3.5 s .. t0+secs+1 s; per-queue tx<N>_packets from `ethtool -S` around each run.
- Limits: client ssh = secs + 2 omit + 8 slack s; link wait after -L = ping 1 s x 15 tries (renegotiation < 5 s).
- Ends with `ethtool -L tx 16` read back via `ethtool -l`; sysctl read back; output tmp/logs/retr_txq_ab-<stamp>.json.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics as st
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retr_cpu_ab as ca  # noqa: E402
import retr_capture as rc  # noqa: E402

LOGS, log = rc.LOGS, ca.log
ORDER = (16, 1, 16, 1)
CASES = [("tcp", 1, 0), ("tcp", 4, 0), ("tcp", 8, 0), ("udp", 4, 64), ("udp", 8, 64), ("udp", 4, 1400), ("udp", 8, 1400)]
TCP_S, UDP_S = 15, 10


def queues_set(n: int) -> None:
    subprocess.run(["sudo", "-n", "ethtool", "-L", rc.S_IF, "tx", str(n)], check=True, capture_output=True)
    for _ in range(15):  # ring realloc drops the link briefly; wait for ping
        if subprocess.run(["ping", "-c", "1", "-W", "1", rc.WOOMERA], capture_output=True).returncode == 0:
            break
        threading.Event().wait(1.0)
    else:
        raise RuntimeError("woomera unreachable after ethtool -L")
    out = subprocess.run(["ethtool", "-l", rc.S_IF], capture_output=True, text=True, check=True).stdout
    cur = out.split("Current hardware settings:")[1]
    assert re.search(rf"TX:\s+{n}\b", cur), f"readback mismatch: {cur}"
    log.info("tx queues = %d", n)


def qpk() -> dict[str, int]:
    out = subprocess.run(["ethtool", "-S", rc.S_IF], capture_output=True, text=True, check=True).stdout
    return {m.group(1): int(m.group(2)) for m in re.finditer(r"^\s*(tx\d+_packets):\s+(\d+)", out, re.M)}


def txp() -> int:
    return int(Path(f"/sys/class/net/{rc.S_IF}/statistics/tx_packets").read_text())


def one_run(proto: str, P: int, ln: int) -> dict:
    secs = TCP_S if proto == "tcp" else UDP_S
    srv = subprocess.Popen(["iperf3", "-s", "-1", "-p", str(rc.PORT), "-B", rc.S_IP, "--bind-dev", rc.S_IF],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    snaps: dict = {}
    t0 = time.monotonic()

    def sampler() -> None:
        for key, at in (("a", ca.WIN_START), ("b", secs + 1.0)):
            threading.Event().wait(max(0.0, t0 + at - time.monotonic()))
            snaps[key] = ca.snap(srv.pid)
            snaps[key]["pk"] = txp()
            snaps[key]["q"] = qpk()

    th = threading.Thread(target=sampler)
    th.start()
    try:
        extra = "" if proto == "tcp" else f" -u -b 0 -l {ln}"
        cmd = (f"iperf3 -c {rc.S_IP} -p {rc.PORT} -B {rc.WOOMERA} --bind-dev {rc.W_IF} -t {secs} -J -P {P} "
               f"-O {rc.OMIT} -R{extra}")
        j = json.loads(rc.sh(rc.WOOMERA, cmd, secs + rc.OMIT + rc.SLACK))
    finally:
        th.join()
        srv.kill()
        srv.wait()
    e = j["end"]
    r = ca.cpu_report(snaps["a"], snaps["b"])
    dq = {k: snaps["b"]["q"][k] - snaps["a"]["q"].get(k, 0) for k in snaps["b"]["q"]}
    tot = sum(dq.values()) or 1
    r["kpps"] = (snaps["b"]["pk"] - snaps["a"]["pk"]) / r["dt"] / 1e3
    r["queues_gt1pct"] = sum(1 for v in dq.values() if v / tot > 0.01)
    r["queues_nonzero"] = sum(1 for v in dq.values() if v)
    if proto == "tcp":
        r.update(mbps=e["sum_received"]["bits_per_second"] / 1e6, retr=e["sum_sent"].get("retransmits"))
    else:
        s = e["sum"]
        r.update(mbps=s["bits_per_second"] / 1e6, retr=None, lost_pct=s.get("lost_percent"))
    r.update(cpu_woomera=e["cpu_utilization_percent"]["host_total"], proto=proto, P=P, len=ln, wmbps=r["gbit_s"] * 1e3)
    return r


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--report", nargs="?", const="")
    ap.add_argument("--runs", type=int, default=3)
    a = ap.parse_args()
    if a.report is not None:
        return report(Path(a.report) if a.report else sorted(LOGS.glob("retr_txq_ab-*.json"))[-1])
    log.info("txq plan order %s cases %s runs %d", ORDER, CASES, a.runs)
    if not a.run:
        return 0
    subprocess.run(["ping", "-c", "2", "-W", "1", rc.WOOMERA], check=True, capture_output=True)
    assert Path(f"/sys/class/net/{rc.S_IF}/carrier").read_text().strip() == "1", "enp8s0 no carrier"
    assert ca.sysctl_get() == "0", "txq_reselection_ms must be 0"
    res = {"start": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "ncpu": ca.NCPU, "blocks": []}
    out = LOGS / f"retr_txq_ab-{time.strftime('%Y%m%d-%H%M%S')}.json"
    try:
        for i, n in enumerate(ORDER):
            queues_set(n)
            blk = {"idx": i, "tx": n, "idle": ca.idle_baseline(), "runs": []}
            res["blocks"].append(blk)
            for proto, P, ln in CASES:
                for k in range(a.runs):
                    try:
                        r = one_run(proto, P, ln)
                    except Exception as ex:  # noqa: BLE001  record and continue; ping check follows
                        log.info("blk%d tx=%d %s P%d l%d run%d FAILED %r", i, n, proto, P, ln, k + 1, ex)
                        blk["runs"].append({"proto": proto, "P": P, "len": ln, "error": repr(ex)})
                        continue
                    blk["runs"].append(r)
                    log.info("blk%d tx=%d %s P%d l%d run%d %.0f Mbit/s %.0f kpps retr=%s busy=%.1f%% max=%.1f%% soft=%.1f%% q>1%%=%d wcpu=%.1f",
                             i, n, proto, P, ln, k + 1, r["mbps"], r["kpps"], r["retr"], r["busy_pct"], r["busiest_pct"],
                             r["soft_pct"], r["queues_gt1pct"], r["cpu_woomera"])
                    out.write_text(json.dumps(res, indent=1))
    finally:
        queues_set(16)
        res["final_tx"] = 16
        res["final_sysctl"] = ca.sysctl_get()
        out.write_text(json.dumps(res, indent=1))
        log.info("final tx 16, sysctl %s; wrote %s", res["final_sysctl"], out)
    return 0


def report(f: Path) -> int:
    d = json.loads(f.read_text())
    print(f"{f.name} final_tx={d.get('final_tx')} sysctl={d.get('final_sysctl')}")
    keys = [("mbps", 0), ("kpps", 0), ("retr", 0), ("busy_pct", 2), ("busiest_pct", 1), ("soft_pct", 2),
            ("cpu_s_per_GB", 3), ("cpu_woomera", 1), ("queues_gt1pct", 0)]
    print("case | blk tx | " + " | ".join(k for k, _ in keys) + " | n/err")
    for proto, P, ln in CASES:
        for b in d["blocks"]:
            rs = [r for r in b["runs"] if r["proto"] == proto and r["P"] == P and r["len"] == ln]
            ok = [r for r in rs if "error" not in r]
            cells = []
            for k, nd in keys:
                v = [r[k] for r in ok if r.get(k) is not None]
                cells.append(f"{st.mean(v):.{nd}f} ({min(v):.{nd}f}-{max(v):.{nd}f})" if v else "-")
            print(f"{proto}{P}{'/' + str(ln) if ln else ''} | {b['idx']} {b['tx']} | " + " | ".join(cells) + f" | {len(ok)}/{len(rs) - len(ok)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
