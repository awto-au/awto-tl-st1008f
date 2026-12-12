#!/usr/bin/env python3
"""Host test: openwrt_sysupgrade_ssh upload sequence (#237), no hardware. Log: tmp/logs/test_sysupgrade_upload.log."""
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import openwrt_sysupgrade_ssh as u  # noqa: E402

LOG = Path(__file__).resolve().parent.parent / "tmp/logs/test_sysupgrade_upload.log"
MD5 = "4a56575797f4e75564a99d8c44709e7f"
bad = 0


def check(name: str, ok: bool, info: str = "") -> None:
    global bad
    bad += not ok
    line = f"{'ok  ' if ok else 'FAIL'} {name}{': ' + info if info and not ok else ''}"
    print(line)
    with LOG.open("a") as fh:
        fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {line}\n")


def run(methods, md5s):
    """upload() with fake ssh: returns (result or exception text, event list)."""
    ev, sums = [], iter(md5s)
    u.clean_uploads = lambda ip, why: ev.append(("clean", why))
    u.ssh = lambda ip, cmd, *a, **k: (ev.append(("md5", cmd.split()[1])), f"{next(sums)}  x")[1]
    u.log = lambda msg: None
    try:
        return u.upload("192.0.2.1", MD5, methods), ev
    except SystemExit as e:
        return f"SystemExit {e}", ev


def push(path):
    raise subprocess.TimeoutExpired(["ssh"], 60)


def pull(path):
    pass


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    p = [u.upload_path(100, n) for n in (1, 2)] + [u.upload_path(101, 1)]
    check("temp names unique per attempt and run", len(set(p)) == 3 and all(x.startswith(u.UP_DIR) for x in p))

    # remote pattern: catches writers of any run (old name too), not the cleanup script's own sh -c line
    cmd = u.writers_cmd()
    pat = re.search(r"pgrep -f '([^']+)'", cmd)[1]
    for ln in ("ash -c cat > /tmp/f.bin", "sh -c cat > /tmp/sysup-4242-1.bin",
               "wget -q -O /tmp/sysup-4242-2.bin http://192.0.2.9:8008/f.bin"):
        check(f"pattern matches {ln!r}", bool(re.search(pat, ln)))
    check("pattern skips its own command line", not re.search(pat, "sh -c " + cmd))
    check("pattern skips sysupgrade itself", not re.search(pat, "sysupgrade /tmp/sysup-4242-1.bin"))

    r, ev = run([push, pull], [MD5])
    check("push timeout -> clean -> pull, new name", isinstance(r, str) and r.endswith("-2.bin") and
          [e[0] for e in ev] == ["clean", "clean", "md5"], f"{r} {ev}")
    r, ev = run([pull, pull], ["0" * 32, MD5])
    check("md5 mismatch -> clean -> retry with new name", r.endswith("-2.bin") and
          [e[0] for e in ev] == ["clean", "md5", "clean", "md5"] and ev[1][1] != ev[3][1], f"{r} {ev}")
    r, ev = run([push, pull], ["0" * 32])
    check("all fail -> SystemExit, cleaned after each", r.startswith("SystemExit") and
          [e[0] for e in ev] == ["clean", "clean", "md5", "clean"], f"{r} {ev}")
    r, ev = run([pull], [MD5])
    check("first try ok -> one clean only", r.endswith("-1.bin") and [e[0] for e in ev] == ["clean", "md5"], f"{r} {ev}")
    # --settle-reboot (slot_state + settle_reboot, fake clock, no hardware)
    check("slot_state good", u.slot_state("booted: b\nbootstate: good b, trial -\n") == ("b", True))
    check("slot_state trial", u.slot_state("booted: b\nbootstate: good a, trial b\n") == ("b", False))
    check("slot_state garbage", u.slot_state("") == ("?", False))
    now = [0.0]
    clock, pause = (lambda: now[0]), (lambda s: now.__setitem__(0, now[0] + s))
    calls = []
    def never_good(ip, cmd, *a, **k):
        calls.append(cmd)
        return "booted: b\nbootstate: good a, trial b\n"
    r = u.settle_reboot("x", run=never_good, clock=clock, pause=pause)
    check("never good -> rc 1, no reboot", r == 1 and not any("reboot" in c for c in calls) and now[0] > u.GOOD_S, f"{r} {calls}")
    # slot read-back (#245): mock ssh returns the device path, then the md5 of what dd would read
    import hashlib
    img = b"x" * 10000
    good = hashlib.md5(img).hexdigest()
    seen = []
    def fake(md5):
        def run(ip, cmd, cap=30, **k):
            seen.append((cmd, cap))
            return "/dev/mtd7\n" if cmd.startswith("echo") else f"{md5}  -\n"
        return run
    ok, got = u.readback_check("x", "b", len(img), good, run=fake(good))
    check("readback match", ok and got == good and "count=3 " in seen[1][0] and "head -c 10000" in seen[1][0] and "mtd" in seen[0][0], str(seen))
    ok, got = u.readback_check("x", "b", len(img), good, run=fake("0" * 32))
    check("readback mismatch -> not ok", not ok and got == "0" * 32)
    check("readback cap: 11.8 MB ~ 6 s, >= measured 3 s", 3 < u.readback_cap(11_797_168) < 9, str(u.readback_cap(11_797_168)))
    print("test_sysupgrade_upload:", "FAIL" if bad else "PASS")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
