#!/usr/bin/env python3
"""vcc_watch — 10 ms SFP Vcc (3.3 V cage rail) sampling on a switch via scripts/tools/vccsample.c (#186).

- Builds tmp/vccsample if missing (`build_fastsample.py vccsample`), copies it to /tmp on the box, runs it over ssh.
- Box prints one summary line per second (sweeps, late ticks, slowest sweep, per-cage min/max/changes) + DIP lines.
- Loss: no line for LOSS_S = unit down or ssh dropped; logged, run fails.
- Log: tmp/logs/vcc_watch_<ip>.log
"""

from __future__ import annotations

import argparse
import re
import select
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from stress_protection import Policy, Unsafe, check_fast_voltage

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "tmp" / "vccsample"
LOSS_S = 10  # box prints every 1 s; under full CPU load a sweep stretches past a second (#186 docs/SW1-PANICS.md)
SSH = ["ssh", "-o", "ConnectTimeout=3", "-o", "ServerAliveInterval=2", "-o", "BatchMode=yes"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("ip")
    ap.add_argument("--secs", type=int, default=60)
    ap.add_argument("--period-ms", type=int, default=10)
    ap.add_argument("--dip-mv", type=int, default=30, help="dip = sample this far below the previous second's mean")
    ap.add_argument("--slow", default="p1", help="cages read once per second (10G-T module: ~9 ms per read)")
    ap.add_argument("--policy", help="enforce absolute supply limits, in addition to logging relative dips")
    ap.add_argument("--run-token", help="supervisor-owned remote process group and unique uploaded binary")
    ap.add_argument("--ready-file", help="supervisor handshake after a valid complete voltage summary")
    a = ap.parse_args()
    policy = Policy.load(a.policy) if a.policy else None
    if policy and policy.target != a.ip:
        ap.error("policy target mismatch")
    if a.run_token and not re.fullmatch(r"stress-all-[0-9a-f]{32}", a.run_token):
        ap.error("invalid run token")
    if not re.fullmatch(r"p[1-8](,p[1-8])*", a.slow) or min(a.secs, a.period_ms, a.dip_mv) <= 0:
        ap.error("invalid sampling arguments")
    remote_bin = f"/tmp/{a.run_token}-vccsample" if a.run_token else "/tmp/vccsample"
    log_path = ROOT / "tmp" / "logs" / f"vcc_watch_{a.ip}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("a")

    def out(msg: str) -> None:
        line = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {msg}"
        print(line, flush=True)
        log.write(line + "\n")
        log.flush()

    if not BIN.exists() and subprocess.call([sys.executable, str(ROOT / "scripts" / "build_fastsample.py"), "vccsample"]):
        out("FAIL: build of tmp/vccsample")
        return 2
    if subprocess.call(["scp", "-O", "-q", str(BIN), f"root@{a.ip}:{remote_bin}"]):
        out("FAIL: copy to the box")
        return 2
    out(f"start {a.ip}: period {a.period_ms} ms, {a.secs} s, dip {a.dip_mv} mV, slow {a.slow}")
    cmd = f"{remote_bin} {a.period_ms} {a.secs} {a.dip_mv} {a.slow}"
    if a.run_token:
        from stress_all import owned_command
        cmd = owned_command(a.run_token, "vcc", cmd)
    p = subprocess.Popen([*SSH, f"root@{a.ip}", cmd],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    dips = late = sweeps = valid_summaries = 0
    while True:
        r, _, _ = select.select([p.stdout], [], [], LOSS_S)
        if not r:
            out(f"LOSS: no line for {LOSS_S} s: box down or ssh dropped")
            p.kill()
            return 2
        line = p.stdout.readline()
        if not line:
            break
        line = line.rstrip()
        out(line)
        dips += line.startswith("DIP")
        if line.startswith("DIP ") and policy:
            try:
                check_fast_voltage(line, policy)
            except Unsafe as ex:
                out(f"STOP: {ex}; modules remain powered; physical module removal required")
                p.kill()
                p.wait()
                return 2
        if line.startswith("S "):
            try:
                if policy and check_fast_voltage(line, policy):
                    valid_summaries += 1
                    if a.ready_file:
                        Path(a.ready_file).write_text("ready\n")
            except Unsafe as ex:
                out(f"STOP: {ex}; modules remain powered; physical module removal required")
                p.kill()
                p.wait()
                return 2
            f = dict(kv.split("=", 1) for kv in line.split()[1:5])
            sweeps += int(f["n"])
            late += int(f["late"])
    rc = p.wait()
    out(f"done rc {rc}: {sweeps} sweeps, {late} late, {dips} dips")
    return (2 if rc or not valid_summaries else 0) if policy else (1 if dips else (2 if rc else 0))


if __name__ == "__main__":
    sys.exit(main())
