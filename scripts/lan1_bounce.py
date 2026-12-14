#!/usr/bin/env python3
"""lan1_bounce — selwyn -> sw2 lan1 -> ASIC route -> sw2 lan7 -> sw1 lan8 (hardware sink), no woomera (#250; docs/ROUTING-OFFLOAD.md).

- Generator: selwyn's 10G copper NIC (nat_bench.bench_nic()) via a netns `bncl` holding a VLAN 991 sub-interface and
  a macvlan (untagged = VLAN 1); static neighbours to sw2's router MAC; udpblast (scripts/tools/udpblast.c) = no
  handshake, N parallel processes = N flows (source ports). pktgen is not in the Fedora kernel.
- sw2: test prefix 10.98.1.0/24 / fd98:1::/64 routed out lan7 via a permanent neighbour (bogus MAC X) with a static
  FDB entry on lan7 (as spg_bounce.py); VLAN 991 SVI + vid 991 on lan1. sw1 lan8 is the sink: a static FDB entry
  X -> lan8 on sw1 makes the ASIC drop it (egress = ingress port); counted at sw1 lan8 ingress, sw1 CPU stays flat.
- Counts (hardware): sw2 lan1 ingress, sw2 lan7 egress, sw2 CPU port 28 egress (sampled port MIB above idle),
  sw1 lan8 ingress (before/after) + sw1 eth0 rx; drop reasons; ethtool -S diffs (sw2 lan1/lan7, selwyn NIC + pause).
- Safety: unicast to X only, per-case time cap, EXIT path reverts selwyn netns, sw2 and sw1 changes; 150 s on-box
  watchdogs re-armed per case; sw2/sw1 reachability verified at the end.
- Log: tmp/logs/lan1_bounce.log; one JSON row per case in tmp/logs/lan1_bounce.jsonl.
"""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import spg_bounce as B  # noqa: E402
import spg_linux as L  # noqa: E402
from boards import SW1_IP, SW2_IP, bench_nic  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/lan1_bounce.log"
JSONL = ROOT / "tmp/logs/lan1_bounce.jsonl"
L.LOG = LOG
UDPBLAST = ROOT / "tmp/udpblast"
NS = "bncl"
NIC = bench_nic()
X = "02:00:00:00:98:02"        # bogus next-hop MAC: static FDB on sw2 lan7 (egress) and sw1 lan8 (ingress = drop)
SW2_LAN1_PORT, SW2_LAN7_PORT, CPU_PORT, SW1_LAN8_PORT = 0, 26, 28, 27
WATCHDOG_S = 150               # re-armed per case (case ~25 s)
# (ns iface, sender src v4, v6, sw2 gateway v4, v6)
IFS = {991: ("bnt991", "10.98.9.2", "fd98:9::2", "10.98.9.1", "fd98:9::1"),
       0: ("bnu0", "10.98.0.3", "fd98::3", "10.98.0.1", "fd98::1")}
DST4, DST6 = "10.98.1.2", "fd98:1::2"

SW2_SETUP = r"""
X=$1
ip addr add 10.98.0.1/24 dev switch.1
ip -6 addr add fd98::1/64 dev switch.1 nodad
ip neigh replace 10.98.0.2 lladdr $X dev switch.1 nud permanent
ip -6 neigh replace fd98::2 lladdr $X dev switch.1 nud permanent
bridge fdb replace $X dev lan7 master static
ip route replace 10.98.1.0/24 via 10.98.0.2 dev switch.1
ip -6 route replace fd98:1::/64 via fd98::2 dev switch.1
bridge vlan add dev lan1 vid 991
ip link add link switch name switch.991 type vlan id 991
ip addr add 10.98.9.1/24 dev switch.991
ip -6 addr add fd98:9::1/64 dev switch.991 nodad
ip link set switch.991 up
"""
SW2_REVERT = r"""
[ -f /tmp/l1b_timer.pid ] && kill $(cat /tmp/l1b_timer.pid) 2>/dev/null; rm -f /tmp/l1b_timer.pid
ip route del 10.98.1.0/24 2>/dev/null; ip -6 route del fd98:1::/64 2>/dev/null
ip neigh del 10.98.0.2 dev switch.1 2>/dev/null; ip -6 neigh del fd98::2 dev switch.1 2>/dev/null
ip link del switch.991 2>/dev/null
bridge vlan del dev lan1 vid 991 2>/dev/null
ip addr del 10.98.0.1/24 dev switch.1 2>/dev/null; ip -6 addr del fd98::1/64 dev switch.1 2>/dev/null
bridge fdb del $1 dev lan7 master static 2>/dev/null
echo REVERTED
"""
SW1_SETUP = "bridge fdb replace $1 dev lan8 master static\n"
SW1_REVERT = r"""
[ -f /tmp/l1b_timer.pid ] && kill $(cat /tmp/l1b_timer.pid) 2>/dev/null; rm -f /tmp/l1b_timer.pid
bridge fdb del $1 dev lan8 master static 2>/dev/null
echo REVERTED
"""


def log(msg: str) -> None:
    L.log(msg)


def sudo(*cmd: str, check: bool = True, timeout: float = 10) -> str:
    try:
        r = subprocess.run(["sudo", "-n", *cmd], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"TIMEOUT {timeout}s: {' '.join(cmd)}")
    if check and r.returncode:
        raise SystemExit(f"FAIL ({r.returncode}): {' '.join(cmd)}: {r.stderr.strip()[-200:]}")
    return r.stdout


def ns(*cmd: str, check: bool = True) -> str:
    return sudo("ip", "-n", NS, *cmd, check=check)


# ---- on-box watchdog (sw1 + sw2) ---------------------------------------------------------------------
def arm(ip: str, revert: str) -> None:
    script = (f"[ -f /tmp/l1b_timer.pid ] && kill $(cat /tmp/l1b_timer.pid) 2>/dev/null\n"
              f"bridge vlan add dev lan1 vid 991 2>/dev/null; true\n" if ip == SW2_IP else
              "[ -f /tmp/l1b_timer.pid ] && kill $(cat /tmp/l1b_timer.pid) 2>/dev/null\n")
    script += (f"cat >/tmp/l1b_revert.sh <<'EOF'\n{revert}\nEOF\n"
               f"setsid sh -c 'echo $$ >/tmp/l1b_timer.pid; sleep {WATCHDOG_S}; sh /tmp/l1b_revert.sh {X}' >/dev/null 2>&1 </dev/null &\n"
               f"sleep 1\n")
    B.sh(ip, script, "arm watchdog", 10)


def revert_all() -> bool:
    ok = True
    for ip, scr, name in ((SW2_IP, SW2_REVERT, "sw2"), (SW1_IP, SW1_REVERT, "sw1")):
        try:
            out = B.sh(ip, scr, f"{name} revert", 20, X)
            ok &= "REVERTED" in out
        except SystemExit as e:
            log(f"{name} REVERT FAILED: {e}")
            ok = False
    try:
        chk = B.sh(SW2_IP, "ip route | grep -c 10.98; ip -6 route | grep -c fd98; ip -br link | grep -c switch.991; "
                           "ip -br addr | grep -c 10.98.0.1; bridge fdb show | grep -c 02:00:00:00:98:02; true", "sw2 revert check", 10)
        chk1 = B.sh(SW1_IP, "bridge fdb show | grep -c 02:00:00:00:98:02; true", "sw1 revert check", 10)
        ok &= all(x.strip() == "0" for x in (chk + chk1).split())
        log(f"revert: sw2/sw1 {'clean, both reachable' if ok else 'INCOMPLETE ' + repr(chk + chk1)}")
    except SystemExit as e:
        log(f"revert check FAILED: {e}")
        ok = False
    return ok


# ---- selwyn netns -----------------------------------------------------------------------------------
def host_setup(da: str) -> None:
    if NS in sudo("ip", "netns", "list").split():
        raise SystemExit(f"netns {NS} exists: leftover of a failed run (ip netns del {NS})")
    sudo("ip", "netns", "add", NS)
    sudo("ip", "link", "add", "link", NIC, "name", "bnt991", "type", "vlan", "id", "991")
    sudo("ip", "link", "add", "link", NIC, "name", "bnu0", "type", "macvlan", "mode", "private")
    for dev, mac in (("bnt991", "02:98:00:00:09:91"), ("bnu0", "02:98:00:00:00:01")):
        sudo("ip", "link", "set", dev, "netns", NS)
        ns("link", "set", dev, "address", mac, "mtu", "1500", "up")
        sudo("ip", "netns", "exec", NS, "sysctl", "-q", "-w", f"net.ipv6.conf.{dev}.accept_ra=0", f"net.ipv6.conf.{dev}.autoconf=0")
    ns("link", "set", "lo", "up")
    for vid, (dev, s4, s6, g4, g6) in IFS.items():
        ns("addr", "add", f"{s4}/24", "dev", dev)
        ns("-6", "addr", "add", f"{s6}/64", "dev", dev, "nodad")
        ns("neigh", "replace", g4, "lladdr", da, "dev", dev, "nud", "permanent")
        ns("-6", "neigh", "replace", g6, "lladdr", da, "dev", dev, "nud", "permanent")


def host_teardown() -> None:
    sudo("ip", "netns", "del", NS, check=False)
    for dev in ("bnt991", "bnu0"):
        sudo("ip", "link", "del", dev, check=False)
    left = [ln for ln in sudo("ip", "-o", "link", "show").splitlines() if re.search(r"\b(bnt991|bnu0)\b", ln)]
    gone = NS not in sudo("ip", "netns", "list").split() and not left
    log(f"selwyn teardown: {'netns and sub-interfaces removed' if gone else 'LEFTOVER ' + repr(left)}")
    sudo("ethtool", "-A", NIC, "rx", "on", "tx", "on", check=False)


def set_route(vid: int) -> None:
    dev, s4, s6, g4, g6 = IFS[vid]
    ns("route", "replace", "10.98.1.0/24", "via", g4, "dev", dev)
    ns("-6", "route", "replace", "fd98:1::/64", "via", g6, "dev", dev)


# ---- counters ---------------------------------------------------------------------------------------
def ethtool_s(dev: str | None) -> dict:
    out = sudo("ethtool", "-S", dev)
    d = {m[1]: int(m[2]) for m in re.finditer(r"^\s+(\w+): (\d+)$", out, re.M)}
    out = sudo("ethtool", "--include-statistics", "-a", dev, check=False)
    d.update({m[1]: int(m[2]) for m in re.finditer(r"^\s+(\w+): (\d+)$", out, re.M)})
    return d


def sw2_ethtool() -> dict:
    out = B.sh(SW2_IP, "ethtool -S lan1 | sed 's/^ */lan1./'; ethtool -S lan7 | sed 's/^ */lan7./'; "
                       "ethtool -S eth0 2>/dev/null | sed 's/^ */eth0./'", "sw2 ethtool -S", 15)
    return {m[1]: int(m[2]) for m in re.finditer(r"^(\S+): (\d+)$", out, re.M)}


def diff(a: dict, b: dict, skip=("link_irq", "unicast", "Flexible", "eth0.")) -> dict:
    return {k: (b[k] - a.get(k, 0)) & 0xFFFFFFFFFFFFFFFF for k in b
            if b[k] != a.get(k, 0) and not any(s in k for s in skip)}


def sw1_snap() -> tuple[int, int]:
    out = B.sh(SW1_IP, L.PRE + f"echo $(r {0x664 + (SW1_LAN8_PORT << 8) + 0x14}) $(cat /sys/class/net/eth0/statistics/rx_packets)\n",
               "sw1 lan8 MIB", 10).split()
    return L.u32(out[-2]), int(out[-1])


def sampler(dur_cs: int) -> str:
    return (L.PRE + f"te=$(( $(upc) + {dur_cs} ))\n: >/tmp/spg_rx\nrm -f /tmp/spg_rx_stop\n"
            f"echo 1 >/sys/kernel/debug/realtek_otto_l3/clear_route_hits\n"
            f"i=0; while [ $i -lt 85 ]; do r $((0xb5b8+i*4)) >/dev/null; i=$((i+1)); done\n"  # drop counters: clear on read
            f"echo READY >>/tmp/spg_rx\n"
            f"while [ ! -e /tmp/spg_rx_stop ] && [ $(upc) -lt $te ]; do\n"
            f' echo "$(upc) $(r {0x664 + (SW2_LAN1_PORT << 8) + 0x14}) $(r {0x664 + (SW2_LAN7_PORT << 8) + 0x2c}) '
            f'$(r {0x664 + (CPU_PORT << 8) + 0x2c})" >>/tmp/spg_rx\ndone\n'
            f"grep -E '10.98.1.0|fd98:1::' /sys/kernel/debug/realtek_otto_l3/routes | sed 's/^/ROUTE /' >>/tmp/spg_rx\n"
            f"ip route show 10.98.1.0/24 | sed 's/^/IPROUTE /' >>/tmp/spg_rx; ip -6 route show fd98:1::/64 | sed 's/^/IPROUTE /' >>/tmp/spg_rx\n"
            f"i=0; while [ $i -lt 85 ]; do v=$(( $(r $((0xb5b8+i*4))) & 0xffff )); [ $v -ne 0 ] && echo \"DROP $i $v\" >>/tmp/spg_rx; i=$((i+1)); done\n"
            f"bridge vlan show dev lan1 | sed 's/^/BRVLAN /' >>/tmp/spg_rx\n"
            f"echo END >>/tmp/spg_rx\n")


def plateau(rows: list[tuple], col: int) -> tuple[int, float, float]:
    """-> (frames above idle, pps over the active intervals minus first/last, idle pps)."""
    iv = [((b[0] - a[0]) / 100, (b[col] - a[col]) & 0xFFFFFFFF) for a, b in zip(rows, rows[1:]) if b[0] > a[0]]
    rates = sorted(d / dt for dt, d in iv)
    bg = rates[len(rates) // 10] if rates else 0.0   # 10th percentile: the run is most of the sample window
    act = [(dt, d - bg * dt) for dt, d in iv if d > 3 * bg * dt + 100]
    total = round(sum(d for _, d in act))
    core = act[1:-1] if len(act) >= 4 else act
    pps = sum(d for _, d in core) / sum(dt for dt, _ in core) if core else 0.0
    return total, pps, bg


def parse(txt: str) -> dict:
    rows, routes, ipr, drops, brv = [], [], [], {}, []
    for ln in txt.splitlines():
        f = ln.split()
        if f[:1] == ["ROUTE"]:
            routes.append(" ".join(f[1:]))
        elif f[:1] == ["IPROUTE"]:
            ipr.append(" ".join(f[1:]))
        elif f[:1] == ["DROP"]:
            drops[int(f[1])] = int(f[2])
        elif f[:1] == ["BRVLAN"]:
            brv.append(" ".join(f[1:]))
        elif f and f[0].isdigit() and len(f) == 4:
            rows.append(tuple(int(x, 0) for x in f))
    in1, pps_in, bg = plateau(rows, 1)
    out7, pps_out, _ = plateau(rows, 2)
    cpu, _, _ = plateau(rows, 3)
    return {"in1": in1, "out7": out7, "cpu28": cpu, "pps_in": round(pps_in), "pps_out": round(pps_out), "bg": round(bg),
            "routes": routes, "iproutes": ipr, "brvlan": brv, "drops": {B.drop_name(i): v for i, v in drops.items()}}


# ---- one case ---------------------------------------------------------------------------------------
def run_case(kind: str, vid: int, size: int, flows: int, secs: float, hops: int, sport: int) -> dict:
    """size = IP packet length (v4 and v6), frame = size + 14 (+4 tagged)."""
    dev, s4, s6, g4, g6 = IFS[vid]
    v6 = kind == "v6"
    payload = size - (48 if v6 else 28)
    frame = size + 14 + (4 if vid else 0)
    set_route(vid)
    arm(SW2_IP, SW2_REVERT)
    arm(SW1_IP, SW1_REVERT)
    h0, s0 = ethtool_s(NIC), sw2_ethtool()
    m0 = sw1_snap()
    L.detach(SW2_IP, sampler(int((secs + 45) * 100)), "sw2 sampler")
    L.wait_file(SW2_IP, "/tmp/spg_rx", "READY", 15, "sw2 sampler ready")  # 85 devmem clears ~3 s
    load1 = os.getloadavg()[0]
    t0 = time.monotonic()
    procs = [subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", NS, str(UDPBLAST), s6 if v6 else s4, DST6 if v6 else DST4,
                               "9", str(payload), str(secs), "1", "0", str(sport + 100 * i), str(hops)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(flows)]
    sent = 0
    for p in procs:
        try:
            out, err = p.communicate(timeout=secs + 15)  # secs run + sudo/netns start; 15 s names a hang
        except subprocess.TimeoutExpired:
            p.kill()
            raise SystemExit(f"TIMEOUT {secs + 15}s: udpblast {kind} vlan {vid} {size}")
        m = re.search(r"sent (\d+)", out)
        if not m:
            raise SystemExit(f"udpblast failed: {err.strip()[-200:]}")
        sent += int(m[1])
    el = time.monotonic() - t0
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{SW2_IP}", "touch /tmp/spg_rx_stop"],
                   capture_output=True, timeout=6)
    smp = parse(L.wait_file(SW2_IP, "/tmp/spg_rx", "END", 15, "sw2 sampler end"))
    h1, s1 = ethtool_s(NIC), sw2_ethtool()
    m1 = sw1_snap()
    gbit = lambda pps: round(pps * frame * 8 / 1e9, 2)  # noqa: E731  L2 frame bytes (no FCS/preamble/IFG)
    row = {"kind": kind, "vlan": vid or None, "size": size, "flows": flows, "secs": secs, "hops": hops, "frame": frame,
           "gen_sent": sent, "gen_pps": round(sent / secs), "gen_gbit": gbit(sent / secs), "gen_load1": round(load1, 1),
           "sw1_lan8_in": (m1[0] - m0[0]) & 0xFFFFFFFF, "sw1_cpu_rx": m1[1] - m0[1],
           "gbit_in": gbit(smp["pps_in"]), "gbit_out": gbit(smp["pps_out"]),
           "host_diff": diff(h0, h1), "sw2_diff": diff(s0, s1), "run_s": round(el, 1), **smp}
    log(f"{kind} {'vlan ' + str(vid) if vid else 'untagged'} {size} B x {flows} flows hops {hops or 'dflt'}: gen {row['gen_pps']} pps "
        f"({row['gen_gbit']} Gbit L2); sw2 lan1 in {smp['in1']} ({smp['pps_in']} pps, {row['gbit_in']} Gbit), lan7 out {smp['out7']} "
        f"({smp['pps_out']} pps, {row['gbit_out']} Gbit), cpu28 {smp['cpu28']}; sw1 lan8 in {row['sw1_lan8_in']}, sw1 cpu rx {row['sw1_cpu_rx']}")
    log(f"    drop reasons {smp['drops'] or 'none'}; host NIC diff {row['host_diff']}; sw2 diff {row['sw2_diff']}")
    for r in smp["routes"]:
        log(f"    l3 row: {r}")
    log(f"    {' | '.join(smp['iproutes'])}; lan1 vlans {smp['brvlan']}")
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--kinds", default="v4,v6")
    ap.add_argument("--vlans", default="0,991", help="0 = untagged")
    ap.add_argument("--sizes", default="128,512,1500", help="IP packet bytes")
    ap.add_argument("--flows", default="1,4")
    ap.add_argument("--secs", type=float, default=3.5, help="per-case generator time (3-5 s; no soaks)")
    ap.add_argument("--hops", type=int, default=0, help="hop limit / TTL (0 = kernel default)")
    ap.add_argument("--sport", type=int, default=40000)
    ap.add_argument("--pause", choices=["on", "off"], default="on", help="off: flow control off on the selwyn NIC (reverted at exit)")
    a = ap.parse_args()
    if not 1 <= a.secs <= 6:
        raise SystemExit("--secs 1..6")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log(f"=== lan1_bounce pause={a.pause}")
    s1 = L.read_state(SW1_IP, [8])
    s2 = L.read_state(SW2_IP, [1, 7])
    if not L.idle(s1) or not L.idle(s2):
        raise SystemExit("an SPG is running: spg_linux.py stop")
    for n, st, ln in (("sw1", s1, [8]), ("sw2", s2, [1, 7])):
        for lan in ln:
            if not st["lan"][lan]["carrier"]:
                raise SystemExit(f"{n} lan{lan} link down")
    if B.sh(SW2_IP, "ip route | grep -c 10.98; ip -6 route | grep -c fd98; true", "sw2 clean check", 10).split() != ["0", "0"]:
        raise SystemExit("sw2 already has 10.98/fd98 routes (spg_bounce or leftover)")
    if L.partner_of("sw1", 8) != ("sw2", 7):
        raise SystemExit("LLDP: sw1 lan8 partner is not sw2 lan7")
    nicmac = Path(f"/sys/class/net/{NIC}/address").read_text().strip()
    fdb = B.sh(SW2_IP, f"bridge fdb show | grep -i {nicmac}; true", "sw2 fdb NIC", 10)
    if "dev lan1" not in fdb:
        raise SystemExit(f"selwyn NIC {NIC} {nicmac} not learned on sw2 lan1: {fdb.strip()!r}")
    br1 = B.sh(SW1_IP, "bridge link | grep -c 'state forwarding'; bridge link | grep 'state forwarding'; true", "sw1 bridge", 10)
    da = s2["brmac"]
    log(f"selwyn {NIC} ({nicmac}) on sw2 lan1 {s2['lan'][1]['speed']} Mbit, sw2 lan7 {s2['lan'][7]['speed']} Mbit -> sw1 lan8 (LLDP); "
        f"DA sw2 router MAC {da}, next hop X {X} (sw2 lan7 FDB; sw1 lan8 FDB = drop); sw1 forwarding ports: {br1.strip()!r}")
    if not UDPBLAST.exists():
        import nat_bench
        nat_bench.ensure_udpblast()
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(SystemExit("SIGTERM")))
    rows, rc = [], 0
    try:
        host_setup(da)
        B.sh(SW2_IP, SW2_SETUP, "sw2 setup", 20, X)
        arm(SW2_IP, SW2_REVERT)
        B.sh(SW1_IP, SW1_SETUP, "sw1 setup", 10, X)
        arm(SW1_IP, SW1_REVERT)
        if a.pause == "off":
            sudo("ethtool", "-A", NIC, "rx", "off", "tx", "off")
            log("flow control OFF on the selwyn NIC (sw2 lan1 already reports RX/TX pause off)")
        for kind in a.kinds.split(","):
            for vid in [int(x) for x in a.vlans.split(",")]:
                for size in [int(x) for x in a.sizes.split(",")]:
                    for flows in [int(x) for x in a.flows.split(",")]:
                        rows.append(run_case(kind, vid, size, flows, a.secs, a.hops, a.sport))
                        rows[-1]["pause"] = a.pause
                        with JSONL.open("a") as fh:
                            fh.write(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **rows[-1]}) + "\n")
    except BaseException as e:  # noqa: BLE001  incl. KeyboardInterrupt/SystemExit: always revert
        log(f"ABORT: {e!r}")
        rc = 1
    finally:
        host_teardown()
        if not revert_all():
            rc = 2
    log("summary (Gbit = L2 frame bytes without FCS/preamble/IFG, over the active sampling intervals):")
    for r in rows:
        log(f"  {r['kind']} {'tag' + str(r['vlan']) if r['vlan'] else 'untag'} {r['size']:>4} B x{r['flows']}: gen {r['gen_gbit']} "
            f"in1 {r['gbit_in']} out7 {r['gbit_out']} Gbit; frames in {r['in1']} out {r['out7']} cpu28 {r['cpu28']} sw1_lan8_in {r['sw1_lan8_in']}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
