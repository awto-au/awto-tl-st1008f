#!/usr/bin/env python3
"""Host test for st1008f-snmp-pass: mock sysfs + fake ethtool/bridge, driven through the pass_persist protocol. No hardware."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "openwrt/linkcheck/files/usr/libexec/st1008f-snmp-pass"
LOG = ROOT / "tmp/logs/test_snmp_pass.log"
SH = shutil.which("busybox") and ["busybox", "sh"] or ["sh"]
ENT, SENS, FDB = "1.3.6.1.2.1.47.1.1.1", "1.3.6.1.2.1.99", "1.3.6.1.2.1.17"
HCIN, HCOUT = "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.2.1.31.1.1.1.10"
INERR, OUTDISC = "1.3.6.1.2.1.2.2.1.14", "1.3.6.1.2.1.2.2.1.19"

ETHTOOL_S = {"lan1": "ifInOctets: 5000000000\n ifOutOctets: 7\n ifOutDiscards: 4294967297\n rx_etherStatsCRCAlignErrors: 3\n tx_x: 1\n",
             "lan2": "ifInOctets: 11\n ifOutOctets: 12\n ifInErrors: 13\n ifOutDiscards: 14\n"}
MAC_BR = "02:00:00:aa:bb:cc"
FDB_OUT = f"""aa:bb:cc:dd:ee:01 dev lan1 vlan 1 master br-lan
aa:bb:cc:dd:ee:02 dev lan2 vlan 20 master br-lan
{MAC_BR} dev lan1 vlan 1 master br-lan permanent
33:33:00:00:00:01 dev lan1 self permanent
aa:bb:cc:dd:ee:03 dev lan5 vlan 1 master br-lan
aa:bb:cc:dd:ee:04 dev br-lan master br-lan permanent
"""
ETHTOOL_M = "\tVendor name                               : FS\n\tVendor PN                                 : SFP-10G-T\n\tVendor SN                                 : F123456\n"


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
        for n in (1, 2):
            (self.root / f"sys/class/net/br-lan/brif/lan{n}").mkdir(parents=True)
        self.w("sys/class/net/br-lan/address", MAC_BR)
        self.hw = 0
        self.hwmon("cpu_thermal", temp1_input=48500)
        self.hwmon("sfp_p1", temp1_input=41250, in0_input=3300, curr1_input=6, power1_input=500, power2_input=1000)
        self.hwmon("sfp_p2", temp1_input=30000, power1_input=0, power2_input=100)
        self.hwmon("smbussfpp511", temp1_input=55000)
        self.tool("ethtool", 'case "$1" in -S) cat "' + str(self.d) + '/s.$2" 2>/dev/null || exit 1;; -m) cat "' + str(self.d) + '/m.$2";; esac')
        self.tool("bridge", f'cat "{self.d}/fdb"')
        for n, t in ETHTOOL_S.items():
            (self.d / f"s.{n}").write_text(t)
        (self.d / "m.lan1").write_text(ETHTOOL_M)
        (self.d / "m.lan2").write_text("\tVendor name : Cisco\n\tVendor PN : GLC-T\n\tVendor SN : ABC9\n")
        (self.d / "fdb").write_text(FDB_OUT)
        self.p = None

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
        env = dict(os.environ, ST1008F_SYSFS_ROOT=str(self.root), ST1008F_STATE=str(self.d / "st"),
                   PATH=f"{self.bin}:{os.environ['PATH']}")
        self.p = subprocess.Popen(SH + [str(HELPER), self.base], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
    check("lan2 SFP from its own ethtool -m", d[f"{e}.11.102"][1] == "ABC9")
    r.stop()

    r = Rig(HCIN).start()
    w = r.walk()
    check("HCIn from ethtool -S (> 2^32), per ifIndex", w == [(f".{HCIN}.3", "counter64", "5000000000"), (f".{HCIN}.4", "counter64", "11"),
                                                             (f".{HCIN}.7", "counter64", "101")] or
          [x[0] for x in w] == [f".{HCIN}.3", f".{HCIN}.4", f".{HCIN}.7"], str(w))
    check("HCIn lan1 value", w[0][2] == "5000000000" and w[1][2] == "11")
    check("HCIn lan5 (no ethtool -S) falls back to kernel rx_bytes", w[2][2] == "105")
    r.stop()

    r = Rig(HCOUT).start()
    w = r.walk()
    check("HCOut values + fallback tx_bytes", [x[2] for x in w] == ["7", "12", "205"])
    r.stop()

    r = Rig(INERR).start()
    w = r.walk()
    check("ifInErrors: ifInErrors, else sum of CRCAlign, else kernel rx_errors", [x[2] for x in w] == ["3", "13", "9"], str(w))
    r.stop()

    r = Rig(OUTDISC).start()
    w = r.walk()
    check("ifOutDiscards 32-bit wrap (2^32+1 -> 1), type counter", w[0][1:] == ("counter", "1") and w[1][2] == "14" and w[2][2] == "8")
    # refresh: counters change only after TTL of uptime
    (r.d / "s.lan2").write_text("ifOutDiscards: 99\n")
    check("cached within TTL", r.get(f"{OUTDISC}.4")[2] == "14")
    r.w("proc/uptime", "1010.00 1")
    check("rebuilt after TTL", r.get(f"{OUTDISC}.4")[2] == "99")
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
    check("dot1dBase getnext crosses into dot1dTp rows", r.get(f"{b}.4.1.5.2", "getnext")[0] .startswith(f".{FDB}.4.3.1"))
    r.stop()

    ok = all(results)
    print(f"{sum(results)}/{len(results)} passed")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
