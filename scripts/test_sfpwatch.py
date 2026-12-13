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
        self.mods = self.d / "mods"  # fake EEPROM per port: file "<port>" = "vendor|pn|sn"; absent = no module
        self.mods.mkdir()
        (self.bin / "ethtool").write_text(
            f'#!/bin/sh\n[ "$1" = -m ] && [ -r {self.mods}/$2 ] || exit 1\n'
            f'IFS="|" read -r v p s < {self.mods}/$2\n'
            'printf "\\tIdentifier : 0x03 (SFP)\\n\\tVendor name : %s\\n\\tVendor PN : %s\\n\\tVendor SN : %s\\n" "$v" "$p" "$s"\n')
        (self.bin / "ethtool").chmod(0o755)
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

    def module(self, port, ident=None):
        f = self.mods / port
        f.unlink(missing_ok=True) if ident is None else f.write_text(ident + "\n")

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

    # 4: the script never resets a port any more (hung-link resets moved to phylink 300-73, #200)
    r = mk()
    r.port(3, copper=True, bridged=False); r.port(5, carrier=0)
    ph = r.hwmon("smbussfpp311", temp1_input=40000, temp1_crit=70000)
    r.hwmon("sfp_p5", temp1_input=40000, power2_input=400)
    r.run(60)
    (r.root / ph / "temp1_input").unlink()
    for _ in range(12):
        r.run(5)
    check("PHY unreadable / light without carrier: no ip call, no reset line", r.ips() == [] and not any("link down/up" in x for x in r.lines()), str(r.lines()))

    # 5: nres mirrors the driver counter (debugfs first line "resets N") for st1008f-metricsd
    r = mk()
    r.port(5, carrier=1, bridged=False)
    r.w("sys/kernel/debug/phylink-sfp-watch/lan5", "resets 7\nreset_phy_unreadable 1")
    r.run(5)
    check("nres mirrors the driver counter", (r.state / "lan5.nres").read_text().strip() == "7")
    r.w("sys/kernel/debug/phylink-sfp-watch/lan5", "resets 9\nreset_phy_unreadable 1"); r.run(5)
    check("nres follows the counter", (r.state / "lan5.nres").read_text().strip() == "9")

    # 9: module change (#200): temperature level and DOM baseline of the old module do not carry over
    r = mk()
    r.port(5, carrier=1, bridged=False)
    hw = r.hwmon("sfp_p5", temp1_input=75000, temp1_crit=80000, power2_input=400)
    r.module("lan5", "FS|SFP-10GSR-85|F1")
    r.run(60)
    check("module: first read learned silently", not any("module changed" in x for x in r.lines()), str(r.lines()))
    check("module: 75 C of 80 warns", len(prio(r, "warning")) == 1, str(r.lines()))
    r.module("lan5", "CISCO|GLC-T|F2"); r.run(60)
    ch = [x for x in r.lines() if "module changed" in x]
    check("module: one info line old -> new", ch == ["info lan5 module changed: FS SFP-10GSR-85 F1 -> CISCO GLC-T F2"], str(ch))
    check("module: levels cleared, the new module warns afresh", len(prio(r, "warning")) == 2, str(r.lines()))
    check("module: counted in nmod", (r.state / "lan5.nmod").read_text().strip() == "1")
    r.run(60)
    check("module: unchanged id, no second line", sum("module changed" in x for x in r.lines()) == 1)
    r.module("lan5"); r.run(60)
    check("module: removal logged as -> none", any(x.endswith("-> none") for x in r.lines()), str(r.lines()[-1:]))
    check("st1008f-linkwatch removed from the image files",
          not list((ROOT / "openwrt/linkcheck/files").rglob("*linkwatch*")))

    for rg in rigs:
        shutil.rmtree(rg.d, ignore_errors=True)
    ok = sum(results)
    print(f"{ok}/{len(results)} passed")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
