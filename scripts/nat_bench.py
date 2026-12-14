#!/usr/bin/env python3
"""nat_bench — CPU-path NAT / routing throughput through the ST1008F (docs/NAT.md, docs/NAT-OPS.md).

Topology (one-armed, all over the generator's single 10G link; sw2 lan1 reaches sw1 via the house switch):
  generator netns natlan  <10G NIC>.991  10.99.1.2/24 gw 10.99.1.1  --VLAN 991-->  switch.991 10.99.1.1
  generator netns natwan  <10G NIC>.992  10.99.2.2/24                   <--VLAN 992--  switch.992 10.99.2.1
- Both test subnets are on-link at the switch -> the ASIC traps every packet to the CPU (l3.c design),
  so each forwarded packet crosses the CPU port twice (RX + TX).
- Test VLANs are tagged on lan1 only, never bridged to VLAN 1; no DHCP; NAT only out switch.992.
- Switch config is runtime only (bridge/ip/nft): nothing is written to flash; a reboot clears it.
- Two switch flavours, detected over SSH: OpenWrt (bridge `switch`, SVIs switch.99x, fw4) and the
  mainline 7.3 initramfs (no bridge, no fw4: SVIs are lan1.99x VLAN subifs, ip_forward set here).

Usage (via ./dev.py nat-bench ...):
  link-check [--secs N]              short generator-to-host 10G check through sw1 only; sw2 idle
  generator-check                    refuse if the benchmark namespaces contain active processes
  setup                              switch SVIs + generator netns
  mode nat|nat-ft|nat-hw|route|route-ft|route-hw   nft: masquerade and/or flowtable (-hw = flags offload, 300-39)
  run [--secs N] [-P N] [--reverse] [--udp MBPS --len B]   iperf3 natlan -> natwan + switch CPU stats
  local [--secs N] [-P N] [--reverse] host <-> switch iperf3 (CPU terminates; NIC/stack ceiling)
  pktgen [--count N --size B]       TX-only driver cost (in-kernel pktgen, kmod-pktgen)
  rxdrop [--secs N --size B]        RX-only driver cost (generator UDP flood, dropped at lan1 ingress)
  v6-setup | v6-run [--onlink] [--dst A]   IPv6 routed through the ASIC (gateway-routed far /64s)
  offload [--onlink 0|1] [--default-v4 0|1] [--default-v6 0|1]   l3.c module parameters (300-17, #59); prints the tables
  dflt-setup                         switch default routes (v4+v6) via natwan + far /128 and /32 on natwan
  routes                             realtek_otto_l3 routes + nexthops (test rows only)
  status | teardown [--generator-only]
Log: tmp/logs/nat_bench.log (one JSON line per run: tmp/logs/nat_bench.jsonl)
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/nat_bench.log"
JSONL = ROOT / "tmp/logs/nat_bench.jsonl"

sys.path.insert(0, str(Path(__file__).resolve().parent))  # `python -I ... _flood` drops the script dir from sys.path
from boards import BENCH_IP, bench_nic  # noqa: E402
LOCAL_10G_NIC = bench_nic()    # selwyn Realtek 10G copper NIC (boards.BENCH_NIC_MAC)
# Generator = selwyn (owner 2026-11-17). The remote (ssh) paths below are dead code: TrueNAS box removed 2026-12-07.
if os.environ.get("NAT_GENERATOR", "local") != "local":
    raise SystemExit("NAT_GENERATOR=truenas removed: TrueNAS decommissioned 2026-12-07 (generator = selwyn)")
GENERATOR_LOCAL = True
HOST_NIC = LOCAL_10G_NIC
GENERATOR_IP = "192.168.25.64"  # unused (remote path); decommissioned
GENERATOR_10G_IP = "192.168.25.71"  # unused (remote path); decommissioned
GENERATOR_CONTAINER = "ix-nat-bench-nat-bench-1"
GEN_DIR = Path(__file__).resolve().parent.parent / "tmp/nat-bench-gen"   # local generator's "/tmp/<file>" helpers
SW_IP = BENCH_IP               # sw2 bench unit (scripts/boards.py)
FT_EXTRA = os.environ.get("NAT_FT_EXTRA_DEVS", "")  # more flowtable devices, e.g. "lan7, lan5": several lan ports in one flowtable (#205)
SW_PORT = os.environ.get("NAT_SW_PORT", "lan4")   # sw2 port the Realtek 10G copper NIC is cabled to (owner 2026-12-09); cabling facts: awto-terminal
FT_DEVS = SW_PORT + (", " + FT_EXTRA if FT_EXTRA else "")
LAN_VID, WAN_VID = 991, 992    # test-only VIDs, tagged on SW_PORT only
SW_LAN, SW_WAN = "10.99.1.1", "10.99.2.1"
H_LAN, H_WAN = "10.99.1.2", "10.99.2.2"
NS_LAN, NS_WAN = "natlan", "natwan"
LOCAL_IPERF_PID = "/tmp/nat-bench-iperf3.pid"
L3_PARAMS = "/sys/module/rtl_otto_dsa/parameters"   # l3_onlink, l3_default_v4/_v6 (300-17, #59)
L3_DBG = "/sys/kernel/debug/realtek_otto_l3"
# Reached only through the switch's default route (dflt-setup): TEST-NET-2, documentation v6
FAR4, FAR6 = "198.51.100.5", "2001:db8:22::5"
CPU_HZ = 1_000_000_000
TAG = os.environ.get("NAT_BENCH_TAG", "")  # set by scripts/nat_clock_variants.py: variant name per row         # `clocks fast` (docs/CLOCKS-OPS.md); one 34Kc pipeline shared by 2 VPEs

SSH = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
       "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ControlMaster=auto", "-o", f"ControlPath={ROOT}/tmp/nat_bench.ssh",
       "-o", "ControlPersist=120", f"root@{SW_IP}"]
GENERATOR_SSH = ["ssh", "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes",
                 "-i", str(Path.home() / ".ssh/id_ed25519"), "-o", "BatchMode=yes",
                 "-o", "ConnectTimeout=8", "-o", "ControlMaster=auto",
                 "-o", f"ControlPath={ROOT}/tmp/nat_bench.gen.ssh",
                 "-o", "ControlPersist=120", f"root@{GENERATOR_IP}"]
# ssh command: LAN login + small /proc reads ~0.3 s; a CPU saturated by softirq stretches it to a few s.
# 20 s = ~1.25x the slowest seen under full load; expiry raises naming the command.
SSH_TMO_S = 20


_MAINLINE: bool | None = None


def mainline() -> bool:
    """True on the mainline initramfs: no `switch` bridge, no fw4."""
    global _MAINLINE
    if _MAINLINE is None:
        _MAINLINE = sw("test -d /sys/class/net/switch && echo owrt || echo mainline").strip() == "mainline"
    return _MAINLINE


_NFT: bool | None = None


def has_nft() -> bool:
    """False where the kernel has no nf_tables (the 7.3 OpenWrt image): no fw4, no filtering."""
    global _NFT
    if _NFT is None:
        _NFT = sw("nft list tables >/dev/null 2>&1 && echo y || echo n").strip() == "y"
    return _NFT


def svi(vid: int) -> str:
    return f"{SW_PORT}.{vid}" if mainline() else f"switch.{vid}"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sw(cmd: str, check: bool = True, tmo: float = SSH_TMO_S) -> str:
    t0 = time.time()
    try:
        r = subprocess.run(SSH + [cmd], capture_output=True, text=True, timeout=tmo)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"switch ssh timed out after {time.time()-t0:.1f}s (limit {tmo}s): {cmd}")
    if check and r.returncode != 0:
        raise SystemExit(f"switch cmd failed ({r.returncode}): {cmd}\n{r.stderr.strip()}")
    return r.stdout


def gen_path(p: str) -> str:
    """Local generator: the helpers' '/tmp/<file>' lives under tmp/nat-bench-gen (never the system /tmp)."""
    return str(GEN_DIR / p[5:]) if GENERATOR_LOCAL and p.startswith("/tmp/") else p


def gen_name() -> str:
    return "selwyn" if GENERATOR_LOCAL else "remote"


def host_run(cmd: list[str], check: bool = True, timeout: float = 10) -> subprocess.CompletedProcess:
    try:
        if GENERATOR_LOCAL:
            r = subprocess.run(["sudo", "-n", *[gen_path(c) for c in cmd]], capture_output=True, text=True,
                               timeout=timeout)
        else:
            remote = shlex.join(["docker", "exec", GENERATOR_CONTAINER, *cmd])
            r = subprocess.run(GENERATOR_SSH + [remote], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"{gen_name()} generator command timed out after {timeout}s: {' '.join(cmd)}")
    if check and r.returncode != 0:
        raise SystemExit(f"{gen_name()} generator cmd failed ({r.returncode}): {' '.join(cmd)}\n{r.stderr.strip()}")
    return r


def gen_load() -> dict:
    """Generator host load at a run: a busy shared host invalidates a rate (#165)."""
    if not GENERATOR_LOCAL:
        return {"gen": "truenas"}
    n = os.cpu_count() or 1
    load1 = os.getloadavg()[0]
    if load1 > n / 4:
        log(f"WARN generator host selwyn busy: load1 {load1:.1f} on {n} CPUs (> {n / 4:.0f}); treat this rate as uncontrolled")
    return {"gen": "selwyn", "gen_load1": round(load1, 2), "gen_ncpu": n}


def host(cmd: list[str], check: bool = True, timeout: float = 10) -> str:
    return host_run(cmd, check=check, timeout=timeout).stdout


def _static_elf(path: Path) -> bool:
    if not path.is_file() or path.read_bytes()[:4] != b"\x7fELF":
        return False
    try:
        r = subprocess.run(["readelf", "-l", str(path)], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        raise SystemExit("readelf is required to verify the generator UDP helper")
    if r.returncode:
        raise SystemExit(f"cannot inspect ELF program headers for {path}: {r.stderr.strip()}")
    return "Requesting program interpreter:" not in r.stdout


def ensure_udpblast() -> Path:
    source = ROOT / "scripts/tools/udpblast.c"
    binary = ROOT / "tmp/udpblast"
    if _static_elf(binary):
        return binary
    if not source.is_file():
        raise SystemExit(f"UDP helper source missing: {source}")
    tmp = binary.with_name(binary.name + ".tmp")
    tmp.unlink(missing_ok=True)
    try:
        r = subprocess.run(["musl-gcc", "-static", "-O2", "-o", str(tmp), str(source)],
                           capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        tmp.unlink(missing_ok=True)
        raise SystemExit("musl-gcc is required to build the generator UDP helper")
    except subprocess.TimeoutExpired:
        tmp.unlink(missing_ok=True)
        raise SystemExit("musl-gcc timed out building the generator UDP helper")
    if r.returncode:
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"musl-gcc failed building {binary}: {r.stderr.strip()}")
    if not _static_elf(tmp):
        tmp.unlink(missing_ok=True)
        raise SystemExit(f"built UDP helper is not a static ELF: {tmp}")
    tmp.replace(binary)
    log(f"built static-musl UDP helper: {binary} ({binary.stat().st_size} B)")
    return binary


def generator_upload(source: Path, destination: str, mode: str = "755") -> None:
    if not source.is_file():
        raise SystemExit(f"generator upload source missing: {source}")
    if destination == "/tmp/udpblast" and not _static_elf(source):
        raise SystemExit("generator UDP helper must be statically linked; run ./dev.py nat-bench build-udpblast")
    if GENERATOR_LOCAL:
        dst = Path(gen_path(destination))
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(source.read_bytes())
        dst.chmod(int(mode, 8))
        return
    remote_script = f"cat > {shlex.quote(destination)} && chmod {mode} {shlex.quote(destination)}"
    remote = shlex.join(["docker", "exec", "-i", GENERATOR_CONTAINER, "sh", "-c", remote_script])
    try:
        r = subprocess.run(GENERATOR_SSH + [remote], input=source.read_bytes(), capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"generator generator upload timed out: {source}")
    if r.returncode:
        raise SystemExit(f"generator generator upload failed ({r.returncode}): {source}: "
                         f"{r.stderr.decode(errors='replace').strip()}")


def generator_link_check(secs: int = 3) -> int:
    """Measure the generator 10G link across sw1 only; sw2 stays idle. Local generator: NIC speed only."""
    if GENERATOR_LOCAL:
        eth = subprocess.run(["ethtool", LOCAL_10G_NIC], capture_output=True, text=True, timeout=5).stdout
        speed = next((ln.split(":")[1].strip() for ln in eth.splitlines() if ln.strip().startswith("Speed:")), "?")
        up = "Link detected: yes" in eth
        log(f"GENERATOR LINK CHECK: selwyn {LOCAL_10G_NIC} {speed} link {'up' if up else 'DOWN'} (no iperf self-test "
            "for the local generator; sw1 must tag VLANs 991/992 on lan5: ./dev.py nat-bench setup checks)")
        return 0 if up and speed.startswith("10000") else 1
    out = subprocess.run(["ip", "-o", "-4", "addr", "show", "dev", LOCAL_10G_NIC],
                         capture_output=True, text=True, timeout=5, check=True).stdout
    local_ip = next((part.split("/")[0] for part in out.split() if part.startswith("192.168.25.")), None)
    if not local_ip:
        raise SystemExit(f"no 192.168.25.x address on local 10G NIC {LOCAL_10G_NIC}")
    try:
        server = subprocess.Popen(["iperf3", "-s", "-1", "-B", local_ip],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except OSError as e:
        raise SystemExit(f"cannot start local iperf3 server: {e}")
    try:
        time.sleep(0.5)
        if server.poll() is not None:
            err = server.stderr.read().strip() if server.stderr else ""
            raise SystemExit(f"local iperf3 server exited early: {err}")
        r = host_run(["iperf3", "-c", local_ip, "-B", GENERATOR_10G_IP,
                      "-t", str(secs), "-P", "4", "-J", "-O", "1"], timeout=secs + 20)
        res = json.loads(r.stdout)
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    if "error" in res:
        log(f"GENERATOR 10G LINK CHECK FAIL: {res['error']}")
        return 1
    mbps = res.get("end", {}).get("sum_received", {}).get("bits_per_second", 0) / 1e6
    log(f"GENERATOR 10G LINK CHECK: generator {GENERATOR_10G_IP} via sw1 only, sw2 idle; "
        f"{mbps:.1f} Mbit/s ({secs}s, 4 streams)")
    return 0


# ---- setup / teardown --------------------------------------------------------
def generator_idle() -> bool:
    present = {line.split()[0] for line in host(["ip", "netns", "list"]).splitlines() if line.split()}
    for ns in (NS_LAN, NS_WAN):
        if ns in present:
            pids = host(["ip", "netns", "pids", ns]).split()
            if pids:
                log(f"refusing to alter generator namespace {ns}: active PIDs {', '.join(pids)}")
                return False
    return True


def setup() -> int:
    host(["ip", "link", "show", HOST_NIC])
    if not generator_idle():
        return 2
    tools = "command -v ip >/dev/null || { echo missing iproute2 >&2; exit 1; }; "
    if not mainline():
        tools += "command -v bridge >/dev/null || { echo missing ip-bridge >&2; exit 1; }; "
    sw(tools)
    if sw(f"cat /sys/class/net/{SW_PORT}/carrier 2>/dev/null || echo 0").strip() != "1":
        up = sw("for p in /sys/class/net/lan[0-9]*; do [ \"$(cat $p/carrier 2>/dev/null)\" = 1 ] && "
                "echo \"$(basename $p)=$(cat $p/speed)\"; done; true").split()
        raise SystemExit(f"FAIL: uplink {SW_PORT} has no carrier; ports with link: {' '.join(up) or 'none'}; "
                         "rerun with NAT_SW_PORT=lanN for the cabled port")
    log(f"setup: switch VLAN {LAN_VID}/{WAN_VID} tagged on {SW_PORT} + SVIs (runtime only)")
    cmds = ["echo 1 > /proc/sys/net/ipv4/ip_forward", "echo 1 > /proc/sys/net/ipv6/conf/all/forwarding"] \
        if mainline() else []
    for vid, ip in ((LAN_VID, SW_LAN), (WAN_VID, SW_WAN)):
        if not mainline():
            cmds += [f"bridge vlan add dev {SW_PORT} vid {vid}", f"bridge vlan add dev switch vid {vid} self"]
        parent = SW_PORT if mainline() else "switch"
        cmds += [f"{{ ip link add link {parent} name {svi(vid)} type vlan id {vid} 2>/dev/null; true; }}",
                 f"ip addr replace {ip}/24 dev {svi(vid)}",
                 f"ip link set {svi(vid)} up"]
    sw(" && ".join(cmds))
    log(f"setup: generator netns {NS_LAN}/{NS_WAN} on {HOST_NIC}.{LAN_VID}/.{WAN_VID}")
    for ns, vid, ip in ((NS_LAN, LAN_VID, H_LAN), (NS_WAN, WAN_VID, H_WAN)):
        sub = f"{HOST_NIC}.{vid}"
        host(["ip", "netns", "del", ns], check=False)
        host(["ip", "link", "del", sub], check=False)
        host(["ip", "netns", "add", ns])
        host(["ip", "link", "add", "link", HOST_NIC, "name", sub, "type", "vlan", "id", str(vid)])
        host(["ip", "link", "set", sub, "netns", ns])
        host(["ip", "-n", ns, "addr", "add", f"{ip}/24", "dev", sub])
        host(["ip", "-n", ns, "link", "set", "lo", "up"])
        # generator NIC runs MTU 9000; switch ports are 1500 (jumbo -> lan1 ParserErrors, silent loss)
        # own MAC per test netns: both subifs otherwise share enp7s0's MAC + link-local (v6 ND to natwan failed)
        host(["ip", "-n", ns, "link", "set", sub, "address", f"02:99:00:00:{vid // 100:02d}:{vid % 100:02d}"])
        host(["ip", "-n", ns, "link", "set", sub, "mtu", "1500", "up"])
    host(["ip", "-n", NS_LAN, "route", "add", "default", "via", SW_LAN])
    status()  # no ping here: fw4 input policy drops the SVI until `mode route`, natwan has no return route (#159)
    log(f"setup done; connectivity is checked by `mode` ({NS_LAN} -> {H_WAN})")
    return 0


def set_mode(mode: str) -> int:
    nat = mode.startswith("nat")
    hw = mode.endswith("-hw")  # flowtable with `flags offload`: the driver gets the flows (300-39, #148)
    ft = mode.endswith("-ft") or hw
    log(f"mode {mode}: masquerade={'on' if nat else 'off'} flowtable={'on' if ft else 'off'}")
    # mainline: fw4 ruleset staged at /etc/fw4-b.nft (mainline/fw4-b.nft, same hook chains as the OpenWrt image) when present
    # Rules inserted at runtime vanish on any fw4 reload (snmpd stop/start reloads it, #214): also stage them as fw4 includes
    # (/tmp file + symlink; a broken symlink after reboot is ignored by fw4).
    inc = ("mkdir -p /usr/share/nftables.d/chain-pre/forward /usr/share/nftables.d/chain-pre/input; "
           f"echo 'iifname {{ {svi(LAN_VID)}, {svi(WAN_VID)} }} accept comment nattest' > /tmp/nattest-fwd.nft; "
           f"echo 'iifname {{ {svi(LAN_VID)}, {svi(WAN_VID)} }} meta l4proto icmpv6 accept comment nattest-nd' > /tmp/nattest-in.nft; "
           "ln -sf /tmp/nattest-fwd.nft /usr/share/nftables.d/chain-pre/forward/05-nattest.nft; "
           "ln -sf /tmp/nattest-in.nft /usr/share/nftables.d/chain-pre/input/05-nattest.nft; ")
    ins = ("nft list chain inet fw4 forward | grep -q nattest || "
           f"nft insert rule inet fw4 forward iifname '{{ {svi(LAN_VID)}, {svi(WAN_VID)} }}' accept comment nattest; "
           "nft list chain inet fw4 input | grep -q nattest-nd || "
           f"nft insert rule inet fw4 input iifname '{{ {svi(LAN_VID)}, {svi(WAN_VID)} }}' meta l4proto icmpv6 "
           "accept comment nattest-nd")  # IPv6 ND replies to the SVIs (fw4 input policy drop)
    if not has_nft():
        fw4 = "true"
    elif mainline():
        fw4 = ("{ test -f /etc/fw4-b.nft && { nft list table inet fw4 >/dev/null 2>&1 || nft -f /etc/fw4-b.nft; "
               + ins + "; }; true; }")
    else:
        fw4 = ("true" if sw("nft list table inet fw4 >/dev/null 2>&1 && echo y || echo n", check=False).strip() == "n"
               else inc + ins)
    sw("nft delete table inet nattest 2>/dev/null; " + fw4)
    if not has_nft() and (nat or ft):
        raise SystemExit("FAIL: mode nat/ft needs nf_tables; this kernel has none")
    rules = ["table inet nattest {"]
    if ft:
        rules += [f"  flowtable ft {{ hook ingress priority 0; devices = {{ {FT_DEVS} }}; {'flags offload;' if hw else ''} }}",
                  "  chain ftadd { type filter hook forward priority 0; policy accept;",
                  "    meta l4proto { tcp, udp } flow add @ft", "  }"]
    if nat:
        rules += ["  chain post { type nat hook postrouting priority srcnat; policy accept;",
                  f"    oifname {svi(WAN_VID)} counter masquerade", "  }"]
    rules += ["}"]
    if has_nft():
        sw("nft -f - <<'EOF'\n" + "\n".join(rules) + "\nEOF")
    # route mode: natwan needs the way back to the LAN subnet (no NAT hides it)
    host(["ip", "-n", NS_WAN, "route", "del", "10.99.1.0/24"], check=False)
    if not nat:
        host(["ip", "-n", NS_WAN, "route", "add", "10.99.1.0/24", "via", SW_WAN])
    sw("conntrack -F 2>/dev/null; echo 1 >/proc/sys/net/netfilter/nf_conntrack_acct; true", check=False)
    return 0


def stop_local_iperf() -> None:
    pid = sw(f"cat {LOCAL_IPERF_PID} 2>/dev/null || true").strip()
    if not pid:
        return
    if not pid.isdecimal() or int(pid) <= 1:
        raise SystemExit(f"invalid local iperf3 PID file {LOCAL_IPERF_PID}: {pid!r}")
    sw(f"if [ -r /proc/{pid}/cmdline ]; then "
       f"tr '\\0' '\\n' < /proc/{pid}/cmdline | grep -Fxq {LOCAL_IPERF_PID} || "
       f"{{ echo 'refusing to stop unowned PID {pid}' >&2; exit 1; }}; kill {pid} || exit 1; fi; "
       f"rm -f {LOCAL_IPERF_PID}")


def stop_pktgen() -> None:
    if sw("grep -q '^pktgen ' /proc/modules && echo loaded || true").strip() == "loaded":
        sw("rmmod pktgen")


def teardown(generator_only: bool = False) -> int:
    if not generator_idle():
        return 2
    if generator_only:
        log("teardown: generator netns only; switch state unchanged")
    else:
        stop_local_iperf()
        log("teardown: nattest table, fw4 reload, SVIs, bridge VLANs, generator netns")
        is_mainline = mainline()
        if not is_mainline:
            stop_pktgen()
        sw("rm -f /usr/share/nftables.d/chain-pre/forward/05-nattest.nft /usr/share/nftables.d/chain-pre/input/05-nattest.nft "
           "/tmp/nattest-fwd.nft /tmp/nattest-in.nft; nft delete table inet nattest 2>/dev/null; nft delete table netdev rxdrop 2>/dev/null; "
           "ip -6 route del 2000::/3 2>/dev/null; "
           f"ip route del default via {H_WAN} 2>/dev/null; ip -6 route del default via {V6[WAN_VID][1]} 2>/dev/null; "
           f"for p in l3_onlink l3_default_v4 l3_default_v6; do echo 0 > {L3_PARAMS}/$p 2>/dev/null; done; "
           + ("echo 0 > /proc/sys/net/ipv4/ip_forward; echo rem_device_all > /proc/net/pktgen/kpktgend_0 2>/dev/null; "
              if is_mainline else "/etc/init.d/firewall reload; ")
           + f"ip link del {svi(LAN_VID)}; ip link del {svi(WAN_VID)}; "
           + ("true" if is_mainline else
              f"bridge vlan del dev {SW_PORT} vid {LAN_VID}; bridge vlan del dev {SW_PORT} vid {WAN_VID}; "
              f"bridge vlan del dev switch vid {LAN_VID} self; bridge vlan del dev switch vid {WAN_VID} self; true"),
           check=False)
    for ns, vid in ((NS_LAN, LAN_VID), (NS_WAN, WAN_VID)):
        host(["ip", "netns", "del", ns], check=False)
        host(["ip", "link", "del", f"{HOST_NIC}.{vid}"], check=False)
    namespaces = {line.split()[0] for line in host(["ip", "netns", "list"]).splitlines() if line.split()}
    links = set()
    for line in host(["ip", "-o", "link", "show"]).splitlines():
        parts = line.split(": ", 2)
        if len(parts) >= 2:
            links.add(parts[1].split("@", 1)[0])
    remaining = (namespaces & {NS_LAN, NS_WAN}) | (links & {f"{HOST_NIC}.{LAN_VID}", f"{HOST_NIC}.{WAN_VID}"})
    if remaining:
        log(f"FAIL teardown: generator benchmark state remains: {', '.join(sorted(remaining))}")
        return 1
    log("teardown: generator benchmark namespaces and VLAN interfaces removed")
    return 0


def status() -> int:
    out = sw(("" if mainline() else f"bridge vlan show dev {SW_PORT}; ") + "ip -br addr | grep '\\.99'; "
             "nft list table inet nattest 2>/dev/null | head -20; "
             "grep -E 'nattest|99[12]' /sys/kernel/debug/realtek_otto_l3/routes; true", check=False)
    log(out.strip())
    r = host_run(["ip", "netns", "exec", NS_LAN, "ping", "-c", "2", "-W", "1", H_WAN],
                 check=False, timeout=10)  # 2 pings x 1 s wait + margin
    log(f"ping {NS_LAN} -> {H_WAN}: {'OK' if r.returncode == 0 else 'FAIL'}")
    return 0 if r.returncode == 0 else 1


# ---- counters -----------------------------------------------------------------
SNAP_CMD = ("cat /proc/stat | grep '^cpu'; echo ==; cat /sys/class/net/eth0/statistics/rx_packets "
            "/sys/class/net/eth0/statistics/tx_packets /sys/class/net/eth0/statistics/rx_bytes "
            "/sys/class/net/eth0/statistics/tx_bytes /sys/class/net/eth0/statistics/rx_dropped "
            "/sys/class/net/eth0/statistics/tx_dropped; echo ==; grep eth0 /proc/interrupts; echo ==; "
            "cat /proc/sys/net/netfilter/nf_conntrack_count 2>/dev/null || echo 0")


def snap() -> dict:
    raw = sw(SNAP_CMD)
    cpu_part, eth_part, irq_part, ct_part = raw.split("==\n")
    cpus = {}
    for line in cpu_part.splitlines():
        f = line.split()
        cpus[f[0]] = [int(x) for x in f[1:]]
    eth = [int(x) for x in eth_part.split()]
    cols = irq_part.split()[1:3]  # per-CPU counts: 2 on SMP OpenWrt, 1 on the UP mainline kernel
    irq = sum(int(x) for x in cols if x.isdigit())
    return {"t": time.time(), "cpu": cpus, "eth0": dict(zip(
        ("rx_packets", "tx_packets", "rx_bytes", "tx_bytes", "rx_dropped", "tx_dropped"), eth)),
        "irq": irq, "ct": int(ct_part.split()[0])}


def cpu_report(a: dict, b: dict) -> dict:
    out = {}
    for name in a["cpu"]:
        d = [y - x for x, y in zip(a["cpu"][name], b["cpu"][name])]
        tot = sum(d[:8]) or 1
        # user nice system idle iowait irq softirq steal
        out[name] = {"busy": round(100 * (1 - (d[3] + d[4]) / tot), 1),
                     "softirq": round(100 * d[6] / tot, 1), "sys": round(100 * d[2] / tot, 1),
                     "irq": round(100 * d[5] / tot, 1)}
    return out


def iperf(ns_srv: str, srv_ip: str, ns_cli: str | None, secs: int, streams: int, reverse: bool,
          udp: int | None, length: int | None, *, ipv6: bool = False, src_ip: str | None = None) -> dict:
    tmo = int((secs + 2) * 1.25) + 5  # run + 2 s omit, 1.25x, + connect
    srv = (["nice", "-n", "19", "ip", "netns", "exec", ns_srv] if ns_srv else []) + \
        ["timeout", str(tmo + 5), "iperf3"] + (["-6"] if ipv6 else []) + ["-s", "-1", "-B", srv_ip]
    if GENERATOR_LOCAL:
        server = subprocess.Popen(["sudo", "-n", *srv], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    else:
        remote = shlex.join(["docker", "exec", GENERATOR_CONTAINER, *srv])
        server = subprocess.Popen(GENERATOR_SSH + [remote], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    cli = (["nice", "-n", "19", "ip", "netns", "exec", ns_cli] if ns_cli else []) + \
        ["iperf3"] + (["-6"] if ipv6 else []) + ["-c", srv_ip] + \
        (["-B", src_ip] if src_ip else []) + ["-t", str(secs), "-P", str(streams), "-J", "-O", "2"]
    if reverse:
        cli.append("-R")
    if udp:
        cli += ["-u", "-b", f"{udp}M"]
    if length:
        cli += ["-l", str(length)]
    server_output = None
    try:
        time.sleep(0.5)  # iperf3 -s binds in <50 ms; 0.5 s keeps the client from racing it
        if server.poll() is not None:
            server_output = server.communicate()
            raise SystemExit(f"generator iperf3 server exited early: {server_output[1].strip()}")
        r = host_run(cli, timeout=tmo)
    finally:
        if server_output is None:
            try:
                server_output = server.communicate(timeout=tmo + 10)
            except subprocess.TimeoutExpired:
                server.terminate()
                try:
                    server.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                raise SystemExit("generator iperf3 SSH session did not exit after its server timeout")
    if server.returncode:
        raise SystemExit(f"generator iperf3 server failed rc {server.returncode}: {server_output[1].strip()}")
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f"iperf3 gave no JSON: {r.stdout[-400:]} {r.stderr[-400:]}")


def summarize(label: str, res: dict, a: dict, b: dict, udp: int | None) -> dict:
    end = res.get("end", {})
    if udp:
        s = end.get("sum", {})
        mbps = s.get("bits_per_second", 0) / 1e6
        extra = {"loss_pct": round(s.get("lost_percent", 0), 2), "pkts": s.get("packets")}
    else:
        mbps = end.get("sum_received", {}).get("bits_per_second", 0) / 1e6
        extra = {"retrans": end.get("sum_sent", {}).get("retransmits"),
                 "bytes_tx": end.get("sum_sent", {}).get("bytes"), "bytes_rx": end.get("sum_received", {}).get("bytes")}  # integrity: both ends
    dt = b["t"] - a["t"]
    e = {k: (b["eth0"][k] - a["eth0"][k]) % 2**32 for k in a["eth0"]}  # 32-bit counters on MIPS32
    cpu = cpu_report(a, b)
    rx_pps = e["rx_packets"] / dt
    tx_pps = e["tx_packets"] / dt
    busy_vpe = sum(cpu[c]["busy"] for c in cpu if c != "cpu") / 100  # VPE-seconds per second
    row = {
        "label": label, "tag": TAG, "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "mbps": round(mbps, 1), **extra,
        **gen_load(),
        "eth0_rx_mbps": round(e["rx_bytes"] * 8 / dt / 1e6, 1), "eth0_tx_mbps": round(e["tx_bytes"] * 8 / dt / 1e6, 1),
        "eth0_rx_pps": int(rx_pps), "eth0_tx_pps": int(tx_pps),
        "eth0_rx_dropped": e["rx_dropped"], "eth0_tx_dropped": e["tx_dropped"],
        "irq_per_s": int((b["irq"] - a["irq"]) / dt), "conntrack": b["ct"], "cpu": cpu,
        # core cycles per CPU-RX packet if the busy VPE time were one 1 GHz pipeline
        "ns_vpe_per_rx_pkt": round(busy_vpe * 1e9 / rx_pps, 0) if rx_pps else None,
    }
    log(f"RESULT {label}: {row['mbps']} Mbit/s {extra} | eth0 rx {row['eth0_rx_mbps']} Mbit/s "
        f"{row['eth0_rx_pps']} pps, tx {row['eth0_tx_mbps']} Mbit/s {row['eth0_tx_pps']} pps, "
        f"drop rx/tx {e['rx_dropped']}/{e['tx_dropped']} | irq/s {row['irq_per_s']} | "
        f"cpu0 {cpu.get('cpu0')} cpu1 {cpu.get('cpu1')} | VPE-ns/pkt {row['ns_vpe_per_rx_pkt']}")
    with JSONL.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


def run(args, local: bool) -> int:
    label = args.label or ("local" if local else "fwd") + \
        f"{'-R' if args.reverse else ''}-P{args.P}{f'-udp{args.udp}-l{args.len}' if args.udp else ''}"
    if local:
        sw(("" if mainline() or not has_nft() else "nft list chain inet fw4 input | grep -q nattest || "
            f"nft insert rule inet fw4 input iifname switch.{LAN_VID} accept comment nattest; ")
           + f"p=$(cat {LOCAL_IPERF_PID} 2>/dev/null); case \"$p\" in ''|*[!0-9]*) p=;; esac; "
           + f"if [ -n \"$p\" ] && [ -r /proc/$p/cmdline ] && "
             f"tr '\\0' '\\n' < /proc/$p/cmdline | grep -Fxq {LOCAL_IPERF_PID}; then :; "
             "elif pidof iperf3 >/dev/null; then echo 'unowned iperf3 is already running' >&2; exit 1; "
           + f"else iperf3 -s -D -B {SW_LAN} --pidfile {LOCAL_IPERF_PID}; fi")
    a = snap()
    if local:
        cli = ["nice", "-n", "19", "ip", "netns", "exec", NS_LAN, "iperf3", "-c", SW_LAN, "-t", str(args.secs),
               "-P", str(args.P), "-J", "-O", "2"] + (["-R"] if args.reverse else []) + \
            (["-u", "-b", f"{args.udp}M", "-l", str(args.len)] if args.udp else [])
        tmo = int((args.secs + 2) * 1.25) + 5
        r = host_run(cli, timeout=tmo)
        res = json.loads(r.stdout)
    else:
        sw(f"echo 1 > {L3_DBG}/clear_route_hits 2>/dev/null; true")
        res = iperf(NS_WAN, args.dst or H_WAN, NS_LAN, args.secs, args.P, args.reverse, args.udp, args.len)
    b = snap()
    if "error" in res:
        log(f"iperf3 error: {res['error']}")
        return 1
    summarize(label, res, a, b, args.udp)
    if not local:
        routes()
    return 0


# ---- l3.c offload knobs (300-17, #59) ---------------------------------------
# l3.c shows a parameter change after 1-2 polls of DELAY_PROBE_TIME (5 s) (docs/ROUTING-OFFLOAD.md).
# Worst case 2 polls, wait 1.25x that, polling once a second; expiry logs and returns 1.
L3_POLL_S = 5
L3_SETTLE_S = 2 * L3_POLL_S * 1.25


def routes() -> str:
    out = sw(f"grep -E 'TABLE|10\\.99|198\\.51|fd99|2001:db8|/0 ' {L3_DBG}/routes; "
             f"echo; head -1 {L3_DBG}/nexthops; grep -v NH_ID {L3_DBG}/nexthops | head -40; "
             f"echo; grep . {L3_PARAMS}/l3_* 2>/dev/null; true", check=False)
    log(out.strip())
    return out


def offload(onlink: int | None, default_v4: int | None, default_v6: int | None) -> int:
    want = {k: v for k, v in (("l3_onlink", onlink), ("l3_default_v4", default_v4),
                              ("l3_default_v6", default_v6)) if v is not None}
    if not sw(f"ls {L3_PARAMS}/l3_onlink 2>/dev/null; true").strip():
        log(f"{L3_PARAMS}/l3_onlink missing: kernel without 300-17")
        return 1
    sw("; ".join(f"echo {v} > {L3_PARAMS}/{k}" for k, v in want.items()) or "true")
    host(["ip", "netns", "exec", NS_LAN, "ping", "-c", "1", "-W", "1", H_WAN], check=False)  # wakes ARP
    t0 = time.time()
    while True:
        out = routes()
        rows = out.splitlines()
        onl = [ln for ln in rows if f" {H_WAN}/32 " in ln]
        dfl = {"l3_default_v4": [ln for ln in rows if " 0.0.0.0/0 " in ln and " fwd " in ln],
               "l3_default_v6": [ln for ln in rows if " ::/0 " in ln and " fwd " in ln]}
        ok = True
        if "l3_onlink" in want:  # the natwan host's own /32 host entry forwards, or is gone
            ok &= bool(onl) and " fwd " in onl[0] if want["l3_onlink"] else not onl
        for k, fam in (("l3_default_v4", "-4"), ("l3_default_v6", "-6")):
            if k in want and sw(f"ip {fam} route show default; true").strip():  # needs dflt-setup
                ok &= bool(dfl[k]) == bool(want[k])
        if ok or time.time() - t0 > L3_SETTLE_S:
            break
        time.sleep(1)  # one table dump per second while waiting for the l3.c poll
    log(f"offload {want}: {'applied' if ok else f'NOT seen after {time.time() - t0:.1f}s (limit {L3_SETTLE_S}s)'}")
    return 0 if ok else 1


def dflt_setup() -> int:
    """Switch default routes via natwan; natwan holds FAR4/FAR6, outside every switch prefix."""
    sw(f"ip route replace default via {H_WAN} dev {svi(WAN_VID)}; "
       f"ip -6 route replace default via {V6[WAN_VID][1]} dev {svi(WAN_VID)}")
    sub = f"{HOST_NIC}.{WAN_VID}"
    host(["ip", "-n", NS_WAN, "addr", "replace", f"{FAR4}/32", "dev", sub])
    host(["ip", "-n", NS_WAN, "-6", "addr", "replace", f"{FAR6}/128", "dev", sub, "nodad"])
    host(["ip", "-n", NS_WAN, "route", "replace", "10.99.1.0/24", "via", SW_WAN])
    r = host_run(["ip", "netns", "exec", NS_LAN, "ping", "-c", "2", "-W", "1", FAR4],
                 check=False, timeout=10)  # 2 pings x 1 s wait + margin
    log(f"ping {NS_LAN} -> {FAR4} (switch default route): {'OK' if r.returncode == 0 else 'FAIL'}")
    routes()
    return 0 if r.returncode == 0 else 1


def pktgen(count: int, size: int) -> int:
    """TX-only cost: in-kernel pktgen on the switch, lan1 -> VLAN 992 -> generator natwan."""
    mac = host(["ip", "netns", "exec", NS_WAN, "cat", f"/sys/class/net/{HOST_NIC}.{WAN_VID}/address"]).strip()
    pg = "/proc/net/pktgen"
    cfg = ([] if mainline() else ["modprobe pktgen"]) + [f"echo rem_device_all > {pg}/kpktgend_0", f"echo add_device {SW_PORT} > {pg}/kpktgend_0"]
    cfg += [f"echo '{c}' > {pg}/{SW_PORT}" for c in (
        f"count {count}", "clone_skb 0", f"pkt_size {size}", "delay 0", f"dst {H_WAN}", f"dst_mac {mac}",
        f"src_min {SW_WAN}", f"src_max {SW_WAN}", f"vlan_id {WAN_VID}", "udp_dst_min 9", "udp_dst_max 9")]
    sw(" && ".join(cfg))
    a = snap()
    # expected >= 5 kpps (CPU TX measured 7.7 kpps at 1400 B): count/5000 s, x1.25, + ssh
    tmo = count / 5000 * 1.25 + 10
    sw(f"echo start > {pg}/pgctrl", tmo=tmo)
    b = snap()
    res = sw(f"grep -A2 Result {pg}/{SW_PORT}")
    cpu = cpu_report(a, b)
    row = {"label": f"pktgen-tx-{size}B", "tag": TAG, "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
           "result": " ".join(res.split()), "cpu": cpu}
    log(f"RESULT pktgen {size} B x {count}: {row['result']} | cpu0 {cpu['cpu0']} cpu1 {cpu.get('cpu1')}")
    with JSONL.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    return 0


def flood(dst: str, secs: float, size: int) -> int:
    """generator-side UDP blaster (runs inside a netns via `_flood`); prints packets sent."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    payload = b"x" * size
    n, end = 0, time.time() + secs
    while time.time() < end:
        for _ in range(256):
            s.sendto(payload, (dst, 9))
        n += 256
    print(n)
    return 0


XDP_TOOL = ROOT / "tmp/xdp/st1008f-xdp"  # scripts/build_xdp_tool.py (#140)


def xdp_attach(mac: str, mode: str) -> None:
    """XDP on eth0 dropping the flood's source MAC (everything else passes); detached by xdp_detach."""
    if not XDP_TOOL.exists():
        raise SystemExit(f"FAIL: {XDP_TOOL.relative_to(ROOT)} missing: python3 scripts/build_xdp_tool.py")
    r = subprocess.run(SSH + ["cat > /tmp/st1008f-xdp && chmod +x /tmp/st1008f-xdp"], input=XDP_TOOL.read_bytes(),
                       capture_output=True, timeout=SSH_TMO_S)
    if r.returncode:
        raise SystemExit(f"FAIL: push {XDP_TOOL.name}: {r.stderr.decode(errors='replace').strip()}")
    out = sw(f"(/tmp/st1008f-xdp eth0 {mac} {mode} > /tmp/xdp.out 2>&1 &); "
             "i=0; while [ $i -lt 30 ] && ! grep -qE 'ATTACHED|BPF_|usage' /tmp/xdp.out 2>/dev/null; do "
             "sleep 0.1 2>/dev/null || sleep 1; i=$((i+1)); done; cat /tmp/xdp.out", check=False)
    log(f"xdp: {out.strip()}")
    if "ATTACHED" not in out:
        raise SystemExit(f"FAIL: XDP attach ({mode}): {out.strip()[-400:]}")


def xdp_detach() -> None:
    log(f"xdp: {sw('killall st1008f-xdp 2>/dev/null; sleep 1; cat /tmp/xdp.out', check=False).strip()}")


def rxdrop(secs: int, size: int, xdp: str | None = None) -> int:
    """RX-only cost: UDP flood to the switch SVI, dropped at lan1 netdev ingress (driver + DSA rx only), or
    with --xdp skb|drv by an XDP program on eth0 (no GRO, no DSA rx, no stack; #140)."""
    mac = host(["ip", "netns", "exec", NS_LAN, "cat", f"/sys/class/net/{HOST_NIC}.{LAN_VID}/address"]).strip()
    if xdp:
        xdp_attach(mac, xdp)
    sw("nft delete table netdev rxdrop 2>/dev/null; nft -f - <<'EOF'\n"
       f"table netdev rxdrop {{ chain in {{ type filter hook ingress device {SW_PORT} priority -500;\n"
       # match the source MAC: the frame may still carry its VLAN tag here, so `ip daddr` misses it
       f"  ether saddr {mac} counter drop\n  }}\n}}\nEOF")
    a = snap()
    generator_upload(Path(__file__), "/tmp/nat_bench.py")
    generator_upload(Path(__file__).with_name("boards.py"), "/tmp/boards.py")
    r = host_run(["nice", "-n", "19", "ip", "netns", "exec", NS_LAN, "python3", "-I", "/tmp/nat_bench.py", "_flood",
                  SW_LAN, str(secs), str(size)], timeout=secs * 1.25 + 5)
    b = snap()
    cnt = sw("nft list table netdev rxdrop | grep counter")
    sw("nft delete table netdev rxdrop")
    if xdp:
        xdp_detach()
    sent = int(r.stdout.strip() or 0)
    dt = b["t"] - a["t"]
    cpu = cpu_report(a, b)
    dropped = int(cnt.split("packets")[1].split()[0])
    pps = dropped / dt
    busy = sum(cpu[c]["busy"] for c in cpu if c != "cpu") / 100
    row = {"label": f"rxdrop-{size}B{'-xdp-' + xdp if xdp else ''}", "tag": TAG, "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "sent": sent,
           "received_pps": int(pps), "cpu": cpu, "ns_vpe_per_pkt": round(busy * 1e9 / pps) if pps else None}
    # RX rate = eth0 packets: with rx-gro-list on (default) the ingress counter sees GRO skbs, not packets
    eth_pps = int(((b["eth0"]["rx_packets"] - a["eth0"]["rx_packets"]) % 2**32) / dt)
    row["eth0_rx_pps"] = eth_pps
    row["ns_vpe_per_pkt"] = round(busy * 1e9 / eth_pps) if eth_pps else None
    log(f"RESULT rxdrop {size} B{' xdp ' + xdp if xdp else ''}: host sent {sent} ({sent/secs:.0f} pps), eth0 rx {eth_pps} pps, ingress-dropped "
        f"{int(pps)} pps | cpu0 {cpu['cpu0']} cpu1 {cpu.get('cpu1')} | VPE-ns/pkt {row['ns_vpe_per_pkt']}")
    with JSONL.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    return 0


# ---- IPv6: routed (no NAT) through the ASIC -----------------------------------
V6 = {LAN_VID: ("fd99:1::1", "fd99:1::2", NS_LAN, "fd99:11::5", "fd99:11::/64"),
      WAN_VID: ("fd99:2::1", "fd99:2::2", NS_WAN, "fd99:22::5", "fd99:22::/64")}


def v6_setup() -> int:
    """Gateway-routed v6 (far /64 behind each host) -> eligible for ASIC forwarding (l3.c)."""
    cmds = []
    for vid, (svi6, hip, ns, far, farnet) in V6.items():
        cmds += [f"ip -6 addr replace {svi6}/64 dev {svi(vid)} nodad",
                 f"ip -6 route replace {farnet} via {hip} dev {svi(vid)}"]
    sw("; ".join(cmds))
    for vid, (svi6, hip, ns, far, farnet) in V6.items():
        sub = f"{HOST_NIC}.{vid}"
        host(["ip", "-n", ns, "-6", "addr", "replace", f"{hip}/64", "dev", sub, "nodad"])
        host(["ip", "-n", ns, "-6", "addr", "replace", f"{far}/128", "dev", sub, "nodad"])
        host(["ip", "-n", ns, "-6", "route", "replace", "default", "via", svi6])
    r = host_run(["ip", "netns", "exec", NS_LAN, "ping", "-6", "-c", "3", "-W", "1",
                  "-I", V6[LAN_VID][3], V6[WAN_VID][3]], check=False, timeout=10)
    log(f"v6 ping far->far: {'OK' if r.returncode == 0 else 'FAIL'}")
    log(sw("grep fd99 /sys/kernel/debug/realtek_otto_l3/routes; true"))
    return 0 if r.returncode == 0 else 1


def v6_run(secs: int, streams: int, onlink: bool, dst: str | None = None, reverse: bool = False) -> int:
    src = V6[LAN_VID][1] if onlink else V6[LAN_VID][3]
    dst = dst or (V6[WAN_VID][1] if onlink else V6[WAN_VID][3])
    sw("echo 1 > /sys/kernel/debug/realtek_otto_l3/clear_route_hits; true")
    a = snap()
    res = iperf(NS_WAN, dst, NS_LAN, secs, streams, reverse, None, None, ipv6=True, src_ip=src)
    b = snap()
    if "error" in res:
        log(f"iperf3 error: {res['error']}")
        return 1
    summarize(f"v6-{'onlink' if onlink else 'gw'}-{dst}-tcp-P{streams}-{secs}s{'-R' if reverse else ''}", res, a, b, None)
    log(sw("grep fd99 /sys/kernel/debug/realtek_otto_l3/routes; true"))
    return 0


# ---- IPv4 far-to-far through the ASIC (same shape as the v6 pair; #250) -------------------------
V4 = {LAN_VID: (SW_LAN, H_LAN, NS_LAN, "10.99.11.5", "10.99.11.0/24"),
      WAN_VID: (SW_WAN, H_WAN, NS_WAN, "10.99.22.5", "10.99.22.0/24")}


def v4_setup() -> int:
    """Gateway-routed v4 (far /24 behind each host) -> ASIC forwarding, same as v6_setup."""
    sw("; ".join(f"ip route replace {farnet} via {hip} dev {svi(vid)}" for vid, (_, hip, _, _, farnet) in V4.items()))
    for vid, (svi4, hip, ns, far, farnet) in V4.items():
        host(["ip", "-n", ns, "addr", "replace", f"{far}/32", "dev", f"{HOST_NIC}.{vid}"])
        host(["ip", "-n", ns, "route", "replace", "default", "via", svi4])
    r = host_run(["ip", "netns", "exec", NS_LAN, "ping", "-c", "3", "-W", "1", "-I", V4[LAN_VID][3], V4[WAN_VID][3]],
                 check=False, timeout=10)
    log(f"v4 ping far->far: {'OK' if r.returncode == 0 else 'FAIL'}")
    log(sw("grep -E '10.99.(11|22)' /sys/kernel/debug/realtek_otto_l3/routes; true"))
    return 0 if r.returncode == 0 else 1


def v4_run(secs: int, streams: int, reverse: bool) -> int:
    sw("echo 1 > /sys/kernel/debug/realtek_otto_l3/clear_route_hits; true")
    a = snap()
    res = iperf(NS_WAN, V4[WAN_VID][3], NS_LAN, secs, streams, reverse, None, None, src_ip=V4[LAN_VID][3])
    b = snap()
    if "error" in res:
        log(f"iperf3 error: {res['error']}")
        return 1
    summarize(f"v4-far-tcp-P{streams}-{secs}s{'-R' if reverse else ''}", res, a, b, None)
    log(sw("grep -E '10.99.(11|22)' /sys/kernel/debug/realtek_otto_l3/routes; true"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("link-check", help="short generator-to-host 10G iperf3 check; sw2 stays idle")
    l.add_argument("--secs", type=int, default=3)
    sub.add_parser("generator-check", help="check the generator benchmark namespaces for active processes")
    sub.add_parser("build-udpblast", help="build the static-musl UDP helper used by the generator generator")
    sub.add_parser("setup")
    m = sub.add_parser("mode")
    m.add_argument("mode", choices=["nat", "nat-ft", "nat-hw", "route", "route-ft", "route-hw"])
    for name in ("run", "local"):
        r = sub.add_parser(name)
        r.add_argument("--secs", type=int, default=15)
        r.add_argument("-P", type=int, default=4)
        r.add_argument("--reverse", action="store_true")
        r.add_argument("--udp", type=int, default=None, help="UDP target Mbit/s")
        r.add_argument("--len", type=int, default=1460, help="UDP payload bytes")
        r.add_argument("--label", default=None)
        r.add_argument("--dst", default=None, help=f"natwan address to reach (e.g. {FAR4} after dflt-setup)")
    o = sub.add_parser("offload")
    o.add_argument("--onlink", type=int, choices=[0, 1], default=None)
    o.add_argument("--default-v4", type=int, choices=[0, 1], default=None,
                   help="IPv4 default route offload; keep 0 where the switch NATs (#58)")
    o.add_argument("--default-v6", type=int, choices=[0, 1], default=None)
    sub.add_parser("dflt-setup")
    sub.add_parser("routes")
    g = sub.add_parser("pktgen")
    g.add_argument("--count", type=int, default=100000)
    g.add_argument("--size", type=int, default=1400)
    d = sub.add_parser("rxdrop")
    d.add_argument("--secs", type=int, default=10)
    d.add_argument("--size", type=int, default=1400)
    d.add_argument("--xdp", choices=["skb", "drv"], help="drop with an XDP program on eth0 instead of nft ingress (#140)")
    f = sub.add_parser("_flood")
    f.add_argument("dst")
    f.add_argument("secs", type=float)
    f.add_argument("size", type=int)
    sub.add_parser("v6-setup")
    v = sub.add_parser("v6-run")
    v.add_argument("--secs", type=int, default=10)
    v.add_argument("-P", type=int, default=4)
    v.add_argument("--onlink", action="store_true", help="host-to-host on-link (expect CPU trap)")
    v.add_argument("--dst", default=None, help="far v6 address on natwan (e.g. one behind 2000::/3)")
    v.add_argument("--reverse", action="store_true")
    sub.add_parser("v4-setup")
    v4 = sub.add_parser("v4-run")
    v4.add_argument("--secs", type=int, default=10)
    v4.add_argument("-P", type=int, default=4)
    v4.add_argument("--reverse", action="store_true")
    sub.add_parser("status")
    t = sub.add_parser("teardown")
    t.add_argument("--generator-only", action="store_true", help="remove idle generator benchmark namespaces without touching the switch")
    a = ap.parse_args()
    if a.cmd == "_flood":
        return flood(a.dst, a.secs, a.size)
    log(f"=== nat_bench {' '.join(sys.argv[1:])} ===")
    if a.cmd == "link-check":
        return generator_link_check(a.secs)
    if a.cmd == "generator-check":
        idle = generator_idle()
        if idle:
            log("generator benchmark namespaces are idle")
        return 0 if idle else 2
    if a.cmd == "build-udpblast":
        ensure_udpblast()
        return 0
    if a.cmd == "setup":
        return setup()
    if a.cmd == "mode":
        return set_mode(a.mode)
    if a.cmd in ("run", "local"):
        return run(a, a.cmd == "local")
    if a.cmd == "pktgen":
        return pktgen(a.count, a.size)
    if a.cmd == "rxdrop":
        return rxdrop(a.secs, a.size, a.xdp)
    if a.cmd == "v6-setup":
        return v6_setup()
    if a.cmd == "v6-run":
        return v6_run(a.secs, a.P, a.onlink, a.dst, a.reverse)
    if a.cmd == "v4-setup":
        return v4_setup()
    if a.cmd == "v4-run":
        return v4_run(a.secs, a.P, a.reverse)
    if a.cmd == "offload":
        return offload(a.onlink, a.default_v4, a.default_v6)
    if a.cmd == "dflt-setup":
        return dflt_setup()
    if a.cmd == "routes":
        routes()
        return 0
    if a.cmd == "status":
        return status()
    return teardown(a.generator_only)


if __name__ == "__main__":
    sys.exit(main())
