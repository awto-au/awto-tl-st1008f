"""Unit tests for runtime_log_check classification (no ssh). Run: python -m unittest scripts/test_runtime_log_check.py"""
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime_log_check as R  # noqa: E402

ALLOW = R.load_allow(R.DEFAULT_ALLOW)
P = "Fri Dec 11 12:04:34 2026 "


def run(*lines, dmesg=()):
    ents = R.parse("\n".join(P + x for x in lines))
    ents += R.parse("\n".join(dmesg), kernel_only=True)
    return R.classify(ents, ALLOW)  # ok, known, benign, unknown, errors


class Classify(unittest.TestCase):
    def test_info_not_gated(self):
        ok, k, b, u, e = run("kern.info kernel: [    9.1] switch: port 1(lan1) entered forwarding state")
        self.assertEqual((ok, sum(u.values()), sum(e.values())), (1, 0, 0))

    def test_known_table57(self):
        _, k, _, u, e = run("kern.warn kernel: [   25.5] rtl83xx-switch 1b000000.switch: routes in table 57 are not offloaded")
        self.assertEqual((sum(k.values()), len(u), len(e)), (1, 0, 0))

    def test_benign_collectd_err_level(self):
        _, _, b, u, e = run('daemon.err collectd[3394]: plugin_load: plugin "cpu" successfully loaded.')
        self.assertEqual((sum(b.values()), len(u), len(e)), (1, 0, 0))

    def test_unknown_warn(self):
        _, _, _, u, e = run("daemon.warn foo[12]: something odd happened")
        self.assertEqual((len(u), len(e)), (1, 0))

    def test_unlisted_err_is_error(self):
        _, _, _, u, e = run("kern.err kernel: [  5.0] new driver exploded")
        self.assertEqual((len(u), len(e)), (0, 1))

    def test_deny_word_at_info_is_error(self):
        _, _, _, u, e = run("daemon.info foo: operation failed badly")
        self.assertEqual((len(u), len(e)), (0, 1))

    def test_oops_and_panic_error(self):
        _, _, _, _, e = run("kern.emerg kernel: [  5.0] Oops: 0000", "kern.crit kernel: [ 6.0] Kernel panic - not syncing")
        self.assertEqual(len(e), 2)

    def test_thermal_known_not_suppressed(self):
        _, k, _, u, e = run("daemon.err st1008f-sfpwatch: lan2 phy 70109mC of rated 70000mC (own-crit): ERR at >= 100 % of rated")
        self.assertEqual((sum(k.values()), len(u), len(e)), (1, 0, 0))

    def test_pid_and_kernel_ts_stripped(self):
        ents = R.parse(P + "daemon.err collectd[99]: x\n" + P + "kern.warn kernel: [   1.5] y")
        self.assertEqual([l for _, l in ents], ["daemon.err collectd: x", "kern.warn kernel: y"])

    def test_dmesg_levels(self):
        ents = R.parse("<4>[    1.0] hello warn\n<6>[    2.0] info\n<3>[ 3.0] bad", kernel_only=True)
        self.assertEqual([(s, l) for s, l in ents],
                         [(4, "kern.warn kernel: hello warn"), (6, "kern.info kernel: info"), (3, "kern.err kernel: bad")])

    def test_allowlist_entries_need_issue(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write("[runtime]\nfoo  # no issue here\n")
            f.flush()
            with self.assertRaises(SystemExit):
                R.load_allow(Path(f.name))

    def test_every_real_entry_compiles_and_has_kind(self):
        self.assertTrue(all(k in ("known", "benign") and isinstance(p, re.Pattern) for p, _, k in ALLOW))


class FlowGate(unittest.TestCase):
    def test_gate_rc(self):
        self.assertEqual([R.gate_rc(i) for i in (0, 1, 2, 3)], [0, 1, 2, 0])

    def test_report_fake_unknown_fails_flow(self):
        from unittest import mock
        for rc, want in ((1, 1), (2, 2), (3, 0), (0, 0)):
            fake = mock.Mock(returncode=rc, stdout="")
            with mock.patch.object(R.subprocess, "run", return_value=fake):
                self.assertEqual(R.report("192.0.2.1"), want)


if __name__ == "__main__":
    unittest.main()
