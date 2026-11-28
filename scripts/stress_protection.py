"""Fail-closed stress policy and snapshot evaluator, without hardware I/O.

Units are hwmon units: millidegrees C and millivolts. Case and PHY limits
are separate thermal domains, tied to a reviewed per-switch inventory.
"""
from __future__ import annotations
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path


class Unsafe(RuntimeError):
    """A latched reason to stop; automatic restart is never permitted."""


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True)
class Module:
    port: str
    case_sensor: str
    phy_sensor: str | None
    case_stop_mc: int
    phy_stop_mc: int | None
    vcc_min_mv: int
    vcc_max_mv: int
    source: str
    case_min_mc: int = 0


@dataclass(frozen=True)
class Policy:
    target: str
    modules: tuple[Module, ...]
    stale_s: float = 5
    frozen_s: float = 60
    carrier_grace_s: float = 3

    @classmethod
    def load(cls, path: str | Path):
        data = json.loads(Path(path).read_text())
        if set(data) - {"target", "modules", "stale_s", "frozen_s", "carrier_grace_s"}:
            raise ValueError("unknown policy fields")
        modules = tuple(Module(**m) for m in data["modules"])
        if not modules or len({m.port for m in modules}) != len(modules):
            raise ValueError("policy needs unique modules")
        sensors = []
        for m in modules:
            if not re.fullmatch(r"lan[1-8]", m.port) or m.case_sensor != "sfp_p" + m.port[3:]:
                raise ValueError("case sensor must match cage/port")
            if not m.source or not -40000 <= m.case_min_mc < m.case_stop_mc <= 125000:
                raise ValueError("document a valid case stop limit")
            if m.phy_sensor is not None:
                if not re.fullmatch(r"[a-zA-Z0-9_]+", m.phy_sensor) or not m.phy_stop_mc or not 0 < m.phy_stop_mc <= 125000:
                    raise ValueError("document a separate PHY limit")
                sensors.append(m.phy_sensor)
            elif m.phy_stop_mc is not None:
                raise ValueError("PHY limit without PHY sensor")
            if not 3000 <= m.vcc_min_mv < m.vcc_max_mv <= 3600:
                raise ValueError("invalid supply range")
            sensors.append(m.case_sensor)
        if len(sensors) != len(set(sensors)):
            raise ValueError("ambiguous sensor mapping")
        policy = cls(data["target"], modules, **{k: data[k] for k in ("stale_s", "frozen_s", "carrier_grace_s") if k in data})
        if not all(number(v) is not None and 0 < v <= cap for v, cap in
                   ((policy.stale_s, 5), (policy.frozen_s, 60), (policy.carrier_grace_s, 3))):
            raise ValueError("watchdog limits may only be tightened")
        return policy


def temp_limit(fields: dict, cap: int) -> tuple[float, list[str]]:
    """Bad EEPROM values never raise/disable the documented policy cap."""
    limits, rejected = [cap], []
    warn, crit = number(fields.get("temp1_max")), number(fields.get("temp1_crit"))
    for name, val in (("temp1_max", warn), ("temp1_crit", crit)):
        if val is not None and 0 < val <= 125000 and not (name == "temp1_max" and crit is not None and val > crit):
            limits.append(val)
        elif name in fields:
            rejected.append(name)
    return min(limits), rejected


class Guard:
    def __init__(self, policy: Policy, started: float, pair: tuple[str, str] | None = None):
        self.policy, self.started, self.pair = policy, started, pair
        self.last_at = self.last_up = self.boot = None
        self.ready = False
        self.failure = self.last_snapshot = None
        self.unchanged = {}
        self.carrier_bad_since = None
        self.link_required = False
        self.rejected = set()
        self.inventory = None

    def trip(self, reason: str):
        if self.failure is None:
            self.failure = reason + "; stop load, leave test ports down; modules remain powered: physical module removal required before retry"
        raise Unsafe(self.failure)

    def tick(self, now: float):
        if self.failure:
            raise Unsafe(self.failure)
        if now - (self.last_at if self.last_at is not None else self.started) >= self.policy.stale_s:
            self.trip("telemetry missing/stale (including an incomplete snapshot)")

    def feed(self, snapshot: dict, now: float):
        self.tick(now)
        self.last_snapshot = snapshot
        up = number(snapshot.get("up"))
        if up is None or not snapshot.get("boot") or (self.boot is not None and snapshot["boot"] != self.boot):
            self.trip("missing/changed boot identity")
        if self.last_up is not None and up <= self.last_up:
            self.trip("repeated/backwards switch uptime")
        self.boot, self.last_up = snapshot["boot"], up
        sensors = snapshot.get("sensors", {})
        if "cpu_thermal" not in sensors:
            self.trip("SoC temperature sensor missing")
        if self.inventory is not None and set(sensors) != self.inventory:
            self.trip(f"sensor inventory changed: was {sorted(self.inventory)}, now {sorted(sensors)}")
        expected = {m.case_sensor for m in self.policy.modules}
        expected.update(m.phy_sensor for m in self.policy.modules if m.phy_sensor)
        unknown = {n for n in sensors if n.startswith(("sfp_", "smbussfp"))} - expected
        if unknown:
            self.trip(f"unreviewed module sensors: {sorted(unknown)}")
        for m in self.policy.modules:
            for name, cap in ((m.case_sensor, m.case_stop_mc), (m.phy_sensor, m.phy_stop_mc)):
                if name is None:
                    continue
                fields = sensors.get(name, {})
                temp = number(fields.get("temp1_input"))
                if temp is None or not -40000 <= temp <= 125000:
                    self.trip(f"{m.port}/{name}: temperature sensor absent or invalid")
                limit, bad = temp_limit(fields, cap)
                self.rejected.update((name, k) for k in bad)
                low = m.case_min_mc if name == m.case_sensor else -40000
                for k in ("temp1_min", "temp1_lcrit"):
                    if k in fields:
                        threshold = number(fields[k])
                        if threshold is not None and -40000 <= threshold < limit:
                            low = max(low, threshold)
                        else:
                            self.rejected.add((name, k))
                if not low <= temp < limit or any(k in fields and number(fields[k]) != 0 for k in
                                                 ("temp1_max_alarm", "temp1_crit_alarm", "temp1_fault")):
                    self.trip(f"{m.port}/{name}: temperature {temp:g} mC, stop {limit:g} mC or sensor alarm")
                previous, since = self.unchanged.get(name, (temp, now))
                if previous != temp:
                    since = now
                self.unchanged[name] = (temp, since)
                if now - since >= self.policy.frozen_s:
                    self.trip(f"{m.port}/{name}: frozen temperature {temp:g} mC for {now - since:g} s (freshness cannot be established)")
            fields = sensors.get(m.case_sensor, {})
            voltage = number(fields.get("in0_input"))
            lo, hi = m.vcc_min_mv, m.vcc_max_mv
            for lower, upper in (("in0_min", "in0_max"), ("in0_lcrit", "in0_crit")):
                vl, vh = number(fields.get(lower)), number(fields.get(upper))
                if vl is not None and vh is not None and 3000 <= vl < vh <= 3600:
                    lo, hi = max(lo, vl), min(hi, vh)
                elif lower in fields or upper in fields:
                    self.rejected.add((m.case_sensor, lower + "/" + upper))
            if voltage is None or not lo <= voltage <= hi or any(k in fields and number(fields[k]) != 0 for k in
                       ("in0_min_alarm", "in0_max_alarm", "in0_lcrit_alarm", "in0_crit_alarm")):
                self.trip(f"{m.port}: supply {voltage} mV outside {lo}..{hi} mV or sensor alarm (DDM, not a calibrated rail measurement)")
        for name, fields in sensors.items():
            if name in expected or "temp1_input" not in fields:
                continue
            temp = number(fields["temp1_input"])
            limits = [number(fields.get(k)) for k in ("temp1_max", "temp1_crit")]
            limits = [x for x in limits if x is not None and 0 < x <= 125000]
            if temp is None or not limits or temp >= min(limits):
                self.trip(f"{name}: invalid/unrated or over-limit board temperature")
        if self.pair:
            ports = snapshot.get("ports", {})
            for port in self.pair:
                if ports.get(port, {}).get("carrier") not in (0, 1) or ports[port].get("admin") not in (0, 1):
                    self.trip(f"{port}: missing/invalid carrier or administrative state")
            a, b = (ports[p] for p in self.pair)
            bad = a["carrier"] != b["carrier"] or any(p["carrier"] and not p["admin"] for p in (a, b))
            bad |= self.link_required and not all(p["carrier"] and p["admin"] for p in (a, b))
            if bad:
                if self.carrier_bad_since is None:
                    self.carrier_bad_since = now
                if now - self.carrier_bad_since >= self.policy.carrier_grace_s:
                    self.trip(f"inconsistent/lost loop carrier: {ports}")
            else:
                self.carrier_bad_since = None
        self.last_at, self.ready = now, True
        self.inventory = set(sensors)


class SnapshotParser:
    """Only a complete BEGIN..END frame can refresh the watchdog."""
    def __init__(self):
        self.frame = None

    def line(self, line: str):
        words = line.strip().split()
        if not words:
            return None
        if words[0] == "BEGIN" and len(words) == 3:
            if self.frame is not None:
                raise ValueError("truncated snapshot")
            self.frame = {"boot": words[1], "up": words[2], "sensors": {}, "ports": {}}
        elif words[0] == "H" and self.frame is not None and len(words) >= 2:
            if words[1] in self.frame["sensors"]:
                raise ValueError("duplicate sensor name")
            self.frame["sensors"][words[1]] = dict(item.split("=", 1) for item in words[2:])
        elif words[0] == "P" and self.frame is not None and len(words) == 4:
            if words[1] in self.frame["ports"]:
                raise ValueError("duplicate port")
            self.frame["ports"][words[1]] = {"admin": int(words[2]), "carrier": int(words[3])}
        elif words == ["END"] and self.frame is not None:
            result, self.frame = self.frame, None
            return result
        else:
            raise ValueError("malformed sensor snapshot")
        return None


def check_fast_voltage(line: str, policy: Policy) -> bool:
    """Check absolute DIP values and complete per-second minima/maxima.

    The C sampler's empty-window sentinels and missing cages are faults.
    """
    if line.startswith("DIP "):
        try:
            words = line.split()
            module = next(m for m in policy.modules if "p" + m.port[3:] == words[2])
            voltage = int(words[3].removeprefix("mv="))
            if not module.vcc_min_mv <= voltage <= module.vcc_max_mv:
                raise Unsafe(f"{module.port} fast Vcc dip {voltage} mV outside rating")
        except (StopIteration, IndexError, ValueError) as ex:
            raise Unsafe(f"invalid/unmapped voltage dip: {line}") from ex
        return False
    if not line.startswith("S "):
        return False
    try:
        fields = dict(item.split("=", 1) for item in line.split()[1:])
        if int(fields["n"]) <= 0:
            raise ValueError("no sweeps")
        for m in policy.modules:
            lo, hi, changes = map(int, fields["p" + m.port[3:]].split("/"))
            if not m.vcc_min_mv <= lo <= hi <= m.vcc_max_mv or changes < 0:
                raise ValueError(f"{m.port} fast Vcc {lo}..{hi} mV outside {m.vcc_min_mv}..{m.vcc_max_mv}")
    except (ValueError, KeyError) as ex:
        raise Unsafe(f"invalid/unsafe fast voltage summary: {ex}") from ex
    return True
