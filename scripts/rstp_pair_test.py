#!/usr/bin/env python3
"""RSTP inter-switch pair flap test (#240): sw1-lan1<->sw2-lan5, sw1-lan8<->sw2-lan7.

One round = flap one inter-switch port, log bridge port states of both ends,
BPDUs and counters. sw2 runs a hard guard: lan7 admin DOWN if lan5 and lan7
both forward > 1.5 s or lan5 rx > 5000 pps; lan7 restored up at the end.
Only the pair is touched. Log: tmp/logs/rstp_pair_test.log
Usage: rstp_pair_test.py {baseline|A|B|C} [--secs N]
  baseline: observe only (30 s); A: sw1 lan8 down 3 s; B: sw2 lan7 down 3 s;
  C: sw1 lan1 (primary link) down 3 s, then up (topology change, #240; use --secs 75 to see a 60 s cycle).
"""
import argparse, os, subprocess, sys, threading, time

SW1, SW2 = "192.168.25.48", "192.168.25.56"
REPO = os.environ.get("ST1008F_REPO") or subprocess.run(
    ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
    cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
LOG = os.path.join(REPO, "tmp", "logs", "rstp_pair_test.log")

# busy loop on shell builtins: no fractional sleep on busybox; bounded by $1 s
OBSERVE = r'''
LIM=$1; A=$2; B=$3; GUARD=$4
SA=/sys/class/net/$A/brport/state; SB=/sys/class/net/$B/brport/state
RX=/sys/class/net/$A/statistics/rx_packets
rd(){ read u _ </proc/uptime; u=${u%.*}${u#*.}; }
rd; end=$((u+LIM*100)); last=""; both=0; t0=$u; read p0 <$RX; trip=0
rm -f /tmp/guard_trip
timeout $((LIM+2)) tcpdump -l -tt -n -i $A stp >/tmp/bpdu_$A.txt 2>&1 &
timeout $((LIM+2)) tcpdump -l -tt -n -i $B stp >/tmp/bpdu_$B.txt 2>&1 &
while :; do
  rd; [ $u -ge $end ] && break
  read a <$SA; read b <$SB
  if [ "$a $b" != "$last" ]; then echo "STATE $u $(date +%s) $A=$a $B=$b"; last="$a $b"; fi
  if [ "$GUARD" = 1 ]; then
    if [ "$a" = 3 ] && [ "$b" = 3 ]; then
      [ $both = 0 ] && both=$u
      if [ $((u-both)) -gt 150 ]; then ip link set $B down; touch /tmp/guard_trip; echo "GUARD both forwarding >1.5 s: $B down at $u"; break; fi
    else both=0; fi
    if [ $((u-t0)) -ge 50 ]; then
      read p <$RX; pps=$(( (p-p0)*100/(u-t0) )); p0=$p; t0=$u
      if [ $pps -gt 5000 ]; then ip link set $B down; touch /tmp/guard_trip; echo "GUARD $A rx $pps pps: $B down at $u"; break; fi
    fi
  fi
done
echo "DONE $u"; sleep 3; for f in /tmp/bpdu_$A.txt /tmp/bpdu_$B.txt; do sed "s|^|$f |" $f >>/tmp/bpdu_all.txt; done
'''


def ssh(host, cmd, stdin=None):
    return subprocess.Popen(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", f"root@{host}", cmd],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def pump(tag, p, t0, out):
    for line in p.stdout:
        out.write(f"{time.monotonic()-t0:8.3f} {tag} {line.rstrip()}\n"); out.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("round", choices=["baseline", "A", "B", "C"])
    ap.add_argument("--secs", type=int, default=None)
    a = ap.parse_args()
    secs = a.secs or (30 if a.round == "baseline" else 20)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    out = open(LOG, "a")
    out.write(f"\n=== round {a.round} {time.strftime('%Y-%m-%dT%H:%M:%S%z')} secs={secs}\n")
    for h, n in ((SW1, "sw1"), (SW2, "sw2")):
        p = ssh(h, "bridge link | grep -E 'lan(1|5|7|8)@'; tcpdump --version 2>&1 | head -1")
        out.write(f"pre {n}:\n{p.communicate()[0]}")
    t0 = time.monotonic()
    # sw1 observer (no guard), sw2 observer with guard; scripts passed via stdin
    p1 = ssh(SW1, f"cat > /tmp/rstp_obs.sh; ash /tmp/rstp_obs.sh {secs} lan1 lan8 0")
    p2 = ssh(SW2, f"cat > /tmp/rstp_obs.sh; ash /tmp/rstp_obs.sh {secs} lan5 lan7 1")
    for p in (p1, p2):
        p.stdin.write(OBSERVE); p.stdin.close()
    th = [threading.Thread(target=pump, args=(n, p, t0, out)) for n, p in (("sw1", p1), ("sw2", p2))]
    for t in th: t.start()
    time.sleep(2)
    if a.round == "A":
        out.write(f"{time.monotonic()-t0:8.3f} ACTION sw1 lan8 down 3 s\n")
        ssh(SW1, "(ip link set lan8 down; sleep 3; ip link set lan8 up) >/dev/null 2>&1 &")
    elif a.round == "B":
        out.write(f"{time.monotonic()-t0:8.3f} ACTION sw2 lan7 down 3 s\n")
        ssh(SW2, "(ip link set lan7 down; sleep 3; [ -e /tmp/guard_trip ] || ip link set lan7 up) >/dev/null 2>&1 &")
    elif a.round == "C":
        out.write(f"{time.monotonic()-t0:8.3f} ACTION sw1 lan1 down 3 s\n")
        ssh(SW1, "(ip link set lan1 down; sleep 3; ip link set lan1 up) >/dev/null 2>&1 &")
    for t in th: t.join()
    for h, n in ((SW1, "sw1"), (SW2, "sw2")):
        p = ssh(h, "cat /tmp/bpdu_all.txt; rm -f /tmp/bpdu_all.txt")
        out.write(f"BPDU capture {n} (epoch, flags):\n" + "".join(
            l.split(": LLC")[0] + " " + l.rsplit("Flags", 1)[-1] + "\n" if "Flags" in l else l + "\n"
            for l in p.communicate()[0].splitlines()))
    # restore lan7 up on sw2 in every case (guard may have taken it down); sw1 lan8 restored by its subshell
    p = ssh(SW2, "ip link set lan7 up; sleep 1; bridge link | grep -E 'lan(5|7)@'; ethtool -S lan5 | grep -E 'Discards'; dmesg | grep -E 'loop:|storm:' | tail -8")
    out.write("post sw2:\n" + p.communicate()[0])
    p = ssh(SW1, "bridge link | grep -E 'lan(1|8)@'; dmesg | grep -E 'loop:|storm:' | tail -8")
    out.write("post sw1:\n" + p.communicate()[0])
    out.close()
    txt = open(LOG).read().split("=== round")[-1]
    print("\n".join(l for l in txt.splitlines() if "/tmp/bpdu" not in l and not l.startswith("17")))


if __name__ == "__main__":
    sys.exit(main())
