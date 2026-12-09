#!/usr/bin/env python3
"""openwrt_syslog — send a running OpenWrt's log to the lizard syslog sink over SSH (#115, docs/SYSLOG.md).

- Sets `system.@system[0].log_ip/log_port/log_proto` (persistent, uci commit), restarts `log`,
  sends a tagged test line, PASS when the token appears in the sink's day file for this sender IP.
- Any unit (NET_MANAGE): config only, no power/console/flash. Log: tmp/logs/openwrt_syslog.log
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import BENCH_IP  # noqa: E402
import syslog_sink as S  # noqa: E402

LOG = S.ROOT / "tmp/logs/openwrt_syslog.log"
CMD_S = 20      # uci + log restart on the switch < 2 s; x10 for a loaded box
ARRIVE_S = 15   # forwarder reconnect <= ~5 s observed on sw1 + write < 1 s; x3; poll 1/s


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ssh(ip: str, cmd: str) -> str:
    r = subprocess.run([*S.SSH, "-o", "StrictHostKeyChecking=accept-new", f"root@{ip}", cmd],
                       capture_output=True, text=True, timeout=CMD_S)
    if r.returncode:
        raise SystemExit(f"FAIL ssh {cmd[:50]!r}: rc {r.returncode} {r.stderr.strip()[:200]}")
    return r.stdout


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ip", default=BENCH_IP)
    a = ap.parse_args()
    rcv = S.sink_ip()
    host = ssh(a.ip, "uci get system.@system[0].hostname").strip()
    ssh(a.ip, f"uci set system.@system[0].log_ip='{rcv}'; uci set system.@system[0].log_port='{S.PORT}'; "
              f"uci set system.@system[0].log_proto='{S.PROTO}'; uci commit system; /etc/init.d/log restart")
    tag = f"st1008f-syslog-test-{int(time.time())}"
    log(f"{a.ip} ({host}): log_ip {rcv}:{S.PORT}/{S.PROTO} set, test line {tag}")
    t0 = time.monotonic()
    while time.monotonic() - t0 < ARRIVE_S:
        # resend each pass: the forwarder only ships lines logged after it reconnects (slow on a busy unit)
        ssh(a.ip, f"logger -t st1008f-syslog '{tag} from {a.ip}'")
        day = S.sink("date +%F").strip()  # file day = sink clock (local)
        path = S.day_file(a.ip, day)
        if S.token_in(S.sink(f"sudo grep -s {tag} {path}", ok=(0, 1, 2)), tag):  # rc 1 no match, 2 file not yet created
            log(f"PASS: {tag} in {S.SINK_SSH}:{path} ({time.monotonic() - t0:.1f} s)")
            return 0
        time.sleep(1)  # poll interval: the write lands < 1 s after the send
    log(f"FAIL: {tag} not in {S.SINK_SSH}:{path} after {ARRIVE_S} s")
    return 1


if __name__ == "__main__":
    sys.exit(main())
