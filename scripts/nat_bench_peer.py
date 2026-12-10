#!/usr/bin/env python3
"""nat_bench_peer: routed iperf3 selwyn natlan (VLAN 991 on sw2 lan4) -> sw2 CPU routing -> house-LAN peer (#190).

Peer = lizard (1G, default) or woomera (10G, `--peer woomera`, root@, bound to its 10G NIC). `--offload` adds an
ASIC-offloaded set (l3_onlink=1; params restored to 0 at exit). Changes, all restored at exit: nat_bench setup + `mode route`, one route on the peer
(10.99.1.0/24 via the bench unit), one iperf3 server on the peer. One run per direction, -P4 -t10.
Log: tmp/logs/nat_bench_peer.log (+ nat_bench.log / nat_bench.jsonl rows).
"""
import argparse
import json
import subprocess
import sys
import time

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import nat_bench as nb  # noqa: E402

PEERS = {  # name: (ssh target, ip, route dev or None, sudo prefix)
    "lizard": ("lizard", "192.168.25.11", None, "sudo -n "),
    "woomera": ("root@192.168.25.41", "192.168.25.41", "enp0s2", ""),  # sw2 lan6 (cabling_map 2026-12-10)
}
PEER_TABLE = {"woomera": 102}  # `ip rule from 192.168.25.41 lookup 102` sends replies to the router unless the route is in it
PEER, PEER_IP, PEER_DEV, SUDO = PEERS["lizard"]
SECS, STREAMS = 10, 4
MODE = "cpu"  # label for the nat_bench row: cpu | asic
SSH_TMO = 15  # ssh login + one command ~0.5 s; 15 s = 30x is generous only because the peer is a desktop; expiry raises


def peer(cmd: str, check: bool = True, tmo: float = SSH_TMO) -> str:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", PEER, cmd],
                       capture_output=True, text=True, timeout=tmo)
    if check and r.returncode:
        raise SystemExit(f"peer cmd failed ({r.returncode}): {cmd}\n{r.stderr.strip()}")
    return r.stdout


def one_run(reverse: bool) -> dict:
    tmo = int((SECS + 2) * 1.25) + 5  # 2 s omit, 1.25x, connect (as nat_bench.iperf)
    srv = subprocess.Popen(["ssh", "-o", "BatchMode=yes", PEER, f"timeout {tmo + 5} iperf3 -s -1 -B {PEER_IP}"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    cli = ["nice", "-n", "19", "ip", "netns", "exec", nb.NS_LAN, "iperf3", "-c", PEER_IP, "-t", str(SECS),
           "-P", str(STREAMS), "-J", "-O", "2"] + (["-R"] if reverse else [])
    a = nb.snap()
    try:
        time.sleep(1.0)  # remote iperf3 bind after ssh login; client would otherwise race it
        if srv.poll() is not None:
            raise SystemExit(f"peer iperf3 exited early: {srv.communicate()[1].strip()}")
        r = nb.host_run(cli, timeout=tmo)
    finally:
        try:
            srv.communicate(timeout=tmo + 5)
        except subprocess.TimeoutExpired:
            srv.kill()
            srv.wait()
    b = nb.snap()
    res = json.loads(r.stdout)
    if "error" in res:
        raise SystemExit(f"iperf3 error: {res['error']}")
    return nb.summarize(f"peer-{PEER}-{MODE}-{'rev' if reverse else 'fwd'}-P{STREAMS}", res, a, b, None)


def set_l3(v: int) -> None:
    global MODE
    MODE = "asic" if v else "cpu"
    nb.sw(f"echo {v} > {nb.L3_PARAMS}/l3_onlink")


def main() -> int:
    global PEER, PEER_IP, PEER_DEV, SUDO
    ap = argparse.ArgumentParser()
    ap.add_argument("--peer", choices=PEERS, default="lizard")
    ap.add_argument("--offload", action="store_true", help="also run with l3_onlink=1 after the CPU-path set")
    args = ap.parse_args()
    PEER, PEER_IP, PEER_DEV, SUDO = PEERS[args.peer]
    nb.log(f"=== nat_bench_peer {args.peer} ===")
    nb.log(f"selwyn load1 {open('/proc/loadavg').read().split()[0]}; sw2 {nb.sw('uname -r; st1008f-slot').split()}")
    rc = nb.setup()
    if rc:
        return rc
    route_added = False
    tbl = ""
    try:
        nb.set_mode("route")
        dev = f" dev {PEER_DEV}" if PEER_DEV else ""
        tbl = f" table {PEER_TABLE[args.peer]}" if args.peer in PEER_TABLE else ""
        peer(f"{SUDO}ip route replace 10.99.1.0/24 via {nb.SW_IP}{dev}")
        if tbl:
            peer(f"{SUDO}ip route replace 10.99.1.0/24 via {nb.SW_IP}{dev}{tbl}")
        route_added = True
        nb.log("peer route: " + peer("ip route get 10.99.1.2").strip())
        ping = nb.host(["ip", "netns", "exec", nb.NS_LAN, "ping", "-c", "3", "-W", "1", PEER_IP], check=False, timeout=8)
        nb.log("ping natlan -> peer: " + " | ".join(ln for ln in ping.splitlines() if "ttl=" in ln or "loss" in ln))
        nb.log("l3 params: " + nb.sw(f"head {nb.L3_PARAMS}/l3_*").replace("\n", " "))
        for rev in (False, True):
            one_run(rev)
        if args.offload:
            set_l3(1)
            time.sleep(12)  # two 5 s driver polls: host rows for both /32 neighbours (doc: one more poll after l3_onlink=1)
            nb.host(["ip", "netns", "exec", nb.NS_LAN, "ping", "-c", "2", "-W", "1", PEER_IP], check=False, timeout=8)
            nb.log("l3 params: " + nb.sw(f"head {nb.L3_PARAMS}/l3_*").replace("\n", " "))
            nb.routes()
            for rev in (False, True):
                one_run(rev)
    finally:
        if args.offload:
            set_l3(0)
        if route_added:
            peer(f"{SUDO}ip route del 10.99.1.0/24", check=False)
            if tbl:
                peer(f"{SUDO}ip route del 10.99.1.0/24{tbl}", check=False)
        nb.teardown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
