#!/usr/bin/env python3
"""dev.py — canonical entry point for awto-tl-st1008f (awto dev.py convention).

AI agents: run `./dev.py describe` for machine-readable JSON help.
Humans: run `./dev.py --help`.

All output is timestamped in LOCAL time and mirrored to ./tmp/logs/dev.log.

TP-Link TL-ST1008F v2 (Realtek RTL9303, MIPS 34Kc BE, 8x SFP+). Every hardware
flow goes through here so it is scripted, not hand-typed: power, console, RAM
loads, builds, log checks.

Console model: scripts/switch_console_daemon.py is the ONLY owner of the UART
(unix socket + logs/serial/st1008-console.log). After any power cut it must
be restarted (PL2303 RX stalls) — `power-cycle` and `ramload` do that for you.
Hazard: light ONE cage only (cage loop, #19); no flash-write commands, ever.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROJECT = "awto-tl-st1008f"
REPO = Path(__file__).resolve().parent
TMP = REPO / "tmp"
LOGS = TMP / "logs"
LOG = LOGS / "dev.log"
SCRIPTS = REPO / "scripts"
CONSOLE_LOG = REPO / "logs/serial/st1008-console.log"
sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
from boards import BENCH_CONSOLE  # noqa: E402
CONSOLE_DEV = BENCH_CONSOLE
SOCK = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "tio-st1008.daemon.sock"


def _stamp() -> str:
    return datetime.now().astimezone().strftime("%H:%M:%S.%f%z")  # local zone incl. DST


def log(msg: str, level: str = "INFO") -> None:
    line = f"{_stamp()}  {level:<5} [dev.py] {msg}"
    sys.stderr.write(line + "\n")
    sys.stderr.flush()
    try:
        LOGS.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


COMMANDS: dict[str, dict] = {}


def command(summary: str, *, args: str = "", kind: str = "action"):
    """Registry: drives dispatch, --help and describe, so they cannot drift."""
    def deco(fn):
        COMMANDS[fn.__name__.replace("cmd_", "").replace("_", "-")] = {
            "summary": summary, "args": args, "kind": kind, "fn": fn}
        return fn
    return deco


def _script(rel: str, extra: list[str], sudo: bool = False) -> int:
    p = SCRIPTS / rel
    if not p.exists():
        log(f"scripts/{rel} not found", "ERROR")
        return 1
    cmd = (["sudo", "-n"] if sudo else []) + [sys.executable, str(p), *extra]
    log("run: " + " ".join(cmd))
    rc = subprocess.call(cmd, cwd=REPO, env={**os.environ, "AWTO_VIA_DEVPY": "1"})
    log(f"rc={rc}: scripts/{rel}", "INFO" if rc == 0 else "ERROR")
    return rc


# ---- hardware: power, console, RAM loads ---------------------------------
@command("RAM-load and run an image from stock U-Boot, then check the boot log",
         args="uboot-mainline|openwrt|openwrt-ours|openwrt-ours-6.18|openwrt-ours-6.18-debug|mainline-kernel|stock [--cage N] [--no-cycle] [--no-network] [--then IMG] [--linux-console-baud N] [--verbose-console] [--procd-watch]",
         kind="hardware")
def cmd_ramload(extra: list[str]) -> int:
    return _script("st1008_ramload.py", extra)


@command("boot an image from RAM through our U-Boot's power-up network window (UDP ESC, TFTP, bootm): no UART (#80)",
         args="IMAGE [--ip A.B.C.D] [--reboot ssh|relay|none] [--turbo PROFILE] [--bootargs ARGS] [--no-check] [--dry-run]",
         kind="hardware")
def cmd_netboot(extra: list[str]) -> int:
    return _script("uboot_netboot.py", extra)


@command("repeat OpenWrt RAM boots on sw2; classify each as held / reset (+ uptime) / setup fail (#166)",
         args="[--runs N] [--hold S] [--image IMG] [--bootargs ARGS] [--verbose-console] [--procd-watch] [--stop-on-reset] [--tag T]",
         kind="hardware")
def cmd_debug_soak(extra: list[str]) -> int:
    return _script("debug_soak.py", extra)


@command("get to a caught stock U-Boot prompt with networking on (power-cycle + catch)",
         args="[--cage N]", kind="hardware")
def cmd_stock(extra: list[str]) -> int:
    return _script("st1008_ramload.py", ["stock", *extra])


@command("relay control; `off`/`on` only — use `stock` for a full safe cycle",
         args="on|off", kind="hardware")
def cmd_power(extra: list[str]) -> int:
    if extra[:1] not in (["on"], ["off"]):
        log("usage: ./dev.py power on|off", "ERROR")
        return 2
    return _script("switch_power.py", extra)


@command("start/restart the console daemon (UART owner)", kind="hardware")
def cmd_console_restart(_extra: list[str]) -> int:
    subprocess.call(["pkill", "-f", "scripts/switch_console_daemon.py"])
    out = (LOGS / "switch_console_daemon.out").open("a")
    subprocess.Popen([sys.executable, str(SCRIPTS / "switch_console_daemon.py"), "--dev", CONSOLE_DEV,
                      "--baud", "115200", "--policy", "pass"], cwd=REPO, stdout=out,
                     stderr=subprocess.STDOUT, start_new_session=True)
    log("console daemon started")
    return 0


@command("send one line to the switch console and print the reply",
         args='"<text>" [--secs N]', kind="hardware")
def cmd_send(extra: list[str]) -> int:
    return _script("switch_console.py", ["send", *extra])


@command("SFP ID EEPROM / DDM from stock U-Boot", args="probe | dump --dev N | ddm --dev N --intf 0 --sda N",
         kind="hardware")
def cmd_sfp(extra: list[str]) -> int:
    return _script("st1008_sfp_ddm.py", extra)


@command("host-side broadcast-storm watcher with relay kill", args="[--duration S] [--abs-pps N]",
         kind="hardware")
def cmd_storm_watch(extra: list[str]) -> int:
    return _script("storm_watch.py", extra)


@command("on-board checks at the mainline U-Boot prompt (timer, bdinfo, dm, drivers)",
         args="[check ...]  (default: all; run `ramload uboot-mainline` first)", kind="check")
def cmd_uboot_test(extra: list[str]) -> int:
    return _script("uboot_mainline_test.py", extra)


@command("SPI-NOR read A/B under the mainline kernel: PIO vs mmio dirmap, md5 + MB/s (#61)",
         args="[--part firmware] [--modes 0,2,1]  (run `ramload mainline-kernel` first)", kind="check")
def cmd_spi_dirmap_test(extra: list[str]) -> int:
    return _script("spi_dirmap_test.py", extra)


@command("on-chip SRAM vs DDR ns per access under the mainline kernel, cached + uncached (#103)",
         args="[--reps 3]  (run `ramload mainline-kernel` first)", kind="check")
def cmd_sram_bench(extra: list[str]) -> int:
    return _script("sram_bench.py", extra)


@command("SPI-NOR window quad read test at our prompt: SFCR2 -> 0x6B / 0xEB, whole-chip CRC vs Dual I/O, restore (#61)",
         args="[quad-out-6b] [quad-io-eb]  (run `ramload uboot-mainline` first)", kind="check")
def cmd_spi_quad_test(extra: list[str]) -> int:
    return _script("spi_quad_test.py", extra)


@command("live links + cage loops from our U-Boot (`rtk linkcheck`): lasers off, one at a time, frame probe (#97)",
         args="[--boot] [--noprobe]  (exit 0 OK, 3 MULTI, 4 LOOP)", kind="hardware")
def cmd_linkcheck(extra: list[str]) -> int:
    return _script("linkcheck.py", extra)


@command("console UART baud ladder (self-restoring; board ends at 115200)",
         args="[divisor ...]  (default 47 24 12 6 5 4 3 2 1; mainline prompt)", kind="check")
def cmd_serial_speed(extra: list[str]) -> int:
    return _script("serial_speed_test.py", extra)


@command("CPU PLL experiment: set e208/e210 from SRAM, decode, measure real rate via sleep (#38)",
         args="<e210> <e208> [e208 ...] [--relock 0|1]  (ladder; values: scripts/clock_calc.py cpu <MHz>)", kind="hardware")
def cmd_cpu_clock(extra: list[str]) -> int:
    return _script("cpu_clock_step.py", extra)


@command("DDR3 clock experiment: self-refresh + MEM PLL + DTRs from SRAM; crc32/highmem verify (#39)",
         args="<MHz> [MHz ...] [--nosr]  (stock bins; e.g. 600 650; mainline prompt)", kind="hardware")
def cmd_mem_clock(extra: list[str]) -> int:
    return _script("mem_clock_step.py", extra)


@command("repeat-rate of one clock step over N power cycles at our RAM U-Boot: cpu | mem (650) | fast (#101); "
         "--session DOMAIN = binary-search sweep stock..max in one powered session (CLAUDE.md Speed sweeps)",
         args="cpu|mem|fast [--n 20] [--from-flash] | --session cpu|ddr|lx|sram [--lo MHz] [--hi MHz] [--step MHz]",
         kind="hardware")
def cmd_clocks_cycle(extra: list[str]) -> int:
    return _script("clocks_cycle.py", extra)


@command("fastest stable setting per domain on sw2: midpoint bisection, one quick test per point (docs/FASTEST-SETTINGS.md)",
         args="--list | [--domain switch-core|lx-arb|cpu|ddr|sram] [--dry-run] | --combine | --discover | --write-doc",
         kind="hardware")
def cmd_fastest_search(extra: list[str]) -> int:
    return _script("fastest_search.py", extra)


@command("short load test of one settings string + old-options re-test matrix on sw2 (docs/FASTEST-SETTINGS.md)",
         args="--picks|--settings S [--no-boot] [--options all|retest|name,..] [--core MHz] | --list | --dry-run", kind="hardware")
def cmd_load_test(extra: list[str]) -> int:
    return _script("load_test.py", extra)


@command("per-DQ read-tap retrain at a DDR bin from probe sweeps, then a real set + crc32 (#48)",
         args="--mhz M [--extra 'dll ...'] [--shifts -16,10]  (run `ramload uboot-mainline --stock-clocks` first)",
         kind="hardware")
def cmd_ddr_retrain(extra: list[str]) -> int:
    return _script("ddr_retrain.py", extra)


@command("static perf for the mainline initramfs board from the OpenWrt musl toolchain -> tmp/perf/perf (#67)",
         kind="build")
def cmd_build_perf(extra: list[str]) -> int:
    return _script("build_perf.py", extra)


@command("perf profile of the NAT path under one nic-bench load: push perf, record -a, top symbols (#67 #65)",
         args="--tag T [--test udp64-100] [--secs 5] [--no-push]  (run `nic-bench boot` first)", kind="hardware")
def cmd_nat_perf(extra: list[str]) -> int:
    return _script("nat_perf.py", extra)


@command("NAT matrix: clocks (base / picks) x SRAM (off / mapped / rings), one nic-bench run each (#65 #71 #103)",
         args="[--only CELL ...] [--perf]", kind="hardware")
def cmd_nat_matrix(extra: list[str]) -> int:
    return _script("nat_matrix.py", extra)


@command("console UART speed on demand, board + host, echo-verified, reverts on failure (#46)",
         args="[RATE]  (default 921600; 115200 = back; at our U-Boot or Linux/OpenWrt)", kind="hardware")
def cmd_console_speed(extra: list[str]) -> int:
    return _script("console_speed.py", extra)


@command("ASIC drop-reason counters (85 x 16 bit, SDK names) over SSH from Linux: snap | diff -- CMD (#74)",
         args="snap | diff -- CMD ...", kind="check")
def cmd_drop_counters(extra: list[str]) -> int:
    return _script("drop_counters.py", extra)


@command("SRAM window vs high DRAM alias check after the zone-3 remap, in U-Boot (#107)",
         args="[--bus 0x1f000000] [--no-unmap] [--no-boot]", kind="hardware")
def cmd_sram_alias_probe(extra: list[str]) -> int:
    return _script("sram_alias_probe.py", extra)


@command("DRAM pattern test + error map (bits -> DQ/lane, bank/row/col, sticky vs read) in U-Boot, optional turbo first (#48 #103)",
         args="[--clocks cpu=1400,ddr=662,sram=500] [--mib N] [--log N] [--args 'low uncached'] [--no-boot]",
         kind="hardware")
def cmd_memtest(extra: list[str]) -> int:
    return _script("memtest.py", extra)


@command("CPU PLL lock vs limit at our prompt: `clocks set cpu` ladder, lock us, e200 bit 15, memtest per point (FASTEST-SETTINGS.md)",
         args="--tag T [--core 408|608] --cpu 1350,1375,1400 [--reads 20] [--mib 32] [--no-boot]", kind="hardware")
def cmd_lock_probe(extra: list[str]) -> int:
    return _script("lock_probe.py", extra)


@command("clock profile now at our prompt, any mode (#46): power-cycle with the saved chain, ESC, `turbo [PROFILE]`",
         args="[PROFILE e.g. cpu=1400,ddr=662,lx=306,sram=500] [--no-cycle] | show", kind="hardware")
def cmd_turbo(extra: list[str]) -> int:
    return _script("turbo.py", extra)


@command("DDR3 probe sweep: `clocks set mem <MHz> nosr probe ...` per setting, canary-bad count each (#48 #49 #56)",
         args="field|dqshift|mpcr|once --mhz N [--reg A --fields 28:24,20:16 --values 0-31] [--extra OPTS]",
         kind="hardware")
def cmd_mem_tap_sweep(extra: list[str]) -> int:
    return _script("mem_tap_sweep.py", extra)


@command("turn bridge STP on in the flash OpenWrt config, from RAM-booted OpenWrt (#43)",
         args="(run after `ramload openwrt`)", kind="hardware")
def cmd_openwrt_flash_stp(extra: list[str]) -> int:
    return _script("openwrt_flash_stp.py", extra)


@command("boot the flash OpenWrt as an unattended power-up would; log STP/ports/uptime/temp (#43)",
         args="[--minutes 10] [--every 30]", kind="hardware")
def cmd_flash_openwrt_watch(extra: list[str]) -> int:
    return _script("flash_openwrt_watch.py", extra)


@command("running OpenWrt: static registry address .48/24, gw+DNS .254 (persists on flash OpenWrt)",
         args="[--ip A.B.C.D]", kind="hardware")
def cmd_openwrt_static_ip(extra: list[str]) -> int:
    return _script("openwrt_static_ip.py", extra)


@command("U-Boot bench (CPU/cache/DRAM/flash MB/s): run <label> | compare [label ...]",
         args="run <label> | compare [label ...]", kind="check")
def cmd_bench(extra: list[str]) -> int:
    return _script("bench.py", extra)


@command("SPI-NOR clock ladder: SFCR divider, whole-chip CRC vs baseline, bench flash (#32)",
         args="[D ...]  (default 1 0 = /4 then /2; stock D=2 = /6)", kind="hardware")
def cmd_flash_speed(extra: list[str]) -> int:
    return _script("flash_speed_step.py", extra)


@command("put our U-Boot slot (uboot-mainline-chain.bin, CRC'd, #105) into flash jffs2-log from the running flash OpenWrt (#47 A; no env change)",
         args="[--overwrite]", kind="hardware")
def cmd_uboot_chain_install(extra: list[str]) -> int:
    return _script("uboot_chain_install.py", extra)


@command("replace OUR older U-Boot in jffs2-log on a running OpenWrt over SSH (sw1: no console; owner OK 2026-10-13, #101)",
         args="--ip A.B.C.D", kind="hardware")
def cmd_uboot_chain_install_ssh(extra: list[str]) -> int:
    if extra[:1] != ["--ip"] or len(extra) != 2:
        log("usage: ./dev.py uboot-chain-install-ssh --ip A.B.C.D", "ERROR")
        return 2
    return _script("uboot_chain_install.py", ["--ssh", extra[1]])


@command("stock env for chainloading our U-Boot from flash (#47 A, #105 CRC-checked slot): test | test-bad (no save) | "
         "apply | revert | boot | prompt (ESC in our 1 s window) | set-mac (#91) | turbo profile (#46); "
         "apply/revert/turbo also over SSH from a running OpenWrt (any unit, sw1 included)",
         args="test|test-bad|apply [--allow-fallback]|revert|boot|prompt | set-mac [MAC] | turbo show|set PROFILE  "
              "[--ssh --ip A.B.C.D: apply|revert|turbo]",
         kind="hardware")
def cmd_uboot_chain_env(extra: list[str]) -> int:
    return _script("uboot_chain_env.py", extra)


@command("OpenWrt on 7.3 as default boot, recovery OpenWrt fallback (#73, docs/DEFAULT-BOOT.md); "
         "install/revert = flash writes, refused without --i-have-owner-approval",
         args="check | test | status | install primary|recovery [--i-have-owner-approval] | "
              "revert --backup DIR [--i-have-owner-approval]", kind="hardware")
def cmd_default_boot(extra: list[str]) -> int:
    return _script("default_boot.py", extra)


@command("mode switch (#8 #46): live = owner slides M1->M2->M3->M1 at our prompt; boot = chain power-on at a set position",
         args="live | boot --expect M1|M2|M3", kind="hardware")
def cmd_mode_map(extra: list[str]) -> int:
    return _script("mode_switch_map.py", extra)


@command("hash every file of the running flash OpenWrt's squashfs root (+ SQUASHFS error count)",
         args="<label> [--against <label>]", kind="check")
def cmd_rootfs_hash(extra: list[str]) -> int:
    return _script("openwrt_rootfs_hash.py", extra)


@command("fastest SPI-NOR clock Linux reads correctly: RAM OpenWrt reads firmware via SPI per step (#50)",
         args="[D:CODE ...]  (first = baseline; default 2:6 1:6 0:6 0:5 0:4 0:3)", kind="hardware")
def cmd_spi_linux(extra: list[str]) -> int:
    return _script("spi_linux_ladder.py", extra)


@command("live M1/M2/M3 switch position from the running OpenWrt over SSH, printed on change (#8)",
         args="[--ip A.B.C.D]", kind="check")
def cmd_mode_watch(extra: list[str]) -> int:
    return _script("mode_watch.py", extra)


@command("running OpenWrt as a managed switch, over the network only: ping, SSH, bridge/STP, ports, mgmt IP, LuCI, sysupgrade",
         args="[--ip A.B.C.D] [--wait S]", kind="check")
def cmd_switch_check(extra: list[str]) -> int:
    return _script("switch_check.py", extra)


@command("boot self-test on a running switch (#108, docs/SELFTEST.md): memory, CPU, SRAM, clocks, registers, "
         "mode switch, ASIC, SFP, flash; summary + JSON",
         args="[--ip IP] [--console] [--last] [--full] [--mem-secs S] [--cpu-secs S]", kind="check")
def cmd_selftest(extra: list[str]) -> int:
    return _script("selftest.py", extra)


@command("full dmesg + logread of a running OpenWrt over SSH, classified vs the boot allowlist",
         args="[--ip A.B.C.D] [--show-ok] [--ephemeral-host-key] [--logs-only] [--follow SECONDS]  (default sw1 .48)", kind="check")
def cmd_switch_logs(extra: list[str]) -> int:
    return _script("switch_logs.py", extra)


@command("capture dmesg and logread on sw2 over serial, interrupting the foreground command",
         args="--interrupt", kind="hardware")
def cmd_console_logs(extra: list[str]) -> int:
    return _script("switch_console.py", ["capture-logs", *extra])


@command("boot stage table of a running OpenWrt's last boot over SSH (dmesg + logread), gaps flagged; compare two runs (#114)",
         args="run [--ip A.B.C.D] [--gap S] [--label L] | compare A B", kind="check")
def cmd_boot_timeline(extra: list[str]) -> int:
    return _script("boot_timeline.py", extra)


@command("tagged bench VLANs on a running OpenWrt bridge over SSH, hitless (runtime + uci, no reload) (#96)",
         args="show | add|remove VIDS --ports P,Q [--ip A.B.C.D]", kind="hardware")
def cmd_switch_vlan(extra: list[str]) -> int:
    return _script("switch_vlan.py", extra)


@command("flash the bench unit with the local upstream-layout OpenWrt (sysupgrade -n from RAM OpenWrt), STP saved (#98)",
         args="(run `ramload openwrt-ours-6.18` + `openwrt-static-ip` first)", kind="hardware")
def cmd_openwrt_install(extra: list[str]) -> int:
    return _script("openwrt_install.py", extra)


@command("bench unit: copy on-chip SRAM + RAM-resident stock U-Boot to private/ over Ethernet (our U-Boot tftpput)",
         args="[--no-boot]", kind="hardware")
def cmd_mem_dump(extra: list[str]) -> int:
    return _script("mem_dump.py", extra)


@command("sysupgrade a running flash OpenWrt over SSH, config kept, backup first (sw1 only on owner request, 2026-10-13; #114)",
         args="--ip A.B.C.D", kind="hardware")
def cmd_openwrt_sysupgrade_ssh(extra: list[str]) -> int:
    return _script("openwrt_sysupgrade_ssh.py", extra)


@command("#111 storm/loop protection steps L2-L5 on sw2 (test bridge lan3+lan4 over the DAC loop; mgmt cage never in it)",
         args="[l2 l3 l4 l5]  (run `ramload mainline-kernel` first)", kind="hardware")
def cmd_storm_test(extra: list[str]) -> int:
    return _script("storm_test.py", extra)


@command("install + start st1008f-metricsd (1 s sensor gauges -> statsd_exporter on lizard)",
         args="[--ip A.B.C.D]", kind="hardware")
def cmd_openwrt_metrics(extra: list[str]) -> int:
    return _script("openwrt_metrics.py", extra)


@command("N software reboots of sw2 through the chain; every expected cage linked after each boot? (#116)",
         args="[--rounds N]", kind="hardware")
def cmd_boot_link_check(extra: list[str]) -> int:
    return _script("boot_link_check.py", extra)


@command("regression canary on sw2 only (docs/CANARY.md): flash image (boot-link x3, #138 hang-test, switch-check) then plain kernel "
         "(selftest, vlanproto, gdma, dss, zc under perf, boot log); PASS/WARN/FAIL/NOTRUN, exit 0/1",
         args="[--only a,b|ids] [--list] [--dry-run] [--update-baseline] [--no-ramload] [--selftest]", kind="hardware")
def cmd_canary(extra: list[str]) -> int:
    return _script("canary.py", extra)


@command("SerDes calibrated with no signal: does it link when the partner lights? sw2 loop pair (#125)",
         args="[--first lanX] [--second lanY] [--reboot] [--dark-cal]", kind="hardware")
def cmd_sds_cal_test(extra: list[str]) -> int:
    return _script("sds_cal_test.py", extra)


@command("SerDes read/inspect over ssh via st1008f-sds (#136): rd|rxeq|link|symerr|idle; wr|readapt|cal need --force",
         args="[--ip IP] [--force] CMD SDS [args]", kind="hardware")
def cmd_sds(extra: list[str]) -> int:
    return _script("sds_ssh.py", extra)


@command("10G link bring-up failure rate on sw2 (#116): bounce a cage pair N times (default lan7+lan8 fibre loop)",
         args="[--pair lanX lanY] [--rounds N]", kind="hardware")
def cmd_link_bounce(extra: list[str]) -> int:
    return _script("link_bounce.py", extra)


@command("set a running OpenWrt's hostname to its registry box name (st1008f-1 / st1008f-2), persistent",
         args="[--ip A.B.C.D]", kind="hardware")
def cmd_openwrt_hostname(extra: list[str]) -> int:
    return _script("openwrt_hostname.py", extra)


@command("point a running OpenWrt's logd at the lizard syslog sink (uci, persistent) + verify a test line arrives (#115)",
         args="[--ip A.B.C.D]", kind="hardware")
def cmd_openwrt_syslog(extra: list[str]) -> int:
    return _script("openwrt_syslog.py", extra)


@command("fetch the switches' syslog day files from the lizard sink into tmp/syslog/<ip>/ (#115)",
         args="[--ip A.B.C.D]", kind="check")
def cmd_syslog_fetch(extra: list[str]) -> int:
    return _script("syslog_fetch.py", extra)


@command("full-flash backup of a RAM-booted OpenWrt over SSH (every MTD, sha256 both ends) to private/mtd-backup-<ts>/",
         args="[--host A.B.C.D] [--out DIR]", kind="hardware")
def cmd_backup(extra: list[str]) -> int:
    return _script("st1008_mtd_backup.py", extra)


@command("power the bench unit (sw2) on via the relay and report boot stages from the console",
         args="[--off-first]", kind="hardware")
def cmd_power_boot(extra: list[str]) -> int:
    return _script("power_boot.py", extra)


@command("reset the running OpenWrt's ports to plain bridge members (drop per-port interfaces / forced speeds)",
         args="[--ip A.B.C.D] [--dry-run]", kind="hardware")
def cmd_switch_net_clean(extra: list[str]) -> int:
    return _script("switch_net_clean.py", extra)


@command("poll a switch's IF-MIB over SNMP: per-port status, Mbit/s, errors/discards; flag growth; JSONL log",
         args="[--ip A.B.C.D] [--every S] [--count N]", kind="check")
def cmd_switch_snmp(extra: list[str]) -> int:
    return _script("switch_snmp.py", extra)


@command("SNMP v2c read-only on a running OpenWrt switch (Omada site community from secrets, LAN-only), verified by snmpget",
         args="[--ip A.B.C.D]", kind="hardware")
def cmd_openwrt_snmp(extra: list[str]) -> int:
    return _script("openwrt_snmp.py", extra)


@command("install the LuCI web UI on the running OpenWrt from the internet (apk) over SSH, then check it",
         args="[--ip A.B.C.D]", kind="hardware")
def cmd_openwrt_luci(extra: list[str]) -> int:
    return _script("openwrt_luci.py", extra)


@command("follow the serial console log live, error-looking lines red (known #NN yellow); read-only",
         args="[--lines N]", kind="check")
def cmd_console_watch(extra: list[str]) -> int:
    return _script("console_watch.py", extra)


@command("open a desktop terminal window running console-watch (when the VS Code task isn't open)",
         args="", kind="check")
def cmd_console_window(_extra: list[str]) -> int:
    term = shutil.which("ptyxis") or shutil.which("gnome-terminal")
    if not term:
        log("no ptyxis/gnome-terminal found", "ERROR")
        return 1
    subprocess.Popen([term, "--", str(REPO / "dev.py"), "console-watch"], cwd=REPO,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    log(f"console window opened ({Path(term).name})")
    return 0


@command("router profile test environment on the bench unit: fake ISP + LAN clients in selwyn netns, apply/revert/reboot checks (#215)",
         args="[run|setup|teardown|status] [--no-perf]   (fake 10.99.x addresses, VLANs 991/992 on the generator NIC; log tmp/logs/router_test.log)",
         kind="hardware")
def cmd_router_test(extra: list[str]) -> int:
    return _script("router_test.py", extra)


@command("CPU-path NAT/routing throughput, one-armed over lan1 VLANs 991/992 (docs/NAT-OPS.md)",
         args="link-check [--secs N] | generator-check | build-udpblast | setup | mode nat|nat-ft|nat-hw|route|route-ft|route-hw | run|local [--secs N] [-P N] [--reverse] "
              "[--udp MBPS --len B] [--dst A] | pktgen | rxdrop | v6-setup | v6-run [--onlink] [--dst A] | "
              "offload [--onlink 0|1] [--default-v4 0|1] [--default-v6 0|1] | dflt-setup | routes | status | teardown [--generator-only]",
         kind="hardware")
def cmd_nat_bench(extra: list[str]) -> int:
    return _script("nat_bench.py", extra)


@command("normalise a booted stack before the controlled NAT comparison",
         args="--pack | --stack A|B|C [--ip A.B.C.D] [--napi irq1|irq0|default] [--rps zero|keep] [--offload K=V] "
              "[--qdisc Q] [--snapshot-only] [--tag TAG] [--snap-dir DIR] [--dry-run]",
         kind="hardware")
def cmd_stack_normalize(extra: list[str]) -> int:
    return _script("stack_normalize.py", extra)


@command("multi-stack NAT comparison on sw2 (A CPU0, B/C CPU1; A requires cages 3, 4, 7, 8 unplugged)",
         args="[--run] [--stacks A,B,C] [--clocks common,final] [--profile clean|profile|both] [--no-boot] "
              "[--gate-only --snapshot-dir DIR]",
         kind="hardware")
def cmd_stack_compare(extra: list[str]) -> int:
    return _script("stack_compare.py", extra)


@command("#149 panic-trigger search on sw2: N boots of stack B per one-factor variant, panic count per variant",
         args="V0..V8 [--boots N] [--first N]",
         kind="hardware")
def cmd_panic_trigger(extra: list[str]) -> int:
    return _script("panic_trigger.py", extra)


@command("NAT-speed ideas as live switches: list | set k=v | reset | matrix [--pairs] [--combo n=k=v,k=v] (#65, #60)",
         args="list | reset | set K=V ... | matrix [--knobs a,b] [--pairs] [--combo NAME=K=V,K=V] [--secs N] [--udp]  (nat-bench set up first)",
         kind="hardware")
def cmd_nat_knobs(extra: list[str]) -> int:
    return _script("nat_knobs.py", extra)


@command("runtime bisect of the stack-path (zc off) NAT gap on the bench unit: base, one factor at a time, cumulative (#196)",
         args="run [--n 3] [--secs 10] | list | restore | sysctl-diff",
         kind="hardware")
def cmd_nat_stack_bisect(extra: list[str]) -> int:
    return _script("nat_stack_bisect.py", extra)


@command("stress a switch over the network only and record where it fails: 1 Hz telemetry per VPE, ping, stage, post-mortem (#144)",
         args="[--ip A.B.C.D] [--cpu-secs N] [--mem-secs N] [--full] [--inject panic|hang --inject-at S] [--lab-ok]",
         kind="hardware")
def cmd_stress_trace(extra: list[str]) -> int:
    return _script("stress_trace.py", extra)


@command("fill-verify most of RAM (tmpfs, md5) from the mainline 7.3 initramfs shell; meminfo check (#27)",
         args="[--passes N] [--min-total-kb K]  (run `ramload uboot-mainline --then mainline-kernel` first)",
         kind="check")
def cmd_mem_stress(extra: list[str]) -> int:
    return _script("mem_stress.py", extra)


@command("function_graph timing of rteth RX/TX under nat-bench load, mainline 7.3 initramfs (#65 #67)",
         args="[--depth N] [--roots f,g] [--load \"--secs 3 -P 4\"]  (nat-bench setup + mode first)",
         kind="hardware")
def cmd_rteth_ftrace(extra: list[str]) -> int:
    return _script("rteth_ftrace.py", extra)


@command("rteth NIC-path before/after suite on mainline 7.3: boot | run --tag T [--runs 3] | table [T ...] (#60 #65)",
         args="boot | run --tag T [--runs N] [--only L ...] | table [T ...]", kind="hardware")
def cmd_nic_bench(extra: list[str]) -> int:
    return _script("nic_path_bench.py", extra)


@command("per-CPU IRQ routing + latency on mainline 7.3 over SSH: snap/diff/pin, timerlat+irqsoff (#73)",
         args="snap L | diff A B | pin NAME MASK | latency L [--secs S] [--load]  (latency: build-kernel --latency)",
         kind="hardware")
def cmd_irq_check(extra: list[str]) -> int:
    return _script("irq_check.py", extra)


@command("CPU-path cost vs clocks: boot flash OpenWrt from ours with one clock change, run the nat-bench set (#65)",
         args="base|cpu800|ddr600|nopref|lx204|all|table [--bench-only]", kind="hardware")
def cmd_nat_clock_variants(extra: list[str]) -> int:
    return _script("nat_clock_variants.py", extra)


@command("dump pinmux/GPIO/I2C registers at the live prompt, or diff two dumps (#51)",
         args="capture <label> | compare <a> <b>", kind="check")
def cmd_reg_diff(extra: list[str]) -> int:
    return _script("reg_diff.py", extra)


@command("read-only presence probes of every RTL9303 block at the U-Boot prompt (#62, docs/HARDWARE-INVENTORY.md)",
         args="[--label L] [--gated]  (--gated also reads IP blocks whose enable bit is 0: may hang)", kind="check")
def cmd_hw_probe(extra: list[str]) -> int:
    return _script("hw_probe.py", extra)


@command("SoC crypto engine at our U-Boot prompt: probe, NIST/RFC KATs, 1 MiB MB/s vs software (#62, docs/CRYPTO.md)",
         args="[run --label L | gen-kat]  (gen-kat: rewrite rtk_crypto_kat.h, host-verified; no hardware)",
         kind="check")
def cmd_crypto_test(extra: list[str]) -> int:
    return _script("crypto_test.py", extra)


@command("read-only md.l probes for hidden/disabled hardware: bonding, encap, HSA/HSM, dummy regs (#68)",
         args="[--label L] [--holes] [--alias] [--list]  (--holes/--alias read unnamed addresses: may hang)",
         kind="check")
def cmd_hidden_probe(extra: list[str]) -> int:
    return _script("hidden_probe.py", extra)


@command("read-only I2C (cages, expander bus) + SPI CS0/CS1 device scan and bus registers, at our prompt (#77, docs/BUS-SCAN.md)",
         args="[--label L] [--network-on] [--keep-lasers]", kind="hardware")
def cmd_bus_scan(extra: list[str]) -> int:
    return _script("bus_scan.py", extra)


@command("owner-approved write probes (#68): eFuse read, CHIP_INFO, CHIP_MODE, free table codes, DMY r/w; "
         "every write journaled + restored",
         args="snapshot <label> | diff <a> <b> | chipinfo | efuse [--addrs R] [--en V] | chipmode <n> [--reg 7c|c6fc] "
              "[--snap] | tables | dmy  (our prompt; power cycle recovers)", kind="hardware")
def cmd_hidden_write_probe(extra: list[str]) -> int:
    return _script("hidden_write_probe.py", extra)


@command("`rtk sds` SerDes test tools on hardware: status, guards, PRBS (near loopback), Ctrl-C restore, "
         "TX eye, RX eye cage 1 + dark cages (#74, docs/SDS-TOOLS.md)",
         args="[all | status guards prbs ctrlc txeye eye] [--label L] | run \"<cmd>\"  (our prompt)",
         kind="hardware")
def cmd_sds_tools_test(extra: list[str]) -> int:
    return _script("sds_tools_test.py", extra)


@command("run the rtk command list on stock and on our U-Boot, diff (see scripts/rtk_parity.py)",
         args="capture --side stock|ours | compare | both [--state] [--slow]", kind="check")
def cmd_rtk_parity(extra: list[str]) -> int:
    return _script("rtk_parity.py", extra)


@command("Smart Packet Generator staged test (#70, docs/SPG.md): stage1 read-only, stage2 dark cage, stage3 cage 1 -> host",
         args="[--target sw1|sw2] [--transport auto|uboot|linux (auto: linux on sw1, uboot on sw2)] stage1 | send --port N [--count N] [--len B] [--ipg N] (Linux: SPG out of lanN via /dev/mem, counted at the LLDP partner) | stage2 [--count N] [--ipg-probe N] | stage3 [--count <=1000] [--ipg N] [--nic NIC (default: by MAC)] | stage4 [--tx 7 --rx 8] [--count <=1000] | stage5 [--count N] [--ipg N] [--dry-run] (lit loop burst; stage1/4/5 + send also run on the Linux transport)",
         kind="hardware")
def cmd_spg_test(extra: list[str]) -> int:
    return _script("spg_test.py", extra)


@command("loop test sw1 <-> sw2 (#111, docs/STORM-PROTECTION-OPS.md#loop-test): close the 2 inter-unit links in a test bridge, check RSTP blocks, loop detect, no storm, revert; sw1 dark ~1 min",
         args="[--stp-off (phase 2: STP off 3 s, loop detect must shut a port)] [--dry-run (read-only pre-flight + plan)]",
         kind="hardware")
def cmd_loop_test(extra: list[str]) -> int:
    return _script("loop_test.py", extra)


# ---- builds ----------------------------------------------------------------
@command("build mainline U-Boot stage 0 (uboot-port/ -> tmp/tftp/uboot-mainline.bin)",
         args="[--clean]", kind="build")
def cmd_build_uboot(extra: list[str]) -> int:
    return _script("build_uboot_mainline.py", extra)


@command("build mainline Linux (SMP: both VPEs) and wrap it as tmp/tftp/mainline.bin",
         args="[--dtb-only] [--up] [--no-highmem] [--latency] [--bench] [--clean] [--variant NAME] [--owrt-userland] [--owrt-busybox] [--w1] [--skip PREFIX]  (base: kernel-base; --skip: leave a patch out, A/B #107; --up: one VPE, A/B #16; "
              "--no-highmem: 256 MiB reference #27; --latency: irqsoff/timerlat tracers #73; --w1: W=1 on our patched objects)",
         kind="build")
def cmd_build_kernel(extra: list[str]) -> int:
    rc = _script("mainline_build_check.py", extra)
    if rc:
        return rc
    sys.path.insert(0, str(SCRIPTS))
    from mainline_build_check import out_dir
    import kernel_base
    variant = extra[extra.index("--variant") + 1] if "--variant" in extra else ""
    b = out_dir("--no-highmem" in extra, "--up" in extra, "--latency" in extra, "--bench" in extra, "--clean" in extra,
                "--owrt-userland" in extra or "--owrt-busybox" in extra, "--owrt-busybox" in extra, variant)
    base = kernel_base.selected()  # Linus-tag bases: tmp/tftp/mainline-7.4-rc1.bin, never mainline.bin
    out = ["--out", str(REPO / f"tmp/tftp/mainline-{base[1:]}{'-clean' if '--clean' in extra else ''}{'3' if '--owrt-busybox' in extra else '2' if '--owrt-userland' in extra else ''}{'-' + variant if variant else ''}.bin")]
    return _script("mainline_uimage.py", ["--vmlinux", str(b / "vmlinux"), "--dtb",
                   str(b / "arch/mips/boot/dts/realtek/tplink-tl-st1008f-v2.dtb"), *out])


@command("our mainline series as branch awto/st1008f/<base> in the machine Linux store (awto-dan#50); local, push needs approval",
         args="[--base TAG]", kind="build")
def cmd_kernel_series_branch(extra: list[str]) -> int:
    return _script("kernel_series_branch.py", extra)


@command("Linux base for build-kernel / build-openwrt --kernel mainline: Linus's latest tag (PIN in scripts/kernel_base.py, "
         "env KERNEL_BASE overrides); update = newest tag from the Linus remote (#16)",
         args="[show | update [--tag vX.Y[-rcN]] | checkout | setup --store PATH]", kind="build")
def cmd_kernel_base(extra: list[str]) -> int:
    return _script("kernel_base.py", extra)


@command("local OpenWrt main buildroot (rtl930x, TL-ST1008F v2): 6.18 + backports or our mainline port -> tmp/tftp/openwrt-ours*.bin (#73)",
         args="[--kernel 6.18|mainline] [--debug] [--kernel-only] [--jobs N] [--update] [--no-overlay] [--default-boot]  (docs/OPENWRT-BUILD.md)",
         kind="build")
def cmd_build_openwrt(extra: list[str]) -> int:
    return _script("build_openwrt.py", extra)


@command("regenerate rtl9300_regs.h + docs/REGISTERS.md from the Realtek SDK headers (#102)",
         args="[--scan] [--check]", kind="build")
def cmd_soc_regs(extra: list[str]) -> int:
    return _script("soc_regs.py", extra)


# ---- checks ----------------------------------------------------------------
@command("strict allowlist check of the console boot log", args="[--boot -1|--all] [--from-line N]",
         kind="check")
def cmd_check_log(extra: list[str]) -> int:
    return _script("boot_log_check.py", extra)


@command("strict allowlist check of a running unit's logread + dmesg (#231); exit 3 = unreachable",
         args="[--ip A.B.C.D ...] [--show-ok]", kind="check")
def cmd_check_runtime_log(extra: list[str]) -> int:
    return _script("runtime_log_check.py", extra)


@command("read-only: stall panics (RCU, hung task), reboot-deadline hook and WDT bootarg are live (#237)",
         args="[--ip A.B.C.D]", kind="check")
def cmd_stall_check(extra: list[str]) -> int:
    return _script("stall_reboot_test.py", ["verify", *extra])


@command("one-shot self-reboot proof on the bench sw2 (#237): sysrq panic, or a shutdown hung by a temp K script",
         args="panic|hung-shutdown", kind="hardware")
def cmd_stall_reboot_test(extra: list[str]) -> int:
    return _script("stall_reboot_test.py", extra)


@command("host flash-write gate (#81): selftest, or check console lines (refuses writes over 0x0-0xDFFFF)",
         args="[--selftest | \"<cmd>\" ...]", kind="check")
def cmd_flash_guard(extra: list[str]) -> int:
    return _script("flash_guard.py", extra or ["--selftest"])


@command("docs: relative links + anchors resolve, docs/README.md lists every doc once",
         args="[extra.md ...]", kind="check")
def cmd_doc_check(extra: list[str]) -> int:
    return _script("doc_link_check.py", extra)


# ---- meta ------------------------------------------------------------------
@command("machine-readable command list (for agents)", kind="meta")
def cmd_describe(_extra: list[str]) -> int:
    print(json.dumps({
        "project": PROJECT, "schema": 1, "entrypoint": "./dev.py",
        "log": str(LOG.relative_to(REPO)),
        "console": {"device": CONSOLE_DEV, "socket": str(SOCK), "log": str(CONSOLE_LOG.relative_to(REPO)),
                    "baud": 115200},
        "exit_codes": {"0": "success", "1": "failure / UNKNOWN log lines", "2": "usage / ERROR log lines"},
        "commands": {n: {k: v for k, v in m.items() if k != "fn"} for n, m in COMMANDS.items()},
    }, indent=2))
    return 0


@command("check tools, adapter, daemon, sudo; run this first when stuck", kind="meta")
def cmd_doctor(_extra: list[str]) -> int:
    bad = 0
    for tool in ("mips64-linux-gnu-gcc", "dtc", "ethtool", "gh", "unsquashfs", "cpio"):
        ok = shutil.which(tool) is not None
        log(f"{tool:22s}: {'ok' if ok else 'MISSING'}", "INFO" if ok else "ERROR")
        bad += not ok
    ok = Path(CONSOLE_DEV).exists()
    log(f"{'serial adapter':22s}: {'ok' if ok else 'MISSING'}", "INFO" if ok else "ERROR")
    bad += not ok
    log(f"{'console daemon':22s}: {'running' if SOCK.exists() else 'not running (./dev.py console-restart)'}",
        "INFO" if SOCK.exists() else "WARN")
    sudo_ok = subprocess.call(["sudo", "-n", "true"], stderr=subprocess.DEVNULL) == 0
    log(f"{'sudo -n (tftpd :69)':22s}: {'ok' if sudo_ok else 'needs password'}", "INFO" if sudo_ok else "WARN")
    return 1 if bad else 0


def usage() -> int:
    print(__doc__.split("Console model:")[0].rstrip())
    print("\nUsage: ./dev.py <command> [args]\n")
    order = ["hardware", "build", "check", "meta"]
    for kind in order:
        group = {n: m for n, m in COMMANDS.items() if m["kind"] == kind}
        print(f"  {kind}:")
        for name, meta in sorted(group.items()):
            arg = f" {meta['args']}" if meta["args"] else ""
            print(f"    {name:<16}{meta['summary']}{arg}")
        print()
    print(f"Log: {LOG.relative_to(REPO)}   JSON help: ./dev.py describe")
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help", "help"):
        return usage()
    name, *extra = argv
    meta = COMMANDS.get(name)
    if meta is None:
        print(f"unknown command: {name!r} - try ./dev.py describe", file=sys.stderr)
        return 2
    if any(a in ("-h", "--help") for a in extra):  # never run a command when asked for help
        print(f"./dev.py {name}{' ' + meta['args'] if meta['args'] else ''}\n\n{meta['summary']}")
        return 0
    ssh_only = name in NET_MANAGE_SSH and "--ssh" in extra  # no console/relay contact: any unit (#105)
    if meta["kind"] in ("hardware", "check") and name not in HOST_ONLY | NET_MANAGE and not ssh_only:
        rc = subprocess.call([sys.executable, str(SCRIPTS / "board_guard.py"), name, *extra], cwd=REPO)
        if rc:
            log(f"{name}: refused by scripts/board_guard.py (not sw2; #91)", "ERROR")
            return rc
    if meta["kind"] == "hardware" and name != "storm-watch":
        _storm_guard()
    try:
        return meta["fn"](extra)
    finally:
        if meta["kind"] == "hardware" and name not in HOST_ONLY | NET_MANAGE | {"console-restart"} and not ssh_only:
            _daemon_policy_pass()


def _daemon_policy_pass() -> None:
    """After a console flow: unattended reboots boot through to OpenWrt again (#133). No daemon = no-op."""
    import socket
    sock = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "tio-st1008.daemon.sock"
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)  # local unix socket; 5 s names a dead daemon
            s.connect(str(sock))
            s.sendall((json.dumps({"op": "policy", "policy": "pass"}) + "\n").encode())
            s.recv(65536)
    except OSError as e:
        log(f"daemon policy -> pass skipped: {e}", "WARN")


# no board contact, or read-only network checks that may target sw1 (#91)
HOST_ONLY = {"storm-watch", "check-log", "check-runtime-log", "stall-check", "flash-guard", "doc-check", "console-watch", "console-window",
             "switch-check", "mode-watch", "switch-logs",
             "canary"}  # orchestrator: every board flow it spawns goes through dev.py/board_guard itself
# Owner-approved management of a running switch over SSH (any unit, sw1 included): no power, console or flash.
NET_MANAGE = {"loop-test",  # SSH only, both units; loop_test.py pre-flights the cabling and reverts on-box
              "stress-trace",  # SSH/ping only, no console; stress_trace.py gates the lab unit itself (--lab-ok)
              "openwrt-snmp", "openwrt-luci", "switch-net-clean", "switch-snmp", "switch-vlan",
              "netboot",  # UDP + TFTP into U-Boot's network window; reboot via ssh/relay only, no flash write (#80)
              "uboot-chain-install-ssh",  # jffs2-log write only (flash_guard), owner OK 2026-10-13
              "openwrt-sysupgrade-ssh",
              "openwrt-syslog", "openwrt-hostname", "openwrt-metrics"}  # uci + exporter packages only  # firmware only (flash_guard), config kept; sw1 on owner request
# NET_MANAGE only with --ssh: u-boot-env write via fw_setenv (flash_guard), coordinator/owner OK 2026-10-13 (#105)
NET_MANAGE_SSH = {"uboot-chain-env"}


def _storm_guard() -> None:
    """Loop guard (#19, 2026-10-10 storm): one detached storm_watch --guard; no-op if running."""
    subprocess.Popen([sys.executable, str(SCRIPTS / "storm_watch.py"), "--guard"], cwd=REPO,
                     stdout=subprocess.DEVNULL, stderr=(LOGS / "storm_watch.log").open("a"),
                     start_new_session=True)


if __name__ == "__main__":
    sys.exit(main())
