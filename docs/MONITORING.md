# Monitoring: 1 s trends in Prometheus + Grafana on lizard

- Owner 2026-10-14: every lab device polled at 1 s for full trends (temperatures, ports). Netdata on TrueNAS retired 2026-12-07; replaced 2026-12-09 on lizard (house Prometheus/Grafana stack, awto-terminal `scripts/lizard_monitor.py`).
- Host: registry `lizard-eno1` ([ip-registry.toml](../../awto-terminal/network/ip-registry.toml)); ssh alias `lizard` (user `claudia`, passwordless sudo). Configs: [lizard/](../lizard/).

## Pieces (all systemd, enabled at boot, `Restart=on-failure`)

| Where | What | Port |
|---|---|---|
| lizard | `awto-st1008f-snmp-exporter` (snmp_exporter, module `ifx`) | 127.0.0.1:9117 |
| lizard | `awto-st1008f-statsd-exporter` (statsd_exporter 0.31.0, TCP in from the two switches only) | 0.0.0.0:8125, 127.0.0.1:9102 |
| lizard | `prometheus` (house instance), jobs `st1008f_snmp` + `st1008f_sensors`, 1 s | 9090 |
| lizard | `grafana-server`, dashboard "st1008f switches (1 s)" (uid `st1008f`) | 3000 |
| switches | `snmpd` (ifXTable), `st1008f-metricsd` (statsd gauges) | 161/udp |

- **View:** `http://<lizard>:3000/d/st1008f` (IP from the registry; LAN only, `IPAddressAllow=192.168.25.0/24`).
- Ports, traffic: SNMP v2c every 1 s, ifXTable columns only (ifName, ifHC{In,Out}Octets, ifHC{In,Out}UcastPkts, ifHighSpeed); exporter timeout 800 ms, no retries. Same walk for sw1 and sw2.
- Sensors: `st1008f-metricsd` pushes statsd gauges over TCP every 1 s: SoC (`cpu_thermal`), per SFP `temp_mC`/`vcc_mV`/`bias_mA`/`tx_uW`/`rx_uW`, copper PHY temperature (`smbussfpp*`), `load1`. Mapped to `st1008f_hwmon_*{node,sensor}` and `st1008f_load1{node}` ([mapping](../lizard/st1008f-statsd-mapping.yml)); gauges expire 15 s after the last push.
- Community: `omada.snmp_community` in `~/.config/awto/secrets.yaml`; rendered into `/etc/awto-st1008f/snmp.yml` (root, mode 600, read by the exporter via `LoadCredential`). Never in the repo.
- Logs: remote syslog to lizard ([SYSLOG.md](SYSLOG.md)).

## Retention and disk

- Prometheus args (`/etc/default/prometheus`): `--storage.tsdb.retention.time=90d --storage.tsdb.retention.size=20GB`; the 20 GB cap is shared with the house LAN data (60 s jobs). Memory cap `MemoryMax=2G` on the unit.
- Our 1 s series: 2 units x (~60 SNMP + ~30 sensor) series.

## Flows

- `./dev.py openwrt-metrics [--ip A.B.C.D] [--conf-only]`: install/refresh `st1008f-metricsd`, write `/etc/st1008f-metrics.conf` (HOST = lizard IP read from the registry, PORT 8125), enable, start. `--conf-only` = lab unit: no file copies, no reboot. Shipped in every image, off until the conf exists.
- Collector side (`scripts/lizard_metrics.py install|status|verify`): pushes [lizard/](../lizard/) configs, community, `statsd_exporter` binary (sha256-pinned), target file from `boards.HOSTNAMES`, adds `scrape_config_files` to `/etc/prometheus/prometheus.yml`, reloads Prometheus. Re-run after changing anything in `lizard/`. Log `tmp/logs/lizard_metrics.log`.
- Tests: `python -m unittest scripts/test_lizard_metrics.py`.
- `awto-terminal` `lizard_monitor.py install` re-renders `/etc/prometheus/prometheus.yml`: re-run `lizard_metrics.py install` afterwards (restores the include line).

## Cost on the switch (sw2, 2026-10-14, OpenWrt main 0ad1348, CPU 1000 MHz; same daemons)

| Collector | CPU per 1 s period |
|---|---|
| `snmpd` serving one ifXTable bulk walk (216 OIDs) | 43 ms |
| `st1008f-metricsd` (6 hwmon on sw2, nc + sleep forks) | 32 ms |
| `prometheus-node-exporter-lua`, all collectors (rejected) | 473 ms per scrape |
| same, hwmon + thermal only (rejected) | 292 ms per scrape |

- Total ~7.5 % of one VPE; userspace, so it runs on the VPE the NAT softirq leaves idle (#65).
- Never poll faster than 1 s; sw1 gets nothing heavier than ifXTable.

## Later

- sw2 SNMP pass helper subtrees (ENTITY-SENSOR etc., #210 work): add a module + walk in [st1008f-snmp.yml](../lizard/st1008f-snmp.yml) for sw2 only, then `lizard_metrics.py install`.
- Other devices (US-48, UNVR): house 60 s jobs only.
- The house `snmp` job (60 s, module `if_mib`, community `public_v2`) also lists sw1/sw2 mgmt IPs; it walks full IF-MIB. Owner call whether to drop them from `targets/snmp.json`.
