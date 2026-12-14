#!/usr/bin/env python3
"""spg_bounce — routed-bounce test: SPG on sw1 -> sw2 routes in the ASIC -> back to sw1 (#250, #251; docs/ROUTING-OFFLOAD.md).

- Path: sw1 lan8 (fibre) -> sw2 lan7, DA = sw2 router MAC, IPv4/IPv6 UDP to a test prefix; sw2 routes it via a
  static next hop (MAC of sw1 lan2, static FDB on sw2 lan3) out lan3 (DAC) -> sw1 lan2. No CPU in the routing path.
- Sender = sw1 only (SPG_MODE takes the unit off the network; spg_linux.py restarts its network after each burst).
  sw2 is never in SPG_MODE and stays on the network; its changes (addr, neigh, FDB, routes, VLAN 991) are reverted
  by an EXIT path here and by an on-box 150 s watchdog; sw2 reachability is verified at the end.
- Counts, all hardware: sw1 egress lan8 (sent, port MIB), sw2 ingress lan7 and egress lan3 (sampled port MIB, above the
  idle rate), sw2 CPU port 28 egress + eth0/switch.1 packet counters (must stay flat), sw1 ingress lan2 (port MIB,
  read before/after the restart). Sink at sw1 = the lan2 ingress itself: lan2 is a standalone port with
  conf.lan2.forwarding=0, so the kernel discards what reaches the CPU; nothing is bridged or re-sent.
- Cases: v4/v6 x untagged (same-VLAN hairpin, VLAN 1) / tagged VLAN 991 (inter-VLAN) x frame sizes. 9000 B is not
  reachable: SPG length max 1518 and all egress ifaces share a 1536 B MTU.
- Log: tmp/logs/spg_bounce.log; one JSON row per case in tmp/logs/spg_bounce.jsonl.
"""

import argparse
import json
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import spg_linux as L  # noqa: E402
from boards import SW1_IP, SW2_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/spg_bounce.log"
JSONL = ROOT / "tmp/logs/spg_bounce.jsonl"
L.LOG = LOG

SW1_LAN8_PORT, SW1_LAN2_PORT = 27, 8
SW2_LAN7_PORT, SW2_LAN3_PORT, CPU_PORT = 26, 16, 28
VID = 991
WATCHDOG_S = 150   # sw2 revert if the host dies: 16 cases x ~45 s would be longer, so the host re-arms it per case (45 s run + 60 s margin)
SRC4, DST4 = "10.98.2.2", "10.98.1.2"
SRC6, DST6 = "fd98:2::2", "fd98:1::2"

SETUP = r"""
C1=$1
ip addr add 10.98.0.1/24 dev switch.1
ip -6 addr add fd98::1/64 dev switch.1 nodad
ip neigh replace 10.98.0.2 lladdr $C1 dev switch.1 nud permanent
ip -6 neigh replace fd98::2 lladdr $C1 dev switch.1 nud permanent
bridge fdb replace $C1 dev lan3 master static
ip route replace 10.98.1.0/24 via 10.98.0.2 dev switch.1
ip -6 route replace fd98:1::/64 via fd98::2 dev switch.1
bridge vlan add dev lan7 vid 991
ip link add link switch name switch.991 type vlan id 991
ip addr add 10.98.9.1/24 dev switch.991
ip -6 addr add fd98:9::1/64 dev switch.991 nodad
ip link set switch.991 up
"""

REVERT = r"""
[ -f /tmp/bounce_timer.pid ] && kill $(cat /tmp/bounce_timer.pid) 2>/dev/null; rm -f /tmp/bounce_timer.pid
ip route del 10.98.1.0/24 2>/dev/null; ip -6 route del fd98:1::/64 2>/dev/null
ip neigh del 10.98.0.2 dev switch.1 2>/dev/null; ip -6 neigh del fd98::2 dev switch.1 2>/dev/null
ip link del switch.991 2>/dev/null
bridge vlan del dev lan7 vid 991 2>/dev/null
ip addr del 10.98.0.1/24 dev switch.1 2>/dev/null; ip -6 addr del fd98::1/64 dev switch.1 2>/dev/null
bridge fdb del $1 dev lan3 master static 2>/dev/null
echo REVERTED
"""


def log(msg: str) -> None:
    L.log(msg)


def sh(ip: str, script: str, what: str, timeout: float = 15, args: str = "") -> str:
    """Run a script file on the box with args (ssh + cat, same shape as spg_linux.ssh)."""
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", f"root@{ip}",
                            f"cat >/tmp/bounce_cmd.sh; sh /tmp/bounce_cmd.sh {args}"],
                           input=script, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"TIMEOUT {timeout}s: {what} on {ip}")
    if p.returncode:
        raise SystemExit(f"FAIL: {what} on {ip}: {p.stderr.strip()[-200:]}")
    return p.stdout


def sw2_setup(c1: str) -> None:
    """Apply the routing setup on sw2 and arm the watchdog (re-armed per case)."""
    sh(SW2_IP, SETUP, "bounce setup", 20, c1)
    arm_watchdog(c1)


def arm_watchdog(c1: str) -> None:
    script = (f"[ -f /tmp/bounce_timer.pid ] && kill $(cat /tmp/bounce_timer.pid) 2>/dev/null\n"
              f"cat >/tmp/bounce_revert.sh <<'EOF'\n{REVERT}\nEOF\n"
              f"setsid sh -c 'echo $$ >/tmp/bounce_timer.pid; sleep {WATCHDOG_S}; sh /tmp/bounce_revert.sh {c1}' >/dev/null 2>&1 </dev/null &\n"
              f"sleep 1\n")  # pid file written by the timer shell itself ($! is the setsid wrapper, not the shell that must be killed)
    sh(SW2_IP, script, "arm watchdog", 10)


def sw2_revert(c1: str) -> bool:
    try:
        out = sh(SW2_IP, REVERT, "bounce revert", 20, c1)
        chk = sh(SW2_IP, "ip route | grep -c 10.98; ip -6 route | grep -c fd98; ip -br link | grep -c switch.991; "
                         "ip -br addr | grep -c 10.98.0.1; true", "revert check", 10)
        ok = "REVERTED" in out and all(x.strip() == "0" for x in chk.split())
        log(f"sw2 revert: {'ok, no 10.98/fd98/switch.991 left, sw2 reachable' if ok else 'INCOMPLETE ' + chk!r}")
        return ok
    except SystemExit as e:
        log(f"sw2 REVERT FAILED: {e}")
        return False


# ---- frames ---------------------------------------------------------------------------------
def csum(b: bytes) -> int:
    if len(b) & 1:
        b += b"\0"
    s = sum(struct.unpack(f">{len(b) // 2}H", b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def ip6b(a: str) -> bytes:
    import ipaddress
    return ipaddress.IPv6Address(a).packed


def build_frame(kind: str, vlan: int | None, length: int, da: str) -> bytes:
    """length = SPG length incl. FCS; returned bytes = length (last 4 = FCS placeholder, replaced by the MAC)."""
    eth = L.mac_bytes(da) + L.mac_bytes(L.SA)
    if vlan:
        eth += struct.pack(">HH", 0x8100, vlan)
    eth += struct.pack(">H", 0x0800 if kind == "v4" else 0x86DD)
    body = length - 4 - len(eth)
    pay = bytes(i & 0xFF for i in range(max(body - (28 if kind == "v4" else 48), 0)))
    if kind == "v4":
        udp = struct.pack(">HHHH", 40000, 9, body - 20, 0) + pay
        hdr = struct.pack(">BBHHHBBH4s4s", 0x45, 0, body, 0, 0, 64, 17, 0, bytes(map(int, SRC4.split("."))),
                          bytes(map(int, DST4.split("."))))
        hdr = hdr[:10] + struct.pack(">H", csum(hdr)) + hdr[12:]
        ip = hdr + udp
    else:
        ulen = body - 40
        udp0 = struct.pack(">HHHH", 40000, 9, ulen, 0) + pay
        ps = ip6b(SRC6) + ip6b(DST6) + struct.pack(">IxxxB", ulen, 17)
        cs = csum(ps + udp0) or 0xFFFF
        udp = udp0[:6] + struct.pack(">H", cs) + udp0[8:]
        ip = struct.pack(">IHBB", 0x60000000, ulen, 17, 64) + ip6b(SRC6) + ip6b(DST6) + udp
    f = eth + ip
    assert len(f) == length - 4, (len(f), length)
    return f + bytes(4)


# ---- sampling (sw2) -------------------------------------------------------------------------------
def sampler(dur_cs: int) -> str:
    st = lambda i: f"$(cat /sys/class/net/{i}/statistics/rx_packets) $(cat /sys/class/net/{i}/statistics/tx_packets)"  # noqa: E731
    return (L.PRE + f"te=$(( $(upc) + {dur_cs} ))\n: >/tmp/spg_rx\nrm -f /tmp/spg_rx_stop\n"
            f'echo "S0 {st("eth0")} {st("switch.1")}" >>/tmp/spg_rx\n'
            f"bridge vlan show | grep -c 991 | sed 's/^/BRVLAN0 /' >>/tmp/spg_rx\n"
            f"echo 'ROUTES0' >>/tmp/spg_rx; echo 1 >/sys/kernel/debug/realtek_otto_l3/clear_route_hits\n"
            f"i=0; while [ $i -lt 85 ]; do r $((0xb5b8+i*4)) >/dev/null; i=$((i+1)); done\n"  # drop counters: clear on read
            f"while [ ! -e /tmp/spg_rx_stop ] && [ $(upc) -lt $te ]; do\n"
            f" bridge vlan add dev lan7 vid 991 2>/dev/null\n"  # netifd drops the unmanaged vid on lan7 when the link flaps (sw1 SPG_MODE)
            f' echo "$(upc) $(r {0x664 + (SW2_LAN7_PORT << 8) + 0x14}) $(r {0x664 + (SW2_LAN3_PORT << 8) + 0x2c}) '
            f'$(r {0x664 + (CPU_PORT << 8) + 0x2c})" >>/tmp/spg_rx\ndone\n'
            f'echo "S1 {st("eth0")} {st("switch.1")}" >>/tmp/spg_rx\n'
            f"grep -E '10.98.1.0|fd98:1::' /sys/kernel/debug/realtek_otto_l3/routes | sed 's/^/ROUTE /' >>/tmp/spg_rx\n"
            f"ip route show 10.98.1.0/24 | sed 's/^/IPROUTE /' >>/tmp/spg_rx; ip -6 route show fd98:1::/64 | sed 's/^/IPROUTE /' >>/tmp/spg_rx\n"
            f"i=0; while [ $i -lt 85 ]; do v=$(( $(r $((0xb5b8+i*4))) & 0xffff )); [ $v -ne 0 ] && echo \"DROP $i $v\" >>/tmp/spg_rx; i=$((i+1)); done\n"
            f"bridge vlan show | sed 's/^/BRVLAN /' >>/tmp/spg_rx; grep -c router_mac /sys/kernel/debug/realtek_otto_l3/router_macs | sed 's/^/RMACS /' >>/tmp/spg_rx\n"
            f"echo END >>/tmp/spg_rx\n")


def excess(rows: list[tuple], col: int) -> tuple[int, float]:
    iv = [((b[0] - a[0]) / 100, (b[col] - a[col]) & 0xFFFFFFFF) for a, b in zip(rows, rows[1:]) if b[0] > a[0]]
    rates = sorted(d / dt for dt, d in iv)
    bg = rates[len(rates) // 2] if rates else 0.0
    return sum(round(d - bg * dt) for dt, d in iv if d > 3 * bg * dt + 100), bg


def drop_name(i: int) -> str:
    import drop_counters
    return drop_counters.name(i)


def parse_samples(txt: str) -> dict:
    rows, s0, s1, routes, iproutes, drops, brvlan = [], None, None, [], [], {}, []
    for ln in txt.splitlines():
        f = ln.split()
        if f[:1] == ["S0"]:
            s0 = [int(x) for x in f[1:]]
        elif f[:1] == ["S1"]:
            s1 = [int(x) for x in f[1:]]
        elif f[:1] == ["ROUTE"]:
            routes.append(" ".join(f[1:]))
        elif f[:1] == ["DROP"]:
            drops[int(f[1])] = int(f[2])
        elif f[:1] == ["BRVLAN"]:
            brvlan.append(" ".join(f[1:]))
        elif f[:1] == ["IPROUTE"]:
            iproutes.append(" ".join(f[1:]))
        elif f and f[0].isdigit() and len(f) == 4:
            rows.append(tuple(int(x, 0) for x in f))
    in7, bg7 = excess(rows, 1)
    out3, bg3 = excess(rows, 2)
    cpu, _ = excess(rows, 3)
    return {"in7": in7, "out3": out3, "cpu28": cpu, "bg": round(max(bg7, bg3)),
            "cpu_pkts": [b - a for a, b in zip(s0, s1)] if s0 and s1 else None, "routes": routes, "iproutes": iproutes,
            "drops": {drop_name(i): v for i, v in drops.items()}, "brvlan": brvlan}


# ---- sw1 MIB (lan2 ingress) ---------------------------------------------------------------------
def lan2_in() -> int:
    out = L.ssh(SW1_IP, L.PRE + f"r {0x664 + (SW1_LAN2_PORT << 8) + 0x14}\n", L.SSH_BASE_S, "sw1 lan2 MIB")
    return L.u32(out.split()[-1])


def run_case(kind: str, vlan: int | None, length: int, count: int, c1: str, da: str) -> dict:
    frame = build_frame(kind, vlan, length, da)
    words = L.template_words(frame)
    mbps = 10000
    wire = length + 8 + 12
    exp_us = count * wire * 8 / mbps
    limit_us = int(exp_us * 1.25) + L.LIMIT_FLOOR_US
    if exp_us * 1.25 > L.RUN_LIT_MAX_US:
        raise SystemExit(f"{count} x {length} B: 1.25x expected {exp_us * 1.25:.0f} us over the 2 s bound")
    load_cap_s = len(words) * 8 * L.LOAD_FORK_S * 1.25
    arm_watchdog(c1)  # whole case (~load + burst + restart) fits well inside the 150 s
    dur_s = 3 + load_cap_s + limit_us / 1e6 + 2
    L.detach(SW2_IP, sampler(int((dur_s + L.NETWORK_RESTART_S) * 100)), "sw2 sampler")
    time.sleep(3)
    m0 = lan2_in()
    t0 = time.monotonic()
    L.detach(SW1_IP, L.burst_script(SW1_LAN8_PORT, 0, length, words, count, None, limit_us), "sw1 burst")
    out = L.wait_file(SW1_IP, "/tmp/spg_out", "NETUP", load_cap_s + limit_us / 1e6 + L.NETWORK_RESTART_S, "sw1 burst + restart")
    el_run = time.monotonic() - t0
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{SW2_IP}", "touch /tmp/spg_rx_stop"],
                   capture_output=True, timeout=6)
    smp = parse_samples(L.wait_file(SW2_IP, "/tmp/spg_rx", "END", 10, "sw2 sampler end"))
    m1 = lan2_in()
    v = re.search(r"VERIFY bad=(\d+)", out)
    m = re.search(r"RES (\w+) (\d+) (\d+)", out)
    if not v or not m or v[1] != "0":
        raise SystemExit(f"template verify/result failed: {out[-300:]!r}")
    row = {"kind": kind, "vlan": vlan, "len": length, "count": count, "result": m[1], "sent": int(m[2]),
           "elapsed_ms": int(m[3]) * 10, "sw1_lan2_in": (m1 - m0) & 0xFFFFFFFF, "run_s": round(el_run), **smp}
    log(f"{kind} {'vlan ' + str(vlan) if vlan else 'untagged'} {length} B x {count}: {m[1]} sent {row['sent']}, "
        f"sw2 in lan7 {smp['in7']}, out lan3 {smp['out3']}, sw2 CPU port out {smp['cpu28']} (eth0/switch.1 pkts "
        f"{smp['cpu_pkts']}), sw1 lan2 in {row['sw1_lan2_in']}; {' | '.join(smp['iproutes'])}")
    log(f"    drop reasons {smp['drops'] or 'none'}")
    for r in smp["routes"]:
        log(f"    l3 row: {r}")
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--kinds", default="v4,v6")
    ap.add_argument("--vlans", default="0,991", help="0 = untagged")
    ap.add_argument("--sizes", default="64,128,512,1500")
    ap.add_argument("--count", type=int, default=2_000_000, help="frames per case (1500 B capped by the 2 s bound)")
    a = ap.parse_args()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log("=== spg_bounce")
    # pre-checks (nothing changed yet)
    s1 = L.read_state(SW1_IP, [8, 2])
    s2 = L.read_state(SW2_IP, [7, 3])
    if not L.idle(s1) or not L.idle(s2):
        raise SystemExit("an SPG is running: spg_linux.py stop")
    for n, st, ln in (("sw1", s1, [8, 2]), ("sw2", s2, [7, 3])):
        for lan in ln:
            if not st["lan"][lan]["carrier"]:
                raise SystemExit(f"{n} lan{lan} link down")
    part = L.partner_of("sw1", 8)
    if part != ("sw2", 7):
        raise SystemExit(f"LLDP: sw1 lan8 partner is {part}, expected sw2 lan7")
    c1 = L.ssh(SW1_IP, "cat /sys/class/net/lan2/address\n", 8, "sw1 lan2 MAC").strip()
    da = s2["brmac"]
    log(f"sw1 lan8 -> sw2 lan7 (LLDP), DA sw2 router MAC {da}, next hop MAC {c1} (sw1 lan2) static on sw2 lan3; "
        f"sw2 lan7 {s2['lan'][7].get('bridge')}, lan3 {s2['lan'][3].get('bridge')}")
    rows, rc = [], 0
    try:
        sw2_setup(c1)
        for kind in a.kinds.split(","):
            for vlan in [int(x) for x in a.vlans.split(",")]:
                for size in [max(int(x), (66 + (4 if vlan else 0)) if kind == "v6" else 0) for x in a.sizes.split(",")]:  # v6 UDP min 66 B (+4 tagged)
                    count = min(a.count, int(L.RUN_LIT_MAX_US / 1.25 / ((size + 20) * 8 / 10000)) - 1000)
                    rows.append(run_case(kind, vlan or None, size, count, c1, da))
                    with JSONL.open("a") as fh:
                        fh.write(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **rows[-1]}) + "\n")
    except BaseException as e:  # noqa: BLE001  incl. KeyboardInterrupt/SystemExit: always revert
        log(f"ABORT: {e!r}")
        rc = 1
    finally:
        if not sw2_revert(c1):
            rc = 2
        try:
            L.cmd_stop(argparse.Namespace(target="sw1"))
        except SystemExit as e:
            log(f"sw1 stop/verify: {e}")
    log("summary (frames; sent = sw1 lan8 egress MIB; in7/out3 = sw2 lan7 ingress / lan3 egress above idle; "
        "cpu28 = sw2 CPU-port egress):")
    for r in rows:
        log(f"  {r['kind']} {'tag' + str(r['vlan']) if r['vlan'] else 'untag'} {r['len']:>4} B: sent {r['sent']} in7 {r['in7']} "
            f"out3 {r['out3']} cpu28 {r['cpu28']} sw1_lan2_in {r['sw1_lan2_in']} bg {r['bg']}/s")
    return rc


if __name__ == "__main__":
    sys.exit(main())
