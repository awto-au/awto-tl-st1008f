#!/usr/bin/env python3
"""Probe the faulting GLC-T (sn MTC106627, 88E1111 PHY at 0x56, MCU ID EEPROM at 0x50) on sw2 (#188, #197).

All access is on-box SMBus (i2cget/i2cset/i2cdump, bytes of 16-bit PHY words swapped).
Dry-run by default: any command that writes needs --write. Every write is guarded in the remote
shell: ethtool -m of the target cage must show Vendor SN MTC106627 AND 0x50 on the cage bus must
read that SN, else the write is refused. Raw output: tmp/glct_probe/<stamp>/; log: tmp/logs/glct_probe.log.
"""
import argparse
import pathlib
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import boards  # noqa: E402

LOG = REPO / "tmp" / "logs" / "glct_probe.log"
TARGET_SN = "MTC106627"
CAGE, BUS = "lan2", 1          # cage N = i2c-(N-1); verified by the SN guard on every run
SIBLING_CAGE, SIBLING_BUS, SIBLING_SN = "lan1", 0, "MTC106630"
# ssh call limit: slowest call = 1024-write bit scan, each write guarded by ethtool -m (~0.2 s) => 4 min
CALL_S = 400
SN_BYTES = " ".join(f"0x{ord(c):02x}" for c in TARGET_SN) + " "
OFFS = " ".join(f"0x{o:02x}" for o in range(0x44, 0x44 + len(TARGET_SN)))

PRE = f"""
G(){{ ethtool -m {CAGE} 2>/dev/null | grep 'Vendor SN' | grep -q {TARGET_SN} && \
[ "$(for o in {OFFS}; do i2cget -f -y {BUS} 0x50 $o; done | tr '\\n' ' ')" = "{SN_BYTES}" ]; }}
pb(){{ n=0; while [ $n -lt 5 ]; do v=$(i2cget -f -y {BUS} 0x56 $1 b 2>/dev/null) && {{ echo $v; return 0; }}; n=$((n+1)); done; return 1; }}
pr(){{ h=$(pb $1) && l=$(pb $1) || {{ echo ERR; return 1; }}; printf '0x%02x%02x\\n' $h $l; }}
pw(){{ G && i2cset -f -y {BUS} 0x56 $1 $(( $2 >> 8 )) b && i2cset -f -y {BUS} 0x56 $1 $(( $2 & 255 )) b || echo "REFUSED pw $1 $2"; }}
al(){{ v=$(pr 2); [ "$v" = 0x0141 ] || {{ pb 2 > /dev/null; echo "realign was $v now $(pr 2)"; }}; }}
"""


def sw(v: int) -> str:
    return f"0x{v:04x}"


class Run:
    def __init__(self, args):
        self.a = args
        self.ip = args.ip
        stamp = args.dir or time.strftime("%Y%m%d-%H%M%S")
        self.dir = REPO / "tmp" / "glct_probe" / stamp
        self.dir.mkdir(parents=True, exist_ok=True)
        LOG.parent.mkdir(parents=True, exist_ok=True)

    def log(self, s):
        with LOG.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {s}\n")
        print(s)

    def sh(self, cmd, name, timeout=CALL_S):
        t0 = time.monotonic()
        try:
            r = subprocess.run(["ssh", "-o", "ConnectTimeout=3", f"root@{self.ip}", "sh", "-s"],
                               input=cmd, capture_output=True, text=True, timeout=timeout)
            out = r.stdout + r.stderr
        except subprocess.TimeoutExpired:
            out = f"TIMEOUT {name}: {timeout} s limit, elapsed {time.monotonic() - t0:.1f} s\n"
        (self.dir / f"{name}.txt").write_text(out)
        self.log(f"[{name}] {time.monotonic() - t0:.1f} s, {len(out)} bytes -> {self.dir.name}/{name}.txt")
        return out

    def need_write(self):
        if not self.a.write:
            self.log("DRY-RUN: command writes; add --write")
            return False
        if self.ip != boards.SW2_IP:
            self.log(f"REFUSED: writes only on sw2 {boards.SW2_IP}")
            return False
        return True

    def regs(self, page_cmd="", rng=range(32), tag="p"):
        """Remote text reading PHY regs; lines '<tag> <reg> <swapped>'."""
        return "al; " + page_cmd + f"for r in {' '.join(map(str, rng))}; do echo \"{tag} $r $(pr $r 2>&1)\"; done; "


def parse_regs(out):
    d = {}
    for ln in out.splitlines():
        p = ln.split()
        if len(p) == 3 and p[2].startswith("0x") and p[1].isdigit():
            d[(p[0], int(p[1]))] = int(p[2], 16)
    return d


def cmd_baseline(R):
    out = []
    ix = lambda c, n: R.sh(PRE + c, n)  # noqa: E731
    out.append(ix(f"cat /proc/uptime; ethtool -m {CAGE}; ethtool -m {CAGE} hex on; ethtool {CAGE} | grep -i 'link\\|speed'", "ethtool"))
    out.append(ix(f"i2cdetect -a -y -r {BUS}", "i2cdetect_all"))
    for i in range(3):
        out.append(ix(f"i2cdump -f -y {BUS} 0x50 b", f"dump50_{i}"))
    out.append(ix(f"i2cdump -f -y {BUS} 0x51 b 2>&1; echo rc=$?; i2cget -f -y {BUS} 0x51 0 2>&1; echo rc=$?", "dump51"))
    out.append(ix(f"i2cdump -f -y {BUS} 0x50 w 2>&1 | head -5", "dump50_word"))
    # EEPROM checksums (SFF-8472: CC_BASE = sum 0-62 at 63, CC_EXT = sum 64-94 at 95)
    d = R.dir / "dump50_0.txt"
    b = bytearray()
    for ln in d.read_text().splitlines()[1:]:
        p = ln.split()
        if len(p) > 16 and p[0].endswith(":"):
            b += bytes(int(x, 16) for x in p[1:17])
    if len(b) == 256:
        R.log(f"CC_BASE calc 0x{sum(b[0:63]) & 0xff:02x} stored 0x{b[63]:02x}; "
              f"CC_EXT calc 0x{sum(b[64:95]) & 0xff:02x} stored 0x{b[95]:02x}")
        same = all((R.dir / f"dump50_{i}.txt").read_text().splitlines()[1:] == d.read_text().splitlines()[1:] for i in (1, 2))
        R.log(f"3 dumps identical: {same}")
    else:
        R.log(f"dump50_0 parsed {len(b)} bytes, expected 256")
    R.sh(PRE + f"ip link set {CAGE} down; " + R.regs() + f"ip link set {CAGE} up", "phy_page_now")
    R.log("baseline done")


def cmd_physcan(R):
    """Read-only on the PHY registers, but page select (reg 22) is a write: --write on the target only."""
    if not R.need_write():
        return
    remote = PRE + f"ip link set {CAGE} down; " + "".join(
        R.regs(page_cmd=f"pw 22 {sw(p)}; ", tag=f"page{p}") for p in range(0, 16)) + f"pw 22 {sw(0)}; pr 22; ip link set {CAGE} up"
    R.sh(remote, "phy_pages_0_15")


def cmd_sibling(R):
    """Read-only on MTC106630: page 0 only (no page-select write), 0x50 dumps, address scan."""
    sh = lambda c, n: R.sh(c, n)  # noqa: E731
    sh(f"ethtool -m {SIBLING_CAGE} | grep 'Vendor SN'", "sib_sn")
    sh(f"i2cdetect -a -y -r {SIBLING_BUS}", "sib_i2cdetect")
    sh(f"i2cdump -f -y {SIBLING_BUS} 0x50 b", "sib_dump50")
    sh(f"i2cdump -f -y {SIBLING_BUS} 0x51 b 2>&1; echo rc=$?", "sib_dump51")
    sh(PRE.replace(f"-y {BUS} 0x56", f"-y {SIBLING_BUS} 0x56") + "al; " + R.regs(tag="sib_p0"), "sib_phy_page0")
    a, b = (R.dir / "dump50_0.txt"), (R.dir / "sib_dump50.txt")
    if a.exists():
        la, lb = a.read_text().splitlines(), b.read_text().splitlines()
        for x, y in zip(la, lb):
            if x[:52] != y[:52]:
                R.log(f"EEPROM diff target: {x[:52]}\n            sibling: {y[:52]}")
    ta, tb = R.dir / "phy_page_now.txt", R.dir / "sib_phy_page0.txt"
    if ta.exists():
        pa, pb = parse_regs(ta.read_text()), parse_regs(tb.read_text())
        for r in range(32):
            va, vb = pa.get(("p", r)), pb.get(("sib_p0", r))
            if va != vb:
                R.log(f"PHY reg {r}: target {va and hex(va)} sibling {vb and hex(vb)}")


def cmd_phybits(R):
    """Per-bit write test on pages 0,1: flip bit, read back, restore. Skips reg 22 (page) and 27 (own test)."""
    if not R.need_write():
        return
    pages = [int(x) for x in R.a.pages.split(",")]
    R.regs_list = [int(x) for x in R.a.regs.split(",")] if R.a.regs else None
    body = f"ip link set {CAGE} down; al; "
    for p in pages:
        body += f"pw 22 {sw(p)}; "
        for r in (R.regs_list or range(32)):
            if r == 22 or r == 27:
                continue
            body += f"o=$(pr {r}); echo \"p{p} r{r} orig $o\"; "
            for bit in range(16):
                if r == 0 and bit == 15:
                    continue
                body += (f"o=$(pr {r}); "
                         f"x=$(( ($o ^ 0x{1 << bit:x}) )); "
                         f"w=$(printf '0x%04x' $x); "
                         f"echo \"p{p} r{r} b{bit} orig=$o flip=$w\"; pw {r} $w; echo \"  rb $(pr {r})\"; pw {r} $o; ")
        body += f"pw 22 {sw(0)}; "
    body += f"ip link set {CAGE} up"
    R.sh(PRE + body, R.a.name or "phybits", timeout=R.a.call_s)


def cmd_snap(R):
    R.sh(PRE + f"cat /proc/uptime; {R.regs(tag='p0')} i2cdump -f -y {BUS} 0x50 b | md5sum; "
         f"ethtool {CAGE} | grep -i 'link det'; dmesg | grep -i 'sfp\\|lan2\\|sgmii' | tail -n 6", R.a.name or "snap")


def cmd_set(R):
    """Write one PHY register (page 0): --reg R --val V (real, un-swapped value)."""
    if not R.need_write():
        return
    R.sh(PRE + f"pw {R.a.reg} {sw(int(R.a.val, 0))}; pr {R.a.reg}", R.a.name or f"set_r{R.a.reg}")


def cmd_softreset(R):
    if not R.need_write():
        return
    body = (f"ip link set {CAGE} down; al; o0=$(pr 0); pw 0 $(( $o0 | 0x8000 )); i=0; "
            f"while [ $i -lt 400 ]; do v=$(pr 0); [ $(( $v & 0x8000 )) -eq 0 ] && break; i=$((i+1)); done; echo \"reset polls $i r0 $v\"; "
            f"{R.regs(tag='p0')} ip link set {CAGE} up")
    R.sh(PRE + body, R.a.name or "softreset")


def cmd_modes(R):
    """HWCFG_MODE nibble sweep (reg 27 bits 3:0), each followed by soft reset; port held down, restored at end."""
    if not R.need_write():
        return
    base = R.a.base
    body = f"ip link set {CAGE} down; al; o0=$(pr 0); o27=$(pr 27); echo \"orig27 $o27 orig0 $(pr 0)\"; "
    for m in range(16):
        v = (base & 0xfff0) | m
        body += (f"echo \"== nibble {m:x} write27 0x{v:04x}\"; pw 27 {sw(v)}; echo \"rb27 $(pr 27)\"; "
                 f"pw 0 $(( $o0 | 0x8000 )); k=0; while [ $k -lt 300 ]; do r0=$(pr 0); [ $(( $r0 & 0x8000 )) -eq 0 ] && break; k=$((k+1)); done; "
                 f"echo \"reset polls $k\"; u0=$(cut -d' ' -f1 /proc/uptime); n=0; "
                 f"while [ $n -lt 250 ]; do r17=$(pr 17); [ $(( $r17 & 0x400 )) -ne 0 ] && break; n=$((n+1)); done; "
                 f"echo \"link wait: $n polls, uptime $u0 to $(cut -d' ' -f1 /proc/uptime), r17 $r17\"; echo \"after reset: r0 $(pr 0) r1 $(pr 1) r17 $(pr 17) r27 $(pr 27) r20 $(pr 20)\"; ")
    body += f"pw 27 {sw(base)}; pw 0 $(( $o0 | 0x8000 )); echo \"restored r27 $(pr 27)\"; ip link set {CAGE} up"
    R.sh(PRE + body, "modes")


def cmd_eeprom(R):
    """Write one byte to 0x50 (--off, --val), immediate read-back, repeated reads."""
    if not R.need_write():
        return
    a = R.a
    body = (f"echo before $(i2cget -f -y {BUS} 0x50 {a.off}); G && i2cset -f -y {BUS} 0x50 {a.off} {a.val} b; echo set_rc=$?; "
            f"for i in 1 2 3 4 5 6; do echo rb$i $(i2cget -f -y {BUS} 0x50 {a.off} 2>&1); done; "
            f"i2cdump -f -y {BUS} 0x50 b | md5sum; i2cdump -f -y {BUS} 0x50 b")
    R.sh(PRE + body, a.name or "eeprom_write")


def cmd_i2c_other(R):
    """Write attempt to 0x51 (absent per scan): expect NAK; only runs behind the target guard."""
    if not R.need_write():
        return
    R.sh(PRE + f"G && i2cset -f -y {BUS} 0x51 0x00 0x00 b 2>&1; echo rc=$?", "write51")


def cmd_bounce(R):
    """Port down (read marker regs), port up, then poll regs 0/24/27 with uptime stamps; collapse repeats."""
    if not R.need_write():
        return
    body = (f"ip link set {CAGE} down; al; echo down r24 $(pr 24) r27 $(pr 27) r0 $(pr 0); ip link set {CAGE} up; i=0; "
            f"while [ $i -lt {R.a.reads} ]; do echo $(cut -d' ' -f1 /proc/uptime) r0 $(pr 0) r24 $(pr 24) r27 $(pr 27); i=$((i+1)); done; "
            "dmesg | tail -n 12")
    out = R.sh(PRE + body, R.a.name or "bounce")
    prev = None
    for ln in out.splitlines():
        k = ln.split(" ", 1)[1] if ln[:1].isdigit() else ln
        if k != prev:
            R.log(ln)
        prev = k


def cmd_reboot(R):
    """Warm reboot of sw2 from Linux; wait for ssh again (polls ssh itself, no sleep)."""
    if not R.need_write():
        return
    R.sh("reboot", "reboot_cmd", timeout=10)
    t0 = time.monotonic()
    LIMIT = 240  # sw2 flash boot to ssh ~1 min (earlier boot loops) x 4
    time.sleep(10)  # deliberate: the box must go down before ssh polling starts, else we reconnect to the old kernel
    while time.monotonic() - t0 < LIMIT:
        r = subprocess.run(["ssh", "-o", "ConnectTimeout=2", f"root@{R.ip}", "cut -d' ' -f1 /proc/uptime"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            R.log(f"sw2 back after {time.monotonic() - t0:.0f} s, uptime {r.stdout.strip()}")
            return
    R.log(f"TIMEOUT: sw2 did not answer ssh within {LIMIT} s")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", choices=["baseline", "physcan", "sibling", "phybits", "snap", "set",
                                    "softreset", "modes", "eeprom", "write51", "reboot", "bounce"])
    ap.add_argument("--ip", default=boards.SW2_IP)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--dir", help="stamp dir under tmp/glct_probe (default: new)")
    ap.add_argument("--name")
    ap.add_argument("--pages", default="0,1")
    ap.add_argument("--regs", help="comma list of regs for phybits (default all but 22, 27)")
    ap.add_argument("--reads", type=int, default=150)
    ap.add_argument("--call-s", type=int, default=CALL_S)
    ap.add_argument("--reg", type=int)
    ap.add_argument("--val")
    ap.add_argument("--off")
    ap.add_argument("--base", type=lambda x: int(x, 0), default=0x8084)
    a = ap.parse_args()
    R = Run(a)
    {"baseline": cmd_baseline, "physcan": cmd_physcan, "sibling": cmd_sibling, "phybits": cmd_phybits,
     "snap": cmd_snap, "set": cmd_set, "softreset": cmd_softreset, "modes": cmd_modes,
     "eeprom": cmd_eeprom, "write51": cmd_i2c_other, "reboot": cmd_reboot, "bounce": cmd_bounce}[a.cmd](R)
    return 0


if __name__ == "__main__":
    sys.exit(main())
