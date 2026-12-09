#!/usr/bin/env python3
"""Host test for st1008f-policy (#209): mock sysfs, fake devmem (file-backed registers) and fake tc. No hardware."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import policy_ctl  # noqa: E402

SCRIPT = ROOT / "openwrt/linkcheck/files/usr/sbin/st1008f-policy"
LOG = ROOT / "tmp/logs/test_policy.log"
PHYS = 0x1B000000
FAKE_DEVMEM = '#!/bin/sh\nf="$MEMDIR/$1"\nif [ -n "$3" ]; then echo "$3" > "$f"; else [ -r "$f" ] && cat "$f" || echo 0x00000000; fi\n'
FAKE_TC = r'''#!/bin/sh
d="$TCDIR"; [ "$1" = -s ] && shift
case "$1 $2" in
"qdisc show") [ -r "$d/q.$4" ] && cat "$d/q.$4" ;;
"qdisc add") echo "qdisc clsact ffff: parent ffff:fff1" > "$d/q.$4" ;;
"filter show") [ -r "$d/f.$4" ] && cat "$d/f.$4" ;;
"filter add") [ -r "$d/q.$4" ] || exit 1; printf 'filter protocol ip pref 209 flower\n  dst_ip 0.0.0.0/8\n  skip_sw\n  in_hw in_hw_count 1\n  Sent hardware 0 bytes 7 pkt\n' > "$d/f.$4" ;;
"filter del") rm -f "$d/f.$4" ;;
esac
exit 0
'''


class Rig:
    def __init__(self):
        self.d = Path(tempfile.mkdtemp(prefix="policy-", dir=ROOT / "tmp"))
        for sub in ("root", "mem", "tc", "state", "bin"):
            (self.d / sub).mkdir()
        for n, p in ((1, 0), (2, 8), (3, 27)):
            f = self.d / f"root/sys/class/net/lan{n}/phys_port_name"
            f.parent.mkdir(parents=True)
            f.write_text(f"p{p}\n")
        for name, body in (("devmem", FAKE_DEVMEM), ("tc", FAKE_TC), ("logger", "#!/bin/sh\nshift 4\necho \"$@\" >> $LOGF\n")):
            (self.d / "bin" / name).write_text(body)
            (self.d / "bin" / name).chmod(0o755)
        self.reg(0xAB4C, 0x00022001)
        self.reg(0xAB44, 0x130)
        self.conf = self.d / "policy.conf"
        self.log = self.d / "log"

    def reg(self, off, val=None):
        f = self.d / "mem" / str(PHYS + off)
        if val is not None:
            f.write_text(f"0x{val:08x}\n")
        return int(f.read_text(), 16) if f.exists() else 0

    def run(self, *args, rc=0):
        env = dict(os.environ, ST1008F_SYSFS_ROOT=str(self.d / "root"), ST1008F_POLICY_CONF=str(self.conf),
                   ST1008F_POLICY_STATE=str(self.d / "state"), MEMDIR=str(self.d / "mem"), TCDIR=str(self.d / "tc"),
                   LOGF=str(self.log), ST1008F_LOGFILE=str(self.log), PATH=f"{self.d / 'bin'}:{os.environ['PATH']}")
        r = subprocess.run(["sh", str(SCRIPT), *args], env=env, capture_output=True, text=True)
        assert r.returncode == rc, (args, r.returncode, r.stderr)
        return r.stdout


results = []


def check(name, cond, extra=""):
    results.append(cond)
    line = f"{'PASS' if cond else 'FAIL'} {name} {extra}".rstrip()
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    r = Rig()
    r.run("apply")
    check("apply: ATK checks 0x7002 (not DA=SA), act drop", r.reg(0xA1AC) == 0x7002 and r.reg(0xA1B0) == 0)
    check("apply: port enable = p0 p8 p27", r.reg(0xA1A8) == (1 | 1 << 8 | 1 << 27), hex(r.reg(0xA1A8)))
    rows = policy_ctl.parse_list(r.run("list"))
    check("list: 8 classes", list(rows) == ["atk-land", "atk-synfin", "atk-null", "atk-xmas", "dst-0/8", "dst-127/8", "src-127/8", "bad-ip-header"], str(list(rows)))
    check("list: atk on in_hw", rows["atk-land"]["state"] == "on" and rows["atk-land"]["in_hw"] == "yes")
    check("list: pie 3 rules in_hw hits", rows["dst-0/8"]["in_hw"] == "yes" and "hw_pkts=21 rules=3" in rows["dst-0/8"]["hits"], rows["dst-0/8"]["hits"])
    check("list: chip-default rows", rows["dst-127/8"]["state"] == rows["bad-ip-header"]["state"] == "chip-default" and rows["src-127/8"]["in_hw"] == "yes")
    r.run("apply")
    check("apply twice: same registers", r.reg(0xA1AC) == 0x7002 and r.reg(0xA1A8) == (1 | 1 << 8 | 1 << 27))
    r.run("off", "atk-null")
    check("off atk-null: bit 0x1000 cleared, others stay, ports stay", r.reg(0xA1AC) == 0x6002 and r.reg(0xA1A8) != 0)
    check("config persisted", "atk-null=off" in r.conf.read_text())
    r.run("off", "atk-land"); r.run("off", "atk-synfin"); r.run("off", "atk-xmas")
    check("all ATK off: regs restored to original 0", r.reg(0xA1AC) == 0 and r.reg(0xA1B0) == 0 and r.reg(0xA1A8) == 0)
    r.run("off", "all")
    check("off all twice ok, rules deleted", not list((r.d / "tc").glob("f.*")))
    rows = policy_ctl.parse_list(r.run("list"))
    check("list after off all: state off, no hw", rows["atk-xmas"]["state"] == rows["dst-0/8"]["state"] == "off" and rows["dst-0/8"]["in_hw"] == "no")
    r.run("apply")
    check("boot apply honours config (all off)", r.reg(0xA1AC) == 0 and not list((r.d / "tc").glob("f.*")))
    r.run("on", "atk-xmas")
    check("on atk-xmas: only XMAS armed", r.reg(0xA1AC) == 0x2000 and r.reg(0xA1A8) != 0)
    r.run("on", "all"); r.run("on", "all")
    check("on all twice: full set + 3 rules", r.reg(0xA1AC) == 0x7002 and len(list((r.d / "tc").glob("f.*"))) == 3)
    r.run("off", "dst-127/8", rc=2)
    r.run("off", "nonsense", rc=2)
    check("chip-default and unknown classes refused (rc 2)", True)
    # pre-existing ATK bits owned by someone else survive on/off
    r.run("off", "all")
    r.reg(0xA1AC, 0x0001)
    r2 = Rig(); r2.reg(0xA1AC, 0x0001); r2.run("apply"); r2.run("off", "all")
    check("foreign ATK bit survives on/off", r2.reg(0xA1AC) == 0x0001, hex(r2.reg(0xA1AC)))
    r.reg(0xAB4C, 0x00022009)  # BAD_DIP_ACT = 1 (trap)
    rows = policy_ctl.parse_list(r.run("list"))
    check("chip-default drift reported", rows["dst-127/8"]["state"] == "chip-default(DIFFERS)" and rows["dst-127/8"]["in_hw"] == "no" and rows["src-127/8"]["in_hw"] == "yes")
    r.run("apply")
    check("chip-default drift logged at apply", "chip default changed" in r.log.read_text())
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
