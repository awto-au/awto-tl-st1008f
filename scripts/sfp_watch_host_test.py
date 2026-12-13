#!/usr/bin/env python3
"""sfp_watch_host_test: shared/sfp-watch/sfp_watch.h on the host, scripted ticks (#200).

- Compiles the shared header with a tiny stdin-driven harness (gcc, ~1 s), runs scenarios, checks the events.
- Same file the Linux patch 300-73 and U-Boot `rtk sfpwatch` include.
Log: tmp/logs/sfp_watch_host_test.log
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "tmp/sfp_watch_host_test"
LOG = ROOT / "tmp/logs/sfp_watch_host_test.log"
GCC_TIMEOUT_S = 60  # gcc on a 150-line header ~1 s; stall rule = 60 s no output

TYPES = "#include <stdint.h>\n#include <stdbool.h>\ntypedef uint32_t u32;\ntypedef uint64_t u64;\n"
MAIN = r"""
#include <stdio.h>
#include "sfp_watch.h"
int main(void)
{
	struct sfpw_state w = {0};
	struct sfpw_in in = {0};
	unsigned now, adm, car, ph, pok, rx;
	unsigned long long pk;
	char cmd[16];

	while (scanf("%15s", cmd) == 1) {
		if (cmd[0] == 'M') {	/* module changed */
			scanf("%u", &now);
			sfpw_module_changed(&w, now);
			continue;
		}
		scanf("%u %u %u %u %u %u %llu", &now, &adm, &car, &ph, &pok, &rx, &pk);
		in.now_ms = now; in.admin_up = adm; in.carrier = car; in.has_phy = ph;
		in.phy_ok = (int)pok - 1; in.rx_uw = (int)rx - 1; in.rx_packets = pk;
		printf("%d %u %u\n", sfpw_step(&w, &in), w.cres, w.n_reset_a + w.n_reset_b + w.n_reset_c);
	}
	return 0;
}
"""
NONE, A, B, C, GIVE = 0, 1, 2, 3, 4


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    line = f"[{time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {msg}"
    print(line)
    with LOG.open("a") as f:
        f.write(line + "\n")


class Port:
    """Feeds ticks to the harness and returns the events."""

    def __init__(self, exe: Path) -> None:
        self.exe, self.t, self.lines = exe, 0, []

    def tick(self, secs=1, *, adm=1, car=0, phy=0, pok=-1, rx=-1, pk=0) -> None:
        """rx >= 0: a DDM sample on every 5th tick (SFPW_B_PERIOD_MS), the others carry none."""
        for i in range(secs):
            self.t += 1000
            fresh = rx if (rx >= 0 and self.t % 5000 == 0) else -1
            self.lines.append(f"T {self.t} {adm} {car} {phy} {pok + 1} {fresh + 1} {pk}")

    def module_changed(self) -> None:
        self.lines.append(f"M {self.t}")

    def run(self) -> list[tuple[int, int, int]]:
        r = subprocess.run([str(self.exe)], input="\n".join(self.lines) + "\n", capture_output=True, text=True, timeout=10)
        return [tuple(map(int, ln.split())) for ln in r.stdout.splitlines()]


def events(res) -> list[tuple[int, int]]:
    """(tick index starting at 1, event) for every non-NONE result."""
    return [(i + 1, e[0]) for i, e in enumerate(res) if e[0]]


def build() -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "linux").mkdir(exist_ok=True)
    (WORK / "linux/types.h").write_text(TYPES)
    (WORK / "main.c").write_text(MAIN)
    exe = WORK / "t"
    r = subprocess.run(["gcc", "-Wall", "-Wextra", "-Werror", "-I", str(WORK), "-I", str(ROOT / "shared/sfp-watch"),
                        str(WORK / "main.c"), "-o", str(exe)], capture_output=True, text=True, timeout=GCC_TIMEOUT_S)
    if r.returncode:
        log("gcc failed:\n" + r.stderr)
        sys.exit(1)
    return exe


def main() -> int:
    exe = build()
    fails = 0

    def check(name: str, got, want) -> None:
        nonlocal fails
        ok = got == want
        fails += not ok
        log(f"{'PASS' if ok else 'FAIL'} {name}" + ("" if ok else f": got {got}, want {want}"))

    # healthy ports: nothing fires
    p = Port(exe)
    p.tick(300, car=1, phy=1, pok=1, pk=0)
    check("healthy copper, idle: no event in 300 s", events(p.run()), [])

    p = Port(exe)
    for i in range(300):
        p.tick(1, car=1, pk=i * 5)
    check("healthy fibre with traffic: no event", events(p.run()), [])

    p = Port(exe)
    p.tick(300, car=0, rx=0)
    check("empty cage / dark fibre (rx 0 uW): no event", events(p.run()), [])

    # (a) PHY unreadable with carrier up
    p = Port(exe)
    p.tick(10, car=1, phy=1, pok=1, pk=0)
    p.tick(5, car=1, phy=1, pok=0, pk=0)
    check("(a) fires on the 3rd failed probe, 3 s after the first", events(p.run()), [(10 + 3, A)])

    p = Port(exe)
    p.tick(10, car=1, phy=1, pok=1, pk=0)
    p.tick(2, car=1, phy=1, pok=0)
    p.tick(1, car=1, phy=1, pok=1)
    p.tick(2, car=1, phy=1, pok=0)
    check("(a) 2 failures, a good probe, 2 failures: no event", events(p.run()), [])

    p = Port(exe)
    p.tick(5, car=1, phy=1, pok=0)
    check("(a) never-seen PHY (no physeen): no event", events(p.run()), [])

    p = Port(exe)
    p.tick(10, car=1, phy=1, pok=1, pk=0)
    for i in range(10):
        p.tick(1, car=1, phy=1, pok=0, pk=100 + i)
    check("(a) unreadable but rx flowing: no reset", events(p.run()), [])

    # (b) light, no carrier
    p = Port(exe)
    p.tick(20, car=0, rx=500)
    check("(b) third 5 s sample with light fires", events(p.run()), [(15, B)])

    p = Port(exe)
    p.tick(30, car=0, phy=1, rx=500)
    check("(b) module PHY attached: not a (b) case", events(p.run()), [])

    p = Port(exe)
    p.tick(60, car=0, rx=4)
    check("(b) below 5 uW: no event", events(p.run()), [])

    # (b) back-off: a dead far end. light, never a carrier; spacing doubles, then give-up
    p = Port(exe)
    p.tick(300, car=0, rx=500)
    ev = events(p.run())
    check("(b) dead far end: resets A..", [e for _, e in ev], [B, B, B, B, GIVE])
    gaps = [ev[i + 1][0] - ev[i][0] for i in range(3)]
    check("(b) dead far end: spacing grows (2nd >= 15 s, 3rd >= 30 s, 4th >= 60 s)",
          (gaps[0] >= 15, gaps[1] >= 30, gaps[2] >= 60), (True, True, True))
    check("(b) gave up exactly once", sum(1 for _, e in ev if e == GIVE), 1)

    # carrier returns and holds: count clears and watching resumes
    p = Port(exe)
    p.tick(15, car=0, rx=500)
    p.tick(20, car=1, pk=0)       # carrier back for 20 s >= SFPW_CLEAR_MS (15 s)
    p.tick(1, car=0)
    res = p.run()
    check("hold: carrier held 20 s clears the reset count", res[-1][1], 0)

    p = Port(exe)
    p.tick(15, car=0, rx=500)
    p.tick(5, car=1, pk=0)        # flap shorter than the hold: count stays
    p.tick(1, car=0)
    check("hold: carrier 5 s only keeps the reset count", p.run()[-1][1], 1)

    # (c) active port goes silent: window 1 after carrier up is settle time, window 2 decides
    def steady(p, n, pk0=0, step=2):
        pk = pk0
        for _ in range(n):
            pk += step
            p.tick(1, car=1, pk=pk)
        return pk

    p = Port(exe)
    pk = steady(p, 130)
    p.tick(12, car=1, pk=pk)
    check("(c) steady 2 min, then 10 s silent: fires on the 10th silent tick", events(p.run()), [(130 + 10, C)])

    p = Port(exe)
    pk = steady(p, 130)
    p.tick(9, car=1, pk=pk)
    p.tick(1, car=1, pk=pk + 1)
    p.tick(9, car=1, pk=pk + 1)
    check("(c) a packet at second 9: no event", events(p.run()), [])

    p = Port(exe)
    pk = 0
    for i in range(240):
        pk += 1 if i % 3 == 0 else 0     # 0.33 pps: below 1 pps, not active
        p.tick(1, car=1, pk=pk)
    p.tick(30, car=1, pk=pk)
    check("(c) idle port (< 1 pps): no event", events(p.run()), [])

    p = Port(exe)
    pk = steady(p, 50)
    p.tick(100, car=1, pk=pk)
    check("(c) busy first minute (link-up churn) then quiet: no event", events(p.run()), [])

    p = Port(exe)
    pk = steady(p, 100)
    p.tick(100, car=1, pk=pk)
    check("(c) busy only until second 100 (window 1 never active): no event", events(p.run()), [])

    p = Port(exe)
    p.tick(1, car=1, pk=0)
    p.tick(2, car=1, pk=100)           # link-up burst: 100 packets in 2 s, then nothing
    p.tick(200, car=1, pk=100)
    check("(c) link-up burst then quiet: no event", events(p.run()), [])

    p = Port(exe)
    pk = steady(p, 130)
    p.tick(4, car=1, pk=pk)
    p.tick(8, car=1, pk=pk + 1)
    p.tick(14, car=1, pk=pk + 1)
    check("(c) 1 pkt then silent again: fires 10 s after the last packet", events(p.run()), [(130 + 4 + 1 + 10, C)])

    # clearing
    p = Port(exe)
    p.tick(10, car=1, phy=1, pok=1)
    p.tick(2, car=1, phy=1, pok=0)
    p.tick(1, adm=0, car=0)
    p.tick(2, car=1, phy=1, pok=0)
    check("admin down clears the counters (a needs 3 new probes)", events(p.run()), [])
    p = Port(exe)
    p.tick(10, car=1, phy=1, pok=1)
    p.module_changed()
    p.tick(10, car=1, phy=1, pok=0)
    check("module change forgets PHY-seen: unreadable PHY of a new module is no (a)", events(p.run()), [])

    # give-up in (a): persistent unreadable with no rx
    p = Port(exe)
    p.tick(10, car=1, phy=1, pok=1)
    p.tick(120, car=1, phy=1, pok=0)
    ev = [e for _, e in events(p.run())]
    check("(a) persistent: 4 resets then one give-up", ev, [A, A, A, A, GIVE])

    log(f"{'FAIL' if fails else 'OK'}: {fails} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
