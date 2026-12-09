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
- Sensors: `st1008f-metricsd` pushes statsd gauges over TCP every 2 s (from the optics snapshot, below): SoC (`cpu_thermal`), per SFP `temp_mC`/`vcc_mV`/`bias_mA`/`tx_uW`/`rx_uW`, copper PHY temperature (`smbussfpp*`), `load1`. Mapped to `st1008f_hwmon_*{node,sensor}` and `st1008f_load1{node}` ([mapping](../lizard/st1008f-statsd-mapping.yml)); gauges expire 15 s after the last push.
- Community: `omada.snmp_community` in `~/.config/awto/secrets.yaml`; rendered into `/etc/awto-st1008f/snmp.yml` (root, mode 600, read by the exporter via `LoadCredential`). Never in the repo.
- Logs: remote syslog to lizard ([SYSLOG.md](SYSLOG.md)).

## Retention and disk

- Prometheus args (`/etc/default/prometheus`): `--storage.tsdb.retention.time=90d --storage.tsdb.retention.size=20GB`; the 20 GB cap is shared with the house LAN data (60 s jobs). Memory cap `MemoryMax=2G` on the unit.
- Our 1 s series: 2 units x (~60 SNMP + ~30 sensor) series.

## Flows

- `./dev.py openwrt-metrics [--ip A.B.C.D] [--conf-only]`: install/refresh `st1008f-metricsd` and `st1008f-optics`, write `/etc/st1008f-metrics.conf` (HOST = lizard IP read from the registry, PORT 8125), enable, start. `--conf-only` = lab unit: no file copies, no reboot. Shipped in every image, off until the conf exists.
- Collector side (`scripts/lizard_metrics.py install|status|verify`): pushes [lizard/](../lizard/) configs, community, `statsd_exporter` binary (sha256-pinned), target file from `boards.HOSTNAMES`, adds `scrape_config_files` to `/etc/prometheus/prometheus.yml`, reloads Prometheus. Re-run after changing anything in `lizard/`. Log `tmp/logs/lizard_metrics.log`.
- Tests: `python -m unittest scripts/test_lizard_metrics.py`.
- `awto-terminal` `lizard_monitor.py install` re-renders `/etc/prometheus/prometheus.yml`: re-run `lizard_metrics.py install` afterwards (restores the include line).

## Cost on the switch (sw2, 2026-10-14, OpenWrt main 0ad1348, CPU 1000 MHz; same daemons)

| Collector | CPU per 1 s period |
|---|---|
| `snmpd` serving one ifXTable bulk walk (216 OIDs) | 43 ms |
| `st1008f-metricsd` (6 hwmon on sw2, nc + sleep forks; before the optics snapshot) | 32 ms |
| `prometheus-node-exporter-lua`, all collectors (rejected) | 473 ms per scrape |
| same, hwmon + thermal only (rejected) | 292 ms per scrape |

## Optics snapshot (#79)

- `st1008f-optics` (procd, always on, `START=98`) is the only reader of hwmon sensors and SFP identity (`ethtool -m`). `st1008f-metricsd` and `st1008f-snmp-pass` read its files; neither touches hwmon or forks `ethtool -m`.
- Files in `/var/run/st1008f-optics/` (tmpfs, atomic rename): `snap` = `# <uptime s>` then `<hwmon name> <attr> <value>` lines (temp1/in0/curr1/power1/power2); `ident.lanN` = `vendor|pn|sn`, refreshed every 600 s (300 passes).
- Period 2 s: one pass over the hwmon inputs, plus `sleep 1`; the snapshot is rewritten every pass.
- Slow dirs: a hwmon dir whose input read takes >= 30 ms (timed with `/proc/uptime`, 10 ms resolution, on pass 0 and every identity pass) is re-read every 5th pass (10 s); other passes reuse its last value (snapshot format unchanged, staleness = header time). 10 s: PHY temperature/voltage move over tens of seconds, and it stays under the 15 s gauge expiry. sw2 timing, 2026-12-09, shell reads: `sfp_p*` and `cpu_thermal` 0-10 ms, `smbussfpp311` 120 ms, `smbussfpp411` 60 ms per input set; the PHY dirs are the only slow ones.
- `sfp-hwmon` reads one 22-byte A2h block per module per 1 s and serves every attribute from it (`300-65`, rc6l; was one I2C transfer per attribute).
- Pass wall time (sw2, rc6k vs rc6l, 9 hwmon dirs, `scripts/hwmon_pass_time.py` on the box, 2026-12-09, optics/metrics/snmp pollers running): `*_input` median 0.51 s -> 0.45 s; all attributes median 1.69 s -> 1.49 s. An `sfp_*` dir cold-reads in 20-30 ms either way (fork-bound); the pass is dominated by the copper-module PHY hwmon dirs `smbussfpp311` (~0.30 s per input set) and `smbussfpp411` (~0.07 s), MDIO over SMBus (not changed by 300-65).
- Stale = snapshot older than 6 s (3 x period) or missing: metricsd withholds sensor gauges, snmp-pass serves the chassis row only; each logs one line per episode (`logread`).
- Cost (sw2, bench unit, rc6k 1000 MHz, 30 s idle window, `scripts/optics_cpu_bench.py`, 2026-12-09): metricsd 3.07 ticks/s before (1 s period, reads hwmon itself); after metricsd 1.43 + reader 1.87 ticks/s at 2 s. Gain is one reader instead of one per consumer, not CPU.
- Slow-dir cadence (same bench, 2026-12-09, 30 s idle window): reader 1.67 -> 1.53-1.63 ticks/s (noise-level; run-to-run spread ~0.1). The PHY cost is SMBus wait, not CPU; the gain is ~180 ms less wall time in 4 of 5 passes (reader sleeps sooner, no change to CPU).
- One full SNMP walk (10 roots, table TTL 5 s, same bench, 2026-12-09): 2.1 s CPU with the Rust helper (snmpd 1.24 s, helpers 0.87 s of which `bridge fdb show` ~0.4 s kernel ASIC dump). Shell-to-Rust comparison: #79. Detail: [SNMP-MIB-COMPARE.md](SNMP-MIB-COMPARE.md#measured-on-sw2-rc6k-2026-12-09-bench-idle-apart-from-lan4-traffic).

- Total ~7.5 % of one VPE; userspace, so it runs on the VPE the NAT softirq leaves idle (#65).
- Never poll faster than 1 s; sw1 gets nothing heavier than ifXTable.

## Later

- sw2 SNMP pass helper subtrees (ENTITY-SENSOR etc., #210 work): add a module + walk in [st1008f-snmp.yml](../lizard/st1008f-snmp.yml) for sw2 only, then `lizard_metrics.py install`.
- Other devices (US-48, UNVR): house 60 s jobs only.
- The house `snmp` job (60 s, module `if_mib`, community `public_v2`) also lists sw1/sw2 mgmt IPs; it walks full IF-MIB. Owner call whether to drop them from `targets/snmp.json`.
