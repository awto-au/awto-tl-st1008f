"""Offline protection tests. No network, switch, serial, relay or stress hardware."""
import copy
import dataclasses
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from stress_protection import Guard, Module, Policy, SnapshotParser, Unsafe, temp_limit, check_fast_voltage
import rail_watch
import stress_all

INCIDENT = json.loads((ROOT / "tests/fixtures/issue-189-sequences.json").read_text())
POLICY = Policy("192.168.25.56", tuple(Module(f"lan{i}", f"sfp_p{i}", f"smbussfpp{i}11", 65000, 60000, 3135, 3465, "#189") for i in (3, 4)))


def sample(up=100):
    sensors = {"cpu_thermal": {"temp1_input": 55000, "temp1_crit": 105000}}
    for m in POLICY.modules:
        sensors[m.case_sensor] = {"temp1_input": 40000, "temp1_max": -52500, "temp1_crit": 80500, "in0_input": 3300}
        sensors[m.phy_sensor] = {"temp1_input": 50000, "temp1_max": 60000, "temp1_crit": 70000}
    return {"boot": "boot-one", "up": up, "sensors": sensors,
            "ports": {"lan3": {"admin": 1, "carrier": 1}, "lan4": {"admin": 1, "carrier": 1}}}


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.guard = Guard(POLICY, 0, ("lan3", "lan4"))

    def feed(self, data=None, now=0):
        self.guard.feed(data or sample(100 + now), now)

    def test_bad_eeprom_falls_back_without_disabling_cap(self):
        self.assertEqual(temp_limit(INCIDENT["bad_eeprom"], 65000), (65000, ["temp1_max"]))
        self.feed()
        self.assertIn(("sfp_p3", "temp1_max"), self.guard.rejected)

    def test_valid_warning_tightens_cap(self):
        self.assertEqual(temp_limit({"temp1_max": 55000, "temp1_crit": 70000}, 65000)[0], 55000)

    def test_invalid_threshold_variants(self):
        for value in (0, -52500, 127996, "?", "nan", float("inf")):
            with self.subTest(value=value):
                self.assertEqual(temp_limit({"temp1_max": value}, 65000)[0], 65000)
        self.assertEqual(temp_limit({"temp1_max": 90000, "temp1_crit": 80000}, 65000)[0], 65000)

    def test_todays_first_link_is_already_too_hot_before_traffic(self):
        data = sample()
        data["sensors"]["smbussfpp411"]["temp1_input"] = INCIDENT["first_failure"]["phy_start_mc"]
        with self.assertRaisesRegex(Unsafe, "lan4.*65600.*60000"):
            self.feed(data)

    def test_todays_extreme_temperatures_and_supply_independently(self):
        for sensor, field, value, reason in (
            ("smbussfpp411", "temp1_input", INCIDENT["first_failure"]["phy_end_mc"], "85900"),
            ("sfp_p4", "temp1_input", INCIDENT["first_failure"]["case_end_mc"], "74300"),
            ("sfp_p4", "in0_input", INCIDENT["first_failure"]["vcc_end_mv"], "3072"),
            ("smbussfpp311", "temp1_input", INCIDENT["second_failure"]["phy_mc"], "89400")):
            with self.subTest(value=value):
                guard = Guard(POLICY, 0)
                data = sample()
                data["sensors"][sensor][field] = value
                with self.assertRaisesRegex(Unsafe, reason):
                    guard.feed(data, 0)

    def test_voltage_boundaries_and_invalid_thresholds(self):
        for voltage in (3135, 3465):
            data = sample()
            data["sensors"]["sfp_p3"].update(in0_input=voltage, in0_min=0, in0_max=65535)
            Guard(POLICY, 0).feed(data, 0)
        for voltage in (3134, 3466, "nan", "?", None):
            data = sample()
            data["sensors"]["sfp_p3"]["in0_input"] = voltage
            with self.assertRaisesRegex(Unsafe, "supply"):
                Guard(POLICY, 0).feed(data, 0)

    def test_eeprom_voltage_warning_tightens_rating(self):
        data = sample()
        data["sensors"]["sfp_p3"].update(in0_min=3250, in0_max=3400, in0_input=3200)
        with self.assertRaisesRegex(Unsafe, "3250"):
            self.feed(data)

    def test_missing_fields_sensors_and_invalid_alarms(self):
        for mutation in (
            lambda s: s["sensors"].pop("smbussfpp311"),
            lambda s: s["sensors"]["sfp_p3"].pop("in0_input"),
            lambda s: s["sensors"]["sfp_p3"].update(temp1_input="?"),
            lambda s: s["sensors"]["sfp_p3"].update(temp1_max_alarm="?"),
            lambda s: s["sensors"]["sfp_p3"].update(in0_max_alarm=1),
        ):
            data = sample()
            mutation(data)
            with self.assertRaises(Unsafe):
                Guard(POLICY, 0).feed(data, 0)

    def test_disappearing_or_new_sensor_stops(self):
        for name in ("cpu_thermal", "smbussfpp311"):
            g = Guard(POLICY, 0)
            g.feed(sample(), 0)
            data = sample(101)
            del data["sensors"][name]
            with self.assertRaisesRegex(Unsafe, "inventory changed|SoC temperature sensor missing"):
                g.feed(data, 1)
        data = sample()
        data["sensors"]["sfp_p8"] = {"temp1_input": 40000}
        with self.assertRaisesRegex(Unsafe, "unreviewed"):
            Guard(POLICY, 0).feed(data, 0)

    def test_frozen_phy_from_today_detected_before_eight_minutes(self):
        # Raise the test-only PHY cap to isolate freshness detection. The actual
        # 66.875 C baseline already fails the production 60 C policy.
        policy = dataclasses.replace(POLICY, modules=tuple(dataclasses.replace(m, phy_stop_mc=70000) for m in POLICY.modules))
        g = Guard(policy, 0)
        for second in range(61):
            data = sample(100 + second)
            for i in (3, 4):
                data["sensors"][f"sfp_p{i}"]["temp1_input"] = INCIDENT["frozen_phy"]["case_start_mc"] + second * 50
                data["sensors"][f"smbussfpp{i}11"].update(temp1_input=INCIDENT["frozen_phy"]["phy_mc"], temp1_max=70000)
            if second == 60:
                with self.assertRaisesRegex(Unsafe, "frozen.*66875"):
                    g.feed(data, second)
            else:
                g.feed(data, second)

    def test_changing_readings_do_not_freeze(self):
        for second in range(120):
            data = sample(100 + second)
            for values in data["sensors"].values():
                values["temp1_input"] += second % 2
            self.feed(data, second)

    def test_steady_reading_is_conservatively_stopped(self):
        for second in range(60):
            self.feed(sample(100 + second), second)
        with self.assertRaisesRegex(Unsafe, "frozen"):
            self.feed(sample(160), 60)

    def test_stale_complete_snapshots_and_eof(self):
        self.feed()
        self.guard.tick(4.9)
        with self.assertRaisesRegex(Unsafe, "stale"):
            self.guard.tick(5)

    def test_reboot_and_replayed_uptime(self):
        for change in ({"boot": "other"}, {"up": 100}, {"up": 99}, {"up": "nan"}):
            g = Guard(POLICY, 0)
            g.feed(sample(), 0)
            data = sample(101)
            data.update(change)
            with self.assertRaises(Unsafe):
                g.feed(data, 1)

    def test_case_minimum_rating(self):
        data = sample()
        data["sensors"]["sfp_p3"]["temp1_input"] = -1
        with self.assertRaises(Unsafe):
            self.feed(data)

    def test_carrier_hang_and_negotiation_grace(self):
        for second in range(4):
            data = sample(100 + second)
            data["ports"]["lan4"]["carrier"] = INCIDENT["second_failure"]["lan4_carrier"]
            if second == 3:
                with self.assertRaisesRegex(Unsafe, "inconsistent/lost"):
                    self.feed(data, second)
            else:
                self.feed(data, second)

    def test_carrier_grace_resets_and_link_loss_after_training(self):
        self.feed()
        data = sample(101)
        data["ports"]["lan4"]["carrier"] = 0
        self.feed(data, 1)
        self.feed(sample(102), 2)
        self.guard.link_required = True
        for second in (3, 4, 5, 6):
            data = sample(100 + second)
            for values in data["ports"].values():
                values["carrier"] = 0
            if second == 6:
                with self.assertRaises(Unsafe):
                    self.feed(data, second)
            else:
                self.feed(data, second)

    def test_fault_latches_and_mentions_physical_removal(self):
        with self.assertRaises(Unsafe):
            self.guard.trip("hot")
        with self.assertRaisesRegex(Unsafe, "physical module removal required"):
            self.feed()
        self.assertFalse(self.guard.ready)

    def test_policy_rejects_loosened_watchdog_and_ambiguous_mapping(self):
        data = json.loads((ROOT / "scripts/policies/sw2-189-example.json").read_text())
        for key, value in (("stale_s", 6), ("frozen_s", 61), ("carrier_grace_s", float("nan"))):
            modified = copy.deepcopy(data)
            modified[key] = value
            with tempfile.NamedTemporaryFile(mode="w+") as f:
                json.dump(modified, f)
                f.flush()
                with self.assertRaises(ValueError):
                    Policy.load(f.name)


class ParserTests(unittest.TestCase):
    def test_absolute_fast_dips_trip_while_relative_in_range_dips_only_log(self):
        self.assertFalse(check_fast_voltage("DIP up=1.1 p3 mv=3200 base=3300", POLICY))
        with self.assertRaisesRegex(Unsafe, "3072"):
            check_fast_voltage("DIP up=1.1 p4 mv=3072 base=3300", POLICY)

    def test_fast_voltage_minmax_and_missing_windows(self):
        good = "S up=100 n=80 late=0 sweep_max_us=9000 p3=3200/3300/20 p4=3200/3300/30"
        self.assertTrue(check_fast_voltage(good, POLICY))
        for broken in (good.replace("3200/3300/30", "3072/3300/30"),
                       good.replace("3200/3300/30", "1073741824/0/0"),
                       good.replace(" p4=3200/3300/30", ""), good.replace("n=80", "n=0")):
            with self.assertRaises(Unsafe):
                check_fast_voltage(broken, POLICY)

    def test_complete_frame_only(self):
        p = SnapshotParser()
        for line in ("BEGIN boot-one 10", "H sfp_p3 temp1_input=40000 in0_input=3300", "P lan3 1 1"):
            self.assertIsNone(p.line(line))
        data = p.line("END")
        self.assertEqual(data["ports"]["lan3"]["carrier"], 1)

    def test_duplicate_names_truncation_and_malformed_data(self):
        for lines in (("BEGIN b 1", "H a temp1_input=1", "H a temp1_input=2"),
                      ("BEGIN b 1", "BEGIN b 2"), ("BEGIN b 1", "H a broken"),
                      ("BEGIN b 1", "P lan3 1 ?"), ("END",)):
            p = SnapshotParser()
            with self.assertRaises(ValueError):
                for line in lines:
                    p.line(line)


class OrchestrationTests(unittest.TestCase):
    def test_unreachable_cleanup_never_claims_power_or_load_shutdown(self):
        monitor = SimpleNamespace(check=lambda: None)
        with tempfile.TemporaryDirectory() as directory:
            runner = stress_all.Runner(POLICY.target, monitor, "stress-all-offline", ("lan3", "lan4"), Path(directory), lambda m: None)
            runner.mutated = True
            runner.parts = ["loop_setup"]
            with patch.object(stress_all.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 5)):
                report = runner.cleanup()
            self.assertFalse(report["remote_stop_verified"])
            self.assertFalse(report["ports_down_verified"])
            self.assertFalse(report["power_removed"])

    def test_missing_owned_pid_is_unverified(self):
        token = "stress-all-test-" + uuid.uuid4().hex
        command = stress_all.cleanup_command(token, ["never_started"], None)
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("unverified", done.stderr)

    def test_default_plan_never_starts_a_subprocess(self):
        args = ["stress_all.py", POLICY.target, "--policy", str(ROOT / "scripts/policies/sw2-189-example.json")]
        with patch.object(sys, "argv", args), patch("subprocess.Popen") as popen, patch("subprocess.run") as run, patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(stress_all.main(), 0)
            self.assertIn("physical module removal", out.getvalue().lower())
            popen.assert_not_called()
            run.assert_not_called()

    def test_lab_guard_runs_before_monitor_or_config(self):
        args = ["stress_all.py", POLICY.target, "--policy", str(ROOT / "scripts/policies/sw2-189-example.json"), "--execute"]
        with patch.object(sys, "argv", args), patch("subprocess.Popen") as popen, patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                stress_all.main()
            popen.assert_not_called()

    def test_shell_plan_parses_and_contains_no_global_kill_or_up_on_cleanup(self):
        operations = stress_all.plan(POLICY.target, "example", ("lan3", "lan4"), 30, "192.168.25.30", True, "stress-all-offline")
        commands = [operations["sensor_ssh"][-1], *operations["switch_commands"].values(), operations["cleanup"]]
        for command in commands:
            subprocess.run(["sh", "-n"], input=command, text=True, check=True)
        self.assertNotIn("killall", "\n".join(commands))
        self.assertNotIn(" up", operations["cleanup"])

    def test_owned_remote_process_group_cleanup_on_local_simulator(self):
        token = "stress-all-test-" + uuid.uuid4().hex
        command = stress_all.owned_command(token, "load", "sleep 60")
        process = subprocess.Popen(["bash", "-c", command])
        path = Path(f"/tmp/{token}/load.pid")
        try:
            end = time.monotonic() + 2
            while not path.exists() and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(path.exists())
            cleanup = stress_all.cleanup_command(token, ["load"], None)
            result = subprocess.run(["bash", "-c", cleanup], capture_output=True, text=True, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            process.wait(timeout=2)
            self.assertNotEqual(process.returncode, 0)
        finally:
            if process.poll() is None:
                os.killpg(int(path.read_text()), signal.SIGKILL)
                process.wait(timeout=2)
            if path.exists():
                path.unlink()
                path.parent.rmdir()

    def test_monitor_eof_trips_without_reconnecting(self):
        monitor = rail_watch.RailMonitor(POLICY.target, POLICY)
        monitor.proc = SimpleNamespace(poll=lambda: 255, returncode=255)
        with self.assertRaisesRegex(Unsafe, "SSH exited"):
            monitor.check()

    def test_monitor_rejects_target_mismatch(self):
        with self.assertRaises(ValueError):
            rail_watch.RailMonitor("192.168.25.48", POLICY)

    def test_hot_during_loop_setup_aborts_before_any_load_and_records_cause(self):
        clock = SimpleNamespace(now=0.0, setup=False)
        calls = []
        class SimMonitor:
            def __init__(self, *args):
                self.guard = Guard(POLICY, 0, ("lan3", "lan4"))
            def start(self):
                calls.append("monitor")
            def check(self):
                if self.guard.last_at is None or clock.now > self.guard.last_at:
                    data = sample(100 + clock.now)
                    if clock.setup:
                        data["sensors"]["smbussfpp311"]["temp1_input"] = 89400
                    self.guard.feed(data, clock.now)
            def close(self):
                calls.append("closed")
        class FakeProcess:
            def __init__(self, cmd, stdout=None, **kwargs):
                self.pid = 123456
                self.returncode = None
                self.setup = "loop_setup.pid" in cmd[-1]
                calls.append("setup" if self.setup else "preflight")
                if self.setup:
                    clock.setup = True
                else:
                    stdout.write("/bin/setsid\n/usr/bin/iperf3\n00:11:22:33:44:55\n")
                    stdout.flush()
                    self.returncode = 0
            def poll(self):
                return self.returncode
            def wait(self, **kwargs):
                self.returncode = -15
                return self.returncode
        def advance(seconds):
            clock.now += seconds
        a = SimpleNamespace(ip=POLICY.target, no_selftest=True, no_fast_vcc=True, bind="192.168.25.30", secs=30)
        with tempfile.TemporaryDirectory() as directory, patch.object(stress_all, "RailMonitor", SimMonitor), \
             patch.object(stress_all.time, "monotonic", lambda: clock.now), patch.object(stress_all.time, "sleep", advance), \
             patch.object(stress_all.subprocess, "Popen", FakeProcess), patch.object(stress_all.os, "killpg"), \
             patch.object(stress_all.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as cleanup:
            rc = stress_all.run_test(a, POLICY, ("lan3", "lan4"), "stress-all-simulated", Path(directory), lambda m: None)
            report = json.loads((Path(directory) / "report.json").read_text())
            self.assertEqual(rc, 2)
            self.assertIn("89400", report["cause"])
            self.assertTrue(report["physical_removal_required"])
            self.assertFalse(report["power_removed"])
            self.assertEqual(calls, ["monitor", "preflight", "setup", "closed"])
            self.assertLess(clock.now, 6)
            cleanup.assert_called_once()


if __name__ == "__main__":
    unittest.main()
