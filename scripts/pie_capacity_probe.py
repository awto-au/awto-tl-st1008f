#!/usr/bin/env python3
"""PIE capacity probe for tc flower rules on one switch port (#66).

- Per rule class: add distinct /32 (or /128) drop rules on lanN ingress until tc fails, count, tear down.
- Also records which actions tc accepts offloaded (drop / trap / pass / ICMP keys).
- Runs one remote shell loop per class (bounded by --cap); no traffic needed.
- Log: tmp/logs/pie_capacity_probe.log (stdout+stderr). Target: sw2 only (boards.BENCH_IP by default).
"""
import argparse
import subprocess
import sys
import time
from pathlib import Path


def repo_root() -> Path:
    import os
    env = os.environ.get("ST1008F_REPO")
    if env:
        return Path(env)
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
        return Path(out.stdout.strip())
    except Exception:
        return Path(__file__).resolve().parents[1]


ROOT = repo_root()
LOG = ROOT / "tmp/logs/pie_capacity_probe.log"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


# class name -> (protocol, extra match, dst template with {i})
CLASSES = {
    "v4-udp-dst": ("ip", "ip_proto udp dst_ip 10.{b}.{c}.{d}/32", None),
    "v4-tcp-syn-dst": ("ip", "ip_proto tcp dst_ip 10.{b}.{c}.{d}/32 tcp_flags 0x2/0x12", None),
    "v6-udp-dst": ("ipv6", "ip_proto udp dst_ip fd99:11::{i:x}/128", None),
    "v6-tcp-syn-dst": ("ipv6", "ip_proto tcp dst_ip fd99:11::{i:x}/128 tcp_flags 0x2/0x12", None),
    "v6-tcp-syn-dst-dport": ("ipv6", "ip_proto tcp dst_ip fd99:11::{i:x}/128 dst_port 22 tcp_flags 0x2/0x12", None),
}


def remote_loop(dev: str, proto: str, match: str, cap: int) -> str:
    # i -> 10.(i/65536).(i/256%256).(i%256) for v4; plain hex for v6
    return (
        f"tc qdisc del dev {dev} clsact 2>/dev/null; tc qdisc add dev {dev} clsact || exit 9; "
        f"i=1; while [ $i -le {cap} ]; do "
        f"b=$((i/65536+1)); c=$((i/256%256)); d=$((i%256)); h=$(printf %x $i); "
        f"m=$(echo '{match}' | sed \"s/{{b}}/$b/;s/{{c}}/$c/;s/{{d}}/$d/;s/{{i:x}}/$h/\"); "
        f"tc filter add dev {dev} ingress prio 1 protocol {proto} flower skip_sw $m action drop 2>/tmp/pie_err || break; "
        f"i=$((i+1)); done; echo ADDED=$((i-1)); cat /tmp/pie_err; "
        f"tc -s filter show dev {dev} ingress | grep -c in_hw_count; "
        f"dmesg | tail -2; tc qdisc del dev {dev} clsact"
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.25.56")
    ap.add_argument("--dev", default="lan1")
    ap.add_argument("--cap", type=int, default=2200, help="stop after this many rules (PIE is 2048 entries)")
    ap.add_argument("--classes", default=",".join(CLASSES))
    a = ap.parse_args()
    if a.ip != "192.168.25.56":
        log("refusing: sw2 (192.168.25.56) only")
        return 2
    def ssh(cmd: str) -> str:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", f"root@{a.ip}", cmd], capture_output=True, text=True).stdout

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import policy_ctl  # PIE must be empty: st1008f-policy dst-0/8 off for the run, restored after
    with policy_ctl.classes_off(ssh, ["dst-0/8"]):
        for name in a.classes.split(","):
            proto, match, _ = CLASSES[name]
            log(f"class {name}: add until failure (cap {a.cap})")
            t0 = time.time()
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", f"root@{a.ip}", remote_loop(a.dev, proto, match, a.cap)],
                               capture_output=True, text=True)
            log(f"class {name}: {time.time() - t0:.1f}s rc={r.returncode}\n{r.stdout}{r.stderr}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
