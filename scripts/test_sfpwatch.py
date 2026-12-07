#!/usr/bin/env python3
"""Host test for st1008f-sfpwatch: mock sysfs tree, `once` mode, fake `ip`, injected clock. No hardware, no waiting."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "openwrt/linkcheck/files/usr/sbin/st1008f-sfpwatch"
LOG = ROOT / "tmp/logs/test_sfpwatch.log"


class Rig:
    def __init__(self):
        self.d = Path(tempfile.mkdtemp(prefix="sfpwatch-", dir=ROOT / "tmp"))
        self.root, self.state, self.bin = self.d / "root", self.d / "state", self.d / "bin"
        self.log, self.ipl = self.d / "log", self.d / "ip.log"
        self.bin.mkdir(parents=True)
        (self.bin / "ip").write_text(f'#!/bin/sh\necho "$@" >> {self.ipl}\n')
        (self.bin / "ip").chmod(0o755)
        self.now = 1000
        (self.root / "proc/net").mkdir(parents=True)
        (self.root / "proc/net/route").write_text("Iface\tDestination\nbr-lan\t00000000\nbr-lan\t0019A8C0\n")
        self.hw = 0

    def w(self, rel, val):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"{val}\n")

    def port(self, n, up=True, carrier=1, copper=False, bridged=True):
        self.w(f"sys/class/net/lan{n}/flags", "0x1003" if up else "0x1002")
        self.w(f"sys/class/net/lan{n}/carrier", carrier)
        if copper:
            (self.root / f"sys/class/net/lan{n}/phydev").mkdir(exist_ok=True)
        if bridged:
            (self.root / f"sys/class/net/br-lan/brif/lan{n}").mkdir(parents=True, exist_ok=True)

    def hwmon(self, name, **files):
        self.hw += 1
        for k, v in files.items():
            self.w(f"sys/class/hwmon/hwmon{self.hw}/{k}", v)
        self.w(f"sys/class/hwmon/hwmon{self.hw}/name", name)
        return f"sys/class/hwmon/hwmon{self.hw}"

    def run(self, advance=60, *args):
        self.now += advance
        env = dict(os.environ, ST1008F_SYSFS_ROOT=str(self.root), ST1008F_STATE=str(self.state),
                   ST1008F_NOW=str(self.now), ST1008F_LOGFILE=str(self.log), PATH=f"{self.bin}:{os.environ['PATH']}")
        r = subprocess.run(["sh", str(SCRIPT), "once", *args], env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        return r

    def lines(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def ips(self):
        return self.ipl.read_text().splitlines() if self.ipl.exists() else []

    def clear(self):
        self.log.unlink(missing_ok=True)


results = []


def check(name, cond, extra=""):
    results.append(cond)
    line = f"{'PASS' if cond else 'FAIL'} {name} {extra}".rstrip()
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


def prio(rig, p):
    return [x for x in rig.lines() if x.startswith(p + " ")]


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    (ROOT / "tmp").mkdir(exist_ok=True)
    rigs = []

    def mk():
        r = Rig()
        rigs.append(r)
        return r

    # 1: thresholds, PHY rated 70 C (own crit), 56 / 63 / 70, then falling with hysteresis
    r = mk()
    r.port(3, copper=True, bridged=False)
    cs = r.hwmon("sfp_p3", temp1_input=40000, temp1_max=70000)
    ph = r.hwmon("smbussfpp311", temp1_input=56000, temp1_crit=70000, temp1_max=60000)
    r.run()
    check("56 C of 70: no log", r.lines() == [], str(r.lines()))
    r.w(ph + "/temp1_input", 63000); r.run()
    check("63 C: one WARN edge", len(prio(r, "warning")) == 1 and "lan3 phy 63000mC of rated 70000mC (own-crit)" in r.lines()[0], str(r.lines()))
    r.run(); r.run()
    check("63 C again: no repeat", len(r.lines()) == 1)
    r.w(ph + "/temp1_input", 70000); r.run()
    check("70 C: ERR edge", len(prio(r, "err")) == 1)
    r.w(ph + "/temp1_input", 67000); r.run()
    check("67 C (>= 100 % - 5 %): stays ERR, no new line", len(r.lines()) == 2, str(r.lines()))
    r.w(ph + "/temp1_input", 58000); r.run()
    check("58 C: cleared with notice", len(prio(r, "notice")) == 1, str(r.lines()))
    r.clear()
    r.w(ph + "/temp1_input", 64000); r.run()
    for _ in range(10):
        r.run()
    check("still-above reminder after 10 cycles", len(prio(r, "warning")) == 2, str(r.lines()))

    # 2: garbage DDM threshold ignored -> default 70; fibre case 63 C warns
    r = mk()
    r.port(5, bridged=False)
    r.hwmon("sfp_p5", temp1_input=63500, temp1_max=-52500, power2_input=300)
    r.run()
    check("garbage -52500 ignored, default rated", any("rated 70000mC (default)" in x for x in r.lines()), str(r.lines()))

    # 3: frozen PHY + moving case -> reset; rate limit; spacing
    r = mk()
    r.port(1, bridged=False); r.port(3, copper=True, bridged=False)
    cs = r.hwmon("sfp_p3", temp1_input=31000, temp1_max=70000)
    ph = r.hwmon("smbussfpp311", temp1_input=66875, temp1_crit=70000)
    r.run()
    for i in range(1, 6):
        r.w(cs + "/temp1_input", 31000 + i * 5000); r.run()
    check("frozen PHY + moving case: one down/up", r.ips() == ["link set lan3 down", "link set lan3 up"], str(r.ips()))
    check("reset logged with reason", any("hung module" in x for x in r.lines()))
    # module stays hung: 5 more cycles per reset; 3 resets max per hour
    for i in range(30):
        r.w(cs + "/temp1_input", 60000 + i * 1000); r.run()
    n = len(r.ips()) // 2
    check("rate limit: max 3 resets in the hour", n == 3, f"resets={n}")
    check("limit logged once as ERR", sum("reset skipped" in x for x in prio(r, "err")) == 1, str(prio(r, "err")))

    # 4: admin-down port never touched even when hung
    r = mk()
    r.port(3, up=False, copper=True, bridged=False)
    cs = r.hwmon("sfp_p3", temp1_input=31000)
    r.hwmon("smbussfpp311", temp1_input=66875, temp1_crit=70000)
    r.run()
    for i in range(1, 7):
        r.w(cs + "/temp1_input", 31000 + i * 5000); r.run()
    check("admin-down port skipped", r.ips() == [], str(r.ips()))

    # 5: optical light-no-carrier 3 checks -> reset (bridge has another live member)
    r = mk()
    r.port(1, carrier=1); r.port(5, carrier=0)
    r.hwmon("sfp_p5", temp1_input=40000, power2_input=400)
    r.run(5); r.run(5)
    check("2 checks: no reset", r.ips() == [])
    r.run(5)
    check("3rd check: reset", r.ips() == ["link set lan5 down", "link set lan5 up"], str(r.ips()))
    r.run(5); r.run(5); r.run(5)
    check("60 s spacing: no second reset after 15 s", len(r.ips()) == 2, str(r.ips()))

    # 6: management path: only carrier-up bridge member is never bounced; carrier down is
    r = mk()
    r.port(1, carrier=1, copper=True)
    cs = r.hwmon("sfp_p1", temp1_input=31000)
    r.hwmon("smbussfpp111", temp1_input=66875, temp1_crit=70000)
    r.run()
    for i in range(1, 7):
        r.w(cs + "/temp1_input", 31000 + i * 5000); r.run()
    check("mgmt path (only live bridge member, carrier up): skipped + logged",
          r.ips() == [] and any("management path" in x for x in r.lines()), str(r.lines()[-2:]))

    # 7: dry-run: logs but runs no ip
    r = mk()
    r.port(1); r.port(5, carrier=0)
    r.hwmon("sfp_p5", temp1_input=40000, power2_input=400)
    for _ in range(3):
        r.run(5, "dry-run")
    check("dry-run: logged, ip untouched", r.ips() == [] and any("dry-run=1" in x for x in r.lines()), str(r.lines()))

    for rg in rigs:
        shutil.rmtree(rg.d, ignore_errors=True)
    ok = sum(results)
    print(f"{ok}/{len(results)} passed")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
