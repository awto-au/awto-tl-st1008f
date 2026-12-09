"""Unit tests: python -m unittest scripts/test_lizard_metrics.py"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lizard_metrics as L  # noqa: E402


class T(unittest.TestCase):
    def test_targets(self):
        d = json.loads(L.render_targets({"1.2.3.4": "st1008f-1"}))
        self.assertEqual(d, [{"targets": ["1.2.3.4"], "labels": {"name": "st1008f-1-mgmt", "box": "st1008f-1"}}])

    def test_parse_result(self):
        doc = {"status": "success", "data": {"result": [{"metric": {"box": "a"}, "value": [1, "2.5"]}]}}
        rows = L.parse_result(doc)
        self.assertEqual(rows, [{"box": "a", "value": 2.5}])
        self.assertEqual(L.boxes_with(rows), {"a"})
        with self.assertRaises(SystemExit):
            L.parse_result({"status": "error"})

    def test_render_snmp(self):
        self.assertEqual(L.render_snmp('community: @COMMUNITY@', 'a@b'), 'community: "a@b"')
        self.assertIn('@COMMUNITY@', (L.SRC / 'st1008f-snmp.yml').read_text())

    def test_files_exist(self):
        for src in L.FILES:
            self.assertTrue((L.SRC / src).exists(), src)


if __name__ == "__main__":
    unittest.main()
