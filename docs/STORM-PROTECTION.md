# Storm and loop protection (#111)

- The switch caps flood traffic in hardware and shuts a looped port, on by default, in U-Boot and Linux.
- Storm control = RTL9303 ingress meters. Loop detection = our probe frames + the RLDP trap + a MAC shut; the chip has no hardware loop detection.
- Bridge STP stays on (#43); loop detection is the second line behind it.
- Status 2026-10-13: built (U-Boot, kernel next-20261009). Not yet run on hardware; test plan: [STORM-PROTECTION-OPS.md](STORM-PROTECTION-OPS.md).
- Steps: [STORM-PROTECTION-OPS.md](STORM-PROTECTION-OPS.md).

## Code

- `shared/rtl930x-storm/rtl930x_storm.h` — registers, defaults, meter set/get, EXCEED flags. Shared core: the builds copy it into U-Boot and the kernel; edit only here.
- U-Boot: `uboot-port/board/tplink/tl-st1008f/rtk_storm.c` — defaults at `rtk network on` (and after a stock `network on`); `rtk storm`, `rtk loopdetect`.
- Linux: `openwrt/patches/300-26-realtek-rtl930x-storm-control-loop-detect.patch` — `drivers/net/dsa/rtl83xx/storm.c`, armed at switch probe (RTL930x only).
- Mainline kernel path only (`mainline_build_check.py`, `build_openwrt.py --kernel mainline`). The OpenWrt 6.18 build (`--kernel 6.18`) does not carry 300-26.

## Hardware (SDK sources)

- Sources: Realtek SDK `swcore_rtl9300.h`, `dal_longan_rate.c`, `dal_longan_trap.c` (GPL-2.0; [SDK-SOURCES.md](SDK-SOURCES.md)).
- Three ingress meters per port, ports 0-28 (28 = CPU): broadcast, multicast, unicast. Over the rate = dropped; no other action exists.
- Per-port mode `STORM_PORT_CTRL` 0x8A6C bit per port: 0 = pps, 1 = 16 kbps units. Shared by the three meters.
- Meter = 64 bit at base + 8 × port; word +0 = TYPE[25] EN[24] RATE[23:0], word +4 = BURST[15:0]. Word order from the stock loader's `reg_field_set_in_buf`.

| Meter | Base | LB_RST | EXCEED |
|---|---|---|---|
| unicast | 0x8A70 | 0x8B58 | 0x8B5C |
| multicast | 0x8B60 | 0x8C48 | 0x8C4C |
| broadcast | 0x8C50 | 0x8D38 | 0x8D3C |

- TYPE (UC/MC only): 0 = unknown only (DLF / unknown MC), 1 = known + unknown.
- RATE in pps mode: SDK writes rate × 1000 / 1014 (rounded, "LONGAN SS-528"); max 0xFFFFFF. BURST in packets (pps mode), max 0xFFFF.
- LB_RST: bit per port, bucket reset; the SDK writes it after every meter change. EXCEED: bit per port, 1 = rate exceeded, write 1 to clear.
- `STORM_CTRL` 0x8A60: `ADMIT_*` = frame type bypasses the meters: RIP 6, DHCP 5, ARPREQ 4, RMA 3, BPDU 2, RTKPKT 1, IGMP 0; INC_IFG 9 (bps mode).
- Per-protocol meters (DHCP 0x98A4, BPDU 0x9920, IGMP 0x999C, ARP 0x9A18; + 4 × port; EN 20, RATE 16:8 pps, BURST 7:0): not used.
- Drop counter: drop reason 60 `STORM_CONTROL` (0xB6A8), global, 16 bit, clear on read ([drop_counters.py](../scripts/drop_counters.py)). No storm interrupt.
- Reset state (2026-10-12 register snapshot, our U-Boot, no `network on`): every meter EN 0, RATE 0xFFFFF, BURST 0xFF; `STORM_CTRL` 0; mode 0 (pps); `RLDP_RLPP_CTRL` 0. Stock firmware never enables them.
- Loop: `RLDP_RLPP_CTRL` 0xA250 `RLDP_RLPP_TRAP[1:0]`: 0 forward, 1 trap to CPU, 2 master CPU. Matches ethertype 0x8899 frames classified RLDP/RLPP. CPU queue: `QM_RSN2CPUQID_CTRL_7` 0xA360 [9:5].
- No RLDP protocol in the SDK drops (no `rtk_rldp_*`). Vendor ST5008F `loopbackDetection` uses an ACL trap, not this register.
- Port shut: `MAC_L2_PORT_CTRL` 0x3268 + 64 × port, TX_EN 1, RX_EN 0. OpenWrt phylink `link_up` sets both again (handled, below).

## Limits

| Meter | Default | Mode | Burst |
|---|---|---|---|
| broadcast | 10000 pps | — | 1000 |
| multicast | 20000 pps | all (TYPE 1) | 2000 |
| unknown unicast | 20000 pps | unknown only (TYPE 0) | 2000 |

- Applied to the 8 cage ports, pps mode. Burst = 100 ms of the rate.
- CPU port (CPU-originated floods): broadcast + multicast only. No unknown-unicast meter: tagged CPU TX may count as unknown unicast and would cap the NAT/routing path (#65) at 20000 pps.
- Line rate, 64 B frames: 14.88 Mpps at 10G, 1.488 Mpps at 1G. The broadcast cap is 0.07 % of 10G, 0.7 % of 1G.
- Normal LAN broadcast (ARP, DHCP, NetBIOS) is tens to hundreds of pps: the cap leaves ≥ 50× headroom; bursts ride the bucket.
- Multicast 20000 pps ≈ 240 Mbit/s of 1500 B frames: room for mDNS/SSDP and several IPTV streams. All multicast, not only unknown: without IGMP snooping offload every group floods anyway.
- Unicast meter counts only unknown destinations (flooded); learned unicast is never metered.
- Bypass on (`ADMIT_BPDU`, `ADMIT_RMA`, `ADMIT_RTKPKT`): STP, LACP/LLDP and our loop probes still pass during a storm.
- Worst case into the CPU: 8 ports × 10000 broadcast pps.
- Override: U-Boot env `rtk_storm` (`off` or `<bc>,<mc>,<uc>`), `rtk storm <bc> <mc> <uc>`; Linux `rtl_otto_dsa.storm_bc|storm_mc|storm_uc=` on the command line, or debugfs at run time. 0 = that meter off.

## Loop detection (Linux, 300-26)

- RLDP trap set to CPU at probe.
- Every `loop_period_ms` (default 100, clamp 20..5000, read-only param `rtl_otto_dsa.loop_period_ms`): a probe out of each user port that is a forwarding bridge member with carrier.
  - 60 B: DA ff:ff:ff:ff:ff:ff, SA 02:93:03:4c:44:<port> (no real host: learning it is harmless), ethertype 0x8899, proto 0x03 (RLDP), "STLD", tx port, per-boot random nonce, sequence.
- RX: an `ETH_P_ALL` packet tap on each user netdev (runs before the bridge rx_handler; `ignore_outgoing`, no TX clones). Frees its reference before the bridge, so no extra clone per CPU-path frame.
- A probe with our nonce, sent on port A, received on port B:
  - Loop when A and B are both forwarding members of the same bridge (A = B counts: a loop outside the switch).
  - Otherwise counted `ignored` (STP blocks one side, or different bridges: the ASIC cannot loop it).
  - Probes from another switch (other nonce) are ignored.
- Action: MAC TX/RX of the higher port number off; `dev_warn` `loop: probe sent on lanA came back on lanB: lanB shut down for 60 s (#111)`.
- Recovery: after `loop_recover_s` (60 s) TX/RX back on (if the MAC link is up), carrier restored, 3 s probe holdoff on that port, then probing resumes; a loop still cabled is shut again within 3.1 s (holdoff + one 100 ms probe period, #240).
- Slow tick, fixed 1 s (storm flags, shut re-clear, recover countdown; not the probe period): while shut it re-clears TX/RX (phylink `link_up` sets them on a link flap).
- Netdev carrier is dropped while shut (STP sees a link down and restarts the port discarding, #240); restored on recovery if the MAC link is up, else phylink raises it on link up. State shows in debugfs.
- Detection time ≤ one probe period (100 ms) + one frame round trip. The meters cap the storm meanwhile.
- CPU cost, from code: 10 probes/s per forwarding port (60 B each), at most 8 user ports = 80 probes/s sent, each flooded to the other bridge members; no extra register reads (those stay on the 1 s tick).
- The probe reaches the CPU either way: trapped (RLDP rule) or, if the chip does not classify proto 0x03 as RLDP, flooded as a broadcast. The trap only stops it circulating. Which one happens is still unverified (test plan).

## Storm reporting (Linux, 300-26)

- EXCEED flags read + cleared every 1 s (slow tick): `dev_warn` `storm: lanN broadcast over the limit, excess dropped (#111)` on the first period, `dev_info` `... back under the limit` at the end.
- Per port and meter: seconds with the flag set (`storm_s`).
- debugfs `/sys/kernel/debug/rtl838x/storm` (0600):
  - Read: mode, bypass bits, trap; per port each meter `pps/burst`, `storm_s`, `NOW`; loop state, probes, ignored; per port loops, last partner, `SHUT n s left`.
  - Write: `<bc> <mc> <uc>` (pps, 0 = off), `loop on`, `loop off` (also re-opens shut ports), `unshut`.
- Module params (read-only at run time): `storm_bc`, `storm_mc`, `storm_uc`, `loop_detect`, `loop_recover_s`.
- Reported by: `st1008f-selftest` item `storm` ([SELFTEST.md](SELFTEST.md)), `./dev.py switch-check` (`storm=` lines), `./dev.py drop-counters snap|diff` (debugfs after the counters).

## U-Boot

- `rtk network on` and `rtk_guard_after_stock()` (after a stock `network on`) program the meters on the 8 cages + CPU and the RLDP trap.
- No loop detection task: U-Boot has no background loop. The isolation guard (every cage forwards to the CPU only, #19) means no cage loop can form while our U-Boot owns the switch.
- `rtk storm [show | clear | on | off | <bc> <mc> <uc>]`: per port meters, EXCEEDED flags (`clear` clears them), bypass bits, drop counter (read clears it).
- `rtk loopdetect`: trap state; per cage the cages it can forward to (isolation table read), MAC TX/RX; `LOOP POSSIBLE` after `rtk port-isolation off`.
- Boot log line `rtk: storm control bc/mc/uc 10000/20000/20000 pps per port, loop-probe trap on (env rtk_storm=default)` (allowlisted).
- Size: +4.3 KiB (488241 B image, 2026-10-13).

## Open

- RLDP classification of our proto 0x03 probe (trapped vs flooded): test plan step L2.
- Whether TX tagged frames from the CPU count against the CPU port's ingress meters: test plan step L1.
- Tool guards (#70 SPG refusals, storm_watch relay kill) become warnings/logging only after the sw2 test (#111 step 4).

## Measured on sw2 (2026-10-13T18:20-18:26+11:00)

Conditions: our U-Boot RAM-loaded (U1), mainline kernel next-20261009 + 300-26 RAM-loaded (L1-L5); `./dev.py storm-test`; test bridge `br-t` = lan7 + lan8 (fibre loop 7 <-> 8), mgmt cage never in it; host storm guard armed, no trip.

| Step | Result |
|---|---|
| U1 U-Boot defaults | pass: every cage bc/mc/uc 10000/20000/20000 pps, CPU uc off, bypass bpdu/rma/rtkpkt 1, probe trap to CPU, cages forward to CPU only |
| L1 Linux defaults | pass: same meters, `loop: on, period <ms>, recover 60 s` |
| L2 STP on | pass: lan8 blocking (state 4), probes sent, no shut |
| L3 STP off | pass: `probe sent on lan7 came back on lan8: lan8 shut down for 60 s` within 2 s |
| L4 recovery | pass: `lan8 back up after 60 s`, shut again |
| L5 meters alone (`loop off`) | pass: the loop circulates multicast; meters cap it (`storm_s` 3-4, `storm: lanN multicast over the limit, excess dropped`), loadavg 0.36; `loop on` then shuts lan8 within 1 s |

- `loops` counts every returned probe while the loop runs (hundreds per event), not events.
- DAC pair 3 <-> 4 does not link under the mainline kernel (lan3 never up, lan4 flaps): the #112 DAC media fix is in the OpenWrt tree only. Fibre pair used instead.
## Measured on sw2: L6 (2026-10-14T20:53+11:00)

Conditions: OpenWrt 6.18.55 local image with 300-26 (build after 99f92b9; UC default off), RAM-loaded; `./dev.py storm-test l6`; lan7 + lan8 (fibre loop) added to OpenWrt's `switch` bridge with STP off; lan1 (uplink to sw1) taken out of `switch` first and put back after; host storm guard armed, no trip.

- Result: pass. `loop: probe sent on lan7 came back on lan8: lan8 shut down for 60 s`, read 7 s after `ip link set up` (links + one probe period); `storm_s` 0 on both ports (the loop was cut before the meters engaged).
- Defaults read back from debugfs: bc 10000 / mc 20000 pps per port, unknown-unicast off, CPU port same; loop on, recover 60 s.
- First attempt aborted on a long console line (BusyBox echo check) and left the loop up 12 s: loop detect had already shut lan8 (`dmesg`); torn down by hand. L6 now uses short commands and tears down in `finally`.

## Loop test sw1 <-> sw2 (2026-12-15)

- Real loop over the DAC + fibre pair on two units: RSTP blocks one link within 0.2 s of the join, no loop detect action; with STP off loop detect shuts a port 0.8-1.0 s after the loop forms, storm bounded. Steps, numbers, findings: [STORM-PROTECTION-OPS.md](STORM-PROTECTION-OPS.md#loop-test-sw1---sw2-devpy-loop-test).

## Loop detect vs RSTP (#240)

- Facts, sw2 dmesg 2026-12-12 (uptime 778-1444 s, rc6v, ustpd):
  - 10:14:23 `probe sent on lan5 came back on lan5: lan5 shut down for 60 s` (own probe reflected by sw1 while its US-48 ports came up).
  - 839 s lan5 back up, probe sent on lan5 came back on lan7: lan7 shut 60 s. Then every 60 s until 1444 s (11 cycles, 22 lines): `lan7 back up after 60 s` and `probe sent on lan7 came back on lan5` in the same millisecond (0.3-0.6 ms apart).
  - Ended only at `network restart` on sw2 (10:25:10). debugfs `lan7: loops 1474 last with lan5`. sw1: 0 `loop:` lines.
- Mechanism (inferred from the log + `ustpd` source; ustpd log level is ERROR, no per-port ubus query exists, so roles were not read live):
  - Shut = MAC RX/TX off, netdev carrier stays up (design above), so ustpd sees no link event; kernel state stays as ustpd set it.
  - A shut port gets no BPDUs: info ages out (max_age 6 s), the port becomes designated/root and forwarding.
  - Re-enable: first probe goes out in the same work tick while the kernel state is still forwarding, long before the first BPDU (about 1 s hello) reaches ustpd, so the detector shuts it again. Self-sustaining; ustpd never gets to block lan7.
  - `shut = max(tx, rx)`: the higher port number is shut regardless of role (lan5, the root port, was shut first).
  - Storm meters are not the cause: `bypass bpdu 1`, BPDUs are not metered.
- Not reproduced: sw1 lan5 module was moved by hand before the test; with the pair rewired (sw1-lan1 <-> sw2-lan5, sw1-lan8 <-> sw2-lan7) a link flap alone does not trigger it (below).
- Pair flap, 2026-12-12 21:37-21:40 +11:00, rc6v both, 0.2 s-class event log (`scripts/rstp_pair_test.py`, log `tmp/logs/rstp_pair_test.log`):
  - Round A (sw1-lan8 down 3 s) and B (sw2-lan7 down 3 s): both ends disabled 0.22 s after the command; up: blocking 4.4 s after (link-up incl. SFP), sw1-lan8 learning then forwarding 0.6-1.2 s after blocking; sw2-lan7 stays blocking; never both forwarding; no `loop:`/`storm:` line.
  - Baseline lan1/lan5 link loss (module pulled by hand): sw2-lan7 blocking to forwarding within 0.1 s of the link-down event.
  - Round C (edge-port topology change): skipped, sw1-lan3 has no carrier.
- Fix (rc6w, `openwrt/patches/300-26`, `storm_work()` / `probe_rcv()` / `port_shut()`):
  1. Probe holdoff `LOOP_HOLDOFF_MS` 3000 after a port re-opens (`hold_until[p]`): no probe sent on it, probes returned on or from it ignored. Waits for: the peer's first BPDU (hello 1 s) so ustpd restarts the port. 3 s = 3 hello periods (RSTP's own loss limit, max_age 6 s / 2); on expiry probing resumes, a real loop is shut again within one probe period.
  2. Shut drops the netdev carrier (`carrier_off[p]`); recovery restores it when the MAC link status (`RTL930X_MAC_LINK_STS`, latched, read twice) is up, otherwise phylink does on link up.
  3. `shut = max(tx, rx)` unchanged: roles are not visible in-kernel (both ends read forwarding when a probe returns), and 1+2 remove the oscillation without it.
- Tests sw2 rc6w, sw1 still rc6v, 2026-12-12 22:06-22:09 +11:00 (`scripts/rstp_pair_test.py`, log `tmp/logs/rstp_pair_test.log`):
  - A (sw1-lan8 down 3 s), B (sw2-lan7 down 3 s), C (sw1-lan1 primary link down 3 s, 75 s observed): never both forwarding; sw2-lan7 forwarding 0.1 s after the lan5 loss, back to blocking 1 s after lan5 returned; no `loop:` line on either unit, no 60 s cycle.
  - The shut path (carrier drop/restore, holdoff) is not exercised on hardware: no non-looping way to trigger it; the 10:14 trigger did not recur. Real-loop proof is `./dev.py storm-test` L3/L4/L6 (physical loop on a looped cage pair, bench only), not run here.
  - Boot of sw2 (rc6w, slot a): `storm: lan5/lan7 broadcast over the limit` for 1 s at 39 s uptime (both inter-switch ports), no shut. sw1 was not booting (it ran rc6v).
    - dmesg: lan5 forwarding from 26.6 s; no port-state change 26.6-37.4 s (PHY bring-up of lan2/lan3 on the same boot, 31.6-37.3 s); then lan6/lan8/lan7 learning+forwarding at 37.5-37.8 s; lan7 back to blocking at 38.87 s. lan5 and lan7 both forwarding 37.82-38.87 s (1.05 s) = the storm window (ustpd timers expired during the gap, BPDUs processed afterwards).
    - Not inherent to RSTP: the usual handshake keeps one port blocking. Seen once in 3 sw2 boots on rc6w and 0 of 7 boots (sw2 x3, sw1 x4) on rc6x. Cause of the ~11 s gap not proven; no change applied, not allowlisted. Next occurrence: capture `bridge link` + ustpd state at 25-40 s.

## 100 ms probe period: loop-test storm FAIL (2026-12-15, rc7g, #234)
- Setup: sw2 rc7g (`loop_period_ms` 100), sw1 rc7f (1 s), `./dev.py loop-test --stp-off`. Logs `tmp/logs/loop-test-rc7g-sw2.out`, `-run1.out`, `-run3.out`; control rc7f on both: `tmp/logs/loop_test.log` (10:28), sw2 reflashed rc7f 11:52 `tmp/logs/loop-test-rc7f-sw2-run2.out`.
- Result: rc7g 3 of 3 runs FAIL check d (phase 2 peak 330k-1.4M pps on the loop ports, 1 s mean 82k-550k vs ceiling 37.5k); rc7f/1 s on the same unit and cabling: peak 1.1k, PASS. Detection was fast in all runs (sw2 shut 0.07-0.09 s after the loop formed). Only the probe period differs.
- Not a sampling artefact: `samples.txt` = netdev rx/tx_packets (port MIB), 4 Hz; the ring is closed in counters (sw2 lan7 rx = sw2 lan3 tx = sw1 lan2 rx, one direction); no meter flag (`storm_s` 0 on every port after the run).
- Flood = the loop probes themselves: pcap on sw2 lan3/lan7 during phase 2 (`tmp/logs/loop_test/rc7g-pcap/`) is mostly ethertype 0x8899 broadcast with our probe source MACs (`02:93:03:4c:44:<port>`), hundreds in 3 s against ~30 sent; they bypass the meters (`bypass rtkpkt 1`), so a ring of two forwarding ports keeps them alive.
- Shut port does not stay shut: sw2 lan7 goes disabled -> blocking -> forwarding 0.2-0.6 s after the shut, repeatedly (carrier returns via phylink; the 1 s slow tick re-clears TX/RX only once a second). Bursts in the counters coincide with these open windows (run1: +82k at the 18.36 s re-open, +20k at 20.45 s). The 1 s control shows the same re-open pattern (`disabled` each 1.04 s) but sends 1 probe/s instead of 10/s, so almost nothing gets in per window.
- Conclusion: 100 ms is not safe to flash on sw1 as is. Detection speed is fine; the open windows + probes at 10/s per port let unmetered probes circulate.
- Not caused by: sampling, 32-bit MIB wrap (values < 2^31), the fresh reboot. lan5 d2 WARN (30.6 s not forwarding) is identical on rc7f and rc7g on a fresh boot: not the image.
- Proposed fix (untested, needs a build, tag rc7h) in `storm_work()`:
  1. Re-clear shut ports on every tick (`period_ms`), not only on the 1 s slow tick: open window <= 100 ms.
  2. While a port of the bridge is shut, send no probes on its forwarding siblings (the loop is already cut; probing resumes on recovery/holdoff).
  3. Re-test: `loop-test --stp-off` x3 on rc7h sw2 (sw1 stays rc7f); pass = check d peak <= 37.5k.
