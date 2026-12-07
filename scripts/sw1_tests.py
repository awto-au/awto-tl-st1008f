#!/usr/bin/env python3
"""sw1_tests — #186 candidate 3 (userland memtest) and 4 (single CPU) on the lab unit, over ssh only (docs/SW1-PANICS-TESTS-OPS.md).
- Refuses any IP but boards.LAB_IP. Not run on hardware yet: use --dry-run (prints every ssh/host command, runs none).
- No reboot anywhere unless `reboot` is given with --reboot-ok AND --all-clear (sw1 lan8 <-> sw2 lan7 drops, sw2 matrix).
- Phases: preflight | cpu1 off|on|status | memtest | copy | flood | soak | collect | single-cpu (cpu1 off + copy + flood + collect).
- Stall guards: every ssh call has a limit; copy_check carries its own 60 s stall guard; a flood/soak ends on the first silent poll.
- Log: tmp/logs/sw1_tests.log
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import LAB_IP  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/sw1_tests.log"
SSH = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
       "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR"]
CALL_S = 10          # one short ssh call: LAN answer < 1 s on a loaded 2-VPE box, x10 (ramlog_read.py uses the same)
PUSH_S = 30          # 1 MB memtest push: ~0.5 s at the measured 8 MB / 4 s (xfer_check.py), x15 for a loaded box
# memtest.c: 4 patterns x SECS each; 40 s per pattern was the measured round (SW1-PANICS.md, 2026-11-23)
MEMTEST_MB, MEMTEST_PAT_S, MEMTEST_PATTERNS = 280, 40, 4  # same size as the 2026-11-23 runs
MEMTEST_S = MEMTEST_PATTERNS * MEMTEST_PAT_S + 40    # 4 x 40 s + fill/report slack
# copy_check: panic seen in round 5 (~1.5 s/round); 400 rounds ~ 10 min = 80x the failing exposure
COPY_ROUNDS = 400
COPY_TOTAL_S = int(COPY_ROUNDS * 1.5 * 1.25) + 60
# flood: crashes came 3 s to 28 min after onset, 90-160 kpps; 60 s x 5 runs = 5 min cap per attempt (sw1_crash_soak.py rule)
FLOOD_S, FLOOD_RUNS, FLOOD_PAYLOAD, FLOOD_FLOWS, FLOOD_PORT = 60, 5, 18, 8, 9
DRY = False


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    if not DRY:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a") as fh:
            fh.write(line + "\n")


def run(cmd, tmo, what, stdin=None):
    """Run a host command; dry-run prints it. Timeout expiry: log what, limit, return rc 124."""
    if DRY:
        print("DRY  " + " ".join(cmd) + (f"  < {stdin}" if stdin else ""))
        return 0, ""
    try:
        fh = open(stdin, "rb") if stdin else None
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=tmo, stdin=fh)
        return r.returncode, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        log(f"TIMEOUT {what}: no answer in {tmo} s (limit); unit hung or gone")
        return 124, ""


def sh(ip, cmd, tmo=CALL_S):
    return run([*SSH, f"root@{ip}", cmd], tmo, f"ssh {cmd[:50]}")


def guard(ip):
    if ip != LAB_IP:
        sys.exit(f"refused: {ip} is not the lab unit {LAB_IP} (boards.LAB_IP)")


def preflight(ip):
    for c in ("uname -a; cat /proc/cmdline; grep -c ^processor /proc/cpuinfo; cat /sys/devices/system/cpu/online",
              "cut -d. -f1 /proc/uptime; cat /sys/class/thermal/thermal_zone0/temp; ls /sys/fs/pstore",
              "cat /sys/kernel/debug/st1008f-blackbox/last",
              "grep -E 'MemTotal|MemFree' /proc/meminfo; df -k /tmp"):
        rc, out = sh(ip, c)
        log(f"preflight rc={rc} {c[:40]}: {out.strip()[:300]}")


def cpu1(ip, mode):
    if mode == "status":
        rc, out = sh(ip, "cat /sys/devices/system/cpu/cpu1/online /sys/devices/system/cpu/online")
    else:
        rc, out = sh(ip, f"echo {0 if mode == 'off' else 1} > /sys/devices/system/cpu/cpu1/online; "
                         "cat /sys/devices/system/cpu/online; grep -c ^processor /proc/cpuinfo")
    log(f"cpu1 {mode} rc={rc}: {out.strip()}")
    return rc


def memtest(ip):
    """Push tmp/memtest (BE MIPS static, scripts/build_memtest.py), md5-check it (ssh pushes corrupt on sw1), run, grep results."""
    bin_ = ROOT / "tmp/memtest"
    if not DRY and not bin_.exists():
        sys.exit("tmp/memtest missing: python3 scripts/build_memtest.py")
    for attempt in (1, 2, 3):
        run([*SSH, f"root@{ip}", "cat > /tmp/memtest && chmod +x /tmp/memtest"], PUSH_S, "push memtest", stdin=str(bin_))
        rc, out = sh(ip, "md5sum /tmp/memtest")
        want = "" if DRY else subprocess.run(["md5sum", str(bin_)], capture_output=True, text=True).stdout.split()[0]
        if DRY or (out.split() and out.split()[0] == want):
            break
        log(f"memtest push md5 mismatch (attempt {attempt}): {out.strip()} vs {want}")
    else:
        return 2
    rc, out = sh(ip, f"/tmp/memtest {MEMTEST_MB} {MEMTEST_PAT_S} 2>&1 | tail -40", MEMTEST_S)
    bad = [ln for ln in out.splitlines() if re.search(r"mismatch|BAD|error", ln, re.I)]
    log(f"memtest {MEMTEST_MB} MB x {MEMTEST_PATTERNS} patterns: rc={rc} mismatch lines {len(bad)}")
    for ln in bad[:20]:
        log("  " + ln)
    return 1 if (bad or rc) else 0


def copy(ip, rounds):
    rc, _ = run([sys.executable, str(ROOT / "scripts/copy_check.py"), ip, "--rounds", str(rounds), "--stall-s", "0"],
                int(rounds * 1.5 * 1.25) + 60, "copy_check")
    log(f"copy_check {rounds} rounds rc={rc} (0 clean, 1 corrupted, 2 stall/crash)")
    return rc


def flood(ip):
    """Host-to-sw1 one-way UDP flood on the CPU alone (SW1-PANICS.md reproducer); udpblast = tmp/udpblast (host build)."""
    if DRY:
        src = "<host src ip via `ip -4 route get`>"
    else:
        rc, out = run(["ip", "-4", "route", "get", ip], CALL_S, "route get")
        m = re.search(r"src (\S+)", out)
        if not m:
            sys.exit("no host source address toward " + ip)
        src = m[1]
    worst = 0
    for i in range(1, FLOOD_RUNS + 1):
        rc, out = run([str(ROOT / "tmp/udpblast"), src, ip, str(FLOOD_PORT), str(FLOOD_PAYLOAD), str(FLOOD_S), str(FLOOD_FLOWS)],
                      FLOOD_S + 15, f"udpblast run {i}")
        alive, up = sh(ip, "cut -d. -f1 /proc/uptime")
        log(f"flood {i}/{FLOOD_RUNS} {FLOOD_S} s: sent {out.strip()[:80]!r}; sw1 ssh rc={alive} up={up.strip()}")
        if alive:
            log("SW1 not answering after the flood: stop, owner hands (docs/SW1-PANICS-TESTS-OPS.md, hang)")
            return 2
    return worst


def soak(ip, runs, sw2_clear):
    if not sw2_clear:
        sys.exit("refused: soak drives nat_bench on sw2; needs --sw2-clear (all-clear from the iperf-matrix session)")
    rc, _ = run([sys.executable, str(ROOT / "scripts/sw1_crash_soak.py"), "--runs", str(runs), "--secs", "20"], runs * 70 + 120, "sw1_crash_soak")
    return rc


def collect(ip):
    rc, _ = run([sys.executable, str(ROOT / "scripts/ramlog_read.py"), "--ip", ip], 30, "ramlog_read")
    rc2, out = sh(ip, "cat /sys/kernel/debug/st1008f-blackbox/last; cut -d. -f1 /proc/uptime; dmesg | tail -n 30")
    log(f"collect pstore rc={rc}; blackbox/uptime/dmesg tail:\n{out.strip()[:1500]}")
    return rc


def main():
    global DRY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("phase", choices=["preflight", "cpu1-off", "cpu1-on", "cpu1-status", "memtest", "copy", "flood", "soak",
                                      "collect", "single-cpu", "reboot"])
    ap.add_argument("--ip", default=LAB_IP)
    ap.add_argument("--rounds", type=int, default=COPY_ROUNDS)
    ap.add_argument("--runs", type=int, default=5, help="soak runs")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sw2-clear", action="store_true", help="the iperf-matrix session gave the all-clear (soak)")
    ap.add_argument("--reboot-ok", action="store_true")
    ap.add_argument("--all-clear", action="store_true", help="all-clear + owner YES (reboot)")
    a = ap.parse_args()
    DRY = a.dry_run
    guard(a.ip)
    p = a.phase
    if p == "reboot":
        if not (a.reboot_ok and a.all_clear):
            sys.exit("refused: reboot needs --reboot-ok and --all-clear (sw1 lan8 <-> sw2 lan7 link drops)")
        return sh(a.ip, "reboot")[0]
    if p == "preflight":
        preflight(a.ip)
    elif p.startswith("cpu1-"):
        return cpu1(a.ip, p[5:])
    elif p == "memtest":
        return memtest(a.ip)
    elif p == "copy":
        return copy(a.ip, a.rounds)
    elif p == "flood":
        return flood(a.ip)
    elif p == "soak":
        return soak(a.ip, a.runs, a.sw2_clear)
    elif p == "collect":
        return collect(a.ip)
    elif p == "single-cpu":
        preflight(a.ip)
        cpu1(a.ip, "off")
        rc = copy(a.ip, a.rounds)
        if rc == 0:
            rc = flood(a.ip)
        if rc == 0:
            cpu1(a.ip, "status")
        collect(a.ip)
        log(f"single-cpu result rc={rc} (0 = no panic, no corruption, no hang)")
        return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
