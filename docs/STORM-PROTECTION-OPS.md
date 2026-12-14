# Storm and loop protection: operations (#111)

Facts, limits and code: [STORM-PROTECTION.md](STORM-PROTECTION.md).

## Build

- U-Boot: `./dev.py build-uboot` (or `scripts/build_uboot_mainline.py`); copies `shared/rtl930x-storm/rtl930x_storm.h`.
- Kernel: `./dev.py build-kernel` (`scripts/mainline_build_check.py`); 300-26 + the shared header. OpenWrt on mainline: `scripts/build_openwrt.py --kernel mainline`.

## Check the state

- U-Boot: `rtk storm` (meters per cage + CPU, EXCEEDED, bypass), `rtk loopdetect` (trap, cage forwarding, MAC TX/RX).
- Linux: `cat /sys/kernel/debug/rtl838x/storm`; `dmesg | grep -E 'storm|loop:'`.
- Host: `./dev.py switch-check` (`storm=` lines), `./dev.py drop-counters snap` (STORM_CONTROL total + debugfs), `./dev.py selftest` (item `storm`).

## Change at run time

- U-Boot: `rtk storm <bc> <mc> <uc>` (pps, 0 = off), `rtk storm off|on`; persistent: env `rtk_storm=off` or `rtk_storm=<bc>,<mc>,<uc>`.
- Linux: `echo "<bc> <mc> <uc>" > /sys/kernel/debug/rtl838x/storm`; `echo "loop off"` / `"loop on"` / `"unshut"` to the same file.
- Linux boot: `rtl_otto_dsa.storm_bc=N rtl_otto_dsa.storm_mc=N rtl_otto_dsa.storm_uc=N rtl_otto_dsa.loop_detect=0 rtl_otto_dsa.loop_recover_s=N`.

## Recover a shut port

- Wait `loop_recover_s` (60 s): TX/RX return by themselves, logged `loop: lanN back up`.
- Now: `echo unshut > /sys/kernel/debug/rtl838x/storm` (after removing the loop cable).

## sw2 test plan

- sw2 only (`scripts/boards.py`); never sw1. Fitted loops (CLAUDE.md Hazards, docs/hardware.md "sw2 loopbacks"): cages 3 ↔ 4 passive DAC (ports 16 ↔ 20, always transmitting), cages 7 ↔ 8 fibre (ports 26 ↔ 27).
- The storm guard (`storm_watch.py --guard`) runs automatically under every `./dev.py` hardware command; its trip (2 × 1 s samples over max(2000 pps, 20 × baseline)) is the pass/fail witness for anything that reaches the host.
- Steps L2-L5 keep the management cage out of the test bridge: a loop never reaches the house LAN.
- Script the console steps into one `./dev.py` flow (CLAUDE.md: no hand-typed sequences); each step = one quick check, no repeats.
- Every boot: `./dev.py check-log`. The probe line is allowlisted; `loop:` / `storm:` warnings are not, so steps L3-L5 are expected to flag them (a real event).

### U1: U-Boot defaults

- `./dev.py ramload uboot-mainline`, then `rtk storm` and `rtk loopdetect`.
- Expect: boot line `rtk: storm control bc/mc/uc 10000/20000/20000 ...`; cages 1-8: `broadcast 10000 pps/1000 multicast 20000 pps/2000 unknown-unicast 20000 pps/2000`; cpu: same with `unknown-unicast off` (pps read back via the 1000/1014 conversion: ±1); bypass bpdu 1 rma 1 rtkpkt 1; mode 0x00000000; trap `to CPU`; every cage `forwards to cages 0x0000000`, `guard` line.
- Fails if: a meter reads `off`, the trap is OFF, or `LOOP POSSIBLE` shows without `port-isolation off`.

### L1: Linux defaults

- `./dev.py ramload mainline-kernel` (initramfs) with a 300-26 kernel.
- Expect: dmesg `storm control bc/mc/uc 10000/20000/20000 pps per port, loop detect on (period 100 ms, recover 60 s) (#111)`; debugfs as U1 plus `loop: on, period 100 ms, recover 60 s, probes 0`.
- Management traffic (SSH, TFTP) over the mgmt cage works as before (meters only drop floods).
- CPU-port meter: a ping flood (`ping -f -b` on a test bridge, short) from the switch; `storm_s` on `cpu` > 0 means CPU TX is metered (open item).

### L2: STP blocks the loop (no shut)

- Bridge `br-t` = lan3 + lan4 only, `stp_state 1`, forward_delay 2 s; bring both up (cage 3 ↔ 4 DAC).
- Expect: STP blocks one port within ~4 s; `probes` rises 10/s per forwarding port; `ignored` rises (probe from the forwarding port lands on the blocked one); `loops 0`, no `SHUT`, no dmesg `loop:`.
- Also read the drop/trap side: the probe reaching the CPU with RLDP reason (trapped) vs flooded. Trapped = `ignored` counts but the blocked port's MIB shows no RX broadcast forwarding; record which in STORM-PROTECTION.md (open item).

### L3: loop without STP: shut within 0.1-0.3 s

- `br-t` = lan3 + lan4, `stp_state 0` (both forwarding at once).
- Expect within ≤ 0.5 s of the ports forwarding: dmesg `loop: probe sent on lan3 came back on lan4: lan4 shut down for 60 s (#111)` (or lan4 → lan3 → lan4 shut: higher port shut either way); debugfs `lan4: loops 1 last with lan3 SHUT 5x s left`; `rtk`-style MAC read: `MAC_L2_PORT_CTRL(20)` bits 1:0 = 0.
- During the < 0.3 s storm: `storm_s` on lan3/lan4 0 or 1, drop reason STORM_CONTROL > 0 possible. Host storm guard: no trip (traffic stayed in br-t).

### L4: recovery and re-detection

- Leave L3 cabled. Expect at +60 s: `loop: lan4 back up after 60 s, probing again`, then a new `loop:` shut within 0.3 s (after the 3 s holdoff); `loops 2`.
- `echo "loop off"` → lan4 TX/RX on, no new shut (now only the meters hold the loop: go straight to L5 or tear down).

### L5: meters alone cap a loop

- `br-t` = lan3 + lan4, `stp_state 0`, `echo "loop off"` first; seed one broadcast (`arping -b -c 1 -I br-t` or the bridge's own ARP).
- Expect: `NOW` on lan3/lan4 broadcast, `storm_s` rising 1/s, dmesg `storm: lan3 broadcast over the limit, excess dropped`; drop-counters STORM_CONTROL nonzero each read; CPU load bounded (≤ 2 × 10000 pps of broadcast reach the CPU).
- Tear down after ≤ 10 s: `echo "loop on"` → shut within 0.3 s (proves L3 again from a running storm), then delete br-t.
- Repeat L3 once on the fibre pair 7 ↔ 8 (lasers on both cages: one pair lit at a time).

### L6: management bridge (last, only after L3 + L5 pass)

- OpenWrt (flash layout, bridge `switch` with STP on, mgmt cage included) + cage 3 ↔ 4 added: STP blocks (L2 behaviour), no `loop:` line.
- Then STP off on `switch` (the 2026-10-10 incident shape): expect a `loop:` shut ≤ 0.3 s and the host storm guard not tripping. If it trips, the relay kill ends the test: record the storm_watch log and dmesg in #111.
- Run: `./dev.py ramload openwrt-ours-6.18`, then `./dev.py storm-test l6` (fibre pair 7 ↔ 8 by default, `--pair` to change).
- lan1 (mgmt/uplink) is taken out of `switch` for the test: the loop never reaches sw1 or the house LAN. Same bridge, kernel and netifd path; a shut that takes 0.3 s would still put ~0.3 s of storm on the uplink if lan1 stayed in.
- STP-on half (L2 behaviour in `switch`) not scripted yet.

## After the test

- Results (pass/fail per step, trapped vs flooded, CPU-port meter yes/no) go in STORM-PROTECTION.md with date + commit.
- #111 step 4 (owner 2026-11-07): SPG only — `allow-lit` count ≤ 16000000 and ≤ 2 s (HIDDEN-FEATURES.md); storm_watch and the loop guards unchanged; sw2 test `./dev.py spg-test stage5`.

## Loop test (sw1 <-> sw2, `./dev.py loop-test`)

- Closes the two real inter-unit links (sw1 lan2 <-> sw2 lan3 DAC, sw1 lan8 <-> sw2 lan7 fibre) in a test bridge `br-looptest` on each unit and checks what the CPU sees and does. Script: `scripts/loop_test.py`; log `tmp/logs/loop_test.log`, raw per-unit files `tmp/logs/loop_test/<ts>/<unit>/`, one JSON row per run `tmp/logs/loop_test.jsonl`.
- Run: `./dev.py loop-test [--stp-off] [--cold] [--dry-run]`; about 40 s, SSH only (no console, no power, no flash).
  - Default (join): fibre pair in `br-looptest` first (one link, no loop), RSTP settles 5 s, then the DAC pair joins = the loop closes. Phase 1 window 7 s.
  - `--stp-off`: phase 2 after phase 1: STP off on the test bridge only, ports forced forwarding, bounded 3 s, loop detect must shut a port.
  - `--cold`: both links join the fresh bridges at once.
  - `--dry-run`: read-only pre-flight, clock calibration and the plan; changes nothing.
- Pre-flight refuses (nothing changed) when: `cabling_map.py` (read-only) does not show the pair as expected, a loop port is not up 10G, `switch` STP is off or ustpd missing, storm meters broadcast/multicast off on a loop port or the CPU port, loop detect off, a port already shut, a house port (sw2 lan2/lan4/lan5) in the plan, the host's management MAC learned behind a loop port, `/tmp/loop_test` or `br-looptest` left over.
- Safety:
  - House ports are never in the loop; sw1 has no other path than the pair, so it is unreachable from the host from the port move until the revert (about 20 s); the host waits for it.
  - Each unit runs a detached on-box actor (all timing, snapshots, revert) plus a watchdog (own pid file, started first): actor gone after the planned end, or still running 25 s later, = watchdog kills it and runs the same `revert.sh` (bridge down and deleted, `unshut`, ports back into `switch`, `network restart` if `switch.1` lost its address).
  - Host waits for both units until watchdog deadline + 20 s; expiry = run reported UNREACHABLE, rc 2 (console/relay needed).
  - The units' clocks differ from the host by 0.2-1.9 s and from each other: the host calibrates each clock from a `date +%s` stream (error about 10 ms) and gives each actor an epoch second plus an extra delay so both start at one host instant.
- Pass (items in the log; PASS / WARN / FAIL; rc 0 unless FAIL):
  - a. Exactly one of the four loop ports blocking after the loop closes, time to block (own-clock events, aligned to a few ms); a2. all four forwarding at once for 0 s (WARN up to 1.5 s).
  - b1. No `loop:` shut during RSTP (`loops` delta 0; `probes` rises 1/s per forwarding port, `ignored` rises). b2 (`--stp-off`): loop detect shuts a port within 3 s of the loop forming (`loop: probe sent on lanA came back on lanB`).
  - c. Non-root unit: BPDUs on both loop ports (tcpdump `stp or LLDP`, rx counters); root unit: rx on at least the forwarding link.
  - d. Loop ports: 1 s mean rx < 200 pps in phase 1, <= 37500 in phase 2 (1.25 x the ingress meters bc 10000 + mc 20000); sw2 lan2/lan4/lan5 peak pps <= max(2 x baseline, baseline + 1000); d2: house port STP state stays forwarding (WARN if not).
  - e. `bridge link` and `bridge vlan` of the loop ports equal to before, no `br-looptest`, no shut port, runtime log gate (`runtime_log_check.py`) shows no new UNKNOWN/ERROR other than the expected `loop:`/`storm:`/own-address lines of phase 2.

### Results (2026-12-15, sw1 + sw2 both 7.4-rc6 flash images, ustpd RSTP, loop detect on with 1 s probe period, meters bc/mc 10000/20000 pps)

- Run `./dev.py loop-test --stp-off` 2026-12-15T10:27-10:28+11:00 (`tmp/logs/loop_test/20261215-102805`), sw1 is the root (lower bridge MAC):
  - Loop closed 11.02 s (sw1) / 11.07 s (sw2) after the common start; sw2 lan3 blocking 0.11 s later, both units stable 0.5 s after the close; all four forwarding at once 0.00 s.
  - Phase 1 (7 s): `loops` 0 on both, sw2 probes +108 ignored +25, sw1 probes +24 ignored +8; sw2 (non-root) tcpdump BPDU/LLDP frames lan3 16, lan7 15; sw1 (root) lan2 0 rx, lan8 2 rx in the 3 s steady window (the root side of the blocked link hears nothing). Loop port peak 8 pps, house ports 4-24 pps (baseline 15).
  - Phase 2 (STP off, ports forced forwarding): loop formed 0.02 s after STP off; `loop: probe sent on lan3 came back on lan7: lan7 shut down` 0.99 s after the loop formed on sw2, `lan2 ... lan8` 0.84 s on sw1 (higher port number shut; both ends of the fibre link); returned probes counted `loops` sw2 lan7 2989, sw1 lan8 154. Port MIB peak (250 ms samples): sw2 lan3/lan7 908 pps, sw1 lan2/lan8 13.9k/14.5k pps, max 1 s mean rx 3481 pps (ceiling 37500); house ports unchanged (24 pps peak).
  - Revert: ports back in `switch`, states equal to before, no shut port; runtime log: only the expected `loop:` line x1 per unit.
  - sw2 lan5 (US-48 fibre, house side) not forwarding 7.3 s during the run (other runs 6.0-14.6 s): blocking -> learning -> forwarding when lan3 leaves `switch` and again when it returns; cause not isolated (WARN d2).
- Run `./dev.py loop-test --cold` 2026-12-15T10:28-10:29+11:00: both blocked/forwarding within 0.15 s of the join, no all-forwarding window, no `loop:` line.
- Findings made while building it (each handled in the script):
  - A new bridge needs `ubus call ustp add_bridge '{"name":..,"proto":"rstp",...}'` before `stp_state 1`; without it the kernel logs `failed to start userspace STP (64512)` and falls back to kernel STP (`stp_state` 1, 4 s + 4 s per port).
  - `stp_state 0` on a converged user-STP bridge leaves a blocking port blocking; the loop only opens after `bridge link set dev X state 3`.
  - SFP watch resets the root-side port of a blocked link: sw1 lan8 `no rx packets for 10 s: link down/up` 12 s after the loop closed (kernel STP run), because the blocked peer sends nothing. Phase windows are kept under 10 s for that reason. #200.
  - Early script versions spun `date`/`sleep 0` forks on the boxes; sw2 then killed random userland (`sh`, `date`) with SIGSEGV in 3 of the first 4 runs. None in the last 4 runs after the fork spin was removed (builtin-only spin, sleeps of whole seconds). sw1 never.
  - sw1's clock moves against the host between runs (offset 0.8-1.9 s over 10 min).

