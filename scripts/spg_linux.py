#!/usr/bin/env python3
"""spg_linux — RTL9303 Smart Packet Generator from Linux (OpenWrt) over ssh + /dev/mem (#70, docs/HIDDEN-FEATURES.md).

- Same registers, template load and safety caps as U-Boot `rtk spg` (uboot-port/.../rtk_spg.c); no kernel change.
- Box has no python: register access = busybox `devmem` at switch core phys 0x1B000000 (U-Boot KSEG1 0xBB000000),
  batched into one `sh -s` per phase (load, run) so a run is not ssh-latency bound.
- `status [--port lanN ...]`: read-only. `stop`: pause + verify idle. `send`: load template, burst, count, stop.
- SPG_MODE=1 stops ALL normal forwarding on the unit (host ping to it dies, measured 2026-12-15): it is on only
  inside the load (~2 s) and the burst; the on-box script turns it off itself (trap), never relying on the network.
- Safety (all checked before the first register write):
  - Port mask = the one lanN named; link must be up (a down MAC sends nothing).
  - DA = the partner unit's own bridge MAC (read live): delivered to its CPU, never flooded. SA unicast, DA unicast.
    Another DA needs --da-ok; a partner that LLDP does not show as the other unit needs --partner-ok (cabling_map.py).
  - count <= 16M and 1.25x expected run <= 2 s (same as U-Boot allow-lit); the SPG's own frame counter stops it.
  - Poll loop on the box has a deadline; a trap stops TX on exit/HUP/INT; host re-stops and verifies idle in finally.
  - Receiver: peer MIB in-ucast delta on the partner port, and a flood check (other peer ports' out-ucast delta).
- Frames leave the port directly: they bypass ingress, L2/L3 lookup and the CPU path of the sending unit.
- Log: tmp/logs/spg_linux.log; one JSON row per send in tmp/logs/spg_linux.jsonl.
"""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import HOSTNAMES, SW1_IP, SW2_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/spg_linux.log"
JSONL = ROOT / "tmp/logs/spg_linux.jsonl"
CABLING_MAP = Path("/mnt/2tb/git/awto-terminal/scripts/network/cabling_map.py")

CAGE_PORT = [0, 8, 16, 20, 24, 25, 26, 27]  # lan1..lan8 = SDK port (DTS SWITCH_PORT_SFP, phys_port_name pN)
PAGE_BASE, STREAM_PAGES, CELL_BYTES = 0x800, 36, 90
LEN_MIN, LEN_MAX = 64, 1518
ETYPE = 0x88B5
SA = "02:00:00:00:70:01"
CNT_LIT_CAP = 16_000_000       # = U-Boot CNT_LIT_CAP: fits the u32 MIB delta
RUN_LIT_MAX_US = 2_000_000     # = U-Boot RUN_LIT_MAX_US: 1.25x expected run must fit
LIMIT_FLOOR_US = 100_000       # added to 1.25x: poll iteration ~5-10 ms with SPG_MODE on (150 ms seen vs 118 expected) + 10 ms uptime tick
SSH_CONNECT_S = 5              # LAN, key auth: connect < 0.5 s; 5 s names a dead box
SSH_BASE_S = 5                 # ssh + sh start + final stop/verify (~0.3 s measured)
LOAD_FORK_S = 0.03             # devmem fork on the MIPS box (measured per call in the log); x ~1.25 headroom
SENT_SLACK = 8                 # background unicast out of the port during the poll (observed +3 with count 1000)
FLOOD_WARN = 1000              # peer other-port out-ucast delta that counts as flooding


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def resolve(target: str) -> tuple[str, str]:
    """-> (name, ip)"""
    t = target.lower()
    if t in ("sw1", "st1008f-1", SW1_IP):
        return "sw1", SW1_IP
    if t in ("sw2", "st1008f-2", SW2_IP):
        return "sw2", SW2_IP
    raise SystemExit(f"unknown target {target!r}: sw1 | sw2")


def other(name: str) -> tuple[str, str]:
    return resolve("sw2" if name == "sw1" else "sw1")


def ssh(ip: str, script: str, timeout: float, what: str) -> str:
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_S}", f"root@{ip}", "cat >/tmp/spg_cmd.sh; sh /tmp/spg_cmd.sh"],
                           input=script, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"TIMEOUT {timeout:.1f}s: {what} on {ip}")
    if p.returncode != 0:
        raise SystemExit(f"FAIL: {what} on {ip}: rc {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


PRE = r"""
B=0x1b000000
r(){ devmem $((B+$1)) 32; }
w(){ devmem $((B+$1)) 32 $2 >/dev/null; }
rmw(){ v=$(r $1); w $1 $(( (v & ~$2) | ($3) )); }
tc(){ rmw 0x7ab0 6 $(( $1 << 1 )); }
gc(){ tc 0; w 0x7ab4 $1; tc $2; }
upc(){ read u _ </proc/uptime; f=${u#*.}; f=${f#0}; echo $(( ${u%.*} * 100 + f )); }
"""

STOP = r"""
fin(){ [ -n "$FINDONE" ] && return; FINDONE=1; gc $((1<<$P)) 3; gc 0 0; rmw 0x7ab0 1 0
 echo "FINAL $(r 0x7ab0) $(r 0x7ab4) $(r 0x7ab8)"; }
"""


def u32(s: str) -> int:
    return int(s, 16)


# ---- state ------------------------------------------------------------------------------
def read_state(ip: str, ports: list[int]) -> dict:
    """SPG globals + per-port link/bridge info, one ssh."""
    sh = PRE + 'echo "GLB $(r 0x7ab0) $(r 0x7ab4) $(r 0x7ab8)"\n'
    for lan in ports:
        sh += (f'echo "LAN {lan} $(cat /sys/class/net/lan{lan}/carrier 2>&1) $(cat /sys/class/net/lan{lan}/speed 2>&1) '
               f'$(cat /sys/class/net/lan{lan}/master/bridge/stp_state 2>/dev/null)"\n'
               f'echo "BR {lan} $(bridge link show dev lan{lan} 2>&1 | sed -n "s/.* state \\([a-z]*\\) .*/\\1/p")"\n')
    sh += 'echo "BRMAC $(cat /sys/class/net/switch/address)"\n'
    out = ssh(ip, sh, SSH_BASE_S + 2, "read state")
    st: dict = {"lan": {}}
    for ln in out.splitlines():
        f = ln.split()
        if f[:1] == ["GLB"]:
            st["glb"], st["grp"], st["sts"] = u32(f[1]), u32(f[2]), u32(f[3])
        elif f[:1] == ["LAN"]:
            st["lan"][int(f[1])] = {"carrier": f[2] == "1", "speed": int(f[3]) if f[3].lstrip("-").isdigit() else 0}
        elif f[:1] == ["BR"]:
            st["lan"][int(f[1])]["bridge"] = f[2] if len(f) > 2 else "not a bridge member"
        elif f[:1] == ["BRMAC"]:
            st["brmac"] = f[1].lower()
    return st


def idle(st: dict) -> bool:
    return (st["grp"] & 0x0FFFFFFF) == 0 and ((st["glb"] >> 1) & 3) != 1


def cmd_status(a: argparse.Namespace) -> int:
    name, ip = resolve(a.target)
    ports = a.port or list(range(1, 9))
    st = read_state(ip, ports)
    log(f"{name} SPG_GLB 0x{st['glb']:08x} (mode {'on' if st['glb'] & 1 else 'off'}, tx_cmd "
        f"{['nop', 'start', 'stop', 'pause'][(st['glb'] >> 1) & 3]}) TX_GRP 0x{st['grp']:07x} TX_DONE 0x{st['sts']:07x} "
        f"-> {'idle' if idle(st) else 'NOT idle'}; bridge MAC {st['brmac']}")
    for lan, d in st["lan"].items():
        log(f"  lan{lan} (port {CAGE_PORT[lan - 1]}): carrier {'up' if d['carrier'] else 'down'}, {d['speed']} Mb/s, "
            f"bridge state {d.get('bridge')}")
    return 0 if idle(st) else 1


def cmd_stop(a: argparse.Namespace) -> int:
    name, ip = resolve(a.target)
    sh = PRE + "P=0\n" + STOP + "FINDONE=\nfin\n"
    out = ssh(ip, sh, SSH_BASE_S, "stop")
    m = re.search(r"FINAL (\S+) (\S+) (\S+)", out)
    glb, grp = u32(m[1]), u32(m[2])
    ok = (grp & 0x0FFFFFFF) == 0 and (glb >> 1) & 3 == 0
    log(f"{name} stop: SPG_GLB 0x{glb:08x} TX_GRP 0x{grp:07x} -> {'idle' if ok else 'NOT idle'}")
    return 0 if ok else 1


# ---- partner / cabling ------------------------------------------------------------------------
def partner_of(name: str, lan: int) -> tuple[str, int] | None:
    """LLDP neighbour of <name> lan<lan> via cabling_map.py (read-only): (peer unit, peer lan) or None."""
    try:
        p = subprocess.run([sys.executable, str(CABLING_MAP), "--switches", name, "--no-omada", "--no-probe", "--no-diff"],
                           capture_output=True, text=True, timeout=30)  # measured ~4 s for one switch; 30 s = hang
    except subprocess.TimeoutExpired:
        log("cabling_map.py TIMEOUT 30s")
        return None
    for ln in p.stdout.splitlines():
        m = re.search(rf"\| lan{lan} \|.*LLDP (st1008f-\d) lan(\d)", ln)
        if m:
            peer = {v: k for k, v in HOSTNAMES.items()}[m[1]]
            return ("sw1" if peer == SW1_IP else "sw2"), int(m[2])
        if re.search(rf"\| lan{lan} \|", ln):
            log(f"  cabling_map: {ln.split('|', 1)[1].strip()[:200]}")
    return None


# ---- template ------------------------------------------------------------------------------
def mac_bytes(s: str) -> bytes:
    b = bytes(int(x, 16) for x in s.split(":"))
    if len(b) != 6:
        raise SystemExit(f"bad MAC {s}")
    return b


def template_words(frame: bytes) -> list[tuple[int, int, int, int]]:
    """(cell, byte index, value, mask) as the SDK/`pb_io` writes: 2 B at idx 88, then 4 B at 84, 80, .. 0 per 90 B cell."""
    out, k, cell = [], 0, 0
    buf = frame + bytes(8)
    while k < len(frame):
        for i in range(0, CELL_BYTES, 4):
            if k >= len(frame):
                break
            nb = 4 if i else 2
            v = int.from_bytes(buf[k:k + nb], "big")
            out.append((cell, 88 - i if i else 88, v, (1 << 8 * nb) - 1))
            k += nb
        cell += 1
    return out


def burst_script(port: int, s: int, length: int, words, count: int, ipg: int | None, limit_us: int,
                 mode_off_burst: bool = False) -> str:
    """One detached on-box script: SPG_MODE on, template load + verify, burst, stop, SPG_MODE off, network restart.
    SPG_MODE=1 breaks normal forwarding and leaves the unit without RX until `/etc/init.d/network restart`
    (measured on sw2, 2026-12-15); `fin` + `rec` run from the EXIT trap, so any failure path still restores it."""
    sid = port * 2 + s
    pg = PAGE_BASE + sid * STREAM_PAGES
    gm, gv = (0x0FFF0000, pg << 16) if sid & 1 else (0x0FFF, pg)
    pp = 0x67E4 + port * 0x60
    c0 = pp + 0x10 + s * 0x14
    mib = 0x664 + (port << 8) + 0x2C
    sh = PRE + f"P={port}\nBAD=\n" + STOP
    sh += ('alive(){ ping -c1 -W1 192.168.25.254 >/dev/null 2>&1 && echo yes || echo no; }\n'
           'rec(){ echo RESULT_END; a=$(alive); echo "ALIVE $a"; [ "$a" = no ] && /etc/init.d/network restart >/dev/null 2>&1; echo NETUP; }\n')
    sh += "FINDONE=\ntrap 'fin; rec' EXIT\ntrap 'exit 1' HUP INT TERM\nrmw 0x7ab0 1 1\n"
    sh += 'pw(){ c=$(( $2 | ($1<<8) | 0x40000000 )); w 0xdcf8 $c; w 0xdcf4 $3; w 0xdcf8 $((c|0x80000000)); }\n'
    sh += ('pc(){ c=$(( $2 | ($1<<8) )); w 0xdcf8 $c; w 0xdcf8 $((c|0x80000000)); t=$(( $(r 0xdcf8) >> 31 )); '
           'v=$(r 0xdcf4); [ $(( v & $4 )) -eq $3 ] && [ $t -eq 0 ] || BAD=$((BAD+1)); }\n')
    sh += f"w 0x{pp + 0x38:x} {(PAGE_BASE + (port * 2 + 1) * STREAM_PAGES) << 16 | (PAGE_BASE + port * 2 * STREAM_PAGES)}\n"
    sh += f"w 0x{c0:x} 0\nw 0x{c0 + 4:x} 0\nw 0x{c0 + 8:x} {length << 16 | length}\nw 0x{c0 + 12:x} 0\nw 0x{c0 + 16:x} 0\n"
    sh += f"w 0xdcf0 {sid}\nrmw 0x{0xDCFC + (sid >> 1) * 4:x} 0x{gm:x} {gv}\n"
    for cell, byte, v, _ in words:
        sh += f"pw {cell} {byte} {v}\n"
    for cell, byte, v, m in words:
        sh += f"pc {cell} {byte} {v} {m}\n"
    sh += 'echo "VERIFY bad=${BAD:-0}"\n'
    if mode_off_burst:
        sh += "rmw 0x7ab0 1 0\n"
    if ipg is not None:
        sh += f"rmw 0x{0x328C + 0x40 * port:x} 0xfffff {ipg}\n"
    sh += (f'if [ -z "$BAD" ]; then\n w 0x{pp:x} 0\n w 0x{pp + 4:x} {count}\n w 0x{c0 + 4:x} {count}\n'
           f" w 0x{pp + 0x10 + (s ^ 1) * 0x14 + 4:x} 0\n"
           f" gc $((1<<{port})) 2\n m0=$(r {mib})\n t0=$(upc)\n gc $((1<<{port})) 1\n res=RUN\n"
           f" while :; do c=$(( ($(r {mib}) - m0) & 0xffffffff )); el=$(( $(upc) - t0 ))\n"
           f"  [ $c -ge {count} ] && {{ res=DONE; break; }}\n"
           f"  [ $el -gt {limit_us // 10000} ] && {{ res=TIMEOUT; break; }}\n done\n"
           f'else res=VERIFYFAIL; c=0; el=0; fi\necho "RES $res $c $el"\nexit 0\n')
    return sh


def sampler_script(rx_port: int, dur_cs: int) -> str:
    """Peer side: sample in-ucast of the receiving port and the summed out-ucast of the other cage ports to a file."""
    outs = " + ".join(f"$(r {0x664 + (p << 8) + 0x2c})" for p in CAGE_PORT if p != rx_port)
    return (PRE + f"te=$(( $(upc) + {dur_cs} ))\n: >/tmp/spg_rx\nrm -f /tmp/spg_rx_stop\nwhile [ ! -e /tmp/spg_rx_stop ] && [ $(upc) -lt $te ]; do\n"
            f' echo "$(upc) $(r {0x664 + (rx_port << 8) + 0x14}) $(( {outs} ))" >>/tmp/spg_rx\ndone\necho END >>/tmp/spg_rx\n')


def detach(ip: str, script: str, what: str) -> None:
    """Start `script` detached on the box (the sender loses its network mid-run, ssh must not carry the run)."""
    ssh_raw = ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_S}", f"root@{ip}",
               "cat >/tmp/spg_run.sh; rm -f /tmp/spg_out; setsid sh /tmp/spg_run.sh >/tmp/spg_out 2>&1 </dev/null &"]
    try:
        p = subprocess.run(ssh_raw, input=script, capture_output=True, text=True, timeout=SSH_BASE_S)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"TIMEOUT {SSH_BASE_S}s: start {what} on {ip}")
    if p.returncode:
        raise SystemExit(f"FAIL: start {what} on {ip}: {p.stderr.strip()[-200:]}")


def wait_file(ip: str, path: str, marker: str, deadline_s: float, what: str) -> str:
    """Poll `cat path` until `marker` appears (box may be unreachable meanwhile: retry), 2 s period."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < deadline_s:
        try:
            p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{ip}", f"cat {path}"],
                               capture_output=True, text=True, timeout=6)
            if p.returncode == 0 and marker in p.stdout:
                return p.stdout
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    raise SystemExit(f"TIMEOUT {deadline_s:.0f}s: {what} ({marker} not in {path} on {ip})")


NETWORK_RESTART_S = 90   # /etc/init.d/network restart -> ssh again: ~30-45 s measured on sw2 (2026-12-15), x2 for sw1's slower link-up


def rx_from_samples(txt: str) -> tuple[int, float, int]:
    """-> (frames above background on the receiving port, background rate/s, other-port out-ucast excess)."""
    rows = [tuple(int(x, 0) for x in ln.split()) for ln in txt.splitlines() if ln and ln[0].isdigit() and len(ln.split()) == 3]
    iv = [((b[0] - a[0]) / 100, (b[1] - a[1]) & 0xFFFFFFFF, b[2] - a[2]) for a, b in zip(rows, rows[1:]) if b[0] > a[0]]
    rates = sorted(d / dt for dt, d, _ in iv)
    bg = rates[len(rates) // 2] if rates else 0.0
    rx = sum(round(d - bg * dt) for dt, d, _ in iv if d > 3 * bg * dt + 100)
    orates = sorted(o / dt for dt, _, o in iv)
    obg = orates[len(orates) // 2] if orates else 0.0
    flood = sum(round(o - obg * dt) for dt, d, o in iv if d > 3 * bg * dt + 100 and o > obg * dt + FLOOD_WARN)
    return rx, bg, flood


def cmd_send(a: argparse.Namespace) -> int:
    mode_off = getattr(a, "mode_off_burst", False)
    name, ip = resolve(a.target)
    lan = a.port
    port = CAGE_PORT[lan - 1]
    pname, pip = other(name)
    if not LEN_MIN <= a.len <= LEN_MAX:
        raise SystemExit(f"len {a.len}: {LEN_MIN}..{LEN_MAX} (incl. FCS)")
    if not 1 <= a.count <= CNT_LIT_CAP:
        raise SystemExit(f"count {a.count}: 1..{CNT_LIT_CAP} (u32 MIB delta); 0 = continuous is not offered")
    # --- plan (no register touched yet)
    st = read_state(ip, [lan])
    d = st["lan"][lan]
    if not idle(st):
        raise SystemExit(f"{name}: generator running (SPG_GLB 0x{st['glb']:08x} TX_GRP 0x{st['grp']:07x}): spg_linux.py stop")
    if not d["carrier"] or d["speed"] <= 0:
        raise SystemExit(f"{name} lan{lan}: link down: the MAC sends nothing on a down link")
    mbps = d["speed"]
    part = partner_of(name, lan)
    log(f"{name} lan{lan} (port {port}): {mbps} Mb/s, bridge state {d.get('bridge')}, LLDP partner "
        f"{f'{part[0]} lan{part[1]}' if part else 'none (house switch / host / unlearned)'}")
    if part is None and not a.partner_ok:
        raise SystemExit("REFUSED: LLDP does not show the other unit on this port (storm guard); --partner-ok overrides")
    if part and part[0] != pname:
        raise SystemExit(f"LLDP partner is {part[0]}, expected {pname}")
    peer_st = read_state(pip, [part[1]] if part else [])
    da = a.da or peer_st["brmac"]
    if a.da and not a.da_ok and a.da.lower() != peer_st["brmac"]:
        raise SystemExit(f"DA {a.da} is not {pname}'s bridge MAC {peer_st['brmac']}: it may flood; --da-ok overrides")
    if mac_bytes(da)[0] & 1 or mac_bytes(SA)[0] & 1:
        raise SystemExit("group DA/SA refused: floods the far switch")
    gap = max(a.ipg if a.ipg is not None else 12, 12)  # IPG_LEN byte times (docs), 12 minimum
    wire = a.len + 8 + gap
    exp_us = a.count * wire * 8 / mbps
    limit_us = int(exp_us * 1.25) + LIMIT_FLOOR_US
    if exp_us * 1.25 > RUN_LIT_MAX_US:
        raise SystemExit(f"expected {exp_us:.0f} us x 1.25 over the {RUN_LIT_MAX_US} us bound: lower --count")
    fps = mbps * 1e6 / (wire * 8)
    log(f"plan: {a.count} x {a.len} B, ipg {a.ipg if a.ipg is not None else '(register)'}, DA {da} (= {pname} bridge) SA {SA}; "
        f"expect {exp_us:.0f} us ({fps / 1e6:.2f} Mfps, {fps * a.len * 8 / 1e9:.2f} Gb/s), limit {limit_us} us; "
        f"caps count<={CNT_LIT_CAP}, 1.25x run<={RUN_LIT_MAX_US} us")
    log(f"  NOTE: {name} forwards nothing while SPG_MODE is on (load + burst, a few s) and runs a network restart after "
        f"(~{NETWORK_RESTART_S // 2} s); every link on {name} flaps")
    rx_port = CAGE_PORT[part[1] - 1] if part else None
    frame = bytearray(mac_bytes(da) + mac_bytes(SA) + ETYPE.to_bytes(2, "big"))
    frame += bytes(i & 0xFF for i in range(a.len - len(frame)))
    words = template_words(bytes(frame))
    load_cap_s = len(words) * 8 * LOAD_FORK_S * 1.25
    row: dict = {"target": name, "lan": lan, "port": port, "count": a.count, "len": a.len, "ipg": a.ipg, "da": da}
    rc = 1
    try:
        dur_s = 3 + load_cap_s + limit_us / 1e6 + 2   # sampler lead-in 3 s, then load, burst, 2 s tail
        if rx_port is not None:
            detach(pip, sampler_script(rx_port, int((dur_s + NETWORK_RESTART_S) * 100)), "rx sampler")  # stop file ends it
            time.sleep(3)
        t0 = time.monotonic()
        detach(ip, burst_script(port, 0, a.len, words, a.count, a.ipg, limit_us, mode_off), "burst")
        out = wait_file(ip, "/tmp/spg_out", "NETUP", load_cap_s + limit_us / 1e6 + NETWORK_RESTART_S, "burst + network restart")
        log(f"  burst script done in {time.monotonic() - t0:.0f} s (incl. network restart)")
        v = re.search(r"VERIFY bad=(\d+)", out)
        m = re.search(r"RES (\w+) (\d+) (\d+)", out)
        fm = re.search(r"FINAL (\S+) (\S+) (\S+)", out)
        if not v or not m or v[1] != "0":
            raise SystemExit(f"FAIL: template verify bad={v and v[1]} / no result: {out[-300:]!r}")
        res, sent, el_cs = m[1], int(m[2]), int(m[3])
        row.update(result=res, sent=sent, elapsed_ms=el_cs * 10)
        rx = bg = flood = None
        if rx_port is not None:
            subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", f"root@{pip}", "touch /tmp/spg_rx_stop"],
                           capture_output=True, timeout=6)
            smp = wait_file(pip, "/tmp/spg_rx", "END", 10, "rx sampler end")
            rx, bg, flood = rx_from_samples(smp)
            row.update(rx_delta=rx, bg_rate=round(bg, 1), flood_excess=flood)
        el_s = el_cs / 100
        log(f"result {res}: sent {sent}/{a.count} (port MIB), elapsed {el_cs * 10} ms (expected {exp_us / 1e3:.1f} ms), "
            + (f"{sent / el_s / 1e6:.2f} Mfps polled (10 ms clock + poll lag: lower bound)" if el_cs else "elapsed < 10 ms: rate n/a"))
        if rx is not None:
            log(f"  {pname} lan{part[1]} ifInUcastPkts above background: {rx} (background {bg:.0f}/s); other-port "
                f"out-ucast excess in burst intervals {flood}")
        ok = res == "DONE" and a.count <= sent <= a.count + SENT_SLACK and (rx is None or (a.count <= rx <= a.count + 200 + a.count // 100)) and not flood
        row["ok"], row["final"] = ok, fm and [fm[1], fm[2], fm[3]]
        rc = 0 if ok else 1
    finally:
        try:
            rc = max(rc, cmd_stop(argparse.Namespace(target=name)))  # verify idle even on error
        except SystemExit as e:
            log(f"STOP/VERIFY FAILED: {e}")
            rc = 2
    with JSONL.open("a") as fh:
        fh.write(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **row}) + "\n")
    log(f"send {'PASS' if rc == 0 else 'FAIL'}")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--target", default="sw2", help="sw1 | sw2 (any role; no console needed)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="read-only")
    s.add_argument("--port", type=int, action="append", choices=range(1, 9), metavar="N", help="lanN (default all)")
    sub.add_parser("stop", help="pause TX, verify idle, SPG_MODE off")
    d = sub.add_parser("send", help="load template, burst --count frames out of lanN, count at the partner")
    d.add_argument("--port", type=int, required=True, choices=range(1, 9), metavar="N", help="lanN to send out of")
    d.add_argument("--count", type=int, default=100000)
    d.add_argument("--len", type=int, default=128, help="frame length incl. FCS")
    d.add_argument("--ipg", type=int, default=None, help="IPG_LEN byte times (default: register, 12 = line rate)")
    d.add_argument("--da", default=None, help="unicast DA (default: the partner unit's bridge MAC)")
    d.add_argument("--da-ok", action="store_true", help="allow a DA that is not the partner's bridge MAC")
    d.add_argument("--mode-off-burst", action="store_true", help="experiment (#251): SPG_MODE off before the burst, only the load runs with it on")
    d.add_argument("--partner-ok", action="store_true", help="allow a port whose LLDP partner is not the other unit")
    a = ap.parse_args()
    return {"status": cmd_status, "stop": cmd_stop, "send": cmd_send}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
