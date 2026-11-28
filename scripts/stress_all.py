#!/usr/bin/env python3
"""Coordinated switch stress test with thermal/voltage interlocks (#189).

Default is an offline operation plan. --execute authorizes this invocation only.
Monitoring starts before configuration, link training, servers or traffic. No
port bounce/retry, power cycle or automatic re-enable follows a fault.
"""
from __future__ import annotations
import argparse
import ipaddress
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from boards import LAB_IP
from rail_watch import RailMonitor, SSH, remote_command
from stress_protection import Policy, Unsafe

ROOT = Path(__file__).resolve().parent.parent
NS = "lp4"
LOOP_A, LOOP_B = "10.98.34.1", "10.98.34.2"
LOOP_MAC = "3a:de:0a:91:10:f4"


def owned_command(token, part, command):
    """A private session/group: disconnecting SSH alone is not cleanup."""
    directory = f"/tmp/{token}"
    script = (f"echo $$ > {directory}/{part}.pid; "
              f"sh -c {shlex.quote(command)} & child=$!; wait \"$child\"")
    return f"mkdir -p {directory} && setsid sh -c {shlex.quote(script)} {token}-{part}"


def cleanup_command(token, parts, pair, original_mac=None, setup_started=False):
    # Validate this invocation's PID and argv marker. No global killall.
    commands = ["failed=0"]
    for part in parts:
        marker = f"{token}-{part}"
        path = f"/tmp/{token}/{part}.pid"
        commands.append(f'''if [ -r {path} ]; then
 read -r p < {path}
 case "$p" in ''|*[!0-9]*|0|1) echo 'invalid owned PID' >&2; failed=1;; *)
 if tr '\\000' '\\n' < /proc/$p/cmdline 2>/dev/null | grep -Fxq {marker}; then
  kill -TERM -- -"$p" 2>/dev/null || :
  sleep 0.2
  kill -KILL -- -"$p" 2>/dev/null || ! kill -0 -- -"$p" 2>/dev/null || failed=1
 elif kill -0 -- -"$p" 2>/dev/null; then
  echo 'unverified process group: leader marker missing' >&2
  failed=1
 fi
 ;; esac
else
 echo 'owned PID file missing; remote stop unverified' >&2
 failed=1
fi''')
    if pair:
        a, b = pair
        commands += [f"ip link set {a} down", f"if [ -e /sys/class/net/{b} ]; then ip link set {b} down; else ip -n {NS} link set {b} down; fi"]
        if setup_started:
            commands += [f"ip addr del {LOOP_A}/30 dev {a} 2>/dev/null || :",
                         f"if ip netns list | grep -q '^{NS}'; then ip -n {NS} addr del {LOOP_B}/30 dev {b} 2>/dev/null || :; ip -n {NS} link set {b} netns 1; ip netns del {NS}; fi"]
            if original_mac:
                commands.append(f"ip link set {b} address {original_mac}")
    commands.append('[ "$failed" -eq 0 ]')
    return "\n".join(commands)


def setup_command(pair):
    a, b = pair
    return (f"set -e; ip netns add {NS}; ip link set {b} down; ip link set {b} netns {NS}; "
            f"ip -n {NS} link set {b} address {LOOP_MAC}; ip -n {NS} link set lo up; "
            f"ip -n {NS} addr replace {LOOP_B}/30 dev {b}; ip addr replace {LOOP_A}/30 dev {a}; "
            f"ip -n {NS} link set {b} up; ip link set {a} up")


def preflight_command(pair):
    commands = ["set -e", "command -v setsid", "command -v iperf3"]
    if pair:
        a, b = pair
        commands += [f"! ip netns list | grep -q '^{NS}'",
                     f"[ ! -e /sys/class/net/{a}/master ]", f"[ ! -e /sys/class/net/{b}/master ]",
                     "! ip -o addr show | grep -q '10[.]98[.]34[.]'",
                     f"cat /sys/class/net/{b}/address"]
    return "\n".join(commands)


def plan(ip, policy, pair, secs, bind, selftest, token):
    parts = ["host_server"] + (["loop_setup", "loop_server", "loop_client"] if pair else []) + (["selftest"] if selftest else [])
    commands = {"read_only_preflight": preflight_command(pair)}
    if pair:
        commands["loop_setup"] = owned_command(token, "loop_setup", setup_command(pair))
        commands["ping"] = f"ping -c3 -W1 -I {pair[0]} {LOOP_B}"
    commands["host_server"] = owned_command(token, "host_server", "iperf3 -s -p 5201")
    if pair:
        commands["loop_server"] = owned_command(token, "loop_server", f"ip netns exec {NS} iperf3 -s -p 5202 -B {LOOP_B}")
        commands["loop_client"] = owned_command(token, "loop_client", f"iperf3 -c {LOOP_B} -B {LOOP_A} -p 5202 --bidir -t {secs} -J")
    if selftest:
        commands["selftest"] = owned_command(token, "selftest", "while :; do st1008f-selftest --quiet --full --mem-secs 30 --cpu-secs 60 || exit; done")
    return {"target": ip, "policy": str(policy), "run_token": token,
            "order": ["start read-only sensor SSH", "5 s healthy baseline", "preflight", "loop setup (if requested)",
                      "wait at most 20 s for both carriers", "ping", "servers and loads", "stop owned groups and leave loop ports down"],
            "sensor_ssh": [*SSH, f"root@{ip}", remote_command(pair or ())],
            "switch_commands": commands,
            "host_load": ["iperf3", "-c", ip, "-B", bind, "-p", "5201", "--bidir", "-P", "4", "-t", str(secs), "-J"],
            "cleanup": cleanup_command(token, parts, pair, "ORIGINAL_MAC_FROM_PREFLIGHT" if pair else None, bool(pair)),
            "power_removed": False,
            "on_fault": "No retries. Physical module removal required; port-down is not power-off."}


class Runner:
    def __init__(self, ip, monitor, token, pair, directory, output):
        self.ip, self.monitor, self.token, self.pair = ip, monitor, token, pair
        self.directory, self.output = directory, output
        self.processes, self.files, self.parts = {}, [], []
        self.original_mac = None
        self.setup_started = False
        self.mutated = False

    def check(self):
        self.monitor.check()
        vcc = self.processes.get("vcc")
        if vcc and vcc.poll() is not None:
            tail = (self.directory / "vcc.log").read_text()[-2048:]
            raise Unsafe(f"fast voltage monitor exited rc={vcc.returncode}: {tail}")

    def pause(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.check()
            time.sleep(0.1)

    def command(self, name, command, timeout=5, owned=False):
        self.check()
        if owned:
            self.parts.append(name)
            self.mutated = True
            command = owned_command(self.token, name, command)
        fh = (self.directory / f"{name}.log").open("w+")
        self.files.append(fh)
        self.output(f"SSH {name}: {command}")
        proc = subprocess.Popen([*SSH, f"root@{self.ip}", command], stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        self.processes[name] = proc
        end = time.monotonic() + timeout
        while proc.poll() is None:
            self.check()
            if time.monotonic() >= end:
                raise Unsafe(f"{name} command timed out")
            time.sleep(0.1)
        if proc.returncode:
            raise Unsafe(f"{name} failed rc={proc.returncode}; see {fh.name}")
        fh.seek(0)
        return fh.read()

    def remote_load(self, name, command):
        self.check()
        self.parts.append(name)
        self.mutated = True
        fh = (self.directory / f"{name}.log").open("w")
        self.files.append(fh)
        command = owned_command(self.token, name, command)
        self.output(f"SSH {name}: {command}")
        self.processes[name] = subprocess.Popen([*SSH, f"root@{self.ip}", command], stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)

    def cleanup(self):
        for proc in self.processes.values():
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        result = {"remote_stop_verified": not self.mutated, "ports_down_verified": not self.pair, "power_removed": False}
        if self.mutated:
            command = cleanup_command(self.token, self.parts, self.pair, self.original_mac, self.setup_started)
            if self.pair:
                command += "\n" + "\n".join(f"read -r f < /sys/class/net/{p}/flags; [ $((f & 1)) -eq 0 ] || exit 3" for p in self.pair)
            self.output(f"SSH cleanup (bounded to 5 s): {command}")
            try:
                done = subprocess.run([*SSH, f"root@{self.ip}", "set -e\n" + command], capture_output=True, text=True, timeout=5)
                result.update(remote_stop_verified=done.returncode == 0, ports_down_verified=done.returncode == 0,
                              cleanup_rc=done.returncode, cleanup_output=done.stdout + done.stderr)
            except (subprocess.TimeoutExpired, OSError) as ex:
                result["cleanup_error"] = str(ex)
        deadline = time.monotonic() + 1
        for proc in self.processes.values():
            try:
                proc.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=1)
        for fh in self.files:
            fh.close()
        return result


def run_test(a, policy, pair, token, directory, output):
    monitor = RailMonitor(a.ip, policy, pair, output)
    runner = Runner(a.ip, monitor, token, pair, directory, output)
    report = {"target": a.ip, "run_token": token, "result": "FAIL", "power_removed": False}
    try:
        monitor.start()
        runner.pause(5)
        if not monitor.guard.ready:
            raise Unsafe("no healthy baseline")
        result = runner.command("preflight", preflight_command(pair))
        if not a.no_fast_vcc:
            ready = directory / "vcc.ready"
            slow = a.vcc_slow or ",".join(sorted({"p1"} | {"p" + m.port[3:] for m in policy.modules if m.phy_sensor}))
            cmd = [sys.executable, str(ROOT / "scripts/vcc_watch.py"), a.ip, "--policy", a.policy,
                   "--secs", str(a.secs + 60), "--slow", slow, "--run-token", token, "--ready-file", str(ready)]
            output(f"HOST {shlex.join(cmd)}")
            fh = (directory / "vcc.log").open("w")
            runner.files.append(fh)
            runner.parts.append("vcc")
            runner.mutated = True
            runner.processes["vcc"] = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + 60
            while not ready.exists():
                runner.check()
                if time.monotonic() >= deadline:
                    raise Unsafe("fast voltage monitor did not provide a valid baseline in 60 s")
                runner.pause(0.1)
        if pair:
            runner.original_mac = result.strip().splitlines()[-1]
            if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", runner.original_mac):
                raise Unsafe("could not capture original loop-port MAC")
            if not {p for p in pair} <= {m.port for m in policy.modules}:
                raise Unsafe("both loop modules require policy entries")
            runner.setup_started = True
            runner.command("loop_setup", setup_command(pair), owned=True)
            end = time.monotonic() + 20
            while True:
                runner.check()
                ports = monitor.guard.last_snapshot["ports"]
                if all(ports[p]["admin"] and ports[p]["carrier"] for p in pair):
                    break
                if time.monotonic() >= end:
                    raise Unsafe("both loop carriers did not establish within 20 s")
                runner.pause(0.1)
            monitor.guard.link_required = True
            runner.command("loop_ping", f"ping -c3 -W1 -I {pair[0]} {LOOP_B}", timeout=5)
        runner.remote_load("host_server", "iperf3 -s -p 5201")
        if pair:
            runner.remote_load("loop_server", f"ip netns exec {NS} iperf3 -s -p 5202 -B {LOOP_B}")
        runner.pause(1)
        for name in ("host_server", "loop_server"):
            if name in runner.processes and runner.processes[name].poll() is not None:
                raise Unsafe(f"{name} exited before traffic")
        if not a.no_selftest:
            runner.remote_load("selftest", "while :; do st1008f-selftest --quiet --full --mem-secs 30 --cpu-secs 60 || exit; done")
        runner.check()
        fh = (directory / "host_iperf.log").open("w")
        runner.files.append(fh)
        cmd = ["iperf3", "-c", a.ip, "-B", a.bind, "-p", "5201", "--bidir", "-P", "4", "-t", str(a.secs), "-J"]
        output(f"HOST {shlex.join(cmd)}")
        runner.processes["host_iperf"] = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        clients = ["host_iperf"]
        if pair:
            runner.remote_load("loop_client", f"iperf3 -c {LOOP_B} -B {LOOP_A} -p 5202 --bidir -t {a.secs} -J")
            clients.append("loop_client")
        end = time.monotonic() + a.secs + 10
        while True:
            runner.check()
            for name, proc in runner.processes.items():
                if name in clients:
                    if proc.poll() not in (None, 0):
                        raise Unsafe(f"{name} failed rc={proc.returncode}")
                elif name in ("host_server", "loop_server", "selftest") and proc.poll() is not None:
                    raise Unsafe(f"{name} exited unexpectedly rc={proc.returncode}")
            if all(runner.processes[n].poll() == 0 for n in clients):
                for name in clients:
                    data = json.loads((directory / f"{name}.log").read_text())
                    if "error" in data or not data.get("end", {}).get("sum_sent", {}).get("bytes", 0):
                        raise Unsafe(f"{name}: no valid traffic result")
                report["result"] = "PASS"
                break
            if time.monotonic() >= end:
                raise Unsafe("load exceeded duration plus 10 s completion budget")
            runner.pause(0.1)
    except (Unsafe, OSError, ValueError, KeyboardInterrupt) as ex:
        report["cause"] = str(ex) or "operator interrupted"
        report["physical_removal_required"] = True
        output("STOP: " + report["cause"] + "; modules remain powered: physical module removal required before retry")
    finally:
        report["last_snapshot"] = monitor.guard.last_snapshot
        report["ignored_thresholds"] = sorted(monitor.guard.rejected)
        try:
            report["cleanup"] = runner.cleanup()
        except Exception as ex:
            report["cleanup"] = {"remote_stop_verified": False, "ports_down_verified": False, "cleanup_error": str(ex), "power_removed": False}
        finally:
            monitor.close()
        if not report["cleanup"]["remote_stop_verified"]:
            report.update(result="FAIL", physical_removal_required=True, cleanup_warning="remote load shutdown unverified; physical intervention required")
        (directory / "report.json").write_text(json.dumps(report, indent=2))
        output(json.dumps(report, indent=2))
    return 0 if report["result"] == "PASS" else 2


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("ip")
    ap.add_argument("--policy", required=True, help="reviewed per-module inventory and documented stop limits")
    ap.add_argument("--secs", type=int, default=1800)
    ap.add_argument("--bind", default="192.168.25.30")
    ap.add_argument("--loop", default="lan3:lan4", help="cabled pair A:B; '' disables loop load")
    ap.add_argument("--lab-ok", action="store_true")
    ap.add_argument("--no-selftest", action="store_true")
    ap.add_argument("--no-fast-vcc", action="store_true", help="use only the slower authoritative rail/temperature snapshots")
    ap.add_argument("--vcc-slow", help="pN list; default slows all policy copper PHY cages plus p1")
    ap.add_argument("--execute", action="store_true", help="perform the reviewed plan; default only prints it")
    a = ap.parse_args()
    try:
        ipaddress.ip_address(a.ip)
        ipaddress.ip_address(a.bind)
        policy = Policy.load(a.policy)
        if policy.target != a.ip or a.secs <= 0:
            raise ValueError("target mismatch or invalid duration")
        pair = tuple(a.loop.split(":")) if a.loop else None
        if pair and (len(pair) != 2 or len(set(pair)) != 2 or any(not re.fullmatch(r"lan[1-8]", p) for p in pair)):
            raise ValueError("--loop needs distinct lan1..lan8 ports")
        if pair and not set(pair) <= {m.port for m in policy.modules}:
            raise ValueError("both loop ports need policy entries")
        # This task's explicit approval boundary is stricter than FREE_UNITS.
        if a.execute and a.ip == LAB_IP and not a.lab_ok:
            raise ValueError("lab target requires --lab-ok before any SSH or configuration")
        if a.vcc_slow and not re.fullmatch(r"p[1-8](,p[1-8])*", a.vcc_slow):
            raise ValueError("invalid --vcc-slow list")
    except (ValueError, TypeError, KeyError) as ex:
        ap.error(str(ex))
    token = "stress-all-" + uuid.uuid4().hex
    operations = plan(a.ip, a.policy, pair, a.secs, a.bind, not a.no_selftest, token)
    if not a.no_fast_vcc:
        slow = a.vcc_slow or ",".join(sorted({"p1"} | {"p" + m.port[3:] for m in policy.modules if m.phy_sensor}))
        operations["fast_voltage"] = {
            "order": "after preflight, before loop setup; wait for validated voltage baseline",
            "build_if_missing": ["python3", "scripts/build_fastsample.py", "vccsample"],
            "upload": ["scp", "-O", "-q", "tmp/vccsample", f"root@{a.ip}:/tmp/{token}-vccsample"],
            "remote": owned_command(token, "vcc", f"/tmp/{token}-vccsample 10 {a.secs + 60} 30 {slow}"),
            "slow_cages": slow,
        }
        operations["cleanup"] = cleanup_command(token, ["vcc"], None) + "\n" + operations["cleanup"]
    if not a.execute:
        print(json.dumps(operations, indent=2))
        return 0
    directory = ROOT / "tmp/logs" / token
    directory.mkdir(parents=True)
    (directory / "plan.json").write_text(json.dumps(operations, indent=2))
    (directory / "policy.json").write_text(Path(a.policy).read_text())
    with (directory / "events.log").open("w") as fh:
        def output(msg):
            line = f"{datetime.now().astimezone().isoformat(timespec='milliseconds')} {msg}"
            print(line, flush=True)
            fh.write(line + "\n")
            fh.flush()
        def interrupted(signum, frame):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupted)
        return run_test(a, policy, pair, token, directory, output)


if __name__ == "__main__":
    sys.exit(main())
