#!/usr/bin/env python3
"""txbycpu_repro — #158 slice 1: tx_by_cpu reclaim reproduction on the bench unit (docs/NAT.md).

- Sets zc=0, threaded NAPI split, tx_by_cpu=K on sw2; `taskset 2 iperf3 -c <host>` on sw2 (xmit on CPU1 = ring 1).
- Samples rteth/rxq tx0/tx1_pending + foreign_reclaims every 1 s; prints max pending per ring, final counters, rate.
- Always restores tx_by_cpu=0, zc=1, napi_thread/pin off. Bench unit only. Log tmp/logs/txbycpu_repro.log.
Usage: txbycpu_repro.py --tx-by-cpu 0|1 [--secs 20]
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/txbycpu_repro.log"
PEER = "192.168.25.30"  # Selwyn, behind sw2 lan8 (boards.BENCH_NIC_MAC)
SSH = ["ssh", "-q", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes", f"root@{BENCH_IP}"]
P = "/sys/module/rtl838x_eth/parameters"
RXQ = "/sys/kernel/debug/rteth/rxq"


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sw(cmd, tmo=10):
    try:
        return subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=tmo).stdout
    except subprocess.TimeoutExpired:
        return ""


def counters():
    t = sw(f"grep -E 'tx[01]_pending|foreign_reclaims' {RXQ}")
    m = re.findall(r"tx(\d)_pending (\d+) foreign_reclaims (\d+)", t)
    return {k: (int(p), int(f)) for k, p, f in m}


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tx-by-cpu", type=int, choices=[0, 1], required=True)
    ap.add_argument("--secs", type=int, default=20)
    a = ap.parse_args()
    srv = subprocess.Popen(["iperf3", "-s", "-1", "-B", PEER, "-p", "5299"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        sw(f"echo 0 > {P}/zc; echo {a.tx_by_cpu} > {P}/tx_by_cpu")
        subprocess.run([sys.executable, str(ROOT / "scripts/nat_knobs.py"), "set", "napi_thread=on", "napi_pin=split"],
                       capture_output=True, timeout=60)
        log(f"tx_by_cpu={sw(f'cat {P}/tx_by_cpu').strip()} zc={sw(f'cat {P}/zc').strip()} before {counters()}")
        it = subprocess.Popen(SSH + [f"taskset 2 iperf3 -c {PEER} -p 5299 -t {a.secs} -J"], stdout=subprocess.PIPE, text=True)
        mx = {"0": 0, "1": 0}
        t0 = time.time()
        while it.poll() is None and time.time() - t0 < a.secs + 15:  # run + 15 s connect/teardown margin
            for k, (p, _) in counters().items():
                mx[k] = max(mx[k], p)
            time.sleep(1)  # 1 s sampling (spec)
        out = it.communicate(timeout=5)[0] if it.poll() is None else it.stdout.read()
        try:
            j = json.loads(out)
            mbit = j["end"]["sum_sent"]["bits_per_second"] / 1e6
            ret = j["end"]["sum_sent"].get("retransmits")
        except (ValueError, KeyError):
            mbit, ret = -1, None
        log(f"RESULT tx_by_cpu={a.tx_by_cpu}: {mbit:.0f} Mbit/s retr {ret}; max pending ring0 {mx['0']} ring1 {mx['1']}; after {counters()}")
        log("dmesg ring busy lines: " + sw("dmesg | grep -ci 'ring.*busy'").strip())
    finally:
        sw(f"echo 0 > {P}/tx_by_cpu; echo 1 > {P}/zc")
        subprocess.run([sys.executable, str(ROOT / "scripts/nat_knobs.py"), "set", "napi_thread=off", "napi_pin=free"],
                       capture_output=True, timeout=60)
        srv.terminate()


if __name__ == "__main__":
    main()
