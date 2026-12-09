#!/usr/bin/env python3
"""Fetch the switches' syslog day files from the lizard sink (#115) into tmp/syslog/<ip>/.

  python scripts/syslog_fetch.py [--ip A.B.C.D]    # log: tmp/logs/syslog_fetch.log
Read-only on lizard: `sudo tar` of /var/log/awto-syslog over ssh.
"""
import argparse
import io
import subprocess
import sys
import tarfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import syslog_sink as S  # noqa: E402

TAR_S = 60  # 30 d x 50 MB cap x 2 senders = 3 GB worst case on 1 Gbit ~ 25 s; x2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ip", action="append", help="sender IP (default: every dir)")
    args = ap.parse_args()
    out_root = S.ROOT / "tmp" / "syslog"
    log = S.ROOT / "tmp" / "logs" / "syslog_fetch.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)
    paths = args.ip or ["."]
    r = subprocess.run([*S.SSH, S.SINK_SSH, f"sudo tar -C {S.SINK_DIR} -cf - {' '.join(paths)}"],
                       capture_output=True, timeout=TAR_S)
    if r.returncode:
        raise SystemExit(f"FAIL tar on {S.SINK_SSH}: rc {r.returncode} {r.stderr.decode()[:200]}")
    with tarfile.open(fileobj=io.BytesIO(r.stdout)) as tf:
        tf.extractall(out_root, filter="data")
        n = len([m for m in tf.getmembers() if m.isfile()])
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} fetched {n} files, {len(r.stdout)} B -> {out_root}"
    print(line)
    with log.open("a") as fh:
        fh.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
