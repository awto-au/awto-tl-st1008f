# Mainline 7.3 network bring-up: operations

Facts (what is built, safety defaults, patch status): [MAINLINE-PORT.md](MAINLINE-PORT.md) sections 7-8. Issue #16.

## Preconditions

- `./dev.py build-kernel` OK (writes `tmp/tftp/mainline.bin`); fibre in cage 1 to the house switch.
- Host watching for loops: `./dev.py storm-watch --duration 3600` in a second terminal for the whole session.
- Console log open (`logs/serial/st1008-console.log`).

## Boot

```
./dev.py ramload mainline-kernel --cage 1                          # stock clocks: CPU 800 MHz
./dev.py ramload uboot-mainline --then mainline-kernel --cage 1    # via ours after `clocks fast`: CPU 1 GHz (NAT numbers)
```

- Stock U-Boot `rtk network on` lights cage 1 only; Linux then isolates every port at DSA setup.
- `check-log` is clean on both paths (2026-10-12); a new driver line shows up as UNKNOWN.

## At `st1008f-linux # `

| Check | Command | Expected |
|---|---|---|
| Drivers probed | `dmesg \| grep -iE 'rtl83xx\|rteth\|rtl838x\|pcs\|otto\|sfp\|dsa'` | eth0 MAC line; DSA switch registered; no `-EPROBE_DEFER` loop, no `Call Trace` |
| Ports exist, all down | `ip -br link` | `eth0`, `lan1`..`lan8`, all `DOWN` |
| No bridge | `ls /sys/class/net/*/bridge 2>/dev/null` | empty |
| Lasers off | `cat /sys/kernel/debug/sfp-p*/state` (debugfs is mounted) | `tx_disable: 1` for every cage with a module |
| MAC | `dmesg \| grep 'Using MAC'` | `16:b0:46:e9:0d:c0` (U-Boot env `ethaddr` via nvmem) |
| Thermal | `cat /sys/class/thermal/thermal_zone0/temp` | m°C, plausible |

## One cage up, ping the house LAN

```
port-up 1 192.168.25.48/24          # cage 1 only; .48 = st1008f-1-mgmt (ip-registry)
ip route add default via 192.168.25.254
ping -c 5 192.168.25.254
ethtool lan1                         # link speed / port
cat /sys/kernel/debug/sfp-p1/state   # tx_disable: 0 now
```

- `port-up` refuses while another `lanN` is up or a bridge exists. It sets `rx-gro-list on` and starts dropbear: `ssh root@192.168.25.48` (blank password).
- Host side: `ping 192.168.25.48`, `iperf3 -c 192.168.25.48` after `iperf3 -s -D` on the switch.
- NAT bench: `./dev.py nat-bench setup|mode|run|local|pktgen|rxdrop` detect the mainline shell (no `switch` bridge): SVIs are `lan1.991`/`lan1.992`, no fw4, `ip_forward` set by `setup`.
- NIC path timing: `./dev.py rteth-ftrace --depth 1|2|3` (after `nat-bench setup` + `mode nat-ft`).
- Driver before/after: `./dev.py nic-bench boot` (ramload at 1 GHz + `port-up 1` + `nat-bench setup` + `mode nat-ft`), `./dev.py nic-bench run --tag T` (3 runs: TCP P4, UDP 1400 B at 600/700/900, UDP 64 B), `./dev.py nic-bench table T1 T2`.
- Tagged test instead of the house VLAN: `port-up 1 10.99.1.1/24 991`, host netns `natlan` on `enp7s0.991` = 10.99.1.2 (same VLAN as [NAT-OPS.md](NAT-OPS.md)); `ping 10.99.1.2`.
- 10G optics: if no link at 10G, record `ethtool lan1` + `dmesg` tail; PCS calibration is the known risk (#16 stage 5).

## Loop check

- `bridge link` -> empty; `ip -d link show lan1` -> no `master`.
- `storm-watch` silent; SG2008P log has no `OSW_DET_LOOP`.
- sw2 loopbacks (3 ↔ 4 DAC, 7 ↔ 8 fibre, docs/hardware.md): mainline initramfs never bridges; never `port-up` both ends of a pair.

## sw1 <-> sw2 routed copper test link (2026-11-20)

- sw1-lan2 (FS SFP-10G-T, AQR113C) <-> sw2-lan2 (GLC-T, 88E1111) is a second link between the two switches next to the 10G DAC (ports: awto-terminal `network/st1008f-cabling.md`). Bridged it would be a loop (STP is per bridge, so a separate VLAN does not avoid the STP block either).
- Both ends run `lan2` as a standalone routed port, not in the `switch` bridge: uci `network.testlink` (device `lan2`, static), sw1 `10.99.0.1/30`, sw2 `10.99.0.2/30`, in firewall zone `lan`; `lan2` removed from `network.lan_vlan.ports`. Persistent (uci commit), carried by the sysupgrade config backup.
- Use: `ping 10.99.0.2` from sw1 / `10.99.0.1` from sw2, iperf3 over it; the link is invisible to the house LAN and to M1/M2 bridging. Undo: `uci del network.testlink`, add `lan2` back to `lan_vlan.ports`, remove `testlink` from the firewall zone, `network reload`.
- Checked 2026-11-20T22:32+11:00: both ends 1000 full, 0% loss, 0.7-1.6 ms.

## OpenWrt with the sw2 loopbacks fitted (#110)

- Boot as usual: `./dev.py ramload uboot-mainline --then openwrt-ours`. Our U-Boot `rtk linkcheck` reports LOOP; ramload accepts it for `openwrt-ours*` (refuses it for other images).
- `st1008f-linkcheck` (START=19, before netifd) finds the loops itself and takes both ends out of every uci `ports` list, logged with the reason; RSTP (ustpd, START=15, #114) on as the second layer:
  - same vendor + serial on two ports (DAC 3 ↔ 4);
  - laser probe: each dark DDM fibre port up alone (standalone, CPU only), light on another port (7 ↔ 8).
- Verified 2026-10-13T15:11 on sw2: console `linkcheck loop lan3<->lan4: same cable`, `lan7->lan8` / `lan8->lan7: passive`, `linkcheck bridge lan_vlan: removed lan3 lan4 lan7 lan8 (loop)`; `bridge link` without lan3/4/7/8; those ports DOWN.
- Earlier check with the ports kept down (15:06): port MIB in/out of ports 16/20/26/27 = 0, storm guard no trip.
- All ports bridged (before the automatic removal): STP blocked lan4 and lan8.

## SMP: IRQ routing and latency (#73)

```
./dev.py build-kernel                 # SMP (default); --up = one VPE; --latency = timerlat + irqsoff tracers
./dev.py irq-check snap A             # per-CPU /proc/interrupts + effective affinity over SSH
./dev.py irq-check diff A B
./dev.py irq-check pin eth0 2         # NIC IRQ to CPU1 (needs 300-18; without it the NIC goes dead)
./dev.py irq-check latency L [--secs S] [--load]
```

- Results: [MAINLINE-PORT.md](MAINLINE-PORT.md) section 9.

## ramload exit codes and readiness (#162)

- `scripts/st1008_ramload.py` rc: 0 ok; 1 / 2 = `boot_log_check` UNKNOWN / ERRORS; 10 other FAIL; 11 console TIMEOUT; 12 console FAIL marker (panic, Oops, U-Boot banner); 13 ssh NOT READY.
  - Before: every string `SystemExit` exited 1 = same as boot_log_check UNKNOWN. Now logged as `RESULT rc=N (kind): detail` in `tmp/logs/st1008_ramload.log`.
- 2 of 15 failures (plain 7.4-rc1, LX 304, 2026-11-07/08) = console TIMEOUT at the `bootm` wait (cap 10 s; boot done 4.0 s in every PASS): boot 3 of `plain_final_boots` log shows the last ramload line 00:11:55, relay check 00:12:05 = 10 s cap. Kernel booted; the one-shot `st1008f-linux # ` line was lost to the garbled console (#159).
- Fix: on a `bootm` wait timeout the stage/limit/elapsed/tail are logged, one Enter is sent, a prompt within 3 s (re-printed at once; 3 s names a dead console) continues the flow with a WARN. No prompt: rc 11.
- Plain kernel `--mgmt`: after ping, `ssh root@BENCH_IP true` (2 x ConnectTimeout 2 s); fail = rc 13. The address is still set over the console (`port-up`), so the console cannot be skipped.
- Host check: `python3 scripts/test_ramload_rc.py`. Hardware check: `scripts/ramload_loop162.py` (results below).

## SFP watch (`st1008f-sfpwatch`)

- Read: `logread -e st1008f-sfpwatch`; levels `daemon.warning` (90 %), `daemon.err` (100 %), `daemon.notice` (cleared). Line = port, sensor, T mC, rated mC, rated source (`own-crit`, `default`).
- Resets are done by the kernel (phylink 300-73, [hardware.md](hardware.md#sfp-watch-in-the-driver)): `dmesg | grep 'SFP watch'` (warn per reset `link down/up #k since boot`, info `giving up`). Counters: `cat /sys/kernel/debug/phylink-sfp-watch/lanN` (`resets`, per trigger, `giveups`). U-Boot: `rtk sfpwatch <cage> [secs]`.
- State: `/tmp/st1008f-sfpwatch/` (cleared at reboot). Facts and thresholds: [hardware.md](hardware.md#runtime-sfp-watch).
- Module swap: one `info lanN module changed: <old> -> <new>` line, port state cleared ([hardware.md](hardware.md#runtime-sfp-watch)). Check: `logread -e 'module changed'`.
- Host tests: `python3 scripts/test_sfpwatch.py` (script, mock sysfs, `once` mode, no waiting); `python3 scripts/sfp_watch_host_test.py` (driver decision core, scripted ticks).
- On the box without side effects: `ST1008F_STATE=/tmp/sw-dry st1008f-sfpwatch once; logread -e st1008f-sfpwatch | tail`.
- Check the counter on an idle linked port: `cat /sys/class/net/lanN/statistics/rx_packets` twice, 5 s apart; STP/LLDP should move it.
- Does not: power-cycle a module (board has no per-cage power switch; pull it), fix GLC-T config loss, touch admin-down ports.
- Shipping: `openwrt/linkcheck/files` is copied whole by `build_openwrt.py` (`default_boot_files`); init scripts get rc.d links at image build. Next image build carries it; no script change.

## SNMP helper (`st1008f-snmp-pass`)

- snmpd `pass_persist` helper (Rust, `openwrt/snmp-pass`, no shell): ENTITY-MIB, ENTITY-SENSOR-MIB, BRIDGE (base, STP, FDB), Q-BRIDGE (FDB, VLAN static, PVID), RMON etherStats, LAG-MIB (kernel bonding 802.3ad). OIDs, config lines and hardware checks: [SNMP-MIB-COMPARE.md](SNMP-MIB-COMPARE.md#helper-st1008f-snmp-pass).
- Run by hand (one root, stdin protocol): `printf 'PING\ngetnext\n.1.3.6.1.2.1.99\n' | /usr/libexec/st1008f-snmp-pass .1.3.6.1.2.1.99`.
- Host test: `python3 scripts/test_snmp_pass.py` (builds the x86 binary, `cargo test`, mock sysfs/ethtool/bridge, 51 checks). Walked on sw2 2026-12-09: `python3 scripts/snmp_pass_walk.py`.
- Build: `ST1008F_OPENWRT_TREE=<tree> python3 scripts/build_snmp_pass.py` (mips_24kc musl, nightly build-std) stages `tmp/snmp-pass/overlay/usr/libexec/st1008f-snmp-pass`. `build_openwrt.py` does not pick the overlay up yet (as the Omada agent): live = copy the binary to `/usr/libexec/` (mv over, `/etc/init.d/snmpd restart`).
- Shipping: registrar + uci-defaults ride `openwrt/linkcheck/files`; uci-defaults 93 registers the 5 roots at first boot (`st1008f-snmp-pass-config stage`). Live: `python3 scripts/openwrt_snmp.py --pass-helper on`, or on the box `st1008f-snmp-pass-config on|off|status`. Cost: 2.1 s CPU for a walk of all roots, poll at 60 s or slower.

### Hardware run (#162, sw2, 2026-12-07T13:36-15:10+11:00)

- `python3 scripts/ramload_loop162.py -n 10`: `ramload uboot-mainline --stock-clocks --then mainline-kernel --mgmt --pre <turbo cpu=1325,ddr=662,lx=306,sram=500 + core 608 writes>` (the `retest_options boot --core 608` pre lines), plain `mainline-7.4-rc3-clean.bin` (no rc4 plain image exists), cage 8 (cage 1 has no cable).
- Result: 11 of 11 boots rc 0 (10 loop + 1 trial), 31-34 s each, 0 `WARN ... missed on the console`; rc 10/11/12/13 not seen, so the Enter nudge was not exercised.
- Tooling faults found by the run (each fixed, `git log` for the diff):

| Fault | Effect | Fix |
|---|---|---|
| default kernel `mainline-7.4-rc4.bin` missing | 10 of 10 rc 1 in 11 s | loop passes `--kernel` |
| `--cage 1` has no cable | TFTP `T T T`, rc 11 | loop passes `--cage 8` |
| board left in a U-Boot TFTP retry loop | next ramload sees no prompt, goes to the (offline) relay | `restart_board` sends Ctrl-C first |
| host connected route lost after a NIC carrier loss | TFTP replies leave by another NIC | `ensure_server_ip` re-adds the address |
| `rtk linkcheck` 21 s with 5 live cages | 14 s cap expired, rc 11 | `linkcheck.py` cap 27 s |
| OpenWrt-ours images unpack to 32.96 MiB | `Image too large: increase CONFIG_SYS_BOOTM_LEN` | defconfig 0x3000000; side build `uboot-mainline-big.bin`, `ST1008F_UBOOT_BIN` selects it |

- Selftest `sfp` (limit 0.4 s x cages + 2 s = 5 s on 8 cages). The flash image of 2026-12-05 still has `L_SFP=2` (`sfp FAIL timeout after 2 s` at its boot selftest). The repo script run on the same box: PASS 1340 ms total, per cage lan1..lan8 50 / 40 / 80 / 420 / 90 / 110 / 90 / 80 ms (lan4 = FS SFP-10G-T). RAM image `openwrt-ours-zcdef` (limit 5 s), boot-time run at uptime 28 s: PASS 4160 ms, lan1 2230 ms (GLC-T), other cages 100-220 ms.
- A Linux `reboot` left the host NIC (Selwyn enp8s0, now enp7s0 after a PCI renumber) without link in 2 of 7 flash reboots while sw2 showed lan8 up with `tx_disable 0`; `ip link set lan8 down; up` on the console restored it. Not reproduced since (#203):
  - Host kernel log 2026-12-08 (mlx4_en Link Down/Up), 12 sw2 software reboots 15:36-15:53: every one went Down ~3 s after the reboot command and Up by itself 42-60 s later; none stuck. The one long Down (14:52:40 -> 14:56:37) is sw2 held at our U-Boot prompt (`uboot-chain-env prompt`): no SerDes, link down is expected.
  - Controlled run `scripts/lan8_carrier_repro.py -n 4` (2026-12-08T22:55-23:01+11:00, sw2 rc6 flash image, host `ip monitor link`, no host change): 4 of 4 carrier 0 at +5/+15/+30 s, 1 at +60 s; host Up 45.6-46.9 s after the reboot command = within 0.2-1.4 s of the sw2 `SerDes 9 configured for 10gbase-r` line (45.5-46.3 s) and before/with `lan8: Link is Up`; sw2 sfp-p8 `link_up`, `rx_los 0`, `tx_fault 0`, `tx_disable 0`. Log `tmp/logs/lan8_carrier_repro.log`.
  - Reading: the ConnectX-3 follows the switch SerDes bring-up immediately, so there is no slow retrain on the host in the normal case. The stuck state was not captured in any log (no host-side journal for the 2 failures); cause class open (candidates: SerDes 9 up/down glitch order at boot on sw2, or mlx4 missing a short-lived signal). If it recurs: before the lan8 down/up, save host `ethtool enp7s0`, `ethtool -S enp7s0`, sw2 `cat /sys/kernel/debug/sfp-p8/state`, and `ethtool -m lan8` rx power. `lan8_carrier_repro.py` does that automatically and then toggles lan8.

## Recover

- Power-cycle via the relay: `./dev.py power off`, `./dev.py power on` (flash chain boots OpenWrt with STP). `./dev.py stock` to stop at the stock prompt.

## Line-rate loop test: selwyn -> sw2 lan3 -> cable -> lan6 -> selwyn (#182)

- `python3 scripts/iperf_hwloop.py [--only tcp-bidir,...]`: iperf3 in host netns on VLANs 991/992, ASIC-switched through the lan3 <-> lan6 fibre (1G, GLC-SX-MM). Kernel loop detect off on sw1 and sw2 for the run (sw1 shuts its DAC lan4 otherwise), STP off on sw2, watchdogs revert both switches.
- Measured 2026-11-21T02:09+11:00, 8 s runs, TCP, selwyn enp8s0 10G -> sw1 10G -> sw2 lan1 10G, sw2 on OpenWrt 7.4-rc3 both CPUs, stock bridge config:
  - One direction: 941 Mbit/s receiver. Both directions at once, unpaced: 932 Mbit/s one stream, 280-333 Mbit/s the other (which one varies per run), 200-380 retransmits, sw2 lan1 `dot1dTpPortInDiscards` +1300..2700 per run.
  - Both directions at once, each paced to 900 Mbit/s (`iperf3 --bidir -b 900M`): 900 + 900 Mbit/s, 0 retransmits, 0 discards.
  - sw2 CPU 1-2 % in every run (eth0 IRQ about 50-80 per 8 s): the path is ASIC only. Selwyn CPU at most 25 % on one core.
- Cause: unpaced TCP bursts arrive at 10G on lan1 and leave at 1G; the ASIC drops at lan1 ingress when two such streams overlap, one stream loses repeatedly. Pause is off on sw2 lan1 and sw1 lan4/lan5 (host NIC enp8s0 has RX/TX on).
- Pause A/B (`scripts/hwloop_pause_ab.py`, 2026-11-21T16:10+11:00, `tcp-bidir` unpaced, 8 s, same stack as above): `ethtool -A rx/tx on` on sw1 lan4, sw1 lan5 and sw2 lan1 changed nothing: `lan1 dot1dTpPortInDiscards` +522 (off) vs +538 (on), one stream 291 vs 251 Mbit/s, 200 vs 216 retransmits (1 run each; the earlier unpaced runs span 275-333 Mbit/s). The ASIC does not act on pause at these ports, as the `RTL930X_FORCE_EN` note in docs/hardware.md suggests. Fix stays on the sender side (pacing).
- Run 2 of that A/B lost sw2 mgmt: lan1, lan5 and lan7 ended admin-down (restore over the console did not bring them up); `UNDO_SW2` now ends with `ip link set up` on lan1/3/5/6/7. The script also joins lan3/lan6 to the bridge for the run (linkcheck keeps the looped cages out of it at boot) and undoes it.
- TBF offload (#177, 2026-11-21T17:00+11:00, sw2 7.4-rc3 flash image): `tc qdisc replace dev lan1 root tbf rate 100mbit burst 32k latency 50ms` is accepted and `tc qdisc show` prints `offloaded` (driver accepts it). Host-originated iperf3 sw2 -> selwyn: 175 Mbit/s without, 95 Mbit/s with. That flow passes the software qdisc first (`overlimits` 42018 counted), so it does not show the ASIC shaping. Hardware proof needs ASIC-forwarded traffic through the loop test (same TBF on a forwarding egress port).
- TBF hardware shaping (#177, `iperf_hwloop.py --tbf-mbit 300 --only tcp-fwd,tcp-rev --dur 8`, 2026-11-21T18:29+11:00, same loop stack, tbf root on sw2 lan3 and lan6): 286 Mbit/s receiver each direction (unshaped 941), sw2 CPU 1-2 %, qdisc counters 360 B / 4 pkt (only CPU-originated packets), 0 overlimits. The rate is enforced by the ASIC, not the software qdisc. Burst 32k gave 29 retransmits per 8 s run; one rate, one run each.
- sw2 mgmt-loss repro attempt (#182, 2026-11-21T18:30+11:00): 6 `ethtool -A lan1` on/off toggles in a row, then `hwloop_pause_ab.py --rounds 2` (4 loop runs): no port went admin-down, mgmt stayed up. The lan7 `entered disabled state` lines in sw2 dmesg are link-down events (partner side), not admin-down. Cause of the one loss not found; `UNDO_SW2` brings the ports up regardless.

## Boot-log findings on a flashed rc6 boot (#203, #204; 2026-12-07T19:30+11:00)
- `own address as source address` (bridge `br_fdb_update`, not driver code) x7 per boot, repeating every 3 s on sw2 `lan5` (addr = sw2 `lan2` MAC, vlan 1):
  - Cause: stale uci `network.x` (proto dhcp, device `lan2`, `force_link 1`, config dated 2026-12-06) on sw2: `udhcpc -i lan2` DISCOVER every 3 s (DHCP retry period), src = lan2 MAC. `lan2` is a bridge port (STP blocking toward house-switch port 6) but the raw-socket frame bypasses the blocking state; it returns via house switch -> sw1 -> sw1 lan5 -> sw2 lan5, where the local lan2 fdb entry triggers the warning.
  - Evidence: `tcpdump -e -n -vv -i lan5 ether src <lan2 MAC>` = only DHCP DISCOVER, xid constant, `secs` counting; no BPDU, no multiplication (one frame per 3 s, not a forwarding loop). `ifdown x`: last warning at uptime 1129 s, none through 1143 s.
  - Fix: `uci delete network.x; uci commit network` on sw2 (done, saved by st1008f-cfgslot). `x` is in no repo file; `testlink` (10.99.0.2/30) is also still on sw2 `lan2` while `lan2` is in `lan_vlan` (the doc above says standalone); not changed.
  - sw1 untouched (read-only): lan2 shows 10.99.0.1/30 + 192.168.25.50/24, the latter looks like a leftover DHCP lease; sw1 `uci show network` has no `x`.
  - Not verified: boot-time check-log on a fresh boot (sw2 not rebooted); sw1 as the path of the returning frame (inferred from topology, not captured on sw1).
- `zc miss` hexdump (first 3 misses per ring, `print_hex_dump` in the zc forward path of 300-39/300-43): frames to the box itself (UDP/53 replies from 192.168.25.254 to sw2) match no flow and no static rule pair, so they take the miss path = normal. Fix: `openwrt/patches-parked/300-58-net-rteth-zc-miss-no-hexdump.patch` (counter kept in debugfs `zc_miss`; compile-checked with `rteth_objcheck.py` on the rc4 object flags, `patch --dry-run` clean on the tree with 300-39/43; not built into an image).
- `config restore -`: stock OpenWrt `80_mount_root` message, printed when `/sysupgrade.tgz` exists (first boot after a keep-config sysupgrade). Not our code (`st1008f-cfgslot` prints `restored config ...` instead). Allowlisted as benign #204 in `scripts/boot_log_allowlist.txt`.
