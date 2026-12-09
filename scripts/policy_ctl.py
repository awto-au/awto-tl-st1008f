"""policy_ctl: drive `st1008f-policy` (on-box, #209) from host tests. Tests that need a class open call `classes_off()`.

- `classes_off(sw, names)`: context manager; `st1008f-policy off <class>` for each class that is on, `on` again on exit
  (also on exception). No-op when the tool is absent (older image).
- `state(sw)`: {class: state} from `st1008f-policy list`. `sw` = callable(cmd) -> stdout (e.g. nat_bench.sw).
"""
from __future__ import annotations

from contextlib import contextmanager

TOOL = "/usr/sbin/st1008f-policy"


def parse_list(out: str) -> dict[str, dict[str, str]]:
    rows = {}
    for ln in out.splitlines():
        f = ln.split()
        if len(f) >= 5 and not ln.startswith(("#", "CLASS")):
            rows[f[0]] = {"family": f[1], "mechanism": f[2], "state": f[3], "in_hw": f[4], "hits": " ".join(f[5:])}
    return rows


def state(sw) -> dict[str, dict[str, str]]:
    return parse_list(sw(f"[ -x {TOOL} ] && {TOOL} list; true"))


@contextmanager
def classes_off(sw, names):
    was_on = [n for n, r in state(sw).items() if n in names and r["state"] == "on"]
    for n in was_on:
        sw(f"{TOOL} off {n}")
    try:
        yield was_on
    finally:
        for n in was_on:
            sw(f"{TOOL} on {n}")
