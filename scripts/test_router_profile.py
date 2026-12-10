#!/usr/bin/env python3
"""No-hardware checks of the opt-in router profile (#215): python -m unittest scripts/test_router_profile.py

- Runs the real openwrt/linkcheck/files/usr/sbin/st1008f-router-profile under /bin/sh against a fake `uci`
  (Python, in-memory model, state in a JSON file) and fake init.d/sysctl, on the default-boot config shape.
- Asserts: refuses without wan_port/wan_vlan, leaves lan_fb + st1008f.mgmt untouched, revert = exact prior state,
  nothing runs at boot (no uci-defaults/init.d/rc.d reference).
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ROOT / "openwrt/linkcheck/files"
WRAP = FILES / "usr/sbin/st1008f-router-profile"
SHARE = FILES / "usr/share/st1008f-router"

FAKE_UCI = r'''#!%(py)s
import json, re, sys
ST = %(state)r
args = sys.argv[1:]
quiet = False
while args and args[0].startswith("-"):
    quiet |= args[0] == "-q"; args.pop(0)
db = json.load(open(ST))   # {pkg: [[name|null, type, {opt: str|[str]}], ...]}
def find(pkg, ref):
    secs = db.get(pkg, [])
    m = re.fullmatch(r"@([\w-]+)\[(-?\d+)\]", ref)
    if m:
        l = [s for s in secs if s[1] == m[1]]
        i = int(m[2])
        return l[i] if -len(l) <= i < len(l) else None
    return next((s for s in secs if s[0] == ref), None)
def split(path):
    pkg, rest = path.split(".", 1)
    m = re.match(r"(@[\w-]+\[-?\d+\]|[^.]+)(?:\.(.*))?$", rest)
    return pkg, m[1], m[2]
def do(line):
    t = line.split(None, 1)
    cmd, arg = t[0], (t[1].strip() if len(t) > 1 else "")
    if cmd in ("set", "add_list", "del_list", "delete", "get"):
        path, _, val = arg.partition("=")
        val = val.strip("'")
        pkg, ref, opt = split(path)
        s = find(pkg, ref)
        if cmd == "set":
            if opt is None:
                if s is None: db.setdefault(pkg, []).append([ref, val, {}])
                else: s[1] = val
                return 0
            if s is None: return 1
            s[2][opt] = val
        elif cmd == "add_list":
            if s is None: return 1
            s[2].setdefault(opt, []); s[2][opt] = s[2][opt] if isinstance(s[2][opt], list) else [s[2][opt]]
            s[2][opt].append(val)
        elif cmd == "del_list":
            if s is None or opt not in s[2]: return 1
            s[2][opt] = [v for v in s[2][opt] if v != val]
        elif cmd == "delete":
            if s is None: return 1
            if opt is None: db[pkg].remove(s)
            elif opt in s[2]: del s[2][opt]
            else: return 1
        elif cmd == "get":
            if s is None: return 1
            v = s[2].get(opt) if opt else s[1]
            if v is None: return 1
            print(" ".join(v) if isinstance(v, list) else v)
        return 0
    return 1
cmd = args[0]
rc = 0
if cmd == "batch":
    for ln in sys.stdin.read().splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"): do(ln)
elif cmd in ("set", "add_list", "del_list", "delete", "get"):
    rc = do(" ".join([cmd] + args[1:]))
elif cmd == "show":
    if len(args) > 1 and not db.get(args[1]): sys.exit(1)
    for pkg, secs in db.items():
        if len(args) > 1 and pkg != args[1].split(".")[0]: continue
        cnt = {}
        for n, ty, o in secs:
            i = cnt.get(ty, 0); cnt[ty] = i + 1
            nm = n if n and not n.startswith("cfg") else f"@{ty}[{i}]"
            print(f"{pkg}.{nm}={ty}")
            for k, v in o.items():
                print(f"{pkg}.{nm}.{k}=" + " ".join(f"'{x}'" for x in (v if isinstance(v, list) else [v])))
elif cmd == "export":
    print(json.dumps({args[1]: db.get(args[1], [])}))
elif cmd == "import":
    db[args[1]] = json.loads(sys.stdin.read())[args[1]]
elif cmd == "commit":
    pass
json.dump(db, open(ST, "w"))
sys.exit(rc)
'''

FAKE_INIT = '#!/bin/sh\necho "$(basename $0) $1" >> %(calls)s\nexit 0\n'

# default-boot shape (DEFAULT-BOOT.md#config): bridge-vlan 1, lan dhcp + lan_fb alias + lan6, lan zone with fallbacks
BASE = {
    "network": [
        ["switch", "device", {"name": "switch", "type": "bridge", "stp": "1"}],
        ["cfg1", "bridge-vlan", {"device": "switch", "vlan": "1", "ports": [f"lan{i}" for i in range(1, 9)]}],
        ["lan", "interface", {"device": "switch.1", "proto": "dhcp"}],
        ["lan_fb", "interface", {"device": "switch.1", "proto": "static", "ipaddr": "192.168.0.1",
                                 "netmask": "255.255.255.0"}],
        ["lan6", "interface", {"device": "switch.1", "proto": "dhcpv6", "reqprefix": "no"}],
    ],
    "firewall": [
        ["cfg2", "defaults", {"input": "REJECT", "forward": "REJECT", "flow_offloading": "1", "flow_offloading_hw": "1"}],
        ["cfg3", "zone", {"name": "lan", "network": ["lan", "lan_fb", "lan6"], "input": "ACCEPT"}],
        ["cfg4", "zone", {"name": "wan", "network": ["wan", "wan6"], "input": "REJECT", "masq": "1"}],
        ["cfg5", "forwarding", {"src": "lan", "dest": "wan"}],
    ],
    "dhcp": [
        ["cfg6", "dnsmasq", {"domain": "lan", "local": "/lan/"}],
        ["lan", "dhcp", {"interface": "lan", "ignore": "1", "dhcpv6": "disabled", "ra": "disabled"}],
    ],
    "system": [["cfg7", "system", {"hostname": "OpenWrt"}],
               ["ntp", "timeserver", {"enabled": "1", "enable_server": "1", "server": ["pool.example"]}]],
    "snmpd": [["cfg8", "agent", {"agentaddress": "UDP:161"}],
              ["public", "com2sec", {"secname": "ro", "source": "default", "community": "public"}],
              ["public6", "com2sec6", {"secname": "ro", "source": "default", "community": "public"}],
              ["cfg9", "system", {"sysLocation": "office", "sysContact": "x@y"}],
              ["st1008f_pass_1", "pass", {"miboid": ".1.3.6.1.2.1.99", "persist": "1"}]],
    "st1008f": [["mgmt", "mgmt", {"fallback": "192.168.25.57/24"}]],
}


class Box:
    def __init__(self, tmp: Path, extra=None, drop=()):
        self.tmp = tmp
        self.state = tmp / "state.json"
        self.calls = tmp / "calls.log"
        self.calls.write_text("")
        db = json.loads(json.dumps(BASE))
        for k in drop:
            db.pop(k)
        if extra:
            db["st1008f"].append(["router", "router", dict(extra)])
        self.state.write_text(json.dumps(db))
        bin_ = tmp / "bin"
        bin_.mkdir()
        (bin_ / "uci").write_text(FAKE_UCI % {"py": sys.executable, "state": str(self.state)})
        (bin_ / "uci").chmod(0o755)
        for n in ("sysctl", "network", "firewall", "dnsmasq", "odhcpd", "snmpd", "sysntpd"):
            f = bin_ / n
            f.write_text(FAKE_INIT % {"calls": self.calls})
            f.chmod(0o755)
        self.dirs = {"D": tmp / "share", "S": tmp / "etc-router", "SYSCTL": tmp / "12-router.conf"}
        self.dirs["D"].mkdir()
        for p in SHARE.iterdir():
            (self.dirs["D"] / p.name).write_text(p.read_text())
        (self.dirs["D"] / "hosts.uci").write_text("set dhcp.h_x='host'\nset dhcp.h_x.name='x'\nset dhcp.h_x.ip='192.168.25.10'\n")
        (self.dirs["D"] / "domain.uci").write_text("set dhcp.@dnsmasq[0].domain='dnt.com.au'\nset dhcp.@dnsmasq[0].local='/dnt.com.au/'\n")
        w = WRAP.read_text()
        w = re.sub(r"^D=.*$", f"D={self.dirs['D']}", w, flags=re.M)
        w = re.sub(r"^S=.*$", f"S={self.dirs['S']}", w, flags=re.M)
        w = re.sub(r"^SYSCTL=.*$", f"SYSCTL={self.dirs['SYSCTL']}", w, flags=re.M)
        w = w.replace("/etc/init.d/", f"{bin_}/")
        w = w.replace("sysctl -p", f"{bin_}/sysctl -p")
        self.script = tmp / "wrapper.sh"
        self.script.write_text(w)

    def db(self):
        return json.loads(self.state.read_text())

    def run(self, *a):
        env = dict(os.environ, PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}")
        return subprocess.run(["/bin/sh", str(self.script), *a], capture_output=True, text=True, env=env, timeout=20)

    def sec(self, pkg, name):
        return next(s for s in self.db()[pkg] if s[0] == name)

    def calls_text(self):
        return self.calls.read_text()


class Profile(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = Path(self._t.name)

    def tearDown(self):
        self._t.cleanup()

    def test_refuses_without_wan(self):
        b = Box(self.tmp)
        before = b.db()
        for extra in ({}, {"wan_port": "lan8"}, {"wan_vlan": "2"}):
            b2 = Box(Path(tempfile.mkdtemp(dir=self.tmp)), extra)
            r = b2.run("apply")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("refusing", r.stderr)
            self.assertFalse(b2.dirs["S"].exists())
            self.assertNotIn("enable", b2.calls_text())
            self.assertEqual(b2.db()["network"], before["network"])

    def test_bad_values(self):
        for extra in ({"wan_port": "eth0", "wan_vlan": "2"}, {"wan_port": "lan8", "wan_vlan": "1"},
                      {"wan_port": "lan8", "wan_vlan": "x"}, {"wan_port": "lan12", "wan_vlan": "2"}):
            b = Box(Path(tempfile.mkdtemp(dir=self.tmp)), extra)
            self.assertEqual(b.run("apply").returncode, 1, extra)
            self.assertEqual(b.db()["network"], BASE["network"])

    def test_apply_revert(self):
        b = Box(self.tmp, {"wan_port": "lan8", "wan_vlan": "2"})
        before = b.db()
        r = b.run("apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        db = b.db()
        n = {s[0]: s for s in db["network"]}
        self.assertEqual(n["lan"][2]["ipaddr"], "192.168.25.254")
        self.assertEqual(n["lan"][2]["proto"], "static")
        self.assertEqual(n["wan"][2]["device"], "switch.2")
        self.assertEqual(n["wan"][2]["mtu"], "1500")
        self.assertEqual(n["wan6"][2]["reqprefix"], "60")
        self.assertEqual(n["st1008f_wan_vlan"][2]["ports"], ["lan8:u*"])
        self.assertEqual(n["cfg1"][2]["ports"], [f"lan{i}" for i in range(1, 8)])  # port left VLAN 1
        # default-boot fallback + mgmt-fallback config untouched
        self.assertEqual(n["lan_fb"], before["network"][3])
        self.assertEqual(db["st1008f"][0], before["st1008f"][0])  # mgmt fallback
        fw = {s[0]: s for s in db["firewall"]}
        self.assertEqual(fw["cfg2"][2]["flow_offloading"], "1")
        self.assertEqual(fw["cfg4"][2]["masq"], "1")
        self.assertEqual(fw["cfg3"][2]["network"], ["lan", "lan_fb", "lan6"])
        self.assertEqual(fw["cfg4"][2]["auto_helper"], "1")
        self.assertEqual(fw["st1008f_wan_bpdu"][2]["path"], "/usr/share/st1008f-router/wan-bpdu")
        self.assertEqual((b.dirs["S"] / "wan_port").read_text().strip(), "lan8")
        d = {s[0]: s for s in db["dhcp"]}
        self.assertNotIn("ignore", d["lan"][2])
        self.assertEqual((d["lan"][2]["start"], d["lan"][2]["limit"], d["lan"][2]["leasetime"]), ("100", "50", "2h"))
        self.assertEqual(d["lan"][2]["ra"], "server")
        self.assertEqual(d["cfg6"][2]["domain"], "dnt.com.au")
        self.assertIn("h_x", d)
        self.assertEqual(db["system"][0][2]["log_ip"], "192.168.25.11")
        self.assertEqual(db["system"][0][2]["log_port"], "514")
        c = b.calls_text()
        self.assertIn("dnsmasq enable", c)
        self.assertIn("odhcpd enable", c)
        self.assertNotIn("snmpd", c)
        self.assertNotIn("reload", c)  # no live effect without --now
        self.assertIn("nf_conntrack_tcp_timeout_established=7440", b.dirs["SYSCTL"].read_text())
        self.assertEqual(b.run("apply").returncode, 1)  # twice refused
        self.assertIn("applied", b.run("status").stdout)
        r = b.run("revert")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        after = b.db()
        for pkg in ("network", "firewall", "dhcp", "system", "snmpd", "st1008f"):
            self.assertEqual(after[pkg], before[pkg], pkg)
        self.assertFalse(b.dirs["SYSCTL"].exists())
        self.assertFalse(b.dirs["S"].exists())
        self.assertIn("dnsmasq disable", b.calls_text())
        self.assertEqual(b.run("revert").returncode, 1)

    def test_ntp_default(self):
        b = Box(self.tmp, {"wan_port": "lan8", "wan_vlan": "2"})
        self.assertEqual(b.run("apply").returncode, 0)
        n = b.sec("system", "ntp")[2]
        self.assertEqual((n["enabled"], n["enable_server"], n["server"]), ("1", "0", ["pool.example"]))
        # no snmp_community: snmpd config and service untouched, skipped message
        self.assertEqual(b.db()["snmpd"], BASE["snmpd"])
        self.assertNotIn("snmpd", b.calls_text())
        self.assertFalse((b.dirs["S"] / "prior.snmpd.uci").exists())
        self.assertEqual(b.run("revert").returncode, 0)
        self.assertEqual(b.db()["system"], BASE["system"])

    def test_ntp_pool_when_no_servers(self):
        b = Box(self.tmp, {"wan_port": "lan8", "wan_vlan": "2"})
        db = b.db()
        db["system"] = [BASE["system"][0]]
        b.state.write_text(json.dumps(db))
        self.assertEqual(b.run("apply").returncode, 0)
        self.assertEqual(len(b.sec("system", "ntp")[2]["server"]), 4)
        self.assertEqual(b.run("revert").returncode, 0)
        self.assertEqual(b.db()["system"], db["system"])

    def test_snmp_apply_revert(self):
        b = Box(self.tmp, {"wan_port": "lan8", "wan_vlan": "2", "snmp_community": "fake-Comm_1"})
        before = b.db()
        r = b.run("apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("fake-Comm_1", r.stdout + r.stderr)
        sn = {s[0]: s for s in b.db()["snmpd"]}
        self.assertEqual((sn["public"][2]["community"], sn["public"][2]["source"]), ("fake-Comm_1", "192.168.25.0/24"))
        self.assertNotIn("public6", sn)
        self.assertEqual(sn["cfg9"][2]["sysLocation"], "")
        self.assertEqual(sn["st1008f_pass_1"], before["snmpd"][4])  # pass helper config untouched
        self.assertIn("snmpd enable", b.calls_text())
        self.assertNotIn("fake-Comm_1", b.run("status").stdout)
        self.assertEqual(b.run("revert").returncode, 0)
        self.assertEqual(b.db()["snmpd"], before["snmpd"])
        self.assertEqual(b.db()["system"], before["system"])

    def test_snmp_without_snmpd_config(self):
        b = Box(self.tmp, {"wan_port": "lan8", "wan_vlan": "2", "snmp_community": "c"}, drop=("snmpd",))
        r = b.run("apply")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("snmp: skipped", r.stdout)
        self.assertNotIn("snmpd", b.db())
        self.assertEqual(b.run("revert").returncode, 0)

    def test_bad_snmp_values(self):
        for extra in ({"snmp_community": "a b"}, {"snmp_community": "a'b"}, {"snmp_community": "x", "snmp_source": "1.2.3.4;x"}):
            b = Box(Path(tempfile.mkdtemp(dir=self.tmp)), {"wan_port": "lan8", "wan_vlan": "2", **extra})
            self.assertEqual(b.run("apply").returncode, 1, extra)
            self.assertEqual(b.db()["snmpd"], BASE["snmpd"])

    def test_overrides_and_revert(self):
        ov = {"wan_port": "lan8", "wan_vlan": "992", "wan_flags": "t", "lan_ip": "10.99.1.254", "lan_prefix": "27",
              "syslog_ip": "10.99.1.3", "domain": "test.invalid", "lan_vlan": "991", "lan_vlan_ports": "lan8:t"}
        b = Box(self.tmp, ov)
        before = b.db()
        r = b.run("apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        n = {s[0]: s for s in b.db()["network"]}
        self.assertEqual((n["lan"][2]["ipaddr"], n["lan"][2]["netmask"], n["lan"][2]["device"]),
                         ("10.99.1.254", "255.255.255.224", "switch.991"))
        self.assertEqual(n["st1008f_wan_vlan"][2]["ports"], ["lan8:t"])
        self.assertEqual(n["st1008f_lan_vlan"][2]["ports"], ["lan8:t"])
        d = {s[0]: s for s in b.db()["dhcp"]}
        self.assertEqual(d["cfg6"][2]["domain"], "test.invalid")
        self.assertEqual(b.db()["system"][0][2]["log_ip"], "10.99.1.3")
        self.assertEqual(b.run("revert").returncode, 0)
        for pkg in ("network", "firewall", "dhcp", "system", "snmpd", "st1008f"):
            self.assertEqual(b.db()[pkg], before[pkg], pkg)

    def test_bad_overrides(self):
        for extra in ({"lan_ip": "1.2.3.4;reboot"}, {"lan_prefix": "31"}, {"wan_flags": "u"}, {"lan_vlan": "991"},
                      {"lan_vlan": "2", "lan_vlan_ports": "lan8:t"}, {"domain": "x'y"}):
            b = Box(Path(tempfile.mkdtemp(dir=self.tmp)), {"wan_port": "lan8", "wan_vlan": "2", **extra})
            self.assertEqual(b.run("apply").returncode, 1, extra)
            self.assertEqual(b.db()["network"], BASE["network"], extra)

    def test_wan_port_must_be_in_vlan1(self):
        b = Box(self.tmp, {"wan_port": "lan9", "wan_vlan": "2"})
        self.assertEqual(b.run("apply").returncode, 1)
        self.assertEqual(b.db()["network"], BASE["network"])


class Static(unittest.TestCase):
    base = (SHARE / "base.uci").read_text()
    wrap = WRAP.read_text()

    def test_never_touches_fallback(self):
        for bad in ("lan_fb", "192.168.0.", "mgmt", "192.168.25.57", "st1008f."):
            self.assertNotIn(bad, re.sub(r"^#.*$", "", self.base, flags=re.M), bad)
        body = re.sub(r"^\s*#.*$", "", self.wrap, flags=re.M)
        for bad in ("lan_fb", "192.168.0.", "mgmt-fallback", "192.168.25.57"):
            self.assertNotIn(bad, body, bad)

    def test_dhcp_dns_is_router_itself(self):
        # ER605 lease capture (docs/ER605-TO-1008-MINIMAL.md#er605-dhcp-lease-capture-2026-12-10): option 6 = router; dnsmasq default, no override
        body = re.sub(r"^\s*#.*$", "", self.base + self.wrap, flags=re.M)
        self.assertNotRegex(body, r"dhcp_option|dhcp-option|dhcp\.lan\.dns")

    def test_no_explicit_helper_sections(self):
        for f in SHARE.iterdir():
            self.assertNotRegex(f.read_text(), r"nathelper|nf_conntrack_helper|='helper'")

    def test_guard_before_any_change(self):
        a = self.wrap[self.wrap.index("apply() {"):self.wrap.index("revert() {")]
        guard = a.index("refusing")
        for act in ("uci export", "uci -q batch", "enable", "uci commit", "cp "):
            self.assertLess(guard, a.index(act), act)

    def test_services_only_in_apply(self):
        for m in re.finditer(r"init\.d/(\$s|dnsmasq|odhcpd)\s+(enable|start|restart)\b", self.wrap):
            fn = self.wrap[:m.start()].rsplit("() {", 1)[0].splitlines()[-1].split()[-1]
            self.assertIn(fn, ("apply", "live"), m.group(0))

    def test_not_wired_into_boot(self):
        hits = [str(p.relative_to(FILES)) for sub in ("etc/uci-defaults", "etc/init.d", "etc/rc.d", "etc/hotplug.d")
                for p in (FILES / sub).rglob("*") if p.is_file() and "router-profile" in p.read_text(errors="ignore")]
        self.assertEqual(hits, [])
        self.assertFalse((FILES / "etc/sysctl.d").exists())
        self.assertFalse((FILES / "etc/config/dhcp").exists())

    def test_shell_syntax(self):
        r = subprocess.run(["/bin/sh", "-n", str(WRAP)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


class Render(unittest.TestCase):
    def test_render(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import router_profile_render as R
        e, _ = R.D.collect({"network": {"subnet": "10.0.0.0/24"}, "host": [
            {"ip": "10.0.0.10", "name": "box_A", "mac": "AA-BB-CC-00-00-01", "mode": "reserved", "status": "active"},
            {"ip": "10.0.0.11", "name": "st", "mac": "AA-BB-CC-00-00-02", "mode": "static", "status": "active"}]})
        t = R.render_hosts(e)
        self.assertIn("set dhcp.h_box_a.mac='aa:bb:cc:00:00:01'", t)
        self.assertNotIn("h_st", t)
        self.assertIn("domain='dnt.com.au'", R.render_domain("dnt.com.au"))
        with self.assertRaises(ValueError):
            R.render_domain("x'; reboot")


if __name__ == "__main__":
    unittest.main()
