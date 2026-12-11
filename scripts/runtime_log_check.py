#!/usr/bin/env python3
"""runtime_log_check — strict allowlist gate on a running unit's logread + dmesg (companion to boot_log_check).

- Pulls `logread` and `dmesg -r` over ssh (read-only; BusyBox dmesg has no -l).
- A line is gated if severity is warn or worse (warn/err/crit/alert/emerg) OR it matches the boot DENY words.
- Gated lines must match an entry in scripts/runtime_log_allowlist.txt (section `[runtime]`, regex fullmatch on
  `<facility>.<severity> <tag>: <message>`, kernel timestamp and `[pid]` stripped).
  Every entry carries `known #NN` (open defect, still printed) or `benign #NN` (reviewed, harmless).
- Not listed: severity err+ or DENY word = ERROR, otherwise UNKNOWN. Info lines without a DENY word are not gated.
- dmesg lines already seen in logread are not counted twice.
- Exit 0 = clean (known/benign only), 1 = UNKNOWN, 2 = ERROR, 3 = unit unreachable (3 ssh tries).
- Sink files (tmp/syslog/<ip>/) carry no severity, so they are not used here.
Log: tmp/logs/runtime_log_check.log
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boot_log_check import DENY, ROOT  # noqa: E402

LOG = ROOT / "tmp/logs/runtime_log_check.log"
DEFAULT_ALLOW = ROOT / "scripts/runtime_log_allowlist.txt"
SSH = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
SSH_TRIES = 3     # a rebooting unit (another flow) answers within ~30 s; 3 x (5 s connect + 5 s pause) covers a blip, not a reboot
SSH_PAUSE_S = 5   # one ConnectTimeout between tries
SSH_CAP_S = 20    # logread+dmesg of ~3000 lines measured ~2 s on the LAN; x10
SEVS = ["emerg", "alert", "crit", "err", "warn", "notice", "info", "debug"]
GATE_MAX = SEVS.index("warn")
LOGREAD = re.compile(r"^\w{3} \w{3} +\d+ [\d:]{8} \d{4} (\w+)\.(\w+) ([^\s:]+?)(?:\[\d+\])?: ?(.*)$")
DMESG = re.compile(r"^<(\d+)>\[ *[\d.]+\] ?(.*)$")
KTS = re.compile(r"^\[ *\d+\.\d+\] ?")


def log(msg: str) -> None:
    print(msg)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(msg + "\n")


def load_allow(path: Path) -> list[tuple[re.Pattern, str, str]]:
    """`regex  # reason known #NN | benign #NN`; section header `[runtime]`. Entries without an issue are refused."""
    out = []
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.rstrip()
        if not line or line.lstrip().startswith("#") or line.strip() == "[runtime]":
            continue
        pat, _, reason = line.partition("  # ")
        m = re.search(r"\b(known|benign) #\d+", reason)
        if not m:
            raise SystemExit(f"{path}:{n}: entry needs '  # reason known #NN' or 'benign #NN'")
        out.append((re.compile(pat.strip()), reason, m.group(1)))
    return out


def parse(text: str, kernel_only: bool = False) -> list[tuple[int, str]]:
    """-> [(severity index, normalised line)] from logread output or `dmesg -r` output (kernel_only)."""
    res = []
    for raw in text.splitlines():
        if kernel_only:
            m = DMESG.match(raw)
            if m:
                res.append((int(m.group(1)) & 7, f"kern.{SEVS[int(m.group(1)) & 7]} kernel: {m.group(2).rstrip()}"))
            continue
        m = LOGREAD.match(raw)
        if not m or m.group(2) not in SEVS:
            continue
        fac, sev, tag, msg = m.groups()
        res.append((SEVS.index(sev), f"{fac}.{sev} {tag}: {KTS.sub('', msg).rstrip()}"))
    return res


def classify(entries, allow):
    """-> (ok count, known Counter, benign Counter, unknown Counter, error Counter), keyed by (norm line)."""
    ok, known, benign, unknown, errors = 0, Counter(), Counter(), Counter(), Counter()
    for sev, line in entries:
        denied = bool(DENY.search(line.split(": ", 1)[-1]))
        if sev > GATE_MAX and not denied:
            ok += 1
            continue
        hit = next((k for p, _, k in allow if p.fullmatch(line)), None)
        if hit == "known":
            known[line] += 1
        elif hit == "benign":
            benign[line] += 1
        else:
            (errors if sev <= SEVS.index("err") or denied else unknown)[line] += 1
    return ok, known, benign, unknown, errors


def fetch(ip: str) -> tuple[str, str]:
    """logread + dmesg -r over ssh; 3 tries, each capped; SystemExit(3) when unreachable."""
    last = ""
    for i in range(1, SSH_TRIES + 1):
        try:
            r = subprocess.run([*SSH, f"root@{ip}", "logread; echo ===DMESG===; dmesg -r"],
                               capture_output=True, text=True, errors="replace", timeout=SSH_CAP_S)
            if r.returncode == 0 and "===DMESG===" in r.stdout:
                a, _, b = r.stdout.partition("===DMESG===\n")
                return a, b
            last = f"rc {r.returncode} {r.stderr.strip()[:120]}"
        except subprocess.TimeoutExpired:
            last = f"timeout {SSH_CAP_S} s"
        log(f"  ssh {ip} try {i}/{SSH_TRIES} failed: {last}")
        if i < SSH_TRIES:
            time.sleep(SSH_PAUSE_S)
    log(f"=== {ip}: UNREACHABLE after {SSH_TRIES} tries ({last}); runtime log not checked")
    raise SystemExit(3)


def check_unit(ip: str, allow, show_ok: bool = False) -> int:
    lr, dm = fetch(ip)
    ents = parse(lr)
    seen = {line.split(": ", 1)[-1] for _, line in ents if line.startswith("kern.")}
    ents += [(s, l) for s, l in parse(dm, kernel_only=True) if l.split(": ", 1)[-1] not in seen]
    ok, known, benign, unknown, errors = classify(ents, allow)
    log(f"--- {ip}: {len(ents)} lines, ok(info) {ok}, benign {sum(benign.values())}, known {sum(known.values())}, "
        f"UNKNOWN {sum(unknown.values())}, ERROR {sum(errors.values())}")
    folded = Counter()  # known lines print once per shape (digits folded): sfpwatch counters repeat dozens of times
    for line, n in known.items():
        folded[re.sub(r"(?<!\w)\d+", "#", line)] += n
    for title, c in (("ERROR  ", errors), ("UNKNOWN", unknown), ("known  ", folded)):
        for line, n in sorted(c.items()):
            log(f"  {title} x{n:<3} {line}")
    if show_ok:
        for line, n in sorted(benign.items()):
            log(f"  benign  x{n:<3} {line}")
    return 2 if errors else 1 if unknown else 0


def gate_rc(rc: int) -> int:
    """Flow exit code from a check result: 1 UNKNOWN / 2 ERROR fail the flow (same codes as boot_log_check); 3 unreachable only warns."""
    return rc if rc in (1, 2) else 0


def report(ip: str) -> int:
    """End of ramload/sysupgrade flows (owner 2026-12-11: fails the flow): print + log, return the flow rc via gate_rc."""
    try:
        r = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--ip", ip],
                           capture_output=True, text=True, timeout=SSH_TRIES * (SSH_CAP_S + SSH_PAUSE_S) + 10)  # worst case all tries time out
        sys.stdout.write(r.stdout)
        rc = r.returncode
    except Exception as e:  # noqa: BLE001
        print(f"runtime_log_check {ip} skipped: {e}")
        rc = 3
    name = {0: "CLEAN", 1: "UNKNOWN", 2: "ERRORS", 3: "unreachable (warning only)"}.get(rc, f"rc {rc}")
    print(f"runtime_log_check {ip} exit {rc} ({name})")
    return gate_rc(rc)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ip", action="append", help="unit IP (repeatable)")
    ap.add_argument("--allow", type=Path, default=DEFAULT_ALLOW)
    ap.add_argument("--show-ok", action="store_true", help="also list benign lines")
    a = ap.parse_args()
    if not a.ip:
        from boards import BENCH_IP
        a.ip = [BENCH_IP]
    allow = load_allow(a.allow)
    log(f"=== {time.strftime('%Y-%m-%dT%H:%M:%S%z')} runtime log check: {', '.join(a.ip)}")
    worst = 0
    for ip in a.ip:
        try:
            worst = max(worst, check_unit(ip, allow, a.show_ok))
        except SystemExit as e:
            worst = max(worst, int(e.code or 0)) if isinstance(e.code, int) else 3
    log(f"=== result: {['CLEAN', 'UNKNOWN lines', 'ERRORS', 'UNREACHABLE'][worst]}")
    return worst


if __name__ == "__main__":
    sys.exit(main())
