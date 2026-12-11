#!/usr/bin/env python3
"""jumbo_test: bounded jumbo-frame tests on sw2 (#229, docs/hardware.md "Jumbo frames").

Subcommands (one pass each, no loops): info | l2 | l3 | uci | mismatch | restore
- Host side = selwyn enp7s0 (Mellanox 10G on sw2-lan8, NOT the generator NIC) + lizard eno1 (1G, house LAN via sw2-lan1).
- l3 reuses nat_bench / nat_bench_peer with enp7s0 as the generator NIC and lan8 as the port.
- Every MTU changed is set back to 1500 on exit; `restore` re-does that and prints the state.
Log: tmp/logs/jumbo_test.log (+ nat_bench.log rows)
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402
import nat_bench_peer as npp  # noqa: E402

LOG = Path(__file__).resolve().parent.parent / "tmp/logs/jumbo_test.log"
NIC = "enp7s0"                      # selwyn Mellanox, sw2-lan8 (cabling live map 2026-12-11)
NIC_MAC, NIC_IP = "00:02:c9:56:ff:e2", "192.168.25.30"
LIZ, LIZ_IP, LIZ_NIC, LIZ_MAC = "lizard", "192.168.25.11", "eno1", "18:60:24:26:af:76"
SW_IP = nb.SW_IP
SW_MTU_DEVS = ["lan8", "lan1"]      # raised together; SVIs/bridge follow
SW_SVIS = ["switch", "switch.1", "switch.991", "switch.992"]
J = 9000
LINK_WAIT_S = 15  # mlx4 MTU change flaps the link ~1-2 s (measured 2026-12-11); 15 s = ~7x, expiry logs and continues


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sw(cmd: str, check: bool = True, tmo: float = 20) -> str:
    for i in range(4):  # ssh to sw2 rides lan8: an enp7s0 MTU change drops it for ~2 s
        try:
            return nb.sw(cmd, check=check, tmo=tmo)
        except SystemExit as e:
            if i == 3:
                raise
            log(f"sw retry {i + 1}: {str(e).splitlines()[0]}")
            time.sleep(2)  # one link flap
    return ""


def selwyn(*cmd: str, check: bool = True, tmo: float = 15) -> str:
    return nb.host_run(list(cmd), check=check, timeout=tmo).stdout


def lizard(cmd: str, check: bool = True, tmo: float = 15) -> str:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", LIZ, cmd],
                       capture_output=True, text=True, timeout=tmo)
    if check and r.returncode:
        raise SystemExit(f"lizard cmd failed ({r.returncode}): {cmd}\n{r.stderr.strip()}")
    return r.stdout


def wait_nic() -> None:
    t0 = time.time()
    while time.time() - t0 < LINK_WAIT_S:
        if Path(f"/sys/class/net/{NIC}/carrier").read_text().strip() == "1":
            return
        time.sleep(0.5)  # carrier poll
    log(f"WARN {NIC} carrier not up after {LINK_WAIT_S}s")


def set_selwyn(m: int, parent: bool = True) -> None:
    """Parent MTU change flaps the link and the VLAN subifs drop their routes: do it before nat_bench setup."""
    if parent:
        selwyn("ip", "link", "set", NIC, "mtu", str(m))
        wait_nic()
    for ns, vid in ((nb.NS_LAN, nb.LAN_VID), (nb.NS_WAN, nb.WAN_VID)):
        selwyn("ip", "-n", ns, "link", "set", f"{NIC}.{vid}", "mtu", str(m), check=False)


def set_lizard(m: int) -> None:
    lizard(f"sudo -n ip link set {LIZ_NIC} mtu {m}")


def set_sw(m: int) -> None:
    ports = "; ".join(f"ip link set {p} mtu {m}" for p in SW_MTU_DEVS)
    svis = "; ".join(f"ip link set {s} mtu {m} 2>/dev/null" for s in SW_SVIS)
    sw(f"{ports}; {svis}; true")


def raise_all(m: int = J, parent: bool = True) -> None:
    set_sw(m)
    set_selwyn(m, parent)
    set_lizard(m)
    log(f"MTUs set {m}: {state()}")


def pin_neigh() -> None:
    selwyn("ip", "neigh", "replace", LIZ_IP, "lladdr", LIZ_MAC, "dev", NIC, "nud", "permanent")
    lizard(f"sudo -n ip neigh replace {NIC_IP} lladdr {NIC_MAC} dev {LIZ_NIC} nud permanent")


def restore_all() -> dict:
    """Idempotent: everything back to 1500 (eth0 1504), neighbour pins removed."""
    for what, fn in (("sw2 SVIs", lambda: sw("for s in switch.992 switch.991 switch.1 switch; do ip link set $s mtu 1500 2>/dev/null; done; "
                                              "for p in lan1 lan8; do ip link set $p mtu 1500; done; ip link set eth0 mtu 1504; true", check=False)),
                     ("selwyn", lambda: set_selwyn(1500)),
                     ("neigh selwyn", lambda: selwyn("ip", "neigh", "del", LIZ_IP, "dev", NIC, check=False)),
                     ("lizard", lambda: (set_lizard(1500), lizard(f"sudo -n ip neigh del {NIC_IP} dev {LIZ_NIC}", check=False)))):
        try:
            fn()
        except (SystemExit, subprocess.SubprocessError, OSError) as e:
            log(f"restore {what} FAILED: {e}")
    s = state()
    log(f"RESTORED state: {s}")
    return s


def state() -> dict:
    out = {}
    out["selwyn_enp7s0"] = selwyn("cat", f"/sys/class/net/{NIC}/mtu").strip()
    out["lizard_eno1"] = lizard(f"cat /sys/class/net/{LIZ_NIC}/mtu").strip()
    raw = sw("for d in lan1 lan8 switch switch.1 eth0; do echo $d $(cat /sys/class/net/$d/mtu); done; "
             "for r in 0x1b00326c 0x1b00392c 0x1b00396c 0x1b00a3a0; do echo $r $(devmem $r); done")
    for ln in raw.splitlines():
        k, v = ln.split()
        out[k] = v
    return out


def counters() -> dict:
    out = {}
    for p in ("lan8", "lan1"):
        raw = sw(f"ethtool -S {p} | grep -E 'ParserErrors|rx_MacDiscards|dot1dTpPortInDiscards|rx_OversizePkts'")
        for ln in raw.splitlines():
            k, v = ln.split(":")
            out[f"{p}.{k.strip()}"] = int(v)
    return out


def delta(a: dict, b: dict) -> str:
    return " ".join(f"{k}+{b[k] - a[k]}" for k in a if b[k] != a[k]) or "no counter moved"


def ping(argv_pre: list[str], size: int, dst: str, ns: str | None = None, n: int = 3) -> bool:
    cmd = (["ip", "netns", "exec", ns] if ns else []) + ["ping", *argv_pre, "-M", "do", "-s", str(size), "-c", str(n), "-W", "1", dst]
    r = nb.host_run(cmd, check=False, timeout=n + 6)  # n probes x 1 s wait + margin
    ok = f" {n} received" in r.stdout or f", {n} received" in r.stdout
    summary = " | ".join(ln for ln in r.stdout.splitlines() if "packets transmitted" in ln or "mtu" in ln.lower() or "rtt" in ln)
    log(f"ping -M do -s {size} {dst}{' (ns ' + ns + ')' if ns else ''}: {'OK' if ok else 'FAIL'} {summary or r.stderr.strip()[:100]}")
    return ok


def ladder(pre: list[str], dst: str, ns: str | None = None) -> bool:
    ok = ping(pre, J - 28, dst, ns)
    if not ok:
        for s in (4000, 1472):
            if ping(pre, s, dst, ns, n=2):
                break
    return ok


def last_row() -> str:
    row = json.loads(nb.JSONL.read_text().splitlines()[-1])
    return f"{row.get('label')}: {row.get('mbps')} Mbit/s retrans {row.get('retrans')} eth0 rx/tx {row.get('eth0_rx_pps')}/{row.get('eth0_tx_pps')} pps drop {row.get('eth0_rx_dropped')}/{row.get('eth0_tx_dropped')} cpu {row.get('cpu', {}).get('cpu')}"


def cmd_info() -> int:
    for ln in (selwyn("ip", "-d", "link", "show", NIC), lizard(f"ip -d link show {LIZ_NIC}; ethtool -i {LIZ_NIC} | head -1")):
        log(ln.strip().replace("\n", " ")[:400])
    log(f"state {state()}")
    return 0


def cmd_l2() -> int:
    """selwyn lan8 <-> lizard via sw2 bridge lan8 -> lan1 (L2 forward between two jumbo ports)."""
    try:
        before = counters()
        raise_all()
        pin_neigh()
        ok = ladder(["-I", NIC], LIZ_IP)
        log(f"counters {delta(before, counters())}")
        if ok:
            tmo = 25  # 10 s + 2 s omit, 1.25x, connect
            srv = subprocess.Popen(["ssh", "-o", "BatchMode=yes", LIZ, f"timeout 30 iperf3 -s -1 -B {LIZ_IP}"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            time.sleep(1.0)  # remote bind after ssh login
            r = nb.host_run(["iperf3", "-c", LIZ_IP, "--bind-dev", NIC, "-B", NIC_IP, "-t", "10", "-J", "-O", "2"],
                            check=False, timeout=tmo)
            srv.communicate(timeout=tmo)
            res = json.loads(r.stdout or "{}")
            end = res.get("end", {})
            log(f"iperf3 selwyn->lizard 9000: {end.get('sum_received', {}).get('bits_per_second', 0) / 1e6:.0f} Mbit/s "
                f"retrans {end.get('sum_sent', {}).get('retransmits')} mss {res.get('start', {}).get('tcp_mss_default')} {res.get('error', '')}")
        else:
            log("iperf3 skipped: 8972-byte DF ping failed (path does not carry 9000)")
            diag_l2()
    finally:
        restore_all()
    return 0


def diag_l2() -> None:
    """Where do jumbo frames die: lan8 ingress, sw2 egress lan1, or the house path beyond it."""
    st = lambda: lizard(f"ethtool -S {LIZ_NIC} | grep -E 'rx_packets|rx_long_length|rx_oversize|rx_dropped|rx_errors|rx_crc' | tr -s ' ' | tr '\\n' ' '")
    log(f"lizard rx before: {st()}")
    cap = subprocess.Popen(["ssh", "-o", "BatchMode=yes", LIZ, f"sudo -n timeout 10 tcpdump -ni {LIZ_NIC} -c 3 'icmp and greater 1500'"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    stats = "ethtool -S lan1 | grep -v ': 0$' | tr -s ' ' | tr '\\n' ' '"
    s1 = sw(stats)
    ping(["-I", NIC], J - 28, SW_IP, n=2)  # selwyn -> sw2 CPU over lan8 only
    a = counters()
    r = sw(f"for s in 8972 4000 2000 1472; do echo $s $(ping -s $s -c 2 -W 1 {LIZ_IP} | grep -c 'bytes from'); done; "
           f"echo 'sw2-from-lizard'; true")
    log(f"sw2 (switch.1 SVI) -> lizard, size: replies/2: {r.strip().replace(chr(10), ' ')} | {delta(a, counters())}")
    log(f"lizard rx after: {st()}")
    log(f"sw2 lan1 nonzero stats before: {s1}")
    log(f"sw2 lan1 nonzero stats after:  {sw(stats)}")
    time.sleep(2)  # tcpdump -c 3 exits on its own or at its 10 s timeout
    cap.terminate()
    log(f"lizard tcpdump icmp >1500 B: {cap.communicate()[0].strip()[-600:] or 'nothing captured'}")


def l3_setup() -> None:
    nb.HOST_NIC = nb.LOCAL_10G_NIC = NIC
    nb.SW_PORT, nb.FT_DEVS = "lan8", "lan8"
    if nb.setup():
        raise SystemExit("nat_bench setup failed")
    nb.set_mode("route")


def run_nb(label: str) -> None:
    a = counters()
    args = argparse.Namespace(secs=10, P=4, reverse=False, udp=None, len=1460, label=label, dst=None)
    nb.run(args, False)
    log(f"RESULT {last_row()} | {delta(a, counters())}")


def cmd_l3() -> int:
    try:
        set_selwyn(J)
        l3_setup()
        raise_all(parent=False)
        log("== routed natlan -> natwan, one-armed on lan8 (10G both sides), CPU path")
        pings = ladder([], nb.H_WAN, nb.NS_LAN)
        if pings:
            run_nb("jumbo9000-route-cpu")
        nb.offload(1, None, None)
        log("== same, ASIC l3_onlink=1")
        if pings:
            ping([], J - 28, nb.H_WAN, nb.NS_LAN)
            run_nb("jumbo9000-route-asic")
        nb.offload(0, None, None)
        log("== routed natlan -> lizard (1G, house path via lan1)")
        npp.peer(f"{npp.SUDO}ip route replace 10.99.1.0/24 via {SW_IP}")
        try:
            peer_ok = ladder([], LIZ_IP, nb.NS_LAN)
            if peer_ok:
                a = counters()
                npp.one_run(False)
                log(f"RESULT {last_row()} | {delta(a, counters())}")
                npp.set_l3(1)
                time.sleep(12)  # two 5 s driver polls (as nat_bench_peer)
                nb.host(["ip", "netns", "exec", nb.NS_LAN, "ping", "-c", "2", "-W", "1", LIZ_IP], check=False, timeout=8)
                a = counters()
                npp.one_run(False)
                log(f"RESULT {last_row()} | {delta(a, counters())}")
        finally:
            npp.set_l3(0)
            npp.peer(f"{npp.SUDO}ip route del 10.99.1.0/24", check=False)
        for mode in ("nat-ft", "nat-hw"):
            log(f"== NAT {mode} natlan -> natwan")
            nb.set_mode(mode)
            if pings and ping([], J - 28, nb.H_WAN, nb.NS_LAN):
                run_nb(f"jumbo9000-{mode}")
    finally:
        try:
            nb.teardown()
        finally:
            restore_all()
    return 0


def uci_wait() -> None:
    t0 = time.time()
    time.sleep(3)  # network restart drops ssh first; polling earlier reads the old session
    while time.time() - t0 < 40:
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "-o", "StrictHostKeyChecking=no",
                                "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", f"root@{SW_IP}", "true"],
                               capture_output=True, timeout=8)
            if r.returncode == 0:
                log(f"sw2 back after {time.time() - t0:.1f}s")
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(1)  # ssh retry
    raise SystemExit("sw2 did not return within 40 s of network restart")


def cmd_uci() -> int:
    try:
        sw("uci set network.lan8_dev.mtu=9000; uci commit network")
        log(f"uci set; runtime lan8 mtu before restart: {sw('cat /sys/class/net/lan8/mtu').strip()}")
        sw("(/etc/init.d/network restart >/dev/null 2>&1 &)")
        uci_wait()
        time.sleep(5)  # STP forward delay 2 s x2 + ports re-add
        log(f"after restart with option mtu 9000: {state()}")
    finally:
        sw("uci delete network.lan8_dev.mtu; uci commit network", check=False)
        log(f"uci reverted: {sw('uci show network.lan8_dev').strip()}")
        sw("(/etc/init.d/network restart >/dev/null 2>&1 &)", check=False)
        uci_wait()
        time.sleep(5)  # as above
        log(f"after revert + restart: {state()}")
        restore_all()
    return 0


def cmd_house() -> int:
    """selwyn enp5s0 <-> lizard on the house LAN, sw2 not in the path: does the house side pass 9000?"""
    nic5 = "enp5s0"
    try:
        selwyn("ip", "link", "set", nic5, "mtu", str(J))
        set_lizard(J)
        time.sleep(3)  # enp5s0 (r8169) link renegotiation after MTU change
        ladder(["-I", nic5], LIZ_IP)
    finally:
        selwyn("ip", "link", "set", nic5, "mtu", "1500", check=False)
        restore_all()
        log(f"enp5s0 mtu now {selwyn('cat', f'/sys/class/net/{nic5}/mtu').strip()}")
    return 0


def cmd_mismatch() -> int:
    """Host 9000, sw2 lan8 1500: oversize frames die at the ingress port parser."""
    try:
        set_selwyn(J)
        time.sleep(5)  # lan8 relearns and STP forwards ~4 s after the link flap (CLAUDE.md: forward_delay 2 s)
        ping(["-I", NIC], 1472, SW_IP, n=2)
        a = counters()
        ping(["-I", NIC], 4000, SW_IP, n=3)
        b = counters()
        log(f"mismatch host 9000 / lan8 1500, 3 x 4000-byte DF to {SW_IP}: {delta(a, b)}")
    finally:
        restore_all()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["info", "l2", "l3", "uci", "mismatch", "house", "restore"])
    a = ap.parse_args()
    log(f"=== jumbo_test {a.cmd} ===")
    if a.cmd == "restore":
        restore_all()
        return 0
    return {"info": cmd_info, "l2": cmd_l2, "l3": cmd_l3, "uci": cmd_uci, "mismatch": cmd_mismatch, "house": cmd_house}[a.cmd]()


if __name__ == "__main__":
    sys.exit(main())
