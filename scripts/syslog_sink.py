"""Shared bits for the lizard syslog sink (#115, docs/SYSLOG.md): registry lookup, day-file path, token check."""

from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT.parent / "awto-terminal/network/ip-registry.toml"  # house IPs live only there
SINK_NAME = "lizard-eno1"
SINK_SSH = "lizard"          # ssh alias (user claudia, passwordless sudo)
SINK_DIR = "/var/log/awto-syslog"
PORT, PROTO = 514, "udp"
SSH = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
SSH_S = 20  # one ssh + sudo cat/grep on a LAN box < 2 s; x10


def sink_ip(registry: Path = REGISTRY) -> str:
    for h in tomllib.loads(registry.read_text())["host"]:
        if h.get("name") == SINK_NAME:
            return h["ip"]
    raise SystemExit(f"{SINK_NAME} not in {registry}")


def day_file(sender_ip: str, day: str) -> str:
    return f"{SINK_DIR}/{sender_ip}/{day}.log"


def token_in(text: str, token: str) -> bool:
    return token in text


def sink(cmd: str, ok: tuple = (0,)) -> str:
    r = subprocess.run([*SSH, SINK_SSH, cmd], capture_output=True, text=True, timeout=SSH_S)
    if r.returncode not in ok:
        raise SystemExit(f"FAIL ssh {SINK_SSH} {cmd[:60]!r}: rc {r.returncode} {r.stderr.strip()[:200]}")
    return r.stdout
