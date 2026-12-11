# Remote syslog (#115)

- Owner 2026-12-09: switch logs go to lizard so a reboot no longer loses them.
- Sink host/IP: registry `lizard-eno1` ([ip-registry.toml](../../awto-terminal/network/ip-registry.toml)); ssh alias `lizard` (user `claudia`, passwordless sudo).

## Receiver (lizard, set up 2026-12-09)

- rsyslog 8.2604, existing house receiver `/etc/rsyslog.d/20-remote-receiver.conf` (UDP + TCP 514, other LAN devices go to `/var/log/remote/<ip>/`). Copy in [lizard/](../lizard/).
- Our senders (`192.168.25.48`, `.56`) match an `if` in that ruleset and go to a daily file, then `stop`:
  - `/var/log/awto-syslog/<sender IP>/<YYYY>-<MM>-<DD>.log`, root-only (0640/0750): read with `sudo`.
  - Sender IP, not hostname. Date = lizard local clock (AEST), not the switch clock.
- Disk cap: [lizard/awto-syslog.logrotate](../lizard/awto-syslog.logrotate) drops a day file over 50 MB (`size 50M`, `rotate 0`); [lizard/awto-syslog.tmpfiles](../lizard/awto-syslog.tmpfiles) deletes files older than 30 d (`systemd-tmpfiles-clean.timer`). Worst case 2 senders x 30 d x 50 MB.
- Firewall: none active on lizard (firewalld off, iptables INPUT ACCEPT); nothing to open. If one is enabled, allow 514/udp (+tcp) from `192.168.25.0/24` only.
- Rebuild (needs sudo on lizard): install `20-remote-receiver.conf` to `/etc/rsyslog.d/`, `awto-syslog.logrotate` to `/etc/logrotate.d/awto-syslog`, `awto-syslog.tmpfiles` to `/etc/tmpfiles.d/awto-syslog.conf`; `systemd-tmpfiles --create`, `rsyslogd -N1`, `systemctl restart rsyslog`.

- Rule lost once: 2026-12-10 13:45 the awto-terminal `lizard_monitor.py` redeploy overwrote `20-remote-receiver.conf` with the house copy; sw1/sw2 logs then landed in `/var/log/remote/<ip>/` (no data lost) until restored 2026-12-11 23:27. Source of truth for the deploy now carries the rule: awto-terminal `hosts/lizard/files/monitoring/rsyslog-remote.conf` (19ba7de). Check: `logger -t syslog-path-test x` on a unit, then grep the day file.
- Switch syslog timestamps are UTC (no TZ set): 11 h behind lizard's AEDT stamps.

## Senders

- `./dev.py openwrt-syslog [--ip A.B.C.D]`: `system.@system[0].log_ip=<lizard>`, `log_port=514`, `log_proto=udp`, `uci commit system`, `log` restart, test line (re-sent each second until it lands), PASS when the token is in the sink file (read over ssh).
- `./dev.py syslog-fetch [--ip A.B.C.D]`: copy day files to `tmp/syslog/<ip>/`; `scripts/syslog_summary.py` reads them.
- Set on sw1 (`.48`) and sw2 (`.56`) 2026-12-09, both PASS. Config survives sysupgrade; a `sysupgrade -n` install needs the flow again.
- Not covered: U-Boot and the kernel before `logd` starts (serial console on the bench unit).
- Tests: `python -m unittest scripts/test_syslog_sink.py`.

## Runtime log gate (#231)

- `./dev.py check-runtime-log [--ip A.B.C.D ...]` = `scripts/runtime_log_check.py`; default unit = bench unit. Log `tmp/logs/runtime_log_check.log`.
- Source: `logread` + `dmesg -r` over ssh, read-only (BusyBox dmesg has no `-l`; `-r` gives `<N>` levels). Sink files carry no severity, so they are not used.
- Gated line: severity warn/err/crit/alert/emerg, or a DENY word from `boot_log_check.py`. Info lines without a DENY word pass.
- Allowlist `scripts/runtime_log_allowlist.txt`, section `[runtime]`: regex fullmatch on `<facility>.<severity> <tag>: <message>` (kernel timestamp and `[pid]` stripped). Entry without `known #NN` / `benign #NN` is refused at load.
  - `known` = open defect, printed every run (not suppressed); `benign` = reviewed harmless.
  - Not listed: err+ or DENY word = ERROR, else UNKNOWN.
- Exit: 0 clean, 1 UNKNOWN, 2 ERROR, 3 unit unreachable (3 ssh tries, 5 s connect cap each, 5 s pause; a rebooting unit is not waited for).
- dmesg lines already in logread are not counted twice.
- Gates the flows (owner 2026-12-11): at the end of `ramload` (openwrt image or `--then openwrt*`) and `openwrt-sysupgrade-ssh`, exit 1/2 becomes the flow's exit code (max with the boot check); exit 3 only prints a warning.
- Tests: `python -m unittest scripts/test_runtime_log_check.py`.
