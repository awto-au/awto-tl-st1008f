#!/usr/bin/env python3
"""Host test: ramload exit-code classification (no hardware). Log: tmp/logs/test_ramload_rc.log."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import st1008_ramload as r  # noqa: E402

CASES = [
    (None, 0, "ok"), (0, 0, "ok"), (1, 1, "boot_log_check UNKNOWN"), (2, 2, "boot_log_check ERRORS"),
    ("TIMEOUT 10s waiting for x", r.RC_CONSOLE_TIMEOUT, "console-timeout"),
    ("FAIL during x: 'Oops' seen", r.RC_CONSOLE_FAIL, "console-fail-marker"),
    ("NOT READY: ssh root@1.2.3.4", r.RC_NET_NOT_READY, "net-not-ready"),
    ("FAIL: bridge STP not enabled", r.RC_OTHER, "other"),
    ("relay off failed", r.RC_OTHER, "other"),
]


def main() -> int:
    bad = 0
    for code, rc, kind in CASES:
        got = r.exit_rc(code)
        if got != (rc, kind):
            print(f"FAIL {code!r}: got {got}, want {(rc, kind)}")
            bad += 1
    print("test_ramload_rc:", "FAIL" if bad else f"PASS ({len(CASES)} cases)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
