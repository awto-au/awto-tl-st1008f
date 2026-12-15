#!/usr/bin/env python3
"""loop_test — close a real cable loop between sw1 and sw2 in a dedicated test bridge and check the CPU handles it (docs/STORM-PROTECTION-OPS.md#loop-test).

- Loop = the two inter-unit links in `br-looptest` on each unit: sw1 lan2 <-> sw2 lan3 (DAC), sw1 lan8 <-> sw2 lan7 (fibre).
  Ports leave the `switch` bridge for the run; house ports (sw2 lan2/lan4/lan5) are never touched, no IPs, no forwarding.
- Phase 1: RSTP (ustpd) on the test bridge: one link must block, no storm, no `loop:` shut.
  Phase 2 (`--stp-off`): STP off on the test bridge only, bounded to P2 s: driver loop detect (300-26) must shut a port.
- Everything runs ON the boxes (detached actor + watchdog, synced to one epoch second). sw1 is unreachable from the host
  while its ports are in the test bridge (its only paths are this pair); the host collects after the revert.
- Revert = actor end, or the on-box watchdog (kills the actor, same revert.sh) if the host/actor dies.
- Log: tmp/logs/loop_test.log; one JSON row per run in tmp/logs/loop_test.jsonl.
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
from boards import SW1_IP, SW2_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/loop_test.log"
JSONL = ROOT / "tmp/logs/loop_test.jsonl"
CABLING_MAP = Path("/mnt/2tb/git/awto-terminal/scripts/network/cabling_map.py")
RTLOG = ROOT / "scripts/runtime_log_check.py"

D = "/tmp/loop_test"
BR = "br-looptest"
DBG = "/sys/kernel/debug/rtl838x/storm"
# unit: (ip, loop ports (DAC end, fibre end), ports to put back into `switch`, sampled house ports, mgmt address)
UNITS = {
    "sw1": (SW1_IP, ("lan2", "lan8"), ["lan8"], [], "192.168.25.48/24"),
    "sw2": (SW2_IP, ("lan3", "lan7"), ["lan3", "lan7"], ["lan2", "lan4", "lan5"], "192.168.25.56/24"),
}
HOUSE = {"lan2", "lan4", "lan5"}  # sw2 ports facing the house: never in the loop

SSH_CONNECT_S = 5       # LAN, key auth: connect < 0.5 s; 5 s names a dead box
SSH_CMD_S = 20          # one read/collect command: < 2 s measured; 20 s = hang
LEAD_S = 9              # calibration done -> S: ssh upload + start on both boxes ~2 s each, serial (<= 4 s), actor wants S-3; x1.25 + margin
CAL_S = 2.4             # clock calibration stream per unit: 2 second ticks seen at 1 s spacing needs > 2 s; 2.4 s names a dead box
B_S = 6                 # S -> test bridge up: 3 s baseline sampling + 3 s setup (create, 1-2 ports moved, ~0.3 s measured on a box)
JOIN_S = 5              # join mode: bridge up with the fibre pair only, RSTP settles this long, then the DAC pair joins (= loop closes); 4 s = forward_delay
TC = B_S + JOIN_S       # loop closes (set to B_S by --cold)
P1_S = 7                # phase 1 window: RSTP convergence < 5 s (docs/STORM-PROTECTION.md #240); phase 1 + 2 end < 10 s after the close: the SFP watch no-rx reset (10 s, silent side of the blocked link) stays out
STEADY_FROM_S = 3       # steady-state sampling starts this long after the loop closes
P2_S = 3                # phase 2 bound (owner request): loop detect needs 1 probe period (1 s) + one frame round trip; x3
R_S = 10                # revert -> final snapshot: ustpd rejoin of `switch` ~ forward_delay 4 s x2 + margin
DEAD_MARGIN_S = 25      # watchdog fires this long after the planned end (actor hung / host dead)
SETTLE_S = 15           # host re-check that port states returned to pre: forward_delay 4 s x 3
STORM_CEIL_PPS = 37500  # 1.25 x (bc 10000 + mc 20000 pps) = what the ingress meters admit on one port (docs/STORM-PROTECTION.md)
LOOP_WINDOW_WARN_S = 1.5  # all four loop ports forwarding at once: boot-time storm window seen was 1.05 s (#240)


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ssh(ip: str, script: str, what: str, timeout: float = SSH_CMD_S, soft: bool = False) -> str | None:
    """Run a script on the box via `cat > file; sh file`. soft: return None instead of exiting."""
    try:
        p = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_S}", f"root@{ip}",
                            "cat >/tmp/loop_cmd.sh; sh /tmp/loop_cmd.sh"],
                           input=script, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        if soft:
            return None
        raise SystemExit(f"TIMEOUT {timeout}s: {what} on {ip}")
    if p.returncode:
        if soft:
            return None
        raise SystemExit(f"FAIL: {what} on {ip}: rc {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}")
    return p.stdout


# ---- on-box scripts (@@X@@ substituted) ---------------------------------------------------------------
ACTOR = r"""
D=@@D@@; BR=@@BR@@; DBG=@@DBG@@
S=@@S@@; X=@@X@@; B=@@B@@; TC=@@TC@@; COLD=@@COLD@@; P1=@@P1@@; P2=@@P2@@; R=@@R@@; PA=@@PA@@; PB=@@PB@@
echo $$ >$D/actor.pid
upc(){ read u _ </proc/uptime; f=${u#*.}; NOW=$(( ${u%.*} * 100 + ${f#0} )); }
L(){ upc; echo "EV $(( NOW - U0 )) $*" >>$D/ev.log; echo "<6>loop_test marker $1" >/dev/kmsg; }
# wait for epoch second $1 on /proc/uptime (no fork per poll: a date spin crashed `date` once, SIGSEGV); EB/UB = epoch and uptime at one second boundary
# $2 = 1: fine (sleep in whole seconds while > 2.3 s away, then spin on builtins only); else coarse (returns up to 2.3 s early).
# No fork in the spin: sw2 crashed random userland (`sh`, `date`: SIGSEGV) during fork storms.
wait_ep(){ t=$(( UB + ($1 - EB) * 100 )); while :; do upc; r=$(( t - NOW )); [ $r -le 0 ] && break
  if [ $r -gt 230 ]; then sleep $(( (r - 130) / 100 )); elif [ "$2" != 1 ]; then break; fi; done; }
snap(){ { echo "## $1"; bridge link; bridge -d link show dev $PA; bridge -d link show dev $PB; bridge vlan show; cat $DBG; ip -br link; } >$D/$1.txt 2>&1; }
snap pre
while [ $(date +%s) -lt $((S-3)) ]; do sleep 1; done
e=$(date +%s); while :; do e2=$(date +%s); [ $e2 -ne $e ] && break; done
upc; EB=$e2; UB=$((NOW + X))  # X cs: shifts S so both units start at the same true instant
wait_ep $S 1
upc; U0=$NOW
echo "U0 $U0" >>$D/ev.log; L START
nice sh $D/sampler.sh $U0 $(( (TC+P1+P2+R) * 100 )) $(( (TC+P1) * 100 - 50 )) $(( (TC+P1+P2) * 100 + 150 )) >$D/sampler.out 2>&1 &
timeout $((TC+P1+P2+R)) bridge -t monitor link >$D/monitor.txt 2>&1 &
wait_ep $((S+B-3))
L SETUP
ip link add $BR type bridge forward_delay 400 hello_time 100 max_age 600 vlan_filtering 0 mcast_snooping 0 stp_state 0
echo 1 >/proc/sys/net/ipv6/conf/$BR/disable_ipv6
for p in $PA $PB; do echo 1 >/proc/sys/net/ipv6/conf/$p/disable_ipv6; done   # port MLD reports (SA = port MAC) flood round the loop = kernel "own address as source" warnings
ubus call ustp add_bridge '{"name":"'$BR'","proto":"rstp","forward_delay":4,"hello_time":1,"max_age":6,"ageing_time":300,"priority":8}' >>$D/ev.log 2>&1
ip link set $PB master $BR
[ $COLD = 1 ] && ip link set $PA master $BR
ip link set $BR type bridge stp_state 1
read stp </sys/class/net/$BR/bridge/stp_state
L STP_STATE_$stp
if [ "$stp" != 2 ]; then L ABORT_no_userspace_STP; sh $D/revert.sh; L REVERTED; touch $D/done; exit 1; fi
L READY
wait_ep $((S+B)) 1
ip link set $BR up
L BRIDGE_UP
wait_ep $((S+TC-1))
timeout $((P1+1)) tcpdump -l -tt -n -e -i $PA 'stp or ether proto 0x88cc' >$D/cap_$PA.txt 2>&1 &
timeout $((P1+1)) tcpdump -l -tt -n -e -i $PB 'stp or ether proto 0x88cc' >$D/cap_$PB.txt 2>&1 &
wait_ep $((S+TC)) 1
if [ $COLD = 0 ]; then ip link set $PA master $BR; fi
L LOOP_CLOSED
wait_ep $((S+TC+P1-1)) 1
snap mid1
wait_ep $((S+TC+P1)) 1
if [ $P2 -gt 0 ]; then
  ip link set $BR type bridge stp_state 0
  bridge link set dev $PA state 3 >>$D/ev.log 2>&1   # user STP stop leaves ports in their last state (blocking stays): force forwarding
  bridge link set dev $PB state 3 >>$D/ev.log 2>&1
  L STP_OFF
  timeout 2 arping -q -b -c 1 -s 10.98.77.1 -I $BR 10.98.77.2 >/dev/null 2>&1 &
  wait_ep $((S+TC+P1+P2)) 1
  snap loop
fi
L TEARDOWN
sh $D/revert.sh
L REVERTED
wait_ep $((S+TC+P1+P2+R-2))
sh $D/finish.sh
wait_ep $((S+TC+P1+P2+R))
L DONE
touch $D/done
"""

SAMPLER = r"""
D=@@D@@; SYS=/sys/class/net
U0=$1; END=$2; FROM=$3; TO=$4   # 4 Hz spin only in [FROM, TO] (phase 2); else 1 Hz with sleep (long spins crashed userland on sw2)
echo $$ >$D/sampler.pid
hlast=""; lastc=-100
while :; do
  read u _ </proc/uptime; f=${u#*.}; t=$(( ${u%.*} * 100 + ${f#0} - U0 ))
  [ $t -ge $END ] && break
  hs=""
  for p in @@HOUSE@@; do { read h <$SYS/$p/brport/state; } 2>/dev/null || h=-; hs="$hs $h"; done
  if [ "$hs" != "$hlast" ]; then echo "HS $t$hs" >>$D/samples.txt; hlast="$hs"; fi
  if [ $((t - lastc)) -ge 25 ]; then
    lastc=$t; line="C $t"
    for p in @@PORTS@@; do read rx <$SYS/$p/statistics/rx_packets; read tx <$SYS/$p/statistics/tx_packets; line="$line $rx $tx"; done
    echo "$line" >>$D/samples.txt
  fi
  if [ $t -lt $FROM ] || [ $t -gt $TO ]; then sleep 1; fi
done
echo "SAMPLER_END $t" >>$D/samples.txt
"""

REVERT = r"""
D=@@D@@; BR=@@BR@@
echo "$(date +%s) revert start" >>$D/revert.log
ip link set $BR down 2>/dev/null
for p in @@PA@@ @@PB@@; do ip link set $p nomaster 2>/dev/null; done
ip link del $BR 2>/dev/null
echo unshut >@@DBG@@ 2>/dev/null
for p in @@MASTERED@@; do ip link set $p master switch 2>/dev/null; done
for p in @@PA@@ @@PB@@; do echo 0 >/proc/sys/net/ipv6/conf/$p/disable_ipv6; ip link set $p up 2>/dev/null; done
ip -4 addr show dev switch.1 | grep -q "@@MGMT@@" || { echo "mgmt address missing: network restart" >>$D/revert.log; /etc/init.d/network restart >/dev/null 2>&1; }
echo "$(date +%s) revert done" >>$D/revert.log
"""

FINISH = r"""
D=@@D@@; DBG=@@DBG@@; PA=@@PA@@; PB=@@PB@@
{ echo "## post"; bridge link; bridge -d link show dev $PA; bridge -d link show dev $PB; bridge vlan show; cat $DBG; ip -br link; } >$D/post.txt 2>&1
dmesg | tail -n 600 >$D/dmesg_delta.txt
"""

WATCHDOG = r"""
D=@@D@@
echo $$ >$D/wd.pid
# soft: actor dead (the box has crashed random userland `sh`/`date` with SIGSEGV during runs) -> revert + finish. hard: actor hung -> kill it, same.
while [ ! -e $D/done ]; do
  now=$(date +%s)
  if [ $now -ge @@SOFT@@ ] && ! kill -0 $(cat $D/actor.pid) 2>/dev/null; then echo "WATCHDOG actor gone $now" >>$D/ev.log; break; fi
  if [ $now -ge @@DEAD@@ ]; then echo "WATCHDOG deadline $now" >>$D/ev.log; kill $(cat $D/actor.pid) 2>/dev/null; break; fi
  sleep 1
done
[ -e $D/done ] && exit 0
kill $(cat $D/sampler.pid) 2>/dev/null
sh $D/revert.sh
sleep 2
sh $D/finish.sh
touch $D/done
"""


def render(tpl: str, **kw: object) -> str:
    for k, v in kw.items():
        tpl = tpl.replace(f"@@{k}@@", str(v))
    assert "@@" not in tpl, tpl
    return tpl


def unit_scripts(name: str, s_epoch: int, x_cs: int, p2: int) -> dict[str, str]:
    ip, (pa, pb), mastered, house, mgmt = UNITS[name]
    ports = " ".join([pa, pb] + house)
    total = TC + P1_S + p2 + R_S
    common = dict(D=D, BR=BR, DBG=DBG, PA=pa, PB=pb)
    return {
        "actor.sh": render(ACTOR, S=s_epoch, X=x_cs, B=B_S, TC=TC, COLD=int(TC == B_S), P1=P1_S, P2=p2, R=R_S, **common),
        "sampler.sh": render(SAMPLER, PORTS=ports, HOUSE=" ".join(house) or "x", D=D),
        "revert.sh": render(REVERT, MASTERED=" ".join(mastered), MGMT=mgmt, **common),
        "wd.sh": render(WATCHDOG, D=D, SOFT=s_epoch + total + 1, DEAD=s_epoch + total + DEAD_MARGIN_S),
        "finish.sh": render(FINISH, D=D, DBG=DBG, PA=pa, PB=pb),
    }


def install_and_start(name: str, s_epoch: int, x_cs: int, p2: int) -> None:
    ip = UNITS[name][0]
    sc = unit_scripts(name, s_epoch, x_cs, p2)
    inst = f"rm -rf {D}; mkdir -p {D}\n"
    for fn, body in sc.items():
        inst += f"cat >{D}/{fn} <<'EOF_LOOPTEST'\n{body}\nEOF_LOOPTEST\n"
    # watchdog first; each shell writes its own pid ($$) into a file, never the setsid wrapper's
    inst += (f"setsid sh {D}/wd.sh >/dev/null 2>&1 </dev/null &\n"
             f"setsid sh {D}/actor.sh >{D}/actor.out 2>&1 </dev/null &\n"
             "sleep 1\n"
             f"[ -s {D}/actor.pid ] && [ -s {D}/wd.pid ] && echo STARTED\n")
    out = ssh(ip, inst, f"install + start loop test (S={s_epoch})", 15)
    if "STARTED" not in (out or ""):
        raise SystemExit(f"{name}: actor/watchdog did not start: {out!r}")
    log(f"{name}: actor + watchdog started (watchdog deadline S+{TC + P1_S + p2 + R_S + DEAD_MARGIN_S}s)")


# ---- clock calibration (the units' clocks differ from the host by up to ~1.5 s) ----------------------------
def calibrate(ip: str) -> float:
    """Host time at which the unit's epoch counter was integer 0 (= offset o: unit second v starts at host time v + o).
    Streams `date +%s` over ssh and stamps each change on arrival: error ~ one fork (10 ms) + LAN latency (< 1 ms)."""
    import os
    import select
    p = subprocess.Popen(["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={SSH_CONNECT_S}", f"root@{ip}",
                          f"timeout {int(CAL_S) + 2} sh -c 'while :; do date +%s; done'"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    t0 = time.monotonic()
    buf, last, ticks = b"", None, []
    while time.monotonic() - t0 < CAL_S + 3:  # + ssh connect (~0.3 s) and slack
        r, _, _ = select.select([p.stdout], [], [], 0.05)
        if r:
            chunk = os.read(p.stdout.fileno(), 4096)
            now = time.time()
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                ln, buf = buf.split(b"\n", 1)
                if ln.strip().isdigit():
                    v = int(ln)
                    if last is not None and v != last:
                        ticks.append(now - 0.010 - v)  # -10 ms: the line left the unit ~ half a fork period before it arrived
                    last = v
        if len(ticks) >= 2 and time.monotonic() - t0 > CAL_S:
            break
    p.kill()
    if len(ticks) < 2:
        raise SystemExit(f"clock calibration of {ip} failed: {len(ticks)} second ticks in {CAL_S + 3:.1f} s")
    spread = max(ticks) - min(ticks)
    if spread > 0.05:
        raise SystemExit(f"clock calibration of {ip}: ticks disagree by {spread * 1000:.0f} ms (> 50 ms)")
    return sum(ticks) / len(ticks)


# ---- pre-flight (read-only) ------------------------------------------------------------------------
PROBE = r"""
echo "EPOCH $(date +%s)"
echo "STP $(cat /sys/class/net/switch/bridge/stp_state 2>&1)"
echo "USTPD $(pidof ustpd)"
echo "UBUS $(ubus list ustp 2>&1)"
echo "NICE $(which nice)"
echo "LEFT $(ls -d @@D@@ 2>/dev/null) $(ip -br link show @@BR@@ 2>/dev/null)"
for p in @@PORTS@@; do
  echo "PORT $p carrier=$(cat /sys/class/net/$p/carrier 2>&1) speed=$(cat /sys/class/net/$p/speed 2>&1) master=$(basename $(readlink /sys/class/net/$p/master) 2>/dev/null) state=$(cat /sys/class/net/$p/brport/state 2>/dev/null)"
done
grep -E '^(loop|lan[0-9]|cpu)' @@DBG@@ | sed 's/^/DBG /'
echo "MGMT $(ip -4 addr show dev switch.1 | grep -c '@@MGMT@@')"
ip route get @@HOSTIP@@ 2>&1 | sed 's/^/ROUTE /'
for p in @@PA@@ @@PB@@; do bridge fdb show br switch dev $p 2>/dev/null | sed "s/^/FDB $p /"; done
"""


def host_mgmt_mac(sw_ip: str) -> str | None:
    """MAC of the host NIC that routes to sw_ip (sw2 mgmt-path check)."""
    p = subprocess.run(["ip", "-j", "route", "get", sw_ip], capture_output=True, text=True, timeout=5)
    dev = json.loads(p.stdout)[0]["dev"]
    return Path(f"/sys/class/net/{dev}/address").read_text().strip().lower()


def host_ip_for(sw_ip: str) -> str:
    p = subprocess.run(["ip", "-j", "route", "get", sw_ip], capture_output=True, text=True, timeout=5)
    return json.loads(p.stdout)[0].get("prefsrc", "192.168.25.33")


def cabling_check(fails: list[str]) -> str:
    """cabling_map.py (read-only, LLDP + learned MACs): the pair must be exactly as expected."""
    try:
        p = subprocess.run([sys.executable, str(CABLING_MAP), "--no-omada", "--no-probe", "--no-diff"],
                           capture_output=True, text=True, timeout=30)  # ~2 s per switch measured; 30 s = hang
    except subprocess.TimeoutExpired:
        fails.append("cabling_map.py TIMEOUT 30 s")
        return ""
    sect, rows = "", {}
    for ln in p.stdout.splitlines():
        ln = re.sub(r"^\S+\s", "", ln, count=1)
        if ln.startswith("## sw"):
            sect = ln.split()[1]
        m = re.match(r"\| (lan\d) \|(.*)", ln)
        if m and sect:
            rows[(sect, m[1])] = m[2]
    want = {("sw1", "lan8"): r"LLDP st1008f-2 lan7", ("sw2", "lan7"): r"LLDP st1008f-1 lan8",
            ("sw2", "lan3"): r"= sw1 lan2"}
    for key, rx in want.items():
        if not re.search(rx, rows.get(key, "")):
            fails.append(f"cabling_map: {key[0]} {key[1]} expected /{rx}/, got {rows.get(key, 'no row')[:150]!r}")
    for key in (("sw1", "lan2"), ("sw1", "lan8"), ("sw2", "lan3"), ("sw2", "lan7")):
        if not re.search(r"up 10000", rows.get(key, "")):
            fails.append(f"cabling_map: {key[0]} {key[1]} is not up 10000 ({rows.get(key, 'no row')[:60]!r})")
    return "; ".join(f"{k[0]} {k[1]}:{v.strip()[:70]}" for k, v in rows.items() if k in want)


def preflight() -> tuple[dict, list[str]]:
    fails: list[str] = []
    info: dict = {}
    assert not ({UNITS["sw2"][1][0], UNITS["sw2"][1][1]} & HOUSE), "house port in the loop plan"
    info["cabling"] = cabling_check(fails)
    hostmac = host_mgmt_mac(SW2_IP)
    for name, (ip, (pa, pb), mastered, house, mgmt) in UNITS.items():
        host_ip = host_ip_for(ip)
        out = ssh(ip, render(PROBE, D=D, BR=BR, DBG=DBG, PORTS=" ".join([pa, pb]), MGMT=mgmt, HOSTIP=host_ip, PA=pa, PB=pb),
                  "pre-flight probe")
        t = {"epoch": 0, "ports": {}, "dbg": {}}
        for ln in out.splitlines():
            f = ln.split(None, 1)
            if not f:
                continue
            if f[0] == "EPOCH":
                t["epoch"] = int(f[1])
            elif f[0] == "STP":
                t["stp"] = f[1].strip()
            elif f[0] == "USTPD":
                t["ustpd"] = len(f) > 1 and f[1].strip().isdigit()
            elif f[0] == "UBUS":
                t["ubus"] = "ustp" in f[1]
            elif f[0] == "NICE":
                t["nice"] = len(f) > 1
            elif f[0] == "LEFT":
                t["left"] = len(f) > 1 and f[1].strip() != ""
            elif f[0] == "PORT":
                m = re.match(r"(\w+) carrier=(\S+) speed=(\S+) master=(\S*) state=(\S*)", f[1])
                t["ports"][m[1]] = {"carrier": m[2], "speed": m[3], "master": m[4], "state": m[5]}
            elif f[0] == "DBG":
                key = f[1].split()[0].rstrip(":")
                if "(port" in f[1] or key == "loop":
                    t["dbg"][key] = f[1]
                elif "SHUT" in f[1]:
                    t["dbg"]["shut:" + key] = f[1]
            elif f[0] == "MGMT":
                t["mgmt"] = int(f[1])
            elif f[0] == "FDB":
                t.setdefault("fdb", []).append(f[1])
        info[name] = t
        if t.get("stp") != "2":
            fails.append(f"{name}: bridge `switch` stp_state {t.get('stp')!r}, expected 2 (RSTP via ustpd): STP is off")
        if not (t.get("ustpd") and t.get("ubus")):
            fails.append(f"{name}: ustpd not running / no ubus ustp")
        if not t.get("nice"):
            fails.append(f"{name}: no `nice` (sampler would compete with forwarding)")
        if t.get("left"):
            fails.append(f"{name}: {D} or {BR} left over from an earlier run: clean up first")
        if not t.get("mgmt"):
            fails.append(f"{name}: mgmt address {mgmt} not on switch.1 (the revert check would misfire)")
        for p, pi in t["ports"].items():
            if name == "sw2" and p in HOUSE:
                fails.append(f"{name}: {p} is a house port")
            if pi["carrier"] != "1" or pi["speed"] != "10000":
                fails.append(f"{name}: {p} carrier {pi['carrier']} speed {pi['speed']} (need 1 / 10000)")
            if p in mastered and pi["master"] != "switch":
                fails.append(f"{name}: {p} master {pi['master']!r}, expected switch")
            if p not in mastered and pi["master"]:
                fails.append(f"{name}: {p} master {pi['master']!r}, expected standalone")
        dbg = t["dbg"]
        if "loop" not in dbg or not dbg["loop"].startswith("loop: on"):
            fails.append(f"{name}: loop detect not on ({dbg.get('loop')!r})")
        for p in (pa, pb, "cpu"):
            ln = dbg.get(p, "")
            m = re.search(r"broadcast (\w+)/.* multicast (\w+)/", ln)
            if not m or "off" in (m[1], m[2]):
                fails.append(f"{name}: storm control off or unreadable on {p}: {ln!r}")
        if any("SHUT" in v for v in dbg.values()):
            fails.append(f"{name}: a port is already shut by loop detect")
        if name == "sw2":
            for ln in t.get("fdb", []):
                if hostmac in ln.lower():
                    fails.append(f"sw2: host management MAC {hostmac} is learned behind a loop port ({ln}): sw2 would become unreachable")
    return info, fails


def _port_of(msg: str) -> str | None:
    """lanN named in a log line (also via smbus:sfp-pN); None if the line names no port."""
    m = re.search(r"\b(lan\d)\b", msg)
    if m:
        return m[1]
    m = re.search(r"sfp-p(\d)", msg)
    return f"lan{m[1]}" if m else None


# ---- result collection -------------------------------------------------------------------------------
FILES = ["ev.log", "samples.txt", "pre.txt", "mid1.txt", "loop.txt", "post.txt", "monitor.txt", "dmesg_delta.txt",
         "revert.log", "actor.out", "done"]


def fetch(name: str, deadline_epoch: float) -> dict[str, str] | None:
    """Poll until the unit answers and `done` exists. Expiry: deadline = watchdog deadline + 20 s (it should have reverted by then)."""
    ip, (pa, pb) = UNITS[name][0], UNITS[name][1]
    cmd = f"cd {D} 2>/dev/null || exit 3\nfor f in {' '.join(FILES)} cap_{pa}.txt cap_{pb}.txt; do echo \"=== $f\"; cat $f 2>&1; done\n"
    while time.time() < deadline_epoch:
        out = ssh(ip, cmd, "collect", 10, soft=True)
        if out and "=== done" in out and "No such file" not in out.split("=== done")[1][:60]:
            return {m[1]: m[2] for m in re.finditer(r"=== (\S+)\n(.*?)(?=\n=== |\Z)", out, re.S)}
        time.sleep(2)
    return None


def link_state(txt: str, ports: list[str]) -> dict:
    out = {}
    for ln in txt.splitlines():
        m = re.match(r"\d+: (\w+)@\w+:.* master (\S+) state (\S+)", ln)
        if m and m[1] in ports:
            out[m[1]] = (m[2], m[3])
    return out


def vlan_blocks(txt: str, ports: list[str]) -> str:
    """`bridge vlan show` lines of the given ports, normalised."""
    keep, cur = [], None
    txt = txt.split("vlan-id", 1)[-1].split("storm:", 1)[0]  # only the `bridge vlan show` block
    for ln in txt.splitlines():
        m = re.match(r"(lan\d|switch)\s+(.*)", ln)
        if m:
            cur = m[1]
        if cur in ports:
            keep.append(f"{cur} {ln.split(None, 1)[-1].strip() if not m else m[2].strip()}")
    return "\n".join(keep)


def dbg_counts(txt: str, ports: list[str]) -> dict:
    d: dict = {"loops": {}, "storm_s": {}, "shut": []}
    m = re.search(r"probes (\d+), ignored (\d+)", txt)
    d["probes"], d["ignored"] = (int(m[1]), int(m[2])) if m else (None, None)
    for p in ports:
        m = re.search(rf"^{p}: loops (\d+)(.*)$", txt, re.M)
        d["loops"][p] = int(m[1]) if m else None
        if m and "SHUT" in m[2]:
            d["shut"].append(p)
        m = re.search(rf"^{p} \(port \d+\): broadcast \S+ storm_s (\d+) multicast \S+ storm_s (\d+)", txt, re.M)
        d["storm_s"][p] = (int(m[1]), int(m[2])) if m else None
    return d


def rates(samples: list[tuple], ncols: int) -> dict[int, list[tuple[int, float, float]]]:
    """Per column pair: [(t_cs_end, rx_pps, tx_pps)] from consecutive C rows."""
    out: dict[int, list] = {i: [] for i in range(ncols)}
    for a, b in zip(samples, samples[1:]):
        dt = (b[0] - a[0]) / 100
        if dt <= 0:
            continue
        for i in range(ncols):
            out[i].append((b[0], (b[1 + 2 * i] - a[1 + 2 * i]) / dt, (b[2 + 2 * i] - a[2 + 2 * i]) / dt))
    return out


def window_stats(rs: list[tuple], lo: float, hi: float) -> tuple[float, float]:
    """(peak rx+tx pps over one sample interval, max 1 s mean of rx pps) within [lo, hi] s."""
    sel = [r for r in rs if lo * 100 <= r[0] <= hi * 100]
    if not sel:
        return 0.0, 0.0
    peak = max(max(r[1], r[2]) for r in sel)
    one = 0.0
    for i, r in enumerate(sel):
        win = [x for x in sel[i:] if x[0] - r[0] < 100]
        one = max(one, sum(x[1] for x in win) / len(win))
    return peak, one


def parse_unit(name: str, files: dict[str, str], p2: int) -> dict:
    ip, (pa, pb), mastered, house, mgmt = UNITS[name]
    ports = [pa, pb] + house
    ev = {}
    u0 = 0
    for ln in files["ev.log"].splitlines():
        m = re.match(r"EV (-?\d+) (\S+)", ln)
        if m:
            ev[m[2]] = int(m[1]) / 100
        m = re.match(r"U0 (\d+)", ln)
        if m:
            u0 = int(m[1])
    st, cs, hs = [], [], []
    for ln in files["samples.txt"].splitlines():
        f = ln.split()
        if f[:1] == ["HS"]:
            hs.append((int(f[1]) / 100, f[2:]))
        elif f[:1] == ["C"] and len(f) == 2 + 2 * len(ports):
            cs.append(tuple(int(x) for x in f[1:]))
    dm, off, stl = [], None, []
    code = {"disabled": "0", "listening": "1", "learning": "2", "forwarding": "3", "blocking": "4"}
    cur = {pa: "-", pb: "-"}
    for ln in files["dmesg_delta.txt"].splitlines():  # printk clock != /proc/uptime: map through the START marker written to /dev/kmsg
        m = re.match(r"\[\s*([\d.]+)\] loop_test marker START", ln)
        if m:
            off = float(m[1]) - ev["START"]
    for ln in files["dmesg_delta.txt"].splitlines():
        m = re.match(r"\[\s*([\d.]+)\] (.*)", ln)
        if m and off is not None and float(m[1]) - off >= -1 and re.search(r"loop:|storm:|br-looptest", m[2]):
            dm.append((float(m[1]) - off, m[2]))
            q = re.match(rf"br-looptest: port \d+\((\w+)\) entered (\w+) state", m[2])
            if q and q[1] in cur and cur[q[1]] != code[q[2]]:
                cur[q[1]] = code[q[2]]
                stl.append((float(m[1]) - off, cur[pa], cur[pb]))
    st = stl
    return {"ev": ev, "st": st, "cs": cs, "hs": hs, "rates": rates(cs, len(ports)), "ports": ports, "dmesg": dm, "u0": u0,
            "pre": files["pre.txt"], "mid1": files.get("mid1.txt", ""), "loop": files.get("loop.txt", ""), "post": files.get("post.txt", ""),
            "cap": {pa: files.get(f"cap_{pa}.txt", ""), pb: files.get(f"cap_{pb}.txt", "")},
            "monitor": files.get("monitor.txt", ""), "revert": files.get("revert.log", "")}


def state_at(st: list[tuple], t: float) -> tuple[str, str]:
    cur = ("-", "-")
    for ts, a, b in st:
        if ts > t:
            break
        cur = (a, b)
    return cur


def analyse(data: dict[str, dict], p2: int) -> tuple[list[tuple[str, str, str]], dict]:
    """-> ([(status, item, detail)], numbers). status PASS | WARN | FAIL."""
    res: list[tuple[str, str, str]] = []
    num: dict = {}
    t_end1 = TC + P1_S
    # (a) STP timeline
    blocked, forwarding_all = [], 0
    for n, d in data.items():
        pa, pb = UNITS[n][1]
        tl = [(t, a, b) for t, a, b in d["st"] if t >= B_S - 0.5]
        names = {"0": "disabled", "1": "listening", "2": "learning", "3": "forwarding", "4": "blocking", "-": "-"}
        log(f"{n} port state timeline (s after S; {pa} / {pb}): " + "; ".join(f"{t:.2f} {names[a]}/{names[b]}" for t, a, b in tl if t <= t_end1 + 0.5))
        fa, fb = state_at(d["st"], t_end1 - 0.3)
        for p, s in ((pa, fa), (pb, fb)):
            if s == "4":
                last_in = max(t for t, a, b in d["st"] if t >= TC and (a if p == pa else b) == "4")
                first_in = [t for t, a, b in d["st"] if t >= TC and (a if p == pa else b) == "4"]
                blocked.append((n, p, first_in[0] - TC, last_in - TC))
        conv = [t for t, a, b in tl if t <= t_end1]
        num[f"{n}_final_states"] = f"{pa} {names[fa]}, {pb} {names[fb]}"
        num[f"{n}_converged_s"] = round((max(conv) - TC), 2) if conv else None
    if len(blocked) == 1:
        n, p, t_first, t_last = blocked[0]
        num["blocked"] = f"{n} {p}"
        num["time_to_block_s"] = round(t_first, 2)
        res.append(("PASS", "a. RSTP blocks exactly one link after the loop closes", f"{n} {p} blocking {t_first:.2f} s after the loop closed (stable from {t_last:.2f} s); "
                    + ", ".join(f"{x} converged {num[x + '_converged_s']} s" for x in data)))
    else:
        res.append(("FAIL", "a. RSTP blocks exactly one link after the loop closes", f"blocked ports after phase 1: {blocked or 'none'}; final " +
                    "; ".join(f"{x}: {num[x + '_final_states']}" for x in data)))
    # loop window: all four forwarding at once
    pts = sorted({t for d in data.values() for t, _, _ in d["st"] if t >= TC - 0.5})
    win, bad = 0.0, None
    for i, t in enumerate(pts):
        nxt = pts[i + 1] if i + 1 < len(pts) else t
        if all(state_at(d["st"], t)[0] == "3" and state_at(d["st"], t)[1] == "3" for d in data.values()) and t < t_end1:
            win += min(nxt, t_end1) - t
            bad = bad if bad is not None else t
    num["loop_window_s"] = round(win, 2)
    res.append(("PASS" if win == 0 else "WARN" if win <= LOOP_WINDOW_WARN_S else "FAIL", "a2. all four loop ports forwarding at once (phase 1)",
                f"{win:.2f} s" + (f" from {bad:.2f} s" if bad is not None else "")))
    # bridge monitor corroboration
    for n, d in data.items():
        k = len(re.findall(r"state (blocking|forwarding|learning|listening|disabled)", d["monitor"]))
        num[f"{n}_monitor_events"] = k
    log("bridge monitor state events: " + ", ".join(f"{n} {num[n + '_monitor_events']}" for n in data) + " (tmp/logs/loop_test_<unit>_monitor.txt)")
    # (b)/(c) driver view, phase 1
    for n, d in data.items():
        pa, pb = UNITS[n][1]
        c0, c1 = dbg_counts(d["pre"], [pa, pb]), dbg_counts(d["mid1"], [pa, pb])
        if c1["probes"] is None or any(v is None for v in c1["loops"].values()):
            res.append(("FAIL", f"b1. {n} driver loop detect counters", "mid-run snapshot missing: the actor on the box died (see ev.log: WATCHDOG)"))
            d["rx"], d["cap_n"] = {pa: 0, pb: 0}, {pa: 0, pb: 0}
            continue
        dl = {p: c1["loops"][p] - c0["loops"][p] for p in (pa, pb)}
        num[f"{n}_p1_probes"] = c1["probes"] - c0["probes"]
        num[f"{n}_p1_ignored"] = c1["ignored"] - c0["ignored"]
        num[f"{n}_p1_loops"] = dl
        shut_lines = [x for x in d["dmesg"] if "shut down" in x[1] and x[0] < t_end1]
        ok = not any(dl.values()) and not shut_lines
        res.append(("PASS" if ok else "FAIL", f"b1. {n} driver loop detect quiet while RSTP blocks",
                    f"probes +{num[n + '_p1_probes']}, ignored +{num[n + '_p1_ignored']}, loops {dl}, shut lines {len(shut_lines)}"))
        # (c) CPU visibility
        ix = {p: i for i, p in enumerate(d["ports"])}
        cs = [r for r in d["cs"] if TC + STEADY_FROM_S <= r[0] / 100 <= t_end1 - 1]
        rx = {p: (cs[-1][1 + 2 * ix[p]] - cs[0][1 + 2 * ix[p]]) if len(cs) > 1 else 0 for p in (pa, pb)}
        cap = {p: len(re.findall(r"^\d+\.\d+ ", d["cap"][p], re.M)) for p in (pa, pb)}
        num[f"{n}_rx_steady"], num[f"{n}_cpu_frames_phase1"] = rx, cap
        d["rx"], d["cap_n"] = rx, cap
    nonroot = blocked[0][0] if blocked else None
    for n, d in data.items():
        pa, pb = UNITS[n][1]
        if n == nonroot:
            ok = all(d["rx"][p] >= 2 for p in (pa, pb)) and all(d["cap_n"][p] >= 2 for p in (pa, pb))
        else:
            ok = any(d["rx"][p] >= 2 for p in (pa, pb))
        res.append(("PASS" if ok else "FAIL", f"c. {n} CPU sees traffic on the loop ports ({'non-root: BPDUs on both' if n == nonroot else 'root: peer probes on the forwarding link'})",
                    f"rx_packets in {P1_S - STEADY_FROM_S - 1} s steady window {d['rx']}; tcpdump stp/lldp frames {d['cap_n']}"))
    # (d) storm: pps
    for n, d in data.items():
        ports = d["ports"]
        for i, p in enumerate(ports):
            rs = d["rates"][i]
            base = window_stats(rs, 0.3, B_S - 3)
            ph1 = window_stats(rs, TC, t_end1)
            ph2 = window_stats(rs, t_end1, t_end1 + p2 + 1) if p2 else (0.0, 0.0)
            num[f"{n}_{p}_pps"] = {"base_peak": round(base[0]), "p1_peak": round(ph1[0]), "p1_1s": round(ph1[1]), "p2_peak": round(ph2[0]), "p2_1s": round(ph2[1])}
            if p in HOUSE and n == "sw2":
                lim = max(2 * base[0], base[0] + 1000)
                ok = ph1[0] <= lim and ph2[0] <= lim
                res.append(("PASS" if ok else "FAIL", f"d. {n} house port {p} flat", f"peak pps baseline {base[0]:.0f}, phase 1 {ph1[0]:.0f}, phase 2 {ph2[0]:.0f} (limit {lim:.0f})"))
            else:
                ok1 = ph1[1] < 200 and ph2[1] <= STORM_CEIL_PPS
                res.append(("PASS" if ok1 else "FAIL", f"d. {n} loop port {p} no storm",
                            f"baseline peak {base[0]:.0f}; phase 1 peak {ph1[0]:.0f}, max 1 s mean rx {ph1[1]:.0f} (< 200); phase 2 peak {ph2[0]:.0f}, max 1 s mean rx {ph2[1]:.0f} (<= {STORM_CEIL_PPS})"))
    # house ports: STP state must stay forwarding (flat pps alone hides a blocked port)
    for n, d in data.items():
        house = UNITS[n][3]
        for i, p in enumerate(house):
            if not d["hs"]:
                continue
            off_s, since = 0.0, None
            for (t, v), (tn, _) in zip(d["hs"], d["hs"][1:] + [(max(r[0] for r in d["cs"]) / 100 if d["cs"] else 0, None)]):
                if v[i] not in ("3", "-"):
                    off_s += tn - t
            num[f"{n}_{p}_not_forwarding_s"] = round(off_s, 1)
            res.append(("PASS" if off_s == 0 else "WARN", f"d2. {n} house port {p} stays forwarding",
                        f"{off_s:.1f} s not forwarding during the run" + ("" if off_s == 0 else
                        " (seen when sw2 lan3 leaves/returns `switch`: blocking -> learning -> forwarding; cause not isolated)")))
    # phase 2: driver loop detect
    if p2:
        t_off = max(d["ev"].get("STP_OFF", 0) for d in data.values())
        t_loop = None  # first instant after STP off with all four loop ports forwarding (a link flap can delay it)
        for t in sorted({t for d in data.values() for t, _, _ in d["st"] if t >= t_off - 0.2}) + [t_off]:
            if t >= t_off - 0.2 and all(state_at(d["st"], t) == ("3", "3") for d in data.values()):
                t_loop = t if t_loop is None else min(t_loop, t)
        num["p2_loop_formed_after_stp_off_s"] = round(t_loop - t_off, 2) if t_loop is not None else None
        got = []
        for n, d in data.items():
            pa, pb = UNITS[n][1]
            lines = [(t, m) for t, m in d["dmesg"] if "shut down" in m and t >= t_off - 0.2]
            c1, c2 = dbg_counts(d["mid1"], [pa, pb]), dbg_counts(d["loop"], [pa, pb])
            num[f"{n}_p2"] = {"loops": {p: c2["loops"][p] - c1["loops"][p] for p in (pa, pb)}, "probes": c2["probes"] - c1["probes"],
                              "ignored": c2["ignored"] - c1["ignored"], "shut_at_end": c2["shut"],
                              "storm_s": c2["storm_s"], "detect_s": round(lines[0][0] - t_loop, 2) if lines and t_loop is not None else None}
            log(f"{n} phase 2 dmesg: " + (" | ".join(f"{t:.2f}s {m}" for t, m in d["dmesg"] if t >= t_off - 0.2) or "none"))
            got.append((n, lines))
        n_ok = [n for n, ls in got if ls]
        det = [num[f"{n}_p2"]["detect_s"] for n in n_ok]
        res.append(("PASS" if n_ok and t_loop is not None and max(det) <= P2_S else "FAIL", "b2. driver loop detect shuts a port within the phase 2 bound",
                    f"loop formed {num['p2_loop_formed_after_stp_off_s']} s after STP off; " + "; ".join(f"{n}: shut {num[n + '_p2']['detect_s']} s after the loop formed, loops {num[n + '_p2']['loops']}, ports shut at end {num[n + '_p2']['shut_at_end']}" for n in n_ok)
                    or "no `loop:` shut line on either unit"))
    # (e) revert
    for n, d in data.items():
        pa, pb = UNITS[n][1]
        mast = UNITS[n][2]
        pre, post = link_state(d["pre"], [pa, pb]), link_state(d["post"], [pa, pb])
        same = pre == post and vlan_blocks(d["pre"], [pa, pb]) == vlan_blocks(d["post"], [pa, pb])
        pc = dbg_counts(d["post"], [pa, pb])
        res.append(("PASS" if same and not pc["shut"] else "FAIL", f"e1. {n} bridge membership, port states, VLANs back to pre",
                    f"pre {pre}, post {post}, shut ports {pc['shut']}" + ("" if same else f"; vlan pre/post differ")))
    return res, num


def rt_counts(ip: str) -> dict[tuple[str, str], int] | None:
    """runtime_log_check.py: {(level, message): count} of ERROR/UNKNOWN lines. Limit 60 s: ~5 s measured for a 2500-line log."""
    try:
        p = subprocess.run([sys.executable, str(RTLOG), "--ip", ip], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None
    out = {}
    for ln in p.stdout.splitlines():
        m = re.match(r"\s+(ERROR|UNKNOWN)\s+x(\d+)\s+(.*)", ln)
        if m:
            out[(m[1], m[3])] = int(m[2])
    return out


def settle_check(name: str, d: dict) -> bool:
    """Host re-check until the loop ports match pre (RSTP rejoin of `switch`). Expiry SETTLE_S."""
    ip, (pa, pb) = UNITS[name][0], UNITS[name][1]
    want = link_state(d["pre"], [pa, pb])
    t0 = time.monotonic()
    while time.monotonic() - t0 < SETTLE_S:
        out = ssh(ip, "bridge link\nls -d /sys/class/net/br-looptest 2>&1\ntrue\n", "settle check", 10, soft=True) or ""  # ls error goes to stdout (2>&1)
        if "No such file" in out and link_state(out, [pa, pb]) == want:
            return True
        time.sleep(1)
    log(f"{name}: ports did not return to {want} within {SETTLE_S} s")
    return False


# ---- main ----------------------------------------------------------------------------------------------
def plan_text(p2: int, s_epoch: int | None) -> list[str]:
    t = [f"S = epoch second both units start on (host now + {LEAD_S} s); times below are seconds after S",
         f"0..{B_S - 3}: baseline sampling (loop ports + sw2 house ports lan2/lan4/lan5, 4 Hz, rx/tx packet counters = port MIB)",
         f"{B_S - 3}: create {BR} (ustpd RSTP via ubus add_bridge, vlan_filtering 0, no IP, IPv6 off), move the fibre pair (sw1 lan8, sw2 lan7) into it"
         + (" and the DAC pair (--cold: both links at once)" if TC == B_S else ""),
         f"{B_S}: bridge up on both units (one link: no loop possible)",
         *([f"{TC}: DAC pair (sw1 lan2, sw2 lan3) joins = the loop closes (RSTP already converged on the fibre link)"] if TC != B_S else []),
         f"{TC - 1}..: tcpdump (stp or LLDP) on each loop port, bridge monitor, port state poll",
         f"{TC}..{TC + P1_S}: phase 1, RSTP: one link must block, no `loop:` shut, no storm"]
    if p2:
        t.append(f"{TC + P1_S}: phase 2, STP off on {BR} (both units), 1 broadcast seed; bound {P2_S} s; loop detect must shut a port")
    t += [f"{TC + P1_S + p2}: revert (unshut, ports back to `switch`, bridge deleted), observe {R_S} s",
          f"watchdog on each box: revert + kill actor at S+{TC + P1_S + p2 + R_S + DEAD_MARGIN_S} s if `done` is missing",
          "sw1 is unreachable from the host between the move and the revert (its only paths are this pair); the host waits for it"]
    return t


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stp-off", action="store_true", help=f"phase 2: STP off on the test bridge for {P2_S} s (loop detect must shut a port)")
    ap.add_argument("--cold", action="store_true", help="close both links at once on a fresh bridge (default: fibre first, DAC joins after RSTP settled)")
    ap.add_argument("--dry-run", action="store_true", help="read-only pre-flight + plan, change nothing")
    a = ap.parse_args()
    global TC
    p2 = P2_S if a.stp_off else 0
    TC = B_S if a.cold else B_S + JOIN_S
    log(f"=== loop_test (stp-off phase {'on' if p2 else 'off'}{', DRY RUN' if a.dry_run else ''})")
    info, fails = preflight()
    log(f"pre-flight cabling: {info['cabling']}")
    for n in UNITS:
        t = info[n]
        log(f"pre-flight {n}: switch stp_state {t.get('stp')}, ports {t['ports']}, {t['dbg'].get('loop')}")
    for ln in plan_text(p2, None):
        log("plan: " + ln)
    if fails:
        for f in fails:
            log(f"REFUSED: {f}")
        return 3
    log("pre-flight OK: cabling as expected, STP on, storm control + loop detect armed, no house port in the loop, host mgmt path not behind it")
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        off = dict(zip(UNITS, ex.map(calibrate, [UNITS[n][0] for n in UNITS])))
    log("clock offsets (unit epoch 0 at host time): " + ", ".join(f"{n} {o:.3f} s" for n, o in off.items())
        + f"; unit clocks differ by {abs(off['sw1'] - off['sw2']):.3f} s, aligned by an extra start delay per unit")
    if a.dry_run:
        log("dry run: nothing changed")
        return 0
    rt0 = {n: rt_counts(UNITS[n][0]) for n in UNITS}
    t_start = time.time() + LEAD_S  # common true start instant (host clock)
    plan_s = {}
    for n, o in off.items():
        v = int(t_start - o)  # last unit second tick <= t_start
        plan_s[n] = (v, int(round((t_start - (v + o)) * 100)))
    s_epoch = int(t_start)  # host-side bookkeeping only
    rc = 0
    try:
        for n in ("sw2", "sw1"):  # sw2 first: it stays reachable; sw1 starts <= 2 s later, still before S
            install_and_start(n, plan_s[n][0], plan_s[n][1], p2)
    except BaseException as e:  # noqa: BLE001  start failed: the watchdogs/actors already started will revert on their own
        log(f"ABORT while starting: {e!r}; watchdogs revert both units by S+{TC + P1_S + p2 + R_S + DEAD_MARGIN_S} s")
        return 2
    total = TC + P1_S + p2 + R_S
    deadline = t_start + total + DEAD_MARGIN_S + 20
    log(f"S = {t_start:.2f} host time ({time.strftime('%H:%M:%S', time.localtime(s_epoch))}); per unit (epoch, +cs) {plan_s}; run ends S+{total} s, watchdog S+{total + DEAD_MARGIN_S} s; collecting (sw1 is dark until its revert)")
    time.sleep(max(0, t_start + total - time.time()))
    files = {}
    for n in ("sw2", "sw1"):
        f = fetch(n, deadline)
        if f is None:
            log(f"{n}: UNREACHABLE after {deadline - t_start:.0f} s (watchdog deadline + 20 s): the on-box revert did not complete; console/relay needed")
            rc = 2
        else:
            files[n] = f
            ssh(UNITS[n][0], f"rm -rf {D}\n", "cleanup", 10, soft=True)  # copy is in memory; analysis must not leave the box dirty if it raises
    if rc:
        return rc
    data = {n: parse_unit(n, files[n], p2) for n in files}
    raw = ROOT / f"tmp/logs/loop_test/{time.strftime('%Y%m%d-%H%M%S')}"
    for n in files:
        (raw / n).mkdir(parents=True, exist_ok=True)
        for fn, body in files[n].items():
            (raw / n / fn).write_text(body)
    log(f"raw files: {raw.relative_to(ROOT)}/<unit>/")
    for n in files:
        (ROOT / f"tmp/logs/loop_test_{n}_monitor.txt").write_text(files[n].get("monitor.txt", ""))
        (ROOT / f"tmp/logs/loop_test_{n}_samples.txt").write_text(files[n].get("samples.txt", ""))
        log(f"{n} events (s after S): " + ", ".join(f"{k} {v:.2f}" for k, v in data[n]["ev"].items()) +
            f"; revert.log: {' | '.join(data[n]['revert'].split(chr(10)))}")
        log(f"{n} dmesg (loop:/storm:/br-looptest): " + (" | ".join(f"{t:.2f}s {m}" for t, m in data[n]["dmesg"]) or "none"))
    res, num = analyse(data, p2)
    for n in files:
        if not settle_check(n, data[n]):
            res.append(("FAIL", f"e2. {n} ports back in `switch` after the revert", "no match within the settle time"))
        else:
            res.append(("PASS", f"e2. {n} ports back in `switch` after the revert", "bridge link matches pre, br-looptest gone"))
    for n in UNITS:
        rt1 = rt_counts(UNITS[n][0])
        if rt0[n] is None or rt1 is None:
            res.append(("FAIL", f"e3. {n} runtime log gate", "runtime_log_check timed out"))
            continue
        new = {k: v - rt0[n].get(k, 0) for k, v in rt1.items() if v > rt0[n].get(k, 0)}
        mine = set(UNITS[n][1])
        port_of = _port_of
        new = {k: v for k, v in new.items() if "loop_test marker" not in k[1]}
        expected = {k: v for k, v in new.items() if re.search(r"loop:|storm:|own address as source|net_ratelimit: \d+ callbacks suppressed", k[1])}  # phase 2 loop: the kernel rate-limits its own-address warning; the summary line is the same expected event
        sfpw = {k: v for k, v in new.items() if "SFP watch" in k[1] and port_of(k[1]) in mine}
        unrelated = {k: v for k, v in new.items() if k not in expected and k not in sfpw and port_of(k[1]) not in mine and port_of(k[1])}
        other = {k: v for k, v in new.items() if k not in expected and k not in sfpw and k not in unrelated}
        res.append(("FAIL" if other else "WARN" if sfpw else "PASS", f"e3. {n} runtime log gate not worse",
                    f"new UNKNOWN/ERROR on this run: {len(other)} unexplained" + (f" {list(other)[:3]}" if other else "")
                    + (f"; SFP watch reset on a loop port (no rx on the silent side of a blocked link): {sum(sfpw.values())}" if sfpw else "")
                    + (f"; expected loop:/storm: (phase 2): {sum(expected.values())}" if expected else "")
                    + (f"; on other ports, not from this test: {sum(unrelated.values())}" if unrelated else "")))
    log("--- results")
    worst = "PASS"
    for st, item, detail in res:
        log(f"{st:4} {item}: {detail}")
        worst = "FAIL" if st == "FAIL" else ("WARN" if st == "WARN" and worst == "PASS" else worst)
    with JSONL.open("a") as fh:
        fh.write(json.dumps({"when": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "stp_off": bool(p2), "result": worst,
                             "numbers": num, "items": res}, default=str) + "\n")
    log(f"=== loop_test {worst}")
    return 0 if worst != "FAIL" else 1


if __name__ == "__main__":
    sys.exit(main())
