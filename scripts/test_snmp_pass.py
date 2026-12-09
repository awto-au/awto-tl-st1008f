#!/usr/bin/env python3
"""Host test for the Rust st1008f-snmp-pass (openwrt/snmp-pass): mock sysfs + fake ethtool/bridge, driven through the pass_persist protocol. No hardware.
Builds the native release binary first (cargo, x86); ST1008F_SNMP_PASS_BIN overrides the binary."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CRATE = ROOT / "openwrt/snmp-pass"
HELPER = Path(os.environ.get("ST1008F_SNMP_PASS_BIN", CRATE / "target/release/st1008f-snmp-pass"))
LOG = ROOT / "tmp/logs/test_snmp_pass.log"
ENT, SENS, FDB = "1.3.6.1.2.1.47.1.1.1", "1.3.6.1.2.1.99", "1.3.6.1.2.1.17"

ETHTOOL_S = {"lan1": "DropEvents: 4294967297\n tx_x: 1\n tx_BroadcastPkts: 5\n", "lan2": "DropEvents: 14\n"}
MAC_BR = "02:00:00:aa:bb:cc"
FDB_OUT = f"""aa:bb:cc:dd:ee:01 dev lan1 vlan 1 master br-lan
aa:bb:cc:dd:ee:02 dev lan2 vlan 20 master br-lan
{MAC_BR} dev lan1 vlan 1 master br-lan permanent
33:33:00:00:00:01 dev lan1 self permanent
aa:bb:cc:dd:ee:03 dev lan5 vlan 1 master br-lan
aa:bb:cc:dd:ee:04 dev br-lan master br-lan permanent
aa:bb:cc:dd:ee:01 dev lan1 vlan 1 self
aa:bb:cc:dd:ee:01 dev lan1 vlan 20 master br-lan
"""
VLAN_OUT = """port              vlan-id
lan1              1 PVID Egress Untagged
lan2              1 PVID Egress Untagged
                  20
lan5              1 PVID Egress Untagged
br-lan            1 Egress Untagged
"""
STP = {"stp_state": 1, "priority": 32768, "root_id": "8000.02000000aabb", "root_path_cost": 100, "root_port": 2,
       "max_age": 2000, "hello_time": 200, "forward_delay": 200}


def num(oid):
    return tuple(int(x) for x in oid.strip(".").split("."))


class Rig:
    def __init__(self, base):
        self.d = Path(tempfile.mkdtemp(prefix="snmppass-", dir=ROOT / "tmp"))
        self.root, self.bin = self.d / "root", self.d / "bin"
        self.bin.mkdir(parents=True)
        self.base = base
        self.w("proc/uptime", "1000.00 1")
        self.w("proc/device-tree/model", "TP-Link TL-ST1008F")
        for n, idx in ((1, 3), (2, 4), (5, 7)):
            self.w(f"sys/class/net/lan{n}/ifindex", idx)
            self.w(f"sys/class/net/lan{n}/statistics/rx_bytes", 100 + n)
            self.w(f"sys/class/net/lan{n}/statistics/tx_bytes", 200 + n)
            self.w(f"sys/class/net/lan{n}/statistics/rx_errors", 9)
            self.w(f"sys/class/net/lan{n}/statistics/tx_dropped", 8)
            self.w(f"sys/class/net/lan{n}/statistics/rx_packets", 1000 + n)
            self.w(f"sys/class/net/lan{n}/statistics/multicast", 50 + n)
            self.w(f"sys/class/net/lan{n}/statistics/rx_crc_errors", 3 if n == 1 else 0)
        for n in (1, 2):
            (self.root / f"sys/class/net/br-lan/brif/lan{n}").mkdir(parents=True)
        self.w("sys/class/net/br-lan/address", MAC_BR)
        for k, v in STP.items():
            self.w(f"sys/class/net/br-lan/bridge/{k}", v)
        for n, (pn, st, cost) in {1: (1, 3, 2), 2: (2, 4, 20)}.items():
            for k, v in dict(port_no=f"0x{pn:x}", state=st, priority=32, path_cost=cost, designated_root="8000.02000000aabb",
                             designated_cost=0, designated_bridge="8000.02000000aabb", designated_port=32768 + pn).items():
                self.w(f"sys/class/net/br-lan/brif/lan{n}/{k}", v)
        self.w("sys/class/net/bond1/ifindex", 9)
        self.w("sys/class/net/bond1/address", "02:00:00:00:00:b1")
        for k, v in dict(mode="802.3ad 4", slaves="lan1 lan2", ad_aggregator=1, ad_actor_key=15, ad_partner_key=7, ad_partner_mac="00:11:22:33:44:55",
                         ad_actor_system="02:00:00:00:00:b1", ad_actor_sys_prio=65535).items():
            self.w(f"sys/class/net/bond1/bonding/{k}", v)
        for n, agg, a_st, p_st in ((1, 1, 63, 61), (2, 2, 7, 5)):
            for k, v in dict(ad_aggregator_id=agg, ad_actor_oper_port_state=a_st, ad_partner_oper_port_state=p_st).items():
                self.w(f"sys/class/net/lan{n}/bonding_slave/{k}", v)
        self.w("sys/class/net/bond2/ifindex", 11)
        self.w("sys/class/net/bond2/bonding/mode", "balance-xor 2")
        self.hw = 0
        self.hwmon("cpu_thermal", temp1_input=48500)
        self.hwmon("sfp_p1", temp1_input=41250, in0_input=3300, curr1_input=6, power1_input=500, power2_input=1000)
        self.hwmon("sfp_p2", temp1_input=30000, power1_input=0, power2_input=100)
        self.hwmon("smbussfpp511", temp1_input=55000)
        self.tool("ethtool", 'case "$1" in -S) cat "' + str(self.d) + '/s.$2" 2>/dev/null || exit 1;; -m) echo "ethtool -m must not run in snmp-pass" >&2; exit 1;; esac')
        self.tool("bridge", f'case "$1" in fdb) cat "{self.d}/fdb";; vlan) cat "{self.d}/vlan";; esac')
        (self.d / "vlan").write_text(VLAN_OUT)
        for n, t in ETHTOOL_S.items():
            (self.d / f"s.{n}").write_text(t)
        self.optics = self.d / "optics"
        self.optics.mkdir()
        self.write_snapshot(1000)
        (self.optics / "ident.lan1").write_text("FS|SFP-10G-T|F123456\n")
        (self.optics / "ident.lan2").write_text("Cisco|GLC-T|ABC9\n")
        (self.d / "fdb").write_text(FDB_OUT)
        self.p = None

    def write_snapshot(self, ts):
        """What st1008f-optics writes: '# <uptime s>' + '<hwmon> <attr> <value>' from the mock hwmon dirs."""
        lines = [f"# {ts}"]
        for h in sorted((self.root / "sys/class/hwmon").glob("hwmon*")):
            nm = (h / "name").read_text().strip()
            for a in ("temp1_input", "in0_input", "curr1_input", "power1_input", "power2_input"):
                if (h / a).exists():
                    lines.append(f"{nm} {a} {(h / a).read_text().strip()}")
        (self.optics / "snap").write_text("\n".join(lines) + "\n")

    def w(self, rel, val):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"{val}\n")

    def hwmon(self, name, **files):
        self.hw += 1
        for k, v in files.items():
            self.w(f"sys/class/hwmon/hwmon{self.hw}/{k}", v)
        self.w(f"sys/class/hwmon/hwmon{self.hw}/name", name)

    def tool(self, name, body):
        f = self.bin / name
        f.write_text("#!/bin/sh\n" + body + "\n")
        f.chmod(0o755)

    def start(self):
        env = dict(os.environ, ST1008F_SYSFS_ROOT=str(self.root), ST1008F_STATE=str(self.d / "st"), ST1008F_OPTICS_DIR=str(self.optics),
                   PATH=f"{self.bin}:{os.environ['PATH']}")
        self.p = subprocess.Popen([str(HELPER), self.base], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  env=env, text=True, bufsize=1)
        return self

    def say(self, *lines):
        self.p.stdin.write("\n".join(lines) + "\n")
        self.p.stdin.flush()

    def rd(self):
        return self.p.stdout.readline().rstrip("\n")

    def get(self, oid, cmd="get"):
        self.say(cmd, "." + oid.lstrip("."))
        first = self.rd()
        if first == "NONE":
            return None
        return first, self.rd(), self.rd()

    def walk(self):
        out, oid = [], self.base
        while True:
            r = self.get(oid, "getnext")
            if r is None:
                return out
            out.append(r)
            oid = r[0]
            assert len(out) < 5000

    def stop(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)  # EOF on stdin ends the loop at once; 10 s only names a hang
        shutil.rmtree(self.d, ignore_errors=True)


results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    line = f"{'PASS' if cond else 'FAIL'} {name} {extra}".rstrip()
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


def ordered(rows):
    k = [num(r[0]) for r in rows]
    return k == sorted(k) and len(set(k)) == len(k)


def main():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("")
    if "ST1008F_SNMP_PASS_BIN" not in os.environ:
        subprocess.run(["cargo", "test", "--release", "--quiet"], cwd=CRATE, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)  # unit tests + native binary
        subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=CRATE, check=True)
    (ROOT / "tmp").mkdir(exist_ok=True)

    r = Rig(SENS).start()
    r.say("PING")
    check("PING -> PONG", r.rd() == "PONG")
    w = r.walk()
    d = {x[0].lstrip("."): x[1:] for x in w}
    check("sensor walk ordered, all under base", ordered(w) and all(x[0].lstrip(".").startswith(SENS + ".") for x in w), f"{len(w)} rows")
    # lan1 SFP idx 100+1; sensors 1010+k; SoC temp idx 2
    s = f"{SENS}.1.1.1"
    check("SoC temp celsius milli 48500", d[f"{s}.4.2"] == ("integer", "48500") and d[f"{s}.1.2"][1] == "8" and d[f"{s}.2.2"][1] == "8")
    check("SFP temp/Vcc/bias", d[f"{s}.4.1011"][1] == "41250" and d[f"{s}.4.1012"][1] == "3300" and d[f"{s}.4.1013"][1] == "6"
          and d[f"{s}.1.1012"][1] == "4" and d[f"{s}.1.1013"][1] == "5")
    check("TX 500 uW = -3.01 dBm (x100), RX 1000 uW = 0 dBm", d[f"{s}.4.1014"][1] == "-301" and d[f"{s}.4.1015"][1] == "0"
          and d[f"{s}.1.1014"][1] == "14" and d[f"{s}.3.1014"][1] == "2" and d[f"{s}.6.1014"][1] == "dBm")
    check("0 uW floors at -40 dBm, 100 uW = -10 dBm", d[f"{s}.4.1024"][1] == "-4000" and d[f"{s}.4.1025"][1] == "-1000")
    check("copper-PHY hwmon (smbussfpp511) not a sensor", f"{s}.4.1051" not in d and not any(".1051" in k for k in d))
    check("get exact == walk row", r.get(f"{s}.4.1011") == (f".{s}.4.1011", "integer", "41250"))
    check("get missing -> NONE", r.get(f"{s}.4.9999") is None)
    r.say("getnext", "." + w[-1][0].lstrip("."))
    check("getnext past last -> NONE", r.rd() == "NONE")
    check("getnext on registered root = first row", r.get(SENS, "getnext")[0] == w[0][0])
    r.say("set", "." + f"{s}.4.2", "integer 1")
    check("set -> not-writable", r.rd() == "not-writable")
    r.stop()

    r = Rig(ENT).start()
    w = r.walk()
    d = {x[0].lstrip("."): x[1:] for x in w}
    check("entity walk ordered", ordered(w), f"{len(w)} rows")
    e = f"{ENT}.1"
    check("chassis row", d[f"{e}.5.1"][1] == "3" and d[f"{e}.2.1"][1] == "TP-Link TL-ST1008F" and d[f"{e}.12.1"][1] == "TP-Link")
    check("SFP module named `lan1 SFP`, class module, serial/mfg/model from ethtool -m",
          d[f"{e}.7.101"][1] == "lan1 SFP" and d[f"{e}.5.101"][1] == "9" and d[f"{e}.11.101"][1] == "F123456"
          and d[f"{e}.12.101"][1] == "FS" and d[f"{e}.13.101"][1] == "SFP-10G-T" and d[f"{e}.2.101"][1] == "FS SFP-10G-T"
          and d[f"{e}.4.101"][1] == "1")
    check("sensor entities contained in module", d[f"{e}.4.1014"][1] == "101" and d[f"{e}.5.1014"][1] == "8" and d[f"{e}.7.1014"][1] == "lan1 SFP tx")
    check("lan2 SFP identity from its ident file (snmp-pass never forks ethtool -m)", d[f"{e}.11.102"][1] == "ABC9")
    # staleness: snapshot 7 s old (> 3 x 2 s) => no SFP/SoC rows, chassis stays, one log line
    r.w("proc/uptime", "1007.00 1")
    d2 = {x[0].lstrip("."): x[1:] for x in r.walk()}
    check("stale snapshot (7 s): chassis only, no SFP/SoC entities", f"{e}.2.1" in d2 and f"{e}.2.101" not in d2 and f"{e}.2.2" not in d2 and f"{e}.2.1014" not in d2)
    check("stale episode flagged once", (r.d / "st/optics.stale").exists())
    r.write_snapshot(1007)
    r.w("proc/uptime", "1013.00 1")
    d3 = {x[0].lstrip("."): x[1:] for x in r.walk()}
    check("fresh snapshot again (6 s old, within 3 x period): sensors back, flag cleared", f"{e}.2.1014" in d3 and not (r.d / "st/optics.stale").exists())
    (r.optics / "snap").unlink()
    r.w("proc/uptime", "1030.00 1")
    d4 = {x[0].lstrip("."): x[1:] for x in r.walk()}
    check("missing snapshot: chassis only", f"{e}.2.1" in d4 and f"{e}.2.101" not in d4)
    r.stop()

    r = Rig(FDB).start()
    w = r.walk()
    d = {x[0].lstrip("."): x[1:] for x in w}
    check("bridge walk ordered, unique", ordered(w), f"{len(w)} rows")
    b = f"{FDB}.1"
    check("dot1dBase: address, 2 ports, type", d[f"{b}.1.0"] == ("octet", "02 00 00 AA BB CC") and d[f"{b}.2.0"][1] == "2" and d[f"{b}.3.0"][1] == "2")
    check("dot1dBasePort lan1 -> ifIndex 3", d[f"{b}.4.1.2.1"][1] == "3" and d[f"{b}.4.1.1.2"][1] == "2")
    mo = "170.187.204.221.238.1"
    check("dot1dTpFdb port + learned", d[f"{FDB}.4.3.1.2.{mo}"][1] == "1" and d[f"{FDB}.4.3.1.3.{mo}"][1] == "3"
          and d[f"{FDB}.4.3.1.1.{mo}"] == ("octet", "AA BB CC DD EE 01"))
    check("dot1qTpFdb vlan 1 and vlan 20 index", d[f"{FDB}.7.1.2.2.1.2.1.{mo}"][1] == "1"
          and d[f"{FDB}.7.1.2.2.1.2.20.170.187.204.221.238.2"][1] == "2")
    check("local MAC permanent = self(4)", d[f"{FDB}.4.3.1.3.2.0.0.170.187.204"][1] == "4")
    check("multicast, non-member dev (lan5), bridge-self rows skipped",
          not any("51.51.0.0.0.1" in k or k.endswith("170.187.204.221.238.3") or k.endswith("170.187.204.221.238.4") for k in d))
    check("getnext crosses dot1dBase -> dot1dStp -> dot1dTp -> dot1qBase", r.get(f"{b}.4.1.5.2", "getnext")[0].startswith(f".{FDB}.2.") and r.get(f"{FDB}.2.15.1.9.2", "getnext")[0].startswith(f".{FDB}.4.3.1") and r.get(f"{FDB}.4.3.1.3.255", "getnext")[0].startswith(f".{FDB}.7.1.1.1"))
    r.stop()


    r = Rig(FDB).start()
    d = {x[0].lstrip("."): x[1:] for x in r.walk()}
    st = f"{FDB}.2"
    check("dot1dStp scalars (spec 3, prio, root id octets, cost, times)", d[f"{st}.1.0"][1] == "3" and d[f"{st}.2.0"][1] == "32768"
          and d[f"{st}.5.0"] == ("octet", "80 00 02 00 00 00 AA BB") and d[f"{st}.6.0"][1] == "100" and d[f"{st}.8.0"][1] == "2000"
          and d[f"{st}.9.0"][1] == "200" and d[f"{st}.11.0"][1] == "200")
    check("dot1dStpRootPort maps kernel port_no 2 -> lan2 (2)", d[f"{st}.7.0"][1] == "2")
    check("dot1dStpPort state forwarding(3)->5, blocking(4)->2; enable", d[f"{st}.15.1.3.1"][1] == "5" and d[f"{st}.15.1.3.2"][1] == "2"
          and d[f"{st}.15.1.4.1"][1] == "1" and d[f"{st}.15.1.5.2"][1] == "20")
    check("dot1dStpPort designated bridge/port octets", d[f"{st}.15.1.8.1"] == ("octet", "80 00 02 00 00 00 AA BB")
          and d[f"{st}.15.1.9.1"] == ("octet", "80 01") and d[f"{st}.15.1.9.2"] == ("octet", "80 02"))
    q = f"{FDB}.7.1"
    check("dot1qBase: numVlans 2, max 4094, gvrp off", d[f"{q}.1.4.0"] == ("gauge", "2") and d[f"{q}.1.2.0"][1] == "4094" and d[f"{q}.1.5.0"][1] == "2")
    check("dot1qVlanStatic vlan 1: egress lan1+lan2 = C0, untagged C0, name, active",
          d[f"{q}.4.3.1.2.1"][1] == "C0" and d[f"{q}.4.3.1.4.1"][1] == "C0" and d[f"{q}.4.3.1.1.1"][1] == "VLAN1" and d[f"{q}.4.3.1.5.1"][1] == "1")
    check("dot1qVlanStatic vlan 20: lan2 tagged = egress 40, untagged 00", d[f"{q}.4.3.1.2.20"][1] == "40" and d[f"{q}.4.3.1.4.20"][1] == "00")
    check("dot1qPvid lan1/lan2 = 1; non-member lan5 and br-lan ignored", d[f"{q}.4.5.1.1.1"] == ("gauge", "1") and f"{q}.4.5.1.1.5" not in d
          and f"{q}.4.3.1.2.5" not in d)
    r.stop()

    LAG = "1.2.840.10006.300.43.1"
    r = Rig(LAG).start()
    w = r.walk()
    d = {x[0].lstrip("."): x[1:] for x in w}
    check("LAG walk ordered", ordered(w), f"{len(w)} rows")
    check("dot3adAgg row = bond ifIndex 9: mac, prio, system, aggregate, keys, partner",
          d[f"{LAG}.1.1.1.1.9"][1] == "9" and d[f"{LAG}.1.1.1.2.9"] == ("octet", "02 00 00 00 00 B1") and d[f"{LAG}.1.1.1.3.9"][1] == "65535"
          and d[f"{LAG}.1.1.1.5.9"][1] == "1" and d[f"{LAG}.1.1.1.7.9"][1] == "15" and d[f"{LAG}.1.1.1.8.9"] == ("octet", "00 11 22 33 44 55")
          and d[f"{LAG}.1.1.1.10.9"][1] == "7")
    check("port list = members of the active aggregator only (lan1 ifIndex 3 -> 0x20)", d[f"{LAG}.1.2.1.1.9"] == ("octet", "20"))
    check("dot3adAggPort: attached agg 9 for lan1, 0 for lan2 (other aggregator); keys", d[f"{LAG}.2.1.1.13.3"][1] == "9" and d[f"{LAG}.2.1.1.13.4"][1] == "0"
          and d[f"{LAG}.2.1.1.5.3"][1] == "15")
    check("actor/partner oper state octets (63 = 3F, 61 = 3D)", d[f"{LAG}.2.1.1.21.3"] == ("octet", "3F") and d[f"{LAG}.2.1.1.23.3"] == ("octet", "3D")
          and d[f"{LAG}.2.1.1.21.4"] == ("octet", "07"))
    check("non-802.3ad bond (bond2) not served", not any(k.endswith(".11") for k in d))
    r.stop()

    RMON = "1.3.6.1.2.1.16.1.1"
    r = Rig(RMON).start()
    w = r.walk()
    d = {x[0].lstrip("."): x[1:] for x in w}
    e = f"{RMON}.1"
    check("etherStats walk ordered", ordered(w), f"{len(w)} rows")
    check("etherStats index/dataSource/status per port", d[f"{e}.1.3"][1] == "3" and d[f"{e}.2.3"] == ("objectid", "1.3.6.1.2.1.2.2.1.1.3")
          and d[f"{e}.21.3"][1] == "1" and d[f"{e}.20.3"][1] == "monitor")
    check("etherStats lan1: DropEvents mod 2^32, octets, pkts, multicast, CRC", d[f"{e}.3.3"] == ("counter", "1") and d[f"{e}.4.3"][1] == "101"
          and d[f"{e}.5.3"][1] == "1001" and d[f"{e}.7.3"][1] == "51" and d[f"{e}.8.3"][1] == "3")
    check("etherStats lan2 DropEvents + CRC 0", d[f"{e}.3.4"][1] == "14" and d[f"{e}.8.4"][1] == "0")
    check("etherStats: no broadcast/bucket/undersize columns (ethtool -S has only tx_ keys)", not any(f"{e}.{c}." in k for k in d for c in (6, 9, 10, 11, 12, 14, 15)))
    check("etherStats lan5 (ethtool -S fails): no DropEvents, kernel columns still served", f"{e}.3.7" not in d and d[f"{e}.4.7"][1] == "105")
    # refresh: counters change only after TTL of uptime
    (r.d / "s.lan2").write_text("DropEvents: 99\n")
    check("cached within TTL", r.get(f"{e}.3.4")[2] == "14")
    r.w("proc/uptime", "1010.00 1")
    check("rebuilt after TTL", r.get(f"{e}.3.4")[2] == "99")
    r.stop()

    ok = all(results)
    print(f"{sum(results)}/{len(results)} passed")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
