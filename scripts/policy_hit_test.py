#!/usr/bin/env python3
"""policy_hit_test: crafted-frame hit tests of the bogus-traffic policy registers on sw2 (#209, docs/BOGUS-TRAFFIC-POLICY.md).

- `atk`: baseline (ATK off) then ATK drop set on the generator port, 10 frames each of LAND, SYN+FIN, NULL, XMAS + control SYN.
  ATK_PRVNT_CTRL/ACT/PORT_EN saved, written, read back, restored in try/finally.
- `atk-service`: with `st1008f-policy` ATK classes on (no register writes by the test): 4 dropped, control passes; then `off` = all pass + registers 0, restored.
- `l3`: L3 exception controls in NAT mode (l3_default_v4=0): bad DIP/SIP/IP-header frames to the router MAC, no register writes.
- Generator = selwyn netns natlan (send) / natwan (receive) via `nat_bench.py setup` + `mode route`, NAT_SW_PORT default lan8.
- Evidence per phase: drop_counters delta (clear-on-read), ATK_PRVNT_STS, switch.991 rx / switch.992 tx, frames seen in natwan.
- Frames: stdlib AF_PACKET (no scapy); `_send`/`_recv` run as root inside the netns. Log: tmp/logs/policy_hit_test.log.
- Repo root: $ST1008F_REPO, else `git rev-parse --show-toplevel`, else file-relative. Target sw2 only.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

DPORT = 5201
SENTINEL = 49999
RECV_WAIT_S = 2  # natwan receive limit: CPU-routed delivery takes ms; 2 s after the last frame = sentinel lost (logged)
SYN, FIN, PSH, URG = 0x02, 0x01, 0x08, 0x20


def csum(b: bytes) -> int:
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack(f"!{len(b) // 2}H", b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def frame(dmac: bytes, smac: bytes, sip: str, dip: str, sport: int, flags: int, ttl: int = 64, bad_ip_csum: bool = False, seq: int = 1) -> bytes:
    s, d = socket.inet_aton(sip), socket.inet_aton(dip)
    tcp = struct.pack("!HHIIBBHHH", sport, DPORT, seq, 0, 5 << 4, flags, 8192, 0, 0)
    tcp = tcp[:16] + struct.pack("!H", csum(s + d + struct.pack("!BBH", 0, 6, len(tcp)) + tcp)) + tcp[18:]
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(tcp), sport, 0x4000, ttl, 6, 0, s, d)
    c = csum(ip) ^ (0xFFFF if bad_ip_csum else 0)
    ip = ip[:10] + struct.pack("!H", c) + ip[12:]
    return (dmac + smac + b"\x08\x00" + ip + tcp).ljust(60, b"\0")


def mac_bytes(m: str) -> bytes:
    return bytes(int(x, 16) for x in m.split(":"))


def send_main(iface: str, router_mac: str, specs: list[dict], count: int) -> None:
    """specs: {idx, sip, dip, flags, ttl, bad_csum}; sport = 40000 + idx*100 + i. Then one control SYN as sentinel."""
    sk = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
    sk.bind((iface, 0))
    smac = mac_bytes(open(f"/sys/class/net/{iface}/address").read().strip())
    dmac = mac_bytes(router_mac)
    for sp in specs:
        for i in range(count):
            sk.send(frame(dmac, smac, sp["sip"], sp["dip"], 40000 + sp["idx"] * 100 + i, sp["flags"], sp.get("ttl", 64), sp.get("bad_csum", False), sp.get("seq", 1)))
    sk.send(frame(dmac, smac, "10.99.1.2", "10.99.2.2", SENTINEL, SYN))
    print(json.dumps({"sent": len(specs) * count + 1}))


def recv_main(iface: str) -> None:
    sk = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
    sk.bind((iface, 0))
    sk.settimeout(RECV_WAIT_S)
    counts: dict[int, int] = {}
    print("READY", flush=True)
    lost = False
    while True:
        try:
            pkt, addr = sk.recvfrom(2048)
        except socket.timeout:
            lost = True
            break
        if addr[2] == 4 or pkt[12:14] != b"\x08\x00" or pkt[23] != 6:  # outgoing, non-IP, non-TCP
            continue
        ihl = (pkt[14] & 0xF) * 4
        sport, dport = struct.unpack("!HH", pkt[14 + ihl:18 + ihl])
        if dport != DPORT:
            continue
        if sport == SENTINEL:
            break
        counts[(sport - 40000) // 100] = counts.get((sport - 40000) // 100, 0) + 1
    print(json.dumps({"seen": counts, "sentinel_lost": lost}))


if len(sys.argv) > 1 and sys.argv[1] == "_send":
    send_main(sys.argv[2], sys.argv[3], json.loads(sys.argv[4]), int(sys.argv[5]))
    sys.exit(0)
if len(sys.argv) > 1 and sys.argv[1] == "_recv":
    recv_main(sys.argv[2])
    sys.exit(0)

# ---- controller (heavy imports only here: `python3 -I` in the netns has no script dir on sys.path)
os.environ.setdefault("NAT_SW_PORT", "lan8")
ROOT = Path(os.environ["ST1008F_REPO"]) if os.environ.get("ST1008F_REPO") else None
if ROOT is None:
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, cwd=Path(__file__).resolve().parent)
    ROOT = Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import drop_counters  # noqa: E402
import nat_bench  # noqa: E402
import policy_regs  # noqa: E402
import sdk_regdump  # noqa: E402
from boards import BENCH_IP, LAB_IP  # noqa: E402

LOG = ROOT / "tmp/logs/policy_hit_test.log"
SCRIPT = Path(__file__).resolve()
ATK_SET = 0x0001 | 0x0002 | 0x1000 | 0x2000 | 0x4000  # DA=SA, LAND, NULL, XMAS, SYN+FIN: cannot occur in normal test traffic
ATK_BIT = {"LAND": 0x0002, "NULL": 0x1000, "XMAS": 0x2000, "SYN+FIN": 0x4000}


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def counters() -> dict[str, int]:
    out = nat_bench.sw("cat /sys/class/net/switch.991/statistics/rx_packets /sys/class/net/switch.992/statistics/tx_packets").split()
    return dict(zip(("sw991_rx", "sw992_tx"), map(int, out)))


def phase(label: str, specs: list[dict], names: dict[int, str], count: int, regs, sts_name: str = "ATK_PRVNT_STS") -> dict:
    """One send; before/after counters. The first drop_counters.snap() clears the counters."""
    drop_counters.snap()
    sts0 = policy_regs.read_regs(regs, [sts_name])[sts_name]
    c0 = counters()
    router_mac = nat_bench.sw("cat /sys/class/net/switch/address").strip()
    rx = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", nat_bench.NS_WAN, "python3", "-I", str(SCRIPT), "_recv",
                           f"{nat_bench.HOST_NIC}.{nat_bench.WAN_VID}"], stdout=subprocess.PIPE, text=True)
    if rx.stdout.readline().strip() != "READY":
        raise SystemExit("receiver in natwan did not start")
    tx = subprocess.run(["sudo", "-n", "ip", "netns", "exec", nat_bench.NS_LAN, "python3", "-I", str(SCRIPT), "_send",
                         f"{nat_bench.HOST_NIC}.{nat_bench.LAN_VID}", router_mac, json.dumps(specs), str(count)],
                        capture_output=True, text=True, timeout=10)  # 61 frames: < 50 ms; 10 s names a stuck sudo/netns
    if tx.returncode:
        rx.kill()
        raise SystemExit(f"sender failed: {tx.stderr.strip()}")
    out, _ = rx.communicate(timeout=RECV_WAIT_S + 5)  # receiver ends on sentinel or RECV_WAIT_S
    seen = json.loads(out.strip().splitlines()[-1])
    c1 = counters()
    drops = drop_counters.delta([], drop_counters.snap())
    sts1 = policy_regs.read_regs(regs, [sts_name])[sts_name]
    res = {"phase": label, "sent_each": count, "natwan_seen": {names[int(k)]: v for k, v in seen["seen"].items()},
           "sentinel_lost": seen["sentinel_lost"], "drop_counters": drops, "sts_before": hex(sts0), "sts_after": hex(sts1),
           "cpu_delta": {k: c1[k] - c0[k] for k in c0}}
    log(json.dumps(res))
    return res


def atk(regs, fields) -> int:
    names = {0: "LAND", 1: "SYN+FIN", 2: "NULL", 3: "XMAS", 4: "control SYN"}
    specs = [{"idx": 0, "sip": "10.99.2.2", "dip": "10.99.2.2", "flags": SYN},
             {"idx": 1, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN | FIN},
             {"idx": 2, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": 0, "seq": 0},  # NULL/XMAS scans: seq 0 (classic signature)
             {"idx": 3, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": FIN | PSH | URG, "seq": 0},
             {"idx": 4, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN}]
    pn = nat_bench.sw(f"cat /sys/class/net/{nat_bench.SW_PORT}/phys_port_name").strip()
    port = int(pn[1:])
    reg_names = [policy_regs.ATK_PORT_EN, policy_regs.ATK_CTRL, policy_regs.ATK_ACT]
    orig = policy_regs.read_regs(regs, reg_names)
    log(f"atk: generator port {nat_bench.SW_PORT} = {pn}; originals { {k: hex(v) for k, v in orig.items()} }")
    phase("baseline ATK off", specs, names, 10, regs)
    ok = False
    try:
        policy_regs.write_reg(regs, policy_regs.ATK_ACT, orig[policy_regs.ATK_ACT] & ~ATK_SET)  # 0 = drop
        policy_regs.write_reg(regs, policy_regs.ATK_CTRL, orig[policy_regs.ATK_CTRL] | ATK_SET)
        policy_regs.write_reg(regs, policy_regs.ATK_PORT_EN, orig[policy_regs.ATK_PORT_EN] | (1 << port))
        now = policy_regs.read_regs(regs, reg_names)
        ok = (now[policy_regs.ATK_CTRL] & ATK_SET) == ATK_SET and now[policy_regs.ATK_PORT_EN] >> port & 1 \
            and not now[policy_regs.ATK_ACT] & ATK_SET
        log(f"atk: written, readback {'OK' if ok else 'MISMATCH'}: { {k: hex(v) for k, v in now.items()} }")
        phase("ATK on (DA=SA LAND NULL XMAS SYN+FIN, drop, p%d)" % port, specs, names, 10, regs)
    finally:
        for n in (policy_regs.ATK_PORT_EN, policy_regs.ATK_CTRL, policy_regs.ATK_ACT):
            policy_regs.write_reg(regs, n, orig[n])
        back = policy_regs.read_regs(regs, reg_names)
        same = all(back[n] == orig[n] for n in reg_names)
        log(f"atk: restored { {k: hex(v) for k, v in back.items()} } identical={same}")
    phase("after restore, ATK off", specs, names, 10, regs)
    return 0 if ok and same else 1


def atk_service(regs, fields) -> int:
    """Service state as installed (`st1008f-policy`, all ATK classes on): 4 classes dropped, control passes; then `off` = pass, `on` again."""
    import policy_ctl
    names = {0: "LAND", 1: "SYN+FIN", 2: "NULL", 3: "XMAS", 4: "control SYN"}
    specs = [{"idx": 0, "sip": "10.99.2.2", "dip": "10.99.2.2", "flags": SYN},
             {"idx": 1, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN | FIN},
             {"idx": 2, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": 0, "seq": 0},
             {"idx": 3, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": FIN | PSH | URG, "seq": 0},
             {"idx": 4, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN}]
    atk_names = ["atk-land", "atk-synfin", "atk-null", "atk-xmas"]
    st = policy_ctl.state(nat_bench.sw)
    log(f"atk-service: list {json.dumps({k: v['state'] for k, v in st.items()})}")
    if any(st.get(n, {}).get("state") != "on" for n in atk_names):
        raise SystemExit("atk-service: ATK classes not all on")
    on = phase("service on (st1008f-policy)", specs, names, 10, regs)
    with policy_ctl.classes_off(nat_bench.sw, atk_names):
        regs_off = policy_regs.read_regs(regs, [policy_regs.ATK_PORT_EN, policy_regs.ATK_CTRL, policy_regs.ATK_ACT])
        log(f"atk-service: off all ATK: registers { {k: hex(v) for k, v in regs_off.items()} }")
        off = phase("service off (atk-*)", specs, names, 10, regs)
    ok = (all(on["natwan_seen"].get(names[i], 0) == 0 for i in range(4)) and on["natwan_seen"].get("control SYN") == 10
          and all(off["natwan_seen"].get(names[i], 0) == 10 for i in range(5)) and not any(regs_off.values()))
    log(f"atk-service: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def dst0(regs, fields) -> int:
    """dst-0/8 PIE rule from `st1008f-policy`: 10 frames to 0.0.0.1 dropped before the CPU, control passes, hw_pkts +10; `off` = rule gone."""
    import policy_ctl
    names = {0: "dst 0.0.0.1", 4: "control SYN"}
    specs = [{"idx": 0, "sip": "10.99.1.2", "dip": "0.0.0.1", "flags": SYN},
             {"idx": 4, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN}]
    hw = lambda: int(policy_ctl.state(nat_bench.sw)["dst-0/8"]["hits"].split("hw_pkts=")[1].split()[0])  # noqa: E731
    if policy_ctl.state(nat_bench.sw)["dst-0/8"]["state"] != "on":
        raise SystemExit("dst0: class not on")
    h0 = hw()
    on = phase("dst-0/8 on", specs, names, 10, regs)
    h1 = hw()
    log(f"dst0: hw_pkts {h0} -> {h1}")
    with policy_ctl.classes_off(nat_bench.sw, ["dst-0/8"]):
        off = phase("dst-0/8 off", specs, names, 10, regs)
    ok = on["natwan_seen"].get("dst 0.0.0.1", 0) == 0 and on["natwan_seen"].get("control SYN") == 10 and h1 - h0 == 10
    log(f"dst0: {'PASS' if ok else 'FAIL'}; off phase natwan {off['natwan_seen']} (CPU path forwards 0/8, informational)")
    return 0 if ok else 1


def l3(regs, fields) -> int:
    names = {0: "A DIP 127.0.0.2 SIP valid", 1: "B SIP 127.0.0.1 DIP valid", 2: "C SIP 127.0.0.1 DIP 127.0.0.2",
             3: "D bad IP header checksum", 4: "control SYN"}
    specs = [{"idx": 0, "sip": "10.99.1.2", "dip": "127.0.0.2", "flags": SYN},
             {"idx": 1, "sip": "127.0.0.1", "dip": "10.99.2.2", "flags": SYN},
             {"idx": 2, "sip": "127.0.0.1", "dip": "127.0.0.2", "flags": SYN},
             {"idx": 3, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN, "bad_csum": True},
             {"idx": 4, "sip": "10.99.1.2", "dip": "10.99.2.2", "flags": SYN}]
    log(f"l3: l3_default_v4={nat_bench.sw('cat ' + nat_bench.L3_PARAMS + '/l3_default_v4').strip()} "
        f"l3_onlink={nat_bench.sw('cat ' + nat_bench.L3_PARAMS + '/l3_onlink').strip()}")
    for i in range(4):  # one quick run per case: each case in its own phase so the drop counters attribute
        phase(names[i], [specs[i], specs[4]], {0: names[i], 4: "control SYN"} | {specs[i]["idx"]: names[i]}, 10, regs)
    return 0


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("atk", "atk-service", "dst0", "l3"):
        print(__doc__)
        return 2
    if nat_bench.SW_IP != BENCH_IP or nat_bench.SW_IP == LAB_IP:
        print("refused: not the bench unit", file=sys.stderr)
        return 2
    regs, fields = sdk_regdump.load()
    return {"atk": atk, "atk-service": atk_service, "dst0": dst0, "l3": l3}[sys.argv[1]](regs, fields)


if __name__ == "__main__":
    sys.exit(main())
