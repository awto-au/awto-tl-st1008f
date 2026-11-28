#!/usr/bin/env python3
"""rail_watch: bounded, fail-closed thermal/voltage monitoring over read-only SSH.

A reviewed --policy is required. No reconnect after a fault and no switch writes.
A snapshot normally takes 1-2 s; this is not a millisecond rail-dip detector.
Port-down does not remove module power (#189).
"""
from __future__ import annotations
import argparse
import json
import queue
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from stress_protection import Guard, Policy, SnapshotParser, Unsafe

ROOT = Path(__file__).resolve().parent.parent
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "-o", "ServerAliveInterval=2", "-o", "ServerAliveCountMax=2"]
REMOTE = r'''v() { x='?'; read -r x < "$1" 2>/dev/null || x='?'; }
while :; do
read -r boot < /proc/sys/kernel/random/boot_id
read -r up rest < /proc/uptime
printf 'BEGIN %s %s\n' "$boot" "$up"
for h in /sys/class/hwmon/hwmon*; do
 v "$h/name"; n=$x; printf 'H %s' "$n"
 for key in temp1_input temp1_max temp1_crit temp1_min temp1_lcrit temp1_max_alarm temp1_crit_alarm temp1_fault in0_input in0_min in0_max in0_lcrit in0_crit in0_min_alarm in0_max_alarm in0_lcrit_alarm in0_crit_alarm; do
  if [ -e "$h/$key" ]; then v "$h/$key"; printf ' %s=%s' "$key" "$x"; fi
 done
 if [ "$n" = cpu_thermal ] && [ ! -e "$h/temp1_crit" ]; then
  v /sys/class/thermal/thermal_zone0/trip_point_0_temp; printf ' temp1_crit=%s' "$x"
 fi
 printf '\n'
done
__PORTS__
printf 'END\n'
sleep 1
done'''


def remote_command(ports=()):
    commands = []
    for port in ports:
        if port not in {f"lan{i}" for i in range(1, 9)}:
            raise ValueError("invalid port")
        commands.append(f'''if [ -e /sys/class/net/{port}/flags ]; then
 v /sys/class/net/{port}/flags; flags=$x; v /sys/class/net/{port}/carrier
 printf 'P {port} %s %s\\n' "$((flags & 1))" "$x"
else
 ip netns exec lp4 sh -c 'read -r f < /sys/class/net/{port}/flags; read -r c < /sys/class/net/{port}/carrier; printf "P {port} %s %s\\n" "$((f & 1))" "$c"' 2>/dev/null
fi''')
    return REMOTE.replace("__PORTS__", "\n".join(commands))


class RailMonitor:
    def __init__(self, ip, policy, pair=None, output=print):
        if ip != policy.target:
            raise ValueError("policy target does not match requested switch")
        self.ip, self.policy, self.pair, self.output = ip, policy, pair, output
        self.guard = Guard(policy, time.monotonic(), pair)
        self.parser = SnapshotParser()
        self.lines = queue.Queue(maxsize=128)
        self.proc = None
        self.stop_reader = threading.Event()

    def start(self):
        self.proc = subprocess.Popen([*SSH, f"root@{self.ip}", remote_command(self.pair or ())],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        def reader():
            for line in self.proc.stdout:
                while not self.stop_reader.is_set():
                    try:
                        self.lines.put((time.monotonic(), line), timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if self.stop_reader.is_set():
                    return
        self.thread = threading.Thread(target=reader, daemon=True)
        self.thread.start()

    def check(self):
        now = time.monotonic()
        self.guard.tick(now)
        while True:
            try:
                received, line = self.lines.get_nowait()
            except queue.Empty:
                break
            if now - received >= self.policy.stale_s:
                self.guard.trip("sensor output backlog is stale")
            self.output(line.rstrip())
            try:
                snapshot = self.parser.line(line)
            except (ValueError, TypeError) as ex:
                self.guard.trip(f"invalid telemetry: {ex}")
            if snapshot:
                self.guard.feed(snapshot, received)
                for name, field in sorted(self.guard.rejected):
                    self.output(f"IGNORED invalid threshold {name}.{field}; documented policy limit retained")
        if self.proc.poll() is not None:
            self.guard.trip(f"sensor SSH exited rc={self.proc.returncode}")

    def close(self):
        self.stop_reader.set()
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=1)
        if self.proc:
            self.thread.join(timeout=1)
            self.proc.stdout.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ip")
    ap.add_argument("--secs", type=int, default=7200)
    ap.add_argument("--policy", required=True)
    a = ap.parse_args()
    policy = Policy.load(a.policy)
    if a.secs <= 0:
        ap.error("--secs must be positive")
    path = ROOT / "tmp/logs" / f"rail_watch_{a.ip}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as log:
        def out(message):
            line = f"{datetime.now().astimezone().isoformat(timespec='milliseconds')} {message}"
            print(line, flush=True)
            log.write(line + "\n")
            log.flush()
        monitor = RailMonitor(a.ip, policy, output=out)
        end = time.monotonic() + a.secs
        try:
            monitor.start()
            while time.monotonic() < end:
                monitor.check()
                time.sleep(0.1)
            if not monitor.guard.ready:
                monitor.guard.trip("no valid baseline before monitor deadline")
            return 0
        except (Unsafe, KeyboardInterrupt, OSError) as ex:
            out(f"STOP {ex}")
            report = {"cause": str(ex), "last_snapshot": monitor.guard.last_snapshot,
                      "physical_removal_required": True, "power_removed": False}
            path.with_suffix(".fault.json").write_text(json.dumps(report, indent=2))
            return 2
        finally:
            monitor.close()


if __name__ == "__main__":
    sys.exit(main())
