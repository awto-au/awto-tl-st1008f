#!/usr/bin/env python3
"""lizard_metrics: deploy / check the 1 s switch metrics collector on lizard (docs/MONITORING.md).

  install   push lizard/ configs, community file (mode 600, from secrets), statsd_exporter binary, reload Prometheus
  status    services + Prometheus targets up
  verify    both switches have fresh SNMP rates + sensor gauges in Prometheus
Log: tmp/logs/lizard_metrics.log. Sudo on lizard needed for install.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from boards import HOSTNAMES  # noqa: E402
from syslog_sink import SINK_SSH, sink_ip  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tmp/logs/lizard_metrics.log"
SRC = ROOT / "lizard"
STATSD_VER = "0.31.0"
STATSD_SHA256 = "5ecc9ef3f2ff3b0dc6e4b7f67a147b414ab2c296c5ec60f91424979b45e9a614"
SSH = ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes"]
SSH_S = 60  # file push / systemctl on a LAN box < 5 s; x12 (daemon-reload on a busy box)
HTTP_S = 5  # Prometheus instant query on the LAN < 0.2 s
PROM_PORT = 9090
# local file -> (lizard path, mode)
FILES = {
    "st1008f-statsd-mapping.yml": ("/etc/awto-st1008f/statsd-mapping.yml", "644"),
    "awto-st1008f-snmp-exporter.service": ("/etc/systemd/system/awto-st1008f-snmp-exporter.service", "644"),
    "awto-st1008f-statsd-exporter.service": ("/etc/systemd/system/awto-st1008f-statsd-exporter.service", "644"),
    "prometheus-st1008f.yml": ("/etc/prometheus/scrape.d/st1008f.yml", "644"),
    "st1008f-dashboard.json": ("/var/lib/grafana/dashboards/st1008f.json", "644"),
}
INCLUDE = "scrape_config_files: ['/etc/prometheus/scrape.d/*.yml']"


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def lizard(cmd: str, data: bytes | None = None) -> str:
    r = subprocess.run([*SSH, SINK_SSH, cmd], input=data, capture_output=True, timeout=SSH_S)
    if r.returncode:
        raise SystemExit(f"FAIL ssh {SINK_SSH} {cmd[:60]!r}: rc {r.returncode} {r.stderr.decode(errors='replace').strip()[:200]}")
    return r.stdout.decode(errors="replace")


def put(data: bytes, dest: str, mode: str) -> None:
    lizard(f"sudo install -D -m {mode} /dev/stdin {dest}", data)


def render_targets(ips: dict[str, str] = HOSTNAMES) -> str:
    """Prometheus file_sd JSON for the switches; `ips` maps IP -> box name."""
    return json.dumps([{"targets": [ip], "labels": {"name": f"{box}-mgmt", "box": box}}
                       for ip, box in sorted(ips.items())], indent=1) + "\n"


def render_snmp(template: str, comm: str) -> str:
    return template.replace("@COMMUNITY@", json.dumps(comm))


def community() -> str:
    import yaml
    return yaml.safe_load(Path("~/.config/awto/secrets.yaml").expanduser().read_text())["omada"]["snmp_community"]


def statsd_binary() -> bytes:
    d = ROOT / "tmp/statsd_exporter"
    d.mkdir(parents=True, exist_ok=True)
    tgz = d / f"statsd_exporter-{STATSD_VER}.linux-amd64.tar.gz"
    if not tgz.exists():
        subprocess.run(["gh", "release", "download", f"v{STATSD_VER}", "-R", "prometheus/statsd_exporter",
                        "-p", tgz.name, "-D", str(d)], check=True, timeout=120)  # ~10 MB download
    if hashlib.sha256(tgz.read_bytes()).hexdigest() != STATSD_SHA256:
        raise SystemExit(f"FAIL sha256 mismatch {tgz}")
    subprocess.run(["tar", "xzf", str(tgz), "-C", str(d)], check=True, timeout=30)
    return (d / f"statsd_exporter-{STATSD_VER}.linux-amd64/statsd_exporter").read_bytes()


def install() -> int:
    for src, (dest, mode) in FILES.items():
        put((SRC / src).read_bytes(), dest, mode)
    put(render_snmp((SRC / "st1008f-snmp.yml").read_text(), community()).encode(), "/etc/awto-st1008f/snmp.yml", "600")
    put(statsd_binary(), "/usr/local/bin/statsd_exporter", "755")
    put(render_targets().encode(), "/etc/prometheus/targets/st1008f-snmp.json", "644")
    lizard(f"grep -q scrape_config_files /etc/prometheus/prometheus.yml || "
           f"sudo sed -i '1i {INCLUDE}' /etc/prometheus/prometheus.yml")
    lizard("sudo promtool check config /etc/prometheus/prometheus.yml >/dev/null 2>&1 || "
           "! command -v promtool >/dev/null")
    lizard("sudo systemctl daemon-reload && sudo systemctl enable --now awto-st1008f-snmp-exporter awto-st1008f-statsd-exporter "
           "&& sudo systemctl restart awto-st1008f-snmp-exporter awto-st1008f-statsd-exporter && sudo systemctl reload prometheus")
    log("PASS: install done (verify next)")
    return 0


def prom(query: str) -> list[dict]:
    url = f"http://{sink_ip()}:{PROM_PORT}/api/v1/query?" + urllib.parse.urlencode({"query": query})
    with urllib.request.urlopen(url, timeout=HTTP_S) as r:
        return parse_result(json.load(r))


def parse_result(doc: dict) -> list[dict]:
    if doc.get("status") != "success":
        raise SystemExit(f"FAIL prometheus: {doc}")
    return [{**s["metric"], "value": float(s["value"][1])} for s in doc["data"]["result"]]


def boxes_with(rows: list[dict], key: str = "box") -> set[str]:
    return {r[key] for r in rows if key in r}


def status() -> int:
    log(lizard("systemctl is-active awto-st1008f-snmp-exporter awto-st1008f-statsd-exporter prometheus grafana-server").replace("\n", " "))
    for r in prom('up{job=~"st1008f_.*"}'):
        log(f"up {r.get('job')} {r.get('instance')} = {int(r['value'])}")
    return 0


def verify() -> int:
    want = set(HOSTNAMES.values())
    rate = boxes_with(prom('rate(ifHCInOctets{job="st1008f_snmp",ifName=~"lan.*"}[10s])'))
    temp = {n.replace("_", "-") for n in boxes_with(prom("st1008f_hwmon_temp_millicelsius"), "node")}
    ok = want <= rate and want <= temp
    log(f"{'PASS' if ok else 'FAIL'}: port rates {sorted(rate)}; sensors {sorted(temp)}; want {sorted(want)}")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["install", "status", "verify"])
    return {"install": install, "status": status, "verify": verify}[ap.parse_args().cmd]()


if __name__ == "__main__":
    sys.exit(main())
