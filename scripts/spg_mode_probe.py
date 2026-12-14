#!/usr/bin/env python3
"""spg_mode_probe — what does SPG_MODE=1 leave behind, and which narrow step undoes it? (#251)

- Runs ONE detached script on the unit (default sw1: lab unit, no console, network restart is the fallback):
  regmap dump A -> SPG_MODE on `--on-s` -> off -> read back -> probe (ping gateway) -> dump B -> recoveries in order
  until the probe passes (dump C after the winner) -> network restart only if none worked.
- Probe = `ping -c1 -W1 192.168.25.254` from the unit. Dumps = /sys/kernel/debug/regmap/dummy-switch@0x1b000000/registers.
- Output: tmp/logs/spg_mode_probe/{A,B,C,log,dmesg}; register diffs A->B and B->C printed and logged.
- Log: tmp/logs/spg_mode_probe.log
"""

import argparse
import difflib
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import spg_linux as L  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tmp/logs/spg_mode_probe"
L.LOG = ROOT / "tmp/logs/spg_mode_probe.log"

SCRIPT = r"""
D=/sys/kernel/debug/regmap/dummy-switch@0x1b000000/registers
O=/tmp/modeprobe; rm -rf $O; mkdir -p $O
l(){ echo "$(cat /proc/uptime | cut -d' ' -f1) $*" >>$O/log; }
alive(){ ping -c1 -W1 192.168.25.254 >/dev/null 2>&1 && echo yes || echo no; }
fb(){ if [ "$(alive)" = no ]; then l "fallback network restart"; /etc/init.d/network restart >/dev/null 2>&1; sleep 3; cat $D >$O/C2 2>&1; fi; l NETUP; }
trap fb EXIT
devmem 0x1b007ab0 32 0
l "alive before $(alive)"
cat $D >$O/A 2>&1; dmesg >$O/dmesg0
devmem 0x1b007ab0 32 1; ON_S; devmem 0x1b007ab0 32 0
l "readback SPG_GLB $(devmem 0x1b007ab0)"
sleep 3
a=$(alive); l "alive after clear $a"
cat $D >$O/B 2>&1
rec(){ n=$1; shift; "$@" >/dev/null 2>&1; sleep 5; a=$(alive); l "recovery $n alive=$a"; [ "$a" = yes ]; }
if [ "$a" = no ]; then
 rec lan-downup sh -c 'for i in 1 2 3 4 5 6 7 8; do ip link set lan$i down; done; for i in 1 2 3 4 5 6 7 8; do ip link set lan$i up; done' ||
 rec ethtool-r sh -c 'for i in 1 2 3 4 5 6 7 8; do ethtool -r lan$i; done' ||
 rec eth0-downup sh -c 'ip link set eth0 down; ip link set eth0 up' ||
 rec switch-downup sh -c 'ip link set switch down; ip link set switch up' ||
 rec network-reload /etc/init.d/network reload ||
 l "no narrow recovery worked"
 [ "$(alive)" = yes ] && cat $D >$O/C 2>&1
fi
dmesg >$O/dmesg1
l DONE
"""


def on_cmd(on_s) -> str:
    """int s -> sleep; 'Nr' -> N register reads (~3 ms each, fork-bound) as a sub-second delay (busybox sleep is integer-only)."""
    t = str(on_s)
    return f"i=0; while [ $i -lt {t[:-1]} ]; do devmem 0x1b007ab4 >/dev/null; i=$((i+1)); done" if t.endswith("r") else f"sleep {t}"


def regs(path: Path) -> dict[str, str]:
    return dict(ln.split(": ", 1) for ln in path.read_text().splitlines() if ": " in ln)


GROUPS = {   # registers that differ A->B and look like config, not counters (first probe 2026-12-15)
    "7818+7828": ["7818", "7828"],
    "7e40-7ec4": ["7e40", "7e44", "7ec0", "7ec4"],
    "7c8c": ["7c8c"],
    "006c+036c": ["006c", "036c"],
    "e008-e01c": ["e008", "e00c", "e01c"],
    "e770+e778+e838": ["e770", "e778", "e838"],
    "d8fc-da5c": ["d8fc", "d920", "d96c", "d974", "d998", "d9e4", "da0c", "da58", "da5c"],
    "b6b8+b4a0": ["b6b8", "b4a0"],
}


STEPS_ON = True
STEPS = {   # DMA_IF_RX_RING_CNTR 0x7C8C stays non-zero + RX_RUNOUT_STS 0xE01C bit set after SPG_MODE (docs/REGISTERS.md)
    "ring-cntr-release": "v=$(devmem 0x1b007c8c); devmem 0x1b007c8c 32 $v; v=$(devmem 0x1b007c90); devmem 0x1b007c90 32 $v; v=$(devmem 0x1b007c94); devmem 0x1b007c94 32 $v",
    "runout-w1c": "devmem 0x1b00e01c 32 0xffffffff",
    "ring-release+runout+eth0": "for o in 7c8c 7c90 7c94; do v=$(devmem 0x1b00$o); devmem 0x1b00$o 32 $v; done; devmem 0x1b00e01c 32 0xffffffff; ip link set eth0 down; ip link set eth0 up",
}


def steps_script(on_s: int) -> str:
    sh = SCRIPT.split("rec(){")[0].replace("ON_S", on_cmd(on_s))
    if not STEPS_ON:
        return sh + "l DONE\n"
    sh += ('mib(){ b=$((0x1b000000+0x664+($1<<8))); o=""; i=0; while [ $i -lt 24 ]; do o="$o $(devmem $((b+i*4)))"; i=$((i+1)); done; echo "$o"; }\n'
           'm0="$(mib 27)|$(mib 28)"; ping -c3 -W1 192.168.25.254 >/dev/null 2>&1; m1="$(mib 27)|$(mib 28)"\n'
           'echo "MIB0 $m0" >>$O/mib; echo "MIB1 $m1" >>$O/mib\n'
           'cat /sys/kernel/debug/rteth/stats >$O/rteth1; grep -i eth /proc/interrupts >>$O/rteth1; for o in e008 e00c e010 e014 e018 e01c e020 e024 7c60 7c64 7c68 7c8c 7c90 7c94; do echo "$o $(devmem 0x1b00$o)" >>$O/rteth1; done\n'
           'ping -c3 -W1 192.168.25.254 >/dev/null 2>&1; cat /sys/kernel/debug/rteth/stats >$O/rteth2; grep -i eth /proc/interrupts >>$O/rteth2\n'
           'if [ "$a" = no ]; then\n')
    for name, cmd in STEPS.items():
        sh += f' l "step {name}"\n {cmd} >/dev/null 2>&1; sleep 5; a=$(alive); l "step {name} alive=$a 7c8c=$(devmem 0x1b007c8c) e01c=$(devmem 0x1b00e01c) e020=$(devmem 0x1b00e020) irq=$(grep eth0 /proc/interrupts | tr -s \' \' | cut -d\' \' -f3)"\n'
        sh += ' [ "$a" = yes ] && { cat $D >$O/C 2>&1; break; }\n'
    return sh + "fi\nl DONE\n"


def restore_script(a_regs: dict[str, str], on_s: int) -> str:
    """Mode on/off, then write the pre-mode (A) values group by group, probing after each."""
    sh = SCRIPT.split("rec(){")[0].replace("ON_S", on_cmd(on_s))
    sh += 'rec(){ :; }\nif [ "$a" = no ]; then\n'
    for name, regs_ in GROUPS.items():
        sh += f' l "restore {name}"\n'
        for r in regs_:
            sh += f" devmem 0x{0x1b000000 + int(r, 16):x} 32 0x{a_regs[r]}\n"
        sh += f' sleep 4; a=$(alive); l "restored {name} alive=$a"; [ "$a" = yes ] && cat $D >$O/C 2>&1 && break\n'
    sh += "fi\nl DONE\n"
    return sh


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--target", default="sw1")
    ap.add_argument("--on-s", type=str, default=1, help="SPG_MODE on time, s (sleep builtin: integer)")
    ap.add_argument("--no-steps", action="store_true", help="with --steps: skip the recoveries, go straight to the network restart + dump C2")
    ap.add_argument("--steps", action="store_true", help="after the deaf state re-apply bridge/L2 state step by step")
    ap.add_argument("--restore", action="store_true", help="after the deaf state write the A values back group by group (needs a prior A dump)")
    a = ap.parse_args()
    name, ip = L.resolve(a.target)
    global STEPS_ON
    STEPS_ON = not a.no_steps
    OUT.mkdir(parents=True, exist_ok=True)
    script = (restore_script(regs(OUT / "A"), a.on_s) if a.restore else steps_script(a.on_s) if a.steps
              else SCRIPT.replace("ON_S", on_cmd(a.on_s)))
    L.detach(ip, script, "mode probe")
    L.log(f"{name}: probe started (unit may go deaf; fallback network restart is built in)")
    t0 = time.monotonic()
    txt = L.wait_file(ip, "/tmp/modeprobe/log", "NETUP", 240, "mode probe")  # 1 s on + ~6 recoveries x 6 s + dumps + restart ~45 s
    L.log(f"{name}: probe done in {time.monotonic() - t0:.0f} s\n" + txt)
    for f in ("A", "B", "C", "C2", "dmesg0", "dmesg1", "log", "mib", "rteth1", "rteth2"):
        r = subprocess.run(["ssh", f"root@{ip}", f"cat /tmp/modeprobe/{f}"], capture_output=True, timeout=60)  # dropbear: no scp
        if r.returncode == 0:
            (OUT / f).write_bytes(r.stdout)
    for x, y in (("A", "B"), ("B", "C")):
        if not (OUT / x).exists() or not (OUT / y).exists():
            continue
        ra, rb = regs(OUT / x), regs(OUT / y)
        ch = [(k, ra[k], rb[k]) for k in ra if k in rb and ra[k] != rb[k]]
        L.log(f"diff {x}->{y}: {len(ch)} registers differ (counters/timers included)")
        for k, va, vb in ch:
            L.log(f"  {k}: {va} -> {vb}")
    if not (OUT / "dmesg1").exists():
        return 1
    d = [ln for ln in difflib.unified_diff((OUT / "dmesg0").read_text().splitlines(), (OUT / "dmesg1").read_text().splitlines(), lineterm="", n=0)
         if ln.startswith("+") and not ln.startswith("+++")]
    L.log("dmesg new lines:\n" + "\n".join(d[:40]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
