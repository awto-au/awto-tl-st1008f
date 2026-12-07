#!/usr/bin/env python3
"""c158_soak — #158 zc + flowtable NAT TCP P4: integrity and soak on the bench unit (docs/NAT.md).

- nat-bench setup, mode nat-ft, zc=1; per direction: `nat_bench run --secs N -P 4 [--reverse]`, tcpdump of 20 frames at natwan
  (checksum flags), zc/ring counters before/after, iperf bytes at both ends (row bytes_tx/bytes_rx), eth errors, dmesg busy lines.
- Always sets zc back to 1 and tears the bench down. Log tmp/logs/c158_soak.log. Bench unit only.
Usage: NAT_SW_PORT=lan8 c158_soak.py [--secs 60]
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402
import zc_bench as zb  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/c158_soak.log"


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def nbrun(*args, tmo=300):
    r = subprocess.run([sys.executable, str(ROOT / "scripts/nat_bench.py"), *args], capture_output=True, text=True, timeout=tmo, cwd=ROOT)
    return r.returncode, r.stdout + r.stderr


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--secs", type=int, default=60)
    ap.add_argument("--mode", default="nat-ft", help="nat-ft (static rule pair feeds zc) or nat-hw (flowtable flags offload feeds zc, #205)")
    a = ap.parse_args()
    nbrun("setup", tmo=120)
    nbrun("mode", a.mode)
    try:
        nb.sw(f"echo 1 > {zb.P}/zc")
        for rev in (False, True):
            z0 = zb.zc()
            dm0 = nb.sw("dmesg | grep -ci 'ring.*busy\\|oops\\|BUG:'", check=False).strip()
            tcp = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", nb.NS_WAN, "tcpdump", "-n", "-vv", "-Q", "in", "-c", "20", "-i",
                                    f"{nb.HOST_NIC}.{nb.WAN_VID}", "tcp"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            rc, out = nbrun("run", "--secs", str(a.secs), "-P", "4", *(["--reverse"] if rev else []), tmo=a.secs + 120)
            try:
                dump = tcp.communicate(timeout=a.secs + 30)[0]
            except subprocess.TimeoutExpired:
                tcp.kill()
                dump = tcp.communicate()[0]
            z1 = zb.zc()
            res = [ln for ln in out.splitlines() if "RESULT" in ln]
            bad = len(re.findall(r"cksum 0x[0-9a-f]+ \(incorrect", dump))
            ok = len(re.findall(r"cksum 0x[0-9a-f]+ \(correct\)", dump))
            d = {k: z1[k] - z0[k] for k in z1 if k in z0 and k in ("zc_fwd", "zc_miss", "zc_busy", "zc_flowtable_fwd")}
            log(f"{'rev' if rev else 'fwd'} {a.secs} s: rc {rc}; {res[-1][:200] if res else out[-200:]}")
            log(f"  zc delta {d}; zc_flows {z1.get('zc_flows')}; tcpdump cksum correct {ok} incorrect {bad}; dmesg busy/oops lines before {dm0} after "
                f"{nb.sw(chr(100) + 'mesg | grep -ci \"ring.*busy\\|oops\\|BUG:\"', check=False).strip()}")
            jl = (ROOT / "tmp/logs/nat_bench.jsonl").read_text().splitlines()[-1]
            m = re.search(r'"bytes_tx": (\d+), "bytes_rx": (\d+)', jl)
            log(f"  iperf bytes tx {m[1] if m else '?'} rx {m[2] if m else '?'}; pending {nb.sw('grep -E tx[01]_pending /sys/kernel/debug/rteth/rxq').strip()}")
    finally:
        nb.sw(f"echo 1 > {zb.P}/zc", check=False)
        nbrun("teardown", tmo=60)


if __name__ == "__main__":
    main()
