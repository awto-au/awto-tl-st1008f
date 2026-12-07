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
        self.rx = 0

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

    def rxports(self, *ports):
        self.w("etc/st1008f-sfpwatch.rxports", "# known periodic senders\n" + "\n".join(ports))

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
    r.hwmon("sfp_p5", temp1_input=63500, temp1_crit=-52500, temp1_max=70000, power2_input=300)
    r.run()
    check("garbage -52500 ignored, default rated", any("rated 70000mC (default)" in x for x in r.lines()), str(r.lines()))

    # 2b: fibre case rated = own temp1_crit (80 C), not temp1_max (70 C)
    r = mk()
    r.port(5, bridged=False)
    fb = r.hwmon("sfp_p5", temp1_input=71000, temp1_max=70000, temp1_crit=80000)
    r.run()
    check("fibre 71 C, crit 80: no WARN", r.lines() == [], str(r.lines()))
    r.w(fb + "/temp1_input", 72000); r.run()
    check("fibre 72 C: WARN (own-crit)", len(prio(r, "warning")) == 1 and "rated 80000mC (own-crit)" in r.lines()[0], str(r.lines()))
    r.w(fb + "/temp1_input", 80000); r.run()
    check("fibre 80 C: ERR", len(prio(r, "err")) == 1, str(r.lines()))

    # 3: listed port goes silent 10 s -> reset; repeats after the spacing, no cap, counter in the log
    def active(r, n, cycles=14):
        for _ in range(cycles):
            r.rx += 10
            r.w(f"sys/class/net/lan{n}/statistics/rx_packets", r.rx); r.run(5)

    r = mk()
    r.port(1, bridged=False); r.port(3, copper=True, bridged=False)
    r.hwmon("sfp_p3", temp1_input=31000, temp1_max=70000)
    r.hwmon("smbussfpp311", temp1_input=40000, temp1_crit=70000)
    r.rx = 100
    r.rxports("lan3")
    active(r, 3)
    check("busy port: no reset", r.ips() == [], str(r.ips()))
    r.run(5)
    check("silent 5 s: no reset yet", r.ips() == [])
    r.run(5)
    check("silent 10 s: one down/up", r.ips() == ["link set lan3 down", "link set lan3 up"], str(r.ips()))
    check("reset logged with reason and counter", any("no rx packets for 10 s" in x and "#1 since boot" in x for x in r.lines()), str(r.lines()))
    r.run(5)
    check("spacing: no second reset after 5 s", len(r.ips()) == 2, str(r.ips()))
    r.run(5)
    check("second reset after 10 s, counter #2", len(r.ips()) == 4 and any("#2 since boot" in x for x in r.lines()), str(r.lines()))
    for _ in range(40):
        r.run(5)
    n = len(r.ips()) // 2
    check("no cap: 20+ resets, counter matches", n >= 20 and f"#{n} since boot" in r.lines()[-1], f"resets={n} {r.lines()[-1]}")

    # 3b: unlisted ports are never reset for silence, even when busy then silent; no file = none listed
    r = mk()
    r.port(1, bridged=False); r.port(3, bridged=False)
    r.rx = 0
    active(r, 3)
    for _ in range(10):
        r.run(5)
    check("unlisted busy-then-silent port: no reset", r.ips() == [], str(r.ips()))
    r.rxports("lan1")
    for _ in range(10):
        r.run(5)
    check("lan1 listed, lan3 not: lan3 still no reset", all("lan3" not in x for x in r.ips()), str(r.ips()))

    # 4: admin-down port never touched, even when active then silent
    r = mk()
    r.port(3, up=False, bridged=False)
    r.rxports("lan3")
    r.rx = 0
    active(r, 3)
    for _ in range(4):
        r.run(5)
    check("admin-down port skipped", r.ips() == [], str(r.ips()))

    # 4b: PHY seen, then unreadable with carrier up for 3 checks -> reset
    r = mk()
    r.port(3, copper=True, bridged=False)
    ph = r.hwmon("smbussfpp311", temp1_input=40000, temp1_crit=70000)
    r.run(60)
    (r.root / ph / "temp1_input").unlink()
    r.run(5); r.run(5)
    check("PHY unreadable 2 checks: no reset", r.ips() == [])
    r.run(5)
    check("PHY unreadable 3 checks: reset", len(r.ips()) == 2 and any("PHY unreadable" in x for x in r.lines()), str(r.lines()))

    # 5: optical light-no-carrier 3 checks -> reset (bridge has another live member)
    r = mk()
    r.port(1, carrier=1); r.port(5, carrier=0)
    r.hwmon("sfp_p5", temp1_input=40000, power2_input=400)
    r.run(5); r.run(5)
    check("2 checks: no reset", r.ips() == [])
    r.run(5)
    check("3rd check: reset", r.ips() == ["link set lan5 down", "link set lan5 up"], str(r.ips()))
    r.run(5); r.run(5)
    check("spacing: no second reset after 10 s", len(r.ips()) == 2, str(r.ips()))
    r.run(5)
    check("second reset after 15 s, counter #2", len(r.ips()) == 4 and any("#2 since boot" in x for x in r.lines()), str(r.lines()))

    # 6: management path: only carrier-up bridge member, silent after active: skipped + logged; no linkwatch
    r = mk()
    r.port(1, carrier=1, copper=True)
    r.rxports("lan1")
    r.rx = 0
    active(r, 1)
    for _ in range(6):
        r.run(5)
    check("mgmt path (only live bridge member, carrier up): skipped + logged",
          r.ips() == [] and sum("management path" in x for x in r.lines()) == 1, str(r.lines()[-2:]))
    check("st1008f-linkwatch removed from the image files",
          not list((ROOT / "openwrt/linkcheck/files").rglob("*linkwatch*")))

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
