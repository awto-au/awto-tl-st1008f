"""Unit tests: python -m unittest scripts/test_dhcp_hosts.py"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dhcp_hosts_from_registry as D  # noqa: E402

REG = {
    "network": {"subnet": "10.0.0.0/24", "dhcp_pool": ["10.0.0.100", "10.0.0.149"]},
    "host": [
        {"ip": "10.0.0.10", "name": "box_A", "mac": "AA-BB-CC-00-00-01", "mode": "reserved", "status": "active"},
        {"ip": "10.0.0.11", "name": "static1", "mac": "AA-BB-CC-00-00-02", "mode": "static", "status": "active"},
        {"ip": "10.0.0.12", "name": "both1", "mac": "AA-BB-CC-00-00-03", "mode": "both", "status": "planned",
         "leasetime": "2h"},
        {"ip": "10.0.0.13", "name": "old", "mac": "AA-BB-CC-00-00-04", "mode": "reserved", "status": "legacy"},
        {"ip": "10.0.0.14", "name": "dupmac", "mac": "aa-bb-cc-00-00-01", "mode": "reserved", "status": "active"},
        {"ip": "10.9.9.9", "name": "outside", "mac": "AA-BB-CC-00-00-05", "mode": "reserved", "status": "active"},
        {"ip": "10.0.0.120", "name": "inpool", "mac": "AA-BB-CC-00-00-06", "mode": "reserved", "status": "active"},
    ],
}


class T(unittest.TestCase):
    def test_collect(self):
        e, p = D.collect(REG)
        self.assertEqual([x["ip"] for x in e], ["10.0.0.10", "10.0.0.12", "10.0.0.120"])
        self.assertEqual(len(p), 2)  # dup MAC, outside subnet
        self.assertEqual(e[0]["name"], "box-a")
        self.assertEqual(e[0]["mac"], "aa:bb:cc:00:00:01")

    def test_render(self):
        e, _ = D.collect(REG)
        t = D.render(e)
        self.assertIn("config host\n\toption name 'box-a'\n\toption mac 'aa:bb:cc:00:00:01'\n\toption ip '10.0.0.10'", t)
        self.assertIn("option leasetime '2h'", t)
        self.assertEqual(t.count("leasetime"), 1)
        self.assertNotIn("static1", t)

    def test_pool_warning(self):
        e, _ = D.collect(REG)
        self.assertEqual(len(D.pool_warnings(REG, e)), 1)

    def test_cross_check(self):
        e, _ = D.collect(REG)
        er = [
            {"mac": "aa:bb:cc:00:00:01", "ip": "10.0.0.10", "name": "x", "enabled": True},   # match
            {"mac": "aa:bb:cc:00:00:03", "ip": "10.0.0.99", "name": "y", "enabled": True},   # MAC, other IP
            {"mac": "de:ad:be:ef:00:01", "ip": "10.0.0.120", "name": "z", "enabled": True},  # IP, other MAC
            {"mac": "de:ad:be:ef:00:02", "ip": "10.0.0.77", "name": "w", "enabled": True},   # ER605 only
        ]
        r = D.cross_check(e, er)
        self.assertEqual(len(r["match"]), 1)
        self.assertEqual(len(r["conflict"]), 2)
        self.assertEqual(len(r["er605_only"]), 1)
        self.assertEqual(r["registry_only"], [])


if __name__ == "__main__":
    unittest.main()
