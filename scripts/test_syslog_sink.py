"""Unit tests: python -m unittest scripts/test_syslog_sink.py"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import syslog_sink as S  # noqa: E402


class T(unittest.TestCase):
    def test_sink_ip(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write('[[host]]\nip="1.2.3.4"\nname="other"\n[[host]]\nip="5.6.7.8"\nname="lizard-eno1"\n')
            f.flush()
            self.assertEqual(S.sink_ip(Path(f.name)), "5.6.7.8")
            S_name = S.SINK_NAME
            S.SINK_NAME = "nope"
            try:
                with self.assertRaises(SystemExit):
                    S.sink_ip(Path(f.name))
            finally:
                S.SINK_NAME = S_name

    def test_day_file(self):
        self.assertEqual(S.day_file("192.168.25.56", "2026-12-09"), "/var/log/awto-syslog/192.168.25.56/2026-12-09.log")

    def test_token(self):
        self.assertTrue(S.token_in("x tag-1 y\n", "tag-1"))
        self.assertFalse(S.token_in("", "tag-1"))


if __name__ == "__main__":
    unittest.main()
