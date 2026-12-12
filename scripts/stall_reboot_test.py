#!/usr/bin/env python3
"""stall_reboot_test — the switch reboots itself after a stall or a hung reboot (#237, docs/hardware.md#watchdog).

    ./dev.py stall-check --ip IP              # read-only: sysctls, hung-task knobs, WDT bootarg, K00 hook (any unit)
    ./dev.py stall-reboot-test panic          # bench sw2 only: echo c > sysrq-trigger -> panic=3 reboot
    ./dev.py stall-reboot-test hung-shutdown  # bench sw2 only: temp K02/K03 that ignore SIGTERM; WDT ends the reboot

- One run per call, no loops. Markers from the console daemon's log; boot_id, slot and checks over ssh.
- panic PASS: `Kernel panic`, then the stock banner, new boot_id, same booted slot.
- hung-shutdown PASS: the hook line, no `reboot: Restarting system` before the stock banner (procd kills each
  test K script after 15 + 10 s, so a reboot without the WDT finishes at ~50 s + the other K scripts).
  The test script and links are removed once the unit is back, also on FAIL.
- Log: tmp/logs/stall_reboot_test.log
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boards  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/stall_reboot_test.log"
CONSOLE = ROOT / "logs/serial/st1008-console.log"
SSH = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
CMD_S = 15         # one read-only ssh command: <1 s on the unit; 15 s names a stuck box
POLL_S = 0.2       # console log poll
PANIC_S = 7        # panic line -> stock banner: 5.25 s on sw2 (panic=3 + reset + stock start, 2026-12-12); x1.25
SHUT_MARK_S = 10   # `reboot` sent -> procd `- shutdown -`: <1 s measured in every console reboot; 10 s names a stuck ssh
# `- shutdown -` -> banner: K00 hook runs <1 s in; WDT_S 23 rounds up to 14 ticks of 1.754 s = 24.6 s; x1.25
HUNG_S = 33
# banner -> ssh answers: sw2 reboot to network ~50 s (openwrt_sysupgrade_ssh UP_S basis); x1.25
UP_S = 65
HANG = "/etc/init.d/st1008f-hang-test"
HANG_LINKS = ("/etc/rc.d/K02st1008f-hang-test", "/etc/rc.d/K03st1008f-hang-test")
WANT = {  # stall-check: path -> expected content
    "/proc/sys/kernel/panic": "3",
    "/proc/sys/kernel/panic_on_rcu_stall": "1",
    "/proc/sys/kernel/hung_task_panic": "1",
    "/proc/sys/kernel/hung_task_timeout_secs": "120",
    "/proc/sys/kernel/hung_task_check_interval_secs": "10",
    "/sys/module/watchdog/parameters/stop_on_reboot": "0",
}


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def ssh(ip: str, cmd: str, cap: float = CMD_S) -> str:
    r = subprocess.run([*SSH, f"root@{ip}", cmd], capture_output=True, text=True, timeout=cap)
    if r.returncode:
        raise RuntimeError(f"ssh {cmd[:50]!r}: rc {r.returncode} {r.stderr.strip()[:200]}")
    return r.stdout


def stall_check(ip: str) -> int:
    out = ssh(ip, "for f in " + " ".join(WANT) + "; do echo \"$f=$(cat $f 2>&1)\"; done; "
                  "ls /etc/rc.d/K00st1008f-shutdown-wdt; ubus call system watchdog | tr -d ' \\n\\t'; echo")
    got = dict(ln.split("=", 1) for ln in out.splitlines() if ln.startswith("/") and "=" in ln)
    bad = [f"{k}={got.get(k)!r} (want {v})" for k, v in WANT.items() if got.get(k) != v]
    if "K00st1008f-shutdown-wdt" not in out:
        bad.append("K00 shutdown hook missing")
    if '"status":"running"' not in out:
        bad.append("procd watchdog not running")
    log(f"stall-check {ip}: {'PASS' if not bad else 'FAIL ' + '; '.join(bad)}")
    return 1 if bad else 0


class Console:
    """New lines of the daemon's console log from the moment of construction."""

    def __init__(self) -> None:
        self.fh = CONSOLE.open("rb")
        self.fh.seek(0, 2)
        self.buf = b""
        self.pending: list[bytes] = []  # lines read but not yet looked at: the next expect() starts with them

    def expect(self, pattern: str, cap: float, what: str, bad: str | None = None) -> tuple[str | None, list[str]]:
        """(matching line or None on timeout, lines seen). A `bad` match returns at once."""
        t0, seen = time.monotonic(), []
        while time.monotonic() - t0 < cap:
            self.buf += self.fh.read()
            *lines, self.buf = self.buf.split(b"\n")
            self.pending += lines
            while self.pending:
                ln = self.pending.pop(0).decode("latin-1").rstrip("\r")
                seen.append(ln)
                if re.search(pattern, ln) or (bad and re.search(bad, ln)):
                    log(f"  console +{time.monotonic() - t0:.1f} s ({what}): {ln.strip()[:120]}")
                    return ln, seen
            time.sleep(POLL_S)
        log(f"  TIMEOUT {cap} s waiting for {what}")
        return None, seen


def boot_id(ip: str) -> str:
    return ssh(ip, "cat /proc/sys/kernel/random/boot_id").strip()


def wait_up(ip: str, old: str) -> str | None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < UP_S:
        try:
            new = boot_id(ip)
            if new != old:
                log(f"  ssh back after {time.monotonic() - t0:.0f} s (from the banner)")
                return new
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
        time.sleep(1)  # one probe a second; each probe is bounded by ConnectTimeout 5 s
    log(f"  TIMEOUT {UP_S} s: {ip} not back on ssh")
    return None


def slot(ip: str) -> str:
    return re.search(r"booted: (\w)", ssh(ip, "st1008f-slot")).group(1)


def test_panic(ip: str) -> int:
    b0, s0 = boot_id(ip), slot(ip)
    con = Console()
    log(f"panic: {ip} boot {b0[:8]} slot {s0}: echo c > /proc/sysrq-trigger (detached, 1 s)")
    subprocess.run([*SSH, f"root@{ip}", "(sleep 1; echo c > /proc/sysrq-trigger) </dev/null >/dev/null 2>&1 &"],
                   capture_output=True, timeout=CMD_S)
    hit, _ = con.expect(r"Kernel panic - not syncing", SHUT_MARK_S, "panic line")
    if not hit:
        return 1
    hit, _ = con.expect(r"U-Boot 2011\.12", PANIC_S, "stock banner after panic=3")
    b1 = wait_up(ip, b0) if hit else None
    if not b1:
        return 1
    s1 = slot(ip)
    ok = s1 == s0
    log(f"panic: {'PASS' if ok else 'FAIL'}: rebooted by itself, slot {s0} -> {s1}")
    return 0 if ok else 1


def test_hung_shutdown(ip: str) -> int:
    b0 = boot_id(ip)
    ssh(ip, f"printf '#!/bin/sh /etc/rc.common\\n# #237 test: ignores SIGTERM, procd kills it after 25 s\\n"
            f"shutdown() {{\\n\\ttrap \"\" TERM\\n\\tsleep 60\\n}}\\n' > {HANG} && chmod 755 {HANG} && "
            + " && ".join(f"ln -sf ../init.d/st1008f-hang-test {lk}" for lk in HANG_LINKS) + " && sync")
    log(f"hung-shutdown: {ip} boot {b0[:8]}: test K02/K03 installed; reboot")
    rc = 1
    try:
        con = Console()
        subprocess.run([*SSH, f"root@{ip}", "(sleep 1; reboot) </dev/null >/dev/null 2>&1 &"],
                       capture_output=True, timeout=CMD_S)
        hit, _ = con.expect(r"procd: - shutdown -", SHUT_MARK_S, "procd shutdown")
        if not hit:
            return 1
        t0 = time.monotonic()
        hit, seen = con.expect(r"U-Boot 2011\.12", HUNG_S, "stock banner (watchdog reset)",
                               bad=r"reboot: Restarting system")
        dt = time.monotonic() - t0
        hook = [ln for ln in seen if "st1008f-shutdown-wdt" in ln]
        clean = [ln for ln in seen if "reboot: Restarting system" in ln]
        log(f"  hook: {hook[0].strip()[:120] if hook else 'NOT SEEN'}")
        ok = bool(hit) and not clean and "U-Boot" in hit and bool(hook)
        log(f"hung-shutdown: {'PASS' if ok else 'FAIL'}: banner {dt:.1f} s after `- shutdown -`"
            f"{', clean restart line seen' if clean else ''}")
        rc = 0 if ok else 1
        if not hit or clean:  # the reboot is still running: wait for its banner before cleaning up
            con.expect(r"U-Boot 2011\.12", 90, "banner of the slow reboot")  # 2 x 25 s test K + ~15 s rest; x1.4
    finally:
        if wait_up(ip, b0):
            ssh(ip, f"rm -f {HANG} {' '.join(HANG_LINKS)}; sync")
            log("  test K script removed")
        else:
            log(f"  CLEANUP PENDING: remove {HANG} and {HANG_LINKS} on {ip} by hand")
            rc = 1
    return rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("mode", choices=["verify", "panic", "hung-shutdown"])
    ap.add_argument("--ip", help="verify only (any unit); the tests always use the bench sw2")
    a = ap.parse_args()
    if a.mode == "verify":
        return stall_check(a.ip or boards.BENCH_IP)
    if boards.BENCH_UNIT != "sw2" or a.ip not in (None, boards.SW2_IP):
        log("REFUSED: tests run on the bench sw2 only (owner 2026-12-12, #237)")
        return 5
    return {"panic": test_panic, "hung-shutdown": test_hung_shutdown}[a.mode](boards.SW2_IP)


if __name__ == "__main__":
    sys.exit(main())
