#!/usr/bin/env python3
"""router_test: scripted test environment for the opt-in router profile (#215). Fake addresses only.

Topology (generator = selwyn Realtek 10G NIC on sw2 lan4, test VLANs only, never routed into 192.168.25.0/24):
  netns isp    <NIC>.992  10.99.2.1/24 + 2001:db8:99:2::1  DHCPv4 + DNS (dnsmasq), RA + DHCPv6-PD /60 (router_test_isp6.py),
                          "internet" host 45.54.76.5 on lo (echo-source :8080, FTP :21, SIP :5060, iperf3 :5201)
  netns lanc1..3 macvlans on <NIC>.991, LAN 10.99.1.0/24 behind sw2 (lanc1 = reserved MAC, lanc3 = static .3:
                          syslog sink, port-forward target, and the ssh path to sw2 while the profile is applied)
  sw2: profile applied with st1008f.router.* test overrides: LAN 10.99.1.254/24 on its own bridge VLAN 991 (lan4:t),
       WAN VLAN 992 on lan4 (tagged); VLAN 1 (the house LAN) is never given DHCP/RA. Fake registry fixture, 33 entries.
Run: ./dev.py router-test [run|setup|teardown|status]   Log ./tmp/logs/router_test.log, results ./tmp/logs/router_test.jsonl
Teardown always reverts the profile and removes the test options, netns and VLAN sub-interfaces. No loops, no soaks.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nat_bench as nb  # noqa: E402  (iperf/snap/summarize helpers; its sw() is replaced below)
import router_profile_render as rpr  # noqa: E402

LOG = ROOT / "tmp/logs/router_test.log"
RESULTS = ROOT / "tmp/logs/router_test.jsonl"
WORK = ROOT / "tmp/router-test"
SW_IP = nb.SW_IP
# VLAN sub-interfaces share the parent's MAC: never take a dotted name
NIC = next((p.name for p in Path("/sys/class/net").iterdir() if "." not in p.name and (p / "address").exists()
            and (p / "address").read_text().strip().lower() == nb.bench_nic.__globals__["BENCH_NIC_MAC"]), nb.HOST_NIC)
LAN_VID, WAN_VID = 991, 992
SW_PORT = nb.SW_PORT
LAN_GW, ISP_GW, INET = "10.99.1.254", "10.99.2.1", "45.54.76.5"   # not TEST-NET: dnsmasq stop-dns-rebind drops those answers
SINK_IP = "10.99.1.3"
DOMAIN = "test.invalid"
UPSTREAM_NAME = "inet.upstream.example"   # not .invalid: dnsmasq answers .invalid locally, never forwards it
NS = {"isp": WAN_VID, "lanc1": LAN_VID, "lanc2": LAN_VID, "lanc3": LAN_VID}
MAC = {"lanc1": None, "lanc2": "02:99:00:00:91:02", "lanc3": "02:99:00:00:91:03", "isp": "02:99:00:00:99:02"}
STATE = {"via": "house"}
RESULT_ROWS: list[dict] = []
SSH_OPTS = ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
PKGS = ("network", "firewall", "dhcp", "system")


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def check(name: str, status: str, detail: str = "") -> bool:
    """status PASS | FAIL | SKIP (SKIP = could not be done, reported, never faked)."""
    log(f"CHECK {status:4} {name}: {detail}")
    row = {"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "check": name, "status": status, "detail": detail}
    RESULT_ROWS.append(row)
    with RESULTS.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    return status == "PASS"


def ok(name: str, cond: bool, detail: str = "") -> bool:
    return check(name, "PASS" if cond else "FAIL", detail)


# ---- selwyn side ----------------------------------------------------------------
def H(cmd: list[str], ns: str | None = None, check_rc: bool = False, timeout: float = 15) -> subprocess.CompletedProcess:
    full = ["sudo", "-n"] + (["ip", "netns", "exec", ns] if ns else []) + cmd
    try:
        r = subprocess.run(full, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"timeout {timeout}s: {' '.join(full)}")
    if check_rc and r.returncode:
        raise SystemExit(f"failed rc={r.returncode}: {' '.join(full)}\n{r.stderr.strip()}")
    return r


def bg(cmd: list[str], ns: str, logname: str) -> None:
    """Daemon in a netns; stopped by killing the netns' pids at teardown."""
    WORK.mkdir(parents=True, exist_ok=True)
    f = open(WORK / logname, "ab")
    subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", ns] + cmd, stdout=f, stderr=f, stdin=subprocess.DEVNULL,
                     start_new_session=True)


def netns_exist(ns: str) -> bool:
    return ns in H(["ip", "netns", "list"]).stdout.split()


def wait_for(fn, limit: float, step: float = 1.0):
    """Poll fn() until truthy or limit seconds; returns (value, elapsed). The limit is stated at each call site."""
    t0 = time.time()
    while True:
        try:
            v = fn()
        except SystemExit:
            v = None
        if v:
            return v, time.time() - t0
        if time.time() - t0 > limit:
            return None, time.time() - t0
        time.sleep(step)


def wait_load(limit_s: int = 300) -> dict:
    """Functional checks do not depend on selwyn load; the short iperf rows do. Wait up to limit_s for load1 < ncpu/4."""
    n = os.cpu_count() or 1
    thr = n / 4
    t0 = time.time()
    while os.getloadavg()[0] > thr and time.time() - t0 < limit_s:
        time.sleep(10)
    l1 = os.getloadavg()[0]
    log(f"selwyn load1 {l1:.2f} on {n} CPUs (threshold {thr:.1f}, waited {time.time() - t0:.0f}s of max {limit_s}s)")
    return {"gen_load1": round(l1, 2), "gen_ncpu": n, "loaded": l1 > thr}


# ---- sw2 side -------------------------------------------------------------------
def ssh_cmd(cmd: str) -> list[str]:
    base = ["ssh"] + SSH_OPTS
    if STATE["via"] == "house":
        return base + [f"root@{SW_IP}", cmd]
    return ["sudo", "-n", "ip", "netns", "exec", "lanc3", "sudo", "-n", "-u", os.environ.get("USER", "dan")] + base + [f"root@{LAN_GW}", cmd]


def sw_rc(cmd: str, tmo: float = 20, stdin: str | None = None) -> tuple[int, str, str]:
    try:
        r = subprocess.run(ssh_cmd(cmd), capture_output=True, text=True, timeout=tmo, input=stdin)
    except subprocess.TimeoutExpired:
        return 255, "", f"ssh timeout {tmo}s: {cmd}"
    return r.returncode, r.stdout, r.stderr


def sw(cmd: str, check: bool = True, tmo: float = 20) -> str:
    rc, out, err = sw_rc(cmd, tmo)
    if check and rc:
        raise SystemExit(f"sw2 cmd failed rc={rc} via {STATE['via']}: {cmd}\n{err.strip()}")
    return out


def sw_up() -> bool:
    if STATE["via"] == "house":   # NM drops the lease on lan4 flaps and the house DHCP never answers via sw2: keep selwyn's reserved address
        # metric 250 > enp5s0's 200: house LAN must not prefer a link this test bounces (awto-terminal#159)
        H(["ip", "addr", "add", "192.168.25.34/24", "dev", NIC, "metric", "250"])
    return sw_rc("true", tmo=8)[0] == 0


def uci_dump() -> str:
    return "".join(sw(f"uci export {p}") for p in PKGS)


nb.sw = sw  # nat_bench.snap()/iperf helpers talk to the box through this
nb.LOG = LOG
nb.JSONL = ROOT / "tmp/logs/router_test_perf.jsonl"


# ---- fixtures ---------------------------------------------------------------------
def fake_registry() -> Path:
    """33 hosts (29 reserved|both, 4 static), same schema as ip-registry.toml; 10.99.1.10-.42, locally administered MACs."""
    lines = ['[network]', 'subnet = "10.99.1.0/24"', 'prefix = 24', f'gateway = "{LAN_GW}"', f'dns = ["{LAN_GW}"]',
             f'domain = "{DOMAIN}"', 'dhcp_pool = ["10.99.1.100", "10.99.1.179"]', '']
    for i in range(1, 34):
        mode = "static" if i in (7, 14, 21, 28) else ("both" if i % 5 == 0 else "reserved")
        lines += ["[[host]]", f'ip = "10.99.1.{9 + i}"', f'name = "fake-host-{i:02d}"',
                  f'mac = "02-99-AA-00-00-{i:02X}"', f'mode = "{mode}"', 'status = "active"', ""]
    p = WORK / "registry-fake.toml"
    WORK.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines))
    return p


RESERVED = ("02:99:aa:00:00:01", "10.99.1.10", "fake-host-01")   # lanc1


def render_fixture() -> Path:
    out = WORK / "profile"
    n = rpr.render_to(out, str(fake_registry()))
    ok("fixture: reservations rendered through dhcp_hosts_from_registry", n == 29, f"{n} reservations from 33 fake hosts")
    return out


# ---- host (selwyn) topology -------------------------------------------------------
def host_teardown() -> None:
    for ns in NS:
        if netns_exist(ns):
            for pid in H(["ip", "netns", "pids", ns]).stdout.split():
                H(["kill", pid])
    for ns in NS:
        H(["ip", "netns", "del", ns])
    # netns deletion releases the macvlans asynchronously: retry the VLAN sub-interface delete for up to 5 s
    for vid in (LAN_VID, WAN_VID):
        wait_for(lambda: (H(["ip", "link", "del", f"{NIC}.{vid}"]), H(["ip", "link", "show", f"{NIC}.{vid}"]).returncode != 0)[1], 5, 0.5)


def host_setup() -> None:
    host_teardown()
    WORK.mkdir(parents=True, exist_ok=True)
    for vid in (LAN_VID, WAN_VID):
        H(["ip", "link", "add", "link", NIC, "name", f"{NIC}.{vid}", "type", "vlan", "id", str(vid)], check_rc=True)
        H(["ip", "link", "set", f"{NIC}.{vid}", "mtu", "1500"])
    for ns in NS:
        H(["ip", "netns", "add", ns], check_rc=True)
        H(["ip", "-n", ns, "link", "set", "lo", "up"])
    # isp: the VLAN sub-interface itself; clients: macvlans on the LAN sub-interface (own MACs)
    H(["ip", "link", "set", f"{NIC}.{WAN_VID}", "netns", "isp"], check_rc=True)
    H(["ip", "-n", "isp", "link", "set", f"{NIC}.{WAN_VID}", "address", MAC["isp"], "up"])
    H(["ip", "-n", "isp", "addr", "add", f"{ISP_GW}/24", "dev", f"{NIC}.{WAN_VID}"])
    H(["ip", "-n", "isp", "addr", "add", f"{INET}/32", "dev", "lo"])
    H(["ip", "-n", "isp", "-6", "addr", "add", "2001:db8:99:2::1/64", "dev", f"{NIC}.{WAN_VID}", "nodad"])
    H(["ip", "link", "set", f"{NIC}.{LAN_VID}", "up"])
    MAC["lanc1"] = RESERVED[0]
    for i, ns in enumerate(("lanc1", "lanc2", "lanc3"), 1):
        ifn = f"lc{i}"
        H(["ip", "link", "add", "link", f"{NIC}.{LAN_VID}", "name", ifn, "type", "macvlan", "mode", "bridge"], check_rc=True)
        H(["ip", "link", "set", ifn, "address", MAC[ns]])
        H(["ip", "link", "set", ifn, "netns", ns], check_rc=True)
        H(["ip", "-n", ns, "link", "set", ifn, "mtu", "1500", "up"])
    H(["ip", "-n", "lanc3", "addr", "add", f"{SINK_IP}/24", "dev", "lc3"])
    H(["ip", "-n", "lanc3", "route", "add", "default", "via", LAN_GW])   # port-forward replies to 10.99.2.x go back via sw2
    # isp daemons
    leases = WORK / "isp.leases"
    bg(["dnsmasq", "-k", "--user=root", "--conf-file=/dev/null", "--no-hosts", "--no-resolv", "--bind-interfaces",
        f"--interface={NIC}.{WAN_VID}", f"--listen-address={ISP_GW}", "--dhcp-range=10.99.2.100,10.99.2.110,2m",
        f"--dhcp-option=option:router,{ISP_GW}", f"--dhcp-option=option:dns-server,{ISP_GW}",
        f"--address=/{UPSTREAM_NAME}/{INET}", "--local=/upstream.example/", "--log-queries", f"--log-facility={WORK}/isp-dnsmasq.log",
        f"--dhcp-leasefile={leases}", "--pid-file="], "isp", "isp-dnsmasq.out")
    bg([sys.executable, str(ROOT / "scripts/router_test_isp6.py"), "--iface", f"{NIC}.{WAN_VID}", "--mac", MAC["isp"],
        "--log", str(ROOT / "tmp/logs/router_test_isp6.log")], "isp", "isp6.out")
    bg(["socat", f"TCP-LISTEN:8080,fork,reuseaddr,bind={INET}", "SYSTEM:echo $SOCAT_PEERADDR"], "isp", "isp-echo.out")
    bg([sys.executable, str(ROOT / "scripts/router_test.py"), "_ftpd", INET], "isp", "isp-ftpd.out")
    (WORK / "sip.rx").unlink(missing_ok=True)
    bg(["socat", "-u", f"UDP-RECV:5060,bind={INET},reuseaddr", f"OPEN:{WORK}/sip.rx,creat,append"], "isp", "isp-sip.out")
    # lanc3: syslog sink + port-forward target
    (WORK / "syslog.rx").unlink(missing_ok=True)
    bg(["socat", "-u", f"UDP-RECV:514,bind={SINK_IP},reuseaddr", f"OPEN:{WORK}/syslog.rx,creat,append"], "lanc3", "sink.out")
    bg(["socat", "TCP-LISTEN:7000,fork,reuseaddr", "SYSTEM:echo pf-ok"], "lanc3", "pf.out")
    log("host: netns isp + lanc1..3 up (VLAN 991/992 on " + NIC + "); daemons started")


def ftpd(bind: str) -> None:
    """Tiny active-mode FTP server (stdlib): control on bind:21, PORT recorded, data connection made back to it."""
    import socket
    import threading
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((bind, 21))
    srv.listen(5)

    def handle(c):
        f = c.makefile("rw", newline="\r\n")
        f.write("220 test\n"); f.flush()
        port = None
        for line in f:
            cmd = line.strip().split(" ", 1)
            v = cmd[0].upper()
            if v == "USER": f.write("331 ok\n")
            elif v == "PASS": f.write("230 ok\n")
            elif v == "PORT":
                p = cmd[1].split(",")
                port = (".".join(p[:4]), int(p[4]) * 256 + int(p[5]))
                open(os.environ.get("FTPD_LOG", str(WORK / "ftpd.port")), "a").write(f"{port[0]}:{port[1]}\n")
                f.write("200 ok\n")
            elif v in ("TYPE", "NOOP"): f.write("200 ok\n")
            elif v == "LIST" and port:
                f.write("150 here\n"); f.flush()
                try:
                    d = socket.create_connection(port, timeout=4, source_address=(bind, 0))   # from the server address: the ALG expectation matches it
                    d.sendall(b"-rw-r--r-- 1 u g 5 Jan 1 00:00 hello\r\n"); d.close()
                    f.write("226 done\n")
                except OSError as e:
                    f.write(f"425 cannot connect {e}\n")
            elif v == "QUIT":
                f.write("221 bye\n"); f.flush(); break
            else: f.write("502 no\n")
            f.flush()
        c.close()
    while True:
        c, _ = srv.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()


# ---- clients ------------------------------------------------------------------------
def dhcp(ns: str, ifn: str) -> dict:
    """udhcpc one-shot with scripts/router_test_udhcpc_env.py as the 'script' (prints the lease env): prints the lease as env lines; we apply it ourselves."""
    r = H(["busybox", "udhcpc", "-i", ifn, "-n", "-q", "-f", "-t", "3", "-T", "2", "-s", str(ROOT / "scripts/router_test_udhcpc_env.py")], ns=ns, timeout=20)
    kv = dict(m.groups() for m in re.finditer(r"^(ip|subnet|router|dns|lease|domain|serverid)=(.*)$", r.stdout, re.M))
    if "ip" in kv:
        pl = ipaddress.ip_network(f"0.0.0.0/{kv['subnet']}").prefixlen
        H(["ip", "-n", ns, "addr", "flush", "dev", ifn])
        H(["ip", "-n", ns, "addr", "add", f"{kv['ip']}/{pl}", "dev", ifn])
        H(["ip", "-n", ns, "route", "replace", "default", "via", kv["router"]])
    else:
        kv["err"] = (r.stdout + r.stderr)[-300:]
    return kv


def q(ns: str, cmd: list[str], timeout: float = 15) -> str:
    return H(cmd, ns=ns, timeout=timeout).stdout.strip()


def tcp_get(ns: str, ip: str, port: int, src: str | None = None) -> str:
    """Connect from netns, read until EOF (servers here answer one line and close); 4 s covers connect + one RTT."""
    code = ("import socket,sys;s=socket.socket();s.settimeout(4)\n"
            + (f"s.bind(('{src}',0))\n" if src else "")
            + f"s.connect(('{ip}',{port}));d=b''\n"
            "while True:\n    c=s.recv(200)\n    if not c: break\n    d+=c\n"
            "print(d.decode().strip())")
    r = H([sys.executable, "-c", code], ns=ns, timeout=10)
    return r.stdout.strip() or r.stderr.strip()[-120:]


def wan_ip() -> str:
    out = sw(f"ip -4 -o addr show dev switch.{WAN_VID}", check=False)
    m = re.search(r"inet (\S+)/", out)
    return m.group(1) if m else ""


# ---- phases ---------------------------------------------------------------------------
def prof(cmd: str) -> tuple[int, str]:
    rc, out, err = sw_rc(f"st1008f-router-profile {cmd}", tmo=40)
    return rc, (out + err).strip()


def set_options() -> None:
    sw("touch /etc/config/st1008f; uci -q get st1008f.router >/dev/null || uci set st1008f.router=router")
    opts = {"wan_port": SW_PORT, "wan_vlan": WAN_VID, "wan_flags": "t", "lan_ip": LAN_GW, "lan_prefix": 24,
            "syslog_ip": SINK_IP, "domain": DOMAIN, "lan_vlan": LAN_VID, "lan_vlan_ports": f"{SW_PORT}:t",
            "hosts_file": "/tmp/st1008f-router-test/hosts.uci"}
    sw(" && ".join(f"uci set st1008f.router.{k}='{v}'" for k, v in opts.items()) + " && uci commit st1008f")


def push_hosts(d: Path) -> None:
    sw_rc("mkdir -p /tmp/st1008f-router-test && cat > /tmp/st1008f-router-test/hosts.uci",
          stdin=(d / "hosts.uci").read_text())


def sw_ssh_wait(via: str, limit: float, what: str) -> float | None:
    STATE["via"] = via
    v, el = wait_for(sw_up, limit, 2)
    log(f"{what}: sw2 reachable via {via}: {'yes' if v else 'NO'} after {el:.0f}s (limit {limit:.0f}s)")
    return el if v else None


def apply_profile(now: bool = True) -> bool:
    """apply --now drops the house-side session (LAN moves to VLAN 991): run detached, then reach sw2 via lanc3."""
    sw("(st1008f-router-profile apply --now >/tmp/router-apply.log 2>&1 &)")
    t0 = time.time()
    # reconfig takes ~10 s on sw2 (network reload + VLAN rebuild); 45 s = 4x
    time.sleep(3)
    el = sw_ssh_wait("test", 45, "apply --now")
    if el is None:
        return ok("apply --now", False, "sw2 not reachable on the test LAN 10.99.1.254 after 45 s")
    log("apply log: " + sw("cat /tmp/router-apply.log", check=False).strip().replace("\n", " | "))
    ok("apply --now", "applied:" in sw("cat /tmp/router-apply.log", check=False),
       f"sw2 back on test LAN after {time.time() - t0:.0f}s")
    return True


def checks_services(tag: str) -> None:
    # apply --now returns while netifd still reloads; odhcpd (re)starts a few s later: 15 s bound (reload ~10 s)
    cmd = "pidof dnsmasq >/dev/null && echo dnsmasq; pidof odhcpd >/dev/null && echo odhcpd; true"
    wait_for(lambda: len(sw(cmd, check=False).split()) == 2, 15, 1)
    run = sw(cmd, check=False).split()
    ok(f"{tag}: dnsmasq + odhcpd running", sorted(run) == ["dnsmasq", "odhcpd"], f"running: {run}")
    rc = sw("ls /etc/rc.d | grep -c 'dnsmasq\\|odhcpd'; true", check=False).strip()
    ok(f"{tag}: dnsmasq + odhcpd enabled (rc.d links)", rc.isdigit() and int(rc) >= 2, f"links: {rc}")
    ok(f"{tag}: profile status applied", "applied" in sw("st1008f-router-profile status", check=False))
    ok(f"{tag}: LAN address", f"inet {LAN_GW}/24" in sw("ip -4 addr show dev switch.991", check=False), "switch.991")


def checks_functional(perf: bool, load: dict) -> None:
    # WAN DHCPv4
    wip, el = wait_for(wan_ip, 30, 1)   # DHCP offer/ack ~1 s + netifd; 30 s
    ok("WAN DHCPv4 lease from isp", bool(wip) and wip.startswith("10.99.2."), f"{wip} after {el:.0f}s")
    gw = sw("ip -4 route show default", check=False).strip()
    ok("WAN default route via isp", f"via {ISP_GW}" in gw, gw)
    # PD /60
    def pd():
        j = sw("ifstatus wan6 2>/dev/null | jsonfilter -e '@[\"ipv6-prefix\"][0].address' -e '@[\"ipv6-prefix\"][0].mask'", check=False).split()
        return j if len(j) == 2 else None
    j, el = wait_for(pd, 40, 2)   # RA wait + solicit/advertise/request/reply: a few s; 40 s
    ok("DHCPv6-PD /60 received on wan6", bool(j) and j[1] == "60" and j[0].startswith("2001:db8:99:1"), f"{j} after {el:.0f}s")
    pdp = (j or ["?"])[0]
    # lan clients
    H(["ip", "link", "set", "lc1", "up"], ns="lanc1")
    k1 = dhcp("lanc1", "lc1")
    ok("DHCPv4 reservation honoured (lanc1, reserved MAC)", k1.get("ip") == RESERVED[1], f"got {k1.get('ip')} want {RESERVED[1]} {k1.get('err', '')}")
    k2 = dhcp("lanc2", "lc2")
    ip2 = ipaddress.ip_address(k2.get("ip", "0.0.0.0"))
    ok("DHCPv4 lease inside pool .100-.149 (lanc2)", ipaddress.ip_address("10.99.1.100") <= ip2 <= ipaddress.ip_address("10.99.1.149"), f"{ip2}")
    ok("DHCPv4 options: router, dns, domain, lease", k2.get("router") == LAN_GW and k2.get("dns", "").split()[0:1] == [LAN_GW]
       and k2.get("domain") == DOMAIN and k2.get("lease") in ("7200", "7199"), str({k: k2.get(k) for k in ("router", "dns", "domain", "lease")}))
    conf = sw("grep -h 'dhcp-range' /var/etc/dnsmasq.conf.*; grep -hc '^dhcp-host=' /var/etc/dnsmasq.conf.*", check=False)
    ok("dnsmasq: pool bounds .100-.149 and 29 reservations", "10.99.1.100,10.99.1.149" in conf and conf.strip().endswith("29"), conf.replace("\n", " | "))
    # DNS
    a = q("lanc2", ["dig", "+short", "+time=2", "+tries=1", f"@{LAN_GW}", UPSTREAM_NAME])
    if a != INET:
        full = q("lanc2", ["dig", "+time=2", "+tries=1", f"@{LAN_GW}", UPSTREAM_NAME])
        log("DNS debug: " + re.sub(r"\s+", " ", full)[:300] + " | resolv.auto: " + sw("cat /tmp/resolv.conf.d/resolv.conf.auto /tmp/resolv.conf.auto 2>&1 | tr '\\n' ' '; grep -h 'server=' /var/etc/dnsmasq.conf.* | tr '\\n' ' '", check=False)
            + " | isp log: " + re.sub(r"\s+", " ", H(["tail", "-c", "400", str(WORK / "isp-dnsmasq.log")]).stdout))
    ok("DNS forward via isp (lanc2 -> sw2 -> isp)", a == INET, a)
    n = q("lanc2", ["dig", "+short", "+time=2", "+tries=1", f"@{LAN_GW}", f"{RESERVED[2]}.{DOMAIN}"])
    ok("DNS local names for reservations (owner: keep)", n == RESERVED[1], n)
    nx = q("lanc2", ["dig", "+time=2", "+tries=1", f"@{LAN_GW}", f"nothere.{DOMAIN}"])
    ok("DNS local domain not forwarded (NXDOMAIN)", "NXDOMAIN" in nx, "status: " + (re.search(r"status: (\w+)", nx) or [None, "?"])[1])
    # RA / SLAAC / RDNSS on lanc2
    cap = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", "lanc2", "timeout", "20", "tcpdump", "-l", "-i", "lc2", "-vv", "-c", "1",
                            "icmp6 and ip6[40]==134"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    H(["sysctl", "-w", "net.ipv6.conf.lc2.accept_ra=2"], ns="lanc2")
    H(["ip", "link", "set", "lc2", "down"], ns="lanc2"); H(["ip", "link", "set", "lc2", "up"], ns="lanc2")
    try:
        ra_txt = cap.communicate(timeout=25)[0]
    except subprocess.TimeoutExpired:
        cap.kill(); ra_txt = ""
    ok("RA seen on LAN with RDNSS option", "rdnss" in ra_txt.lower() and "router lifetime" in ra_txt.lower(),
       " ".join(l.strip() for l in ra_txt.splitlines() if "rdnss" in l.lower() or "lifetime" in l.lower())[:200])
    def slaac():
        o = q("lanc2", ["ip", "-6", "-o", "addr", "show", "dev", "lc2", "scope", "global"])
        return re.findall(r"inet6 (2001:db8:99:1[0-9a-f]*:[^/ ]+)/64", o) or None
    s, el = wait_for(slaac, 15, 1)
    pdnet = ipaddress.ip_network(pdp + "/60", strict=False) if pdp != "?" else None
    ok("SLAAC address in the delegated /60 (lanc2)", bool(s) and bool(pdnet) and ipaddress.ip_address(s[0]) in pdnet, f"{s} pd={pdnet} after {el:.0f}s")
    # NAT functional
    src = tcp_get("lanc1", INET, 8080)
    ok("NAT: isp sees the WAN address, not the LAN client", src == wip and src != k1.get("ip"), f"seen {src} wan {wip}")
    # conntrack timeouts + syncookies
    ct = sw("for f in tcp_timeout_established udp_timeout udp_timeout_stream icmp_timeout; do cat /proc/sys/net/netfilter/nf_conntrack_$f; done; cat /proc/sys/net/ipv4/tcp_syncookies", check=False).split()
    ok("conntrack timeouts + syncookies applied", ct == ["7440", "60", "180", "30", "1"], f"est/udp/stream/icmp/syncookies {ct}")
    # syslog
    mark = f"router-test-{int(time.time())}"
    sw(f"logger -t router_test {mark}")
    sink, el = wait_for(lambda: mark in (WORK / "syslog.rx").read_text(errors="replace") if (WORK / "syslog.rx").exists() else False, 10, 1)
    ok("syslog line reaches the sink (10.99.1.3:514)", bool(sink), f"after {el:.0f}s")
    # port forward (test-only rule; the ER605's two are disabled)
    sw("uci add firewall redirect >/dev/null; uci set firewall.@redirect[-1].name=router_test_pf; uci set firewall.@redirect[-1].src=wan; "
       f"uci set firewall.@redirect[-1].proto=tcp; uci set firewall.@redirect[-1].src_dport=7000; uci set firewall.@redirect[-1].dest=lan; "
       f"uci set firewall.@redirect[-1].dest_ip={SINK_IP}; uci set firewall.@redirect[-1].dest_port=7000; uci set firewall.@redirect[-1].target=DNAT; "
       "uci commit firewall; /etc/init.d/firewall reload >/dev/null 2>&1")
    pf = tcp_get("isp", wip, 7000)
    ok("port forward wan:7000 -> lanc3:7000 (test rule)", pf == "pf-ok", pf.replace("\n", " ")[-200:])
    if pf != "pf-ok":
        log("PF debug: " + sw("nft list chain inet fw4 dstnat_wan 2>&1 | tr '\\n' ' '; uci show firewall | grep -A9 router_test_pf | tr '\\n' ' '", check=False)[:600])
    helpers_and_paths(perf, load, wip, k1.get("ip", ""))


def zc_counters() -> dict:
    out = sw("cat /sys/kernel/debug/rteth/rxq", check=False)
    return {k: int(v) for k, v in re.findall(r"^(zc_fwd|zc_miss|zc_flowtable_fwd) (\d+)$", out, re.M)}


def helpers_and_paths(perf: bool, load: dict, wip: str, lan1_ip: str) -> None:
    mods = sw("lsmod | grep -o 'nf_conntrack_\\(ftp\\|h323\\|pptp\\|sip\\)' | sort -u | tr '\\n' ' '", check=False).split()
    ok("ALG modules loaded (ftp h323 pptp sip)", set(mods) == {"nf_conntrack_ftp", "nf_conntrack_h323", "nf_conntrack_pptp", "nf_conntrack_sip"}, str(mods))
    ruleset = sw("nft list ruleset 2>/dev/null | grep -o 'ct helper [A-Za-z0-9.]*' | sort -u | tr '\\n' ','", check=False)
    ok("fw4 ct helper objects present", all(h in ruleset for h in ("ftp", "Q.931", "RAS", "pptp", "sip")), ruleset)
    # FTP active mode: PORT must be rewritten to the WAN address, data connection comes back through the ALG
    (WORK / "ftpd.port").unlink(missing_ok=True)
    code = ("import ftplib,sys\nf=ftplib.FTP();f.connect(sys.argv[1],21,timeout=8);f.login('u','p');f.set_pasv(False)\n"
            "l=[];f.retrlines('LIST',l.append);print(len(l));f.quit()")
    r = H(["python3", "-c", code, INET], ns="lanc1", timeout=20)
    seen = (WORK / "ftpd.port").read_text().strip() if (WORK / "ftpd.port").exists() else ""
    ok("ALG ftp: active-mode LIST works, PORT rewritten to WAN address", r.stdout.strip() == "1" and seen.startswith(wip + ":"),
       f"server saw PORT {seen}; client {r.stdout.strip()} {r.stderr.strip()[-300:]}".replace("\n", " "))
    ct = sw("conntrack -L -p tcp --dport 21 2>/dev/null; true", check=False)
    ok("ftp control flow tracked, not offloaded", "dport=21" in ct and "[OFFLOAD]" not in ct, ct.strip()[:160].replace("\n", " | "))
    # SIP: Contact / Via rewritten
    msg = (f"REGISTER sip:{INET} SIP/2.0\\r\\nVia: SIP/2.0/UDP {lan1_ip}:5060;branch=z9hG4bK1\\r\\nFrom: <sip:u@{INET}>;tag=1\\r\\n"
           f"To: <sip:u@{INET}>\\r\\nCall-ID: t1@{lan1_ip}\\r\\nCSeq: 1 REGISTER\\r\\nContact: <sip:u@{lan1_ip}:5060>\\r\\nContent-Length: 0\\r\\n\\r\\n")
    code = f"import socket;s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM);s.bind(('{lan1_ip}',5060));s.sendto(b\"{msg}\".decode('unicode_escape').encode(),('{INET}',5060))"
    H(["python3", "-c", code], ns="lanc1")
    rx, _ = wait_for(lambda: (WORK / "sip.rx").exists() and (WORK / "sip.rx").stat().st_size > 0, 5, 1)
    sip = (WORK / "sip.rx").read_text(errors="replace") if rx else ""
    ok("ALG sip(udp): Via/Contact rewritten to the WAN address", wip in sip and lan1_ip not in sip.split("Call-ID")[0], sip.replace("\r\n", " | ")[:140])
    check("ALG pptp / h323 / ESP-IKE passthrough flows", "SKIP", "module + fw4 helper objects checked only; no PPTP/H.323/IPsec peer or client on selwyn without installs")
    # zero-copy path vs stack path (short iperf rows; selwyn load stated)
    if not perf:
        check("NAT zero-copy / stack path rows", "SKIP", "--no-perf"); return
    bg(["iperf3", "-s", "-B", INET, "-D"], "isp", "iperf.out")
    time.sleep(1)  # iperf3 -D binds in <50 ms; 1 s margin
    rows = {}
    for label, zc in (("zc", 1), ("stack", 0)):
        if zc == 0:
            sw("echo 0 > /sys/module/rtl838x_eth/parameters/zc; echo rr > /sys/kernel/debug/rteth/rxq")
        else:
            sw("echo 1 > /sys/module/rtl838x_eth/parameters/zc; echo 'l3_net_route 1' > /sys/kernel/debug/rteth/rxq")
        c0, a = zc_counters(), nb.snap()
        cli = ["iperf3", "-c", INET, "-t", "3", "-P", "2", "-J", "-O", "1"]
        r = nb.host_run(["ip", "netns", "exec", "lanc1"] + cli, timeout=20)
        b, c1 = nb.snap(), zc_counters()
        try:
            res = json.loads(r.stdout)
            row = nb.summarize(f"router-test-{label}", res, a, b, None)
        except (json.JSONDecodeError, KeyError):
            row = {"mbps": 0, "err": r.stdout[-200:] + r.stderr[-200:]}
        d = {k: c1.get(k, 0) - c0.get(k, 0) for k in c1}
        rows[label] = (row, d)
    sw("echo 1 > /sys/module/rtl838x_eth/parameters/zc; echo 'l3_net_route 1' > /sys/kernel/debug/rteth/rxq")
    zc_row, zc_d = rows["zc"]
    st_row, st_d = rows["stack"]
    ok("NAT zero-copy path: flowtable-fed zc forwarding used", zc_d.get("zc_flowtable_fwd", 0) + zc_d.get("zc_fwd", 0) > 1000 and zc_row["mbps"] > 100,
       f"{zc_row['mbps']} Mbit/s (3 s, -P2, gen load1 {load['gen_load1']}); zc counters delta {zc_d}")
    ok("NAT stack path (zc=0): no zc forwarding, still forwards", st_d.get("zc_flowtable_fwd", 0) + st_d.get("zc_fwd", 0) == 0 and st_row["mbps"] > 50,
       f"{st_row['mbps']} Mbit/s; zc counters delta {st_d}")
    H(["pkill", "-x", "iperf3"], ns="isp")


def bpdu_capture(tag: str) -> int:
    """STP frames on the generator NIC (untagged, from sw2 lan4). Control before apply, must be 0 after."""
    r = H(["timeout", "7", "tcpdump", "-n", "-e", "-i", NIC, "-c", "50", "ether dst 01:80:c2:00:00:00"], timeout=15)
    m = re.search(r"(\d+) packets captured", r.stderr)
    n = int(m[1]) if m else -1
    log(f"BPDU capture {tag}: {n} frames in 7 s on {NIC}")
    return n


# ---- reboot ----------------------------------------------------------------------------
def reboot(via: str) -> float | None:
    STATE["via"] = via
    sw_rc("(reboot -d 1 >/dev/null 2>&1 &)")
    down, _ = wait_for(lambda: not sw_up(), 30, 2)   # reboot -d 1 + shutdown ~5 s; 30 s
    # boot to ssh ~40 s (DEFAULT-BOOT.md, OW_READY 40 s); 3x = 120 s
    el = sw_ssh_wait(via, 120, "reboot")
    log(f"reboot: went down {'yes' if down else 'NOT SEEN'}")
    return el


def status() -> int:
    log(f"via={STATE['via']} netns={[n for n in NS if netns_exist(n)]}")
    return 0


def teardown(initial_uci: str | None = None) -> int:
    log("teardown: revert profile if applied, remove test options, netns, VLAN sub-interfaces")
    for via in ("house", "test"):
        STATE["via"] = via
        if sw_up():
            if "applied" in sw("st1008f-router-profile status", check=False) and "not applied" not in sw("st1008f-router-profile status", check=False):
                sw_rc("(st1008f-router-profile revert --now >/tmp/router-revert.log 2>&1 &)")
                time.sleep(3)
                STATE["via"] = "house"
                wait_for(sw_up, 45, 2)
            break
    STATE["via"] = "house"
    if sw_up():
        sw("uci -q delete st1008f.router; uci commit st1008f; [ -s /etc/config/st1008f ] || rm -f /etc/config/st1008f; "
           "rm -rf /tmp/st1008f-router-test /tmp/router-apply.log /tmp/router-revert.log; "
           f"tc filter del dev {SW_PORT} egress pref 1 2>/dev/null; tc filter del dev {SW_PORT} ingress pref 1 2>/dev/null; "
           "echo 1 > /sys/module/rtl838x_eth/parameters/zc; echo 'l3_net_route 1' > /sys/kernel/debug/rteth/rxq; true", check=False)
    host_teardown()
    left = [n for n in NS if netns_exist(n)] + [v for v in (LAN_VID, WAN_VID) if H(["ip", "link", "show", f"{NIC}.{v}"]).returncode == 0]
    ok("teardown: selwyn netns + VLAN sub-interfaces removed", not left, str(left))
    return 0 if not left else 1


# ---- main flow --------------------------------------------------------------------------
def run_all(a) -> int:
    others = subprocess.run(["pgrep", "-f", "scripts/router_test.py run"], capture_output=True, text=True).stdout.split()
    if len([p for p in others if p != str(os.getpid())]) > 0:
        raise SystemExit(f"another router_test run is active: pids {others}")
    load = wait_load()
    host_setup()
    d = render_fixture()
    STATE["via"] = "house"
    # --- profile OFF: default behaviour
    if not sw_up():
        raise SystemExit(f"sw2 {SW_IP} unreachable")
    before = uci_dump()
    (WORK / "uci-before.txt").write_text(before)
    had_cfg = sw("test -e /etc/config/st1008f && echo y || echo n").strip()
    running = sw("pidof dnsmasq odhcpd; true", check=False).strip()
    links = sw("ls /etc/rc.d | grep -c 'dnsmasq\\|odhcpd'; true", check=False).strip()
    ok("profile OFF: no dnsmasq/odhcpd running, no rc.d links", running == "" and links == "0", f"pids '{running}' links {links}")
    has_fb = sw("uci -q get network.lan_fb.ipaddr; true", check=False).strip() == "192.168.0.1"
    if not has_fb:
        check("fallback 192.168.0.1 (lan_fb)", "SKIP", "sw2's kept config has no network.lan_fb (config predates it; uci-defaults run on first boot only): nothing to test")
    b0 = bpdu_capture("before apply (control: house-side BPDUs on lan4 untagged)")
    check("BPDU control capture before apply", "PASS" if b0 > 0 else "SKIP", f"{b0} BPDU frames in 7 s (capture works if > 0)")
    rc, out = prof("apply")
    ok("apply refuses without wan_port/wan_vlan, no change", rc != 0 and "refusing" in out and uci_dump() == before, out[:120])
    push_hosts(d)
    set_options()
    if not apply_profile():
        teardown(); return 1
    checks_services("applied")
    checks_functional(not a.no_perf, load)
    bpdu_after = bpdu_capture("applied")
    ok("no STP BPDUs leave the WAN port (applied)", bpdu_after == 0, f"{bpdu_after} frames in 7 s on {NIC} (control before apply: {b0})")
    # --- reboot with the profile applied
    el = reboot("test")
    if el is None:
        ok("reboot persistence (applied)", False, "sw2 not back on the test LAN within 120 s")
        teardown(); return 1
    checks_services("after reboot, applied")
    wip, _ = wait_for(wan_ip, 30, 2)
    k = dhcp("lanc2", "lc2")
    dn = q("lanc2", ["dig", "+short", "+time=2", "+tries=1", f"@{LAN_GW}", UPSTREAM_NAME])
    ok("after reboot, applied: WAN lease + LAN DHCP", bool(wip) and k.get("ip", "").startswith("10.99.1."), f"wan {wip} lan {k.get('ip')}")
    ok("after reboot, applied: DNS forward via isp", dn == INET, dn)
    sc = sw("cat /proc/sys/net/netfilter/nf_conntrack_icmp_timeout; lsmod | grep -c nf_conntrack_ftp; ls /etc/sysctl.d/", check=False).split()
    ok("after reboot, applied: sysctl (icmp 30) + ftp helper module", sc[:1] == ["30"] and sc[1:2] != ["0"], str(sc))
    bp2 = bpdu_capture("applied after reboot")
    ok("no STP BPDUs leave the WAN port (after reboot)", bp2 == 0, f"{bp2} frames")
    # --- revert
    sw_rc("(st1008f-router-profile revert --now >/tmp/router-revert.log 2>&1 &)")
    time.sleep(3)
    el = sw_ssh_wait("house", 45, "revert --now")
    ok("revert --now: sw2 back on the house address", el is not None, f"192.168.25.56 after {el}s")
    if el is not None:
        after = uci_dump()
        ok("revert restores prior UCI exactly (network/firewall/dhcp/system)", after == before,
           "identical" if after == before else "DIFF: " + " ".join(l for l in __import__("difflib").unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0))[:300])
        wait_for(lambda: sw("tc filter show dev lan4 egress | grep -c 'pref 1 '; true", check=False).strip() == "0", 8, 1)
        down = sw("pidof dnsmasq odhcpd; ls /etc/rc.d | grep -c 'dnsmasq\\|odhcpd'; ls /etc/sysctl.d/12-st1008f-router.conf /etc/st1008f-router 2>&1 | grep -c 'No such'; tc filter show dev lan4 egress | grep -c 'pref 1 '", check=False).split()
        ok("revert: services stopped + disabled, sysctl + state files gone, BPDU filter gone", down[-3:] == ["0", "2", "0"] and len(down) == 3, str(down))
    # --- reboot with the profile reverted
    el = reboot("house")
    ok("reboot persistence (reverted): sw2 back on house address", el is not None, f"{el}")
    if el is not None:
        after2 = uci_dump()
        ok("after reboot, reverted: UCI identical to before", after2 == before, "identical" if after2 == before else "differs")
        run = sw("pidof dnsmasq odhcpd; ls /etc/rc.d | grep -c 'dnsmasq\\|odhcpd'; true", check=False).split()
        ok("after reboot, reverted: no dnsmasq/odhcpd running, no rc.d links", run == ["0"], str(run))
        if has_fb:
            H(["ip", "addr", "add", "192.168.0.2/24", "dev", NIC])
            r = H(["ping", "-c", "2", "-W", "2", "-I", NIC, "192.168.0.1"], timeout=10)
            H(["ip", "addr", "del", "192.168.0.2/24", "dev", NIC])
            ok("after reboot, reverted: 192.168.0.1 fallback reachable (2 pings via lan4)", r.returncode == 0, str(r.stdout.strip().splitlines()[-2:]))
        else:
            check("after reboot, reverted: 192.168.0.1 fallback reachable", "SKIP", "no lan_fb on this unit (see above)")
    rcl = subprocess.run([sys.executable, str(ROOT / "dev.py"), "check-log"], capture_output=True, text=True, timeout=120, cwd=ROOT)
    ok("./dev.py check-log clean after the two reboots", rcl.returncode == 0, (rcl.stdout + rcl.stderr).strip().splitlines()[-1][:160] if (rcl.stdout + rcl.stderr).strip() else "")
    teardown()
    if had_cfg == "n":
        sw("rm -f /etc/config/st1008f", check=False)
    final = uci_dump() == before
    ok("final: sw2 UCI equals the state before the run", final)
    summ = {s: sum(1 for r in RESULT_ROWS if r["status"] == s) for s in ("PASS", "FAIL", "SKIP")}
    log(f"SUMMARY {summ}")
    return 0 if summ["FAIL"] == 0 else 1


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "_ftpd":
        ftpd(sys.argv[2]); return 0
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "setup", "teardown", "status"])
    ap.add_argument("--no-perf", action="store_true", help="skip the two short iperf rows")
    a = ap.parse_args()
    try:
        if a.cmd == "run":
            try:
                return run_all(a)
            except BaseException as e:
                log(f"ABORT {type(e).__name__}: {e}; tearing down")
                teardown()
                raise
        if a.cmd == "setup":
            host_setup(); push_hosts(render_fixture()); return 0
        if a.cmd == "teardown":
            return teardown()
        return status()
    finally:
        pass


if __name__ == "__main__":
    sys.exit(main())
