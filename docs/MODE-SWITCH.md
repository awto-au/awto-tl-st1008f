# Mode slider: M1, M2, M3

The 3-position slider on the unit. Read once at power-up by our U-Boot and by Linux; moving it while running changes nothing until the next boot.

## What each position does

| Position | Clocks (CPU / DDR) | Switching in Linux | U-Boot network window |
|---|---|---|---|
| M1 | turbo profile (built-in default) | on: all cages bridged and forwarding, RSTP on | off |
| M2 | stock 800 / 600, always | off: every cage reaches only the CPU (see note) | on: first cage with link, 192.168.1.1 |
| M3 | turbo profile, as M1 | off, as M2 | off |
| any (fault fallback), invalid slider | stock | off, as M2 | off |

- Note (#173): `st1008f-mode` ships in every image from the 2026-11-19 build (`openwrt/linkcheck/files`); the sw1/sw2 images flashed before then lack it: M2/M3 stay bridged in Linux there.
- M2 is the escape position: stock clocks, no switching, network access to U-Boot. Always safe.
- Turbo default (owner 2026-11-18): `cpu=1350,ddr=662,lx=306,sram=500`, built into U-Boot (`TURBO_DEFAULT` in bootsel.c). No setting needed.
- Stock clocks = what TP-Link ships: CPU 800, DDR 600, LX 175, SRAM 250, SPI 25.5 MHz. Used in M2 and on any failure.
- "Switching off" = Linux per-port `isolated` flag; the bridge `switch` still holds lan1-lan8 so a host on any cage still manages the unit.
- Fault fallback = the boot fell back to the recovery path; always isolated.
- Per-port exception: `uci set network.lanN_dev.st1008f_open=1` keeps that port non-isolated in every mode (`st1008f-mode` writes `isolate=0` for it at each boot; the plain `isolate` option alone is overwritten). The sw2 port used for US-48 management: awto-terminal `network/st1008f-cabling.md`.

## The setting (optional override)

| Setting | Meaning | Written by |
|---|---|---|
| `st1008f_turbo` | replaces the built-in profile in M1 and M3, e.g. `cpu=1100,ddr=650`; keys `cpu ddr lx sram swcore`, MHz, any subset | `./dev.py uboot-chain-env turbo set PROFILE [--ssh --ip A.B.C.D]` |

- Stored in the stock env (`u-boot-env` flash area, CRC-checked). Absent or empty = the built-in default. `apply` and the installers never write it.
- An invalid override (unknown key, bad number, unsupported value) = stock clocks, one `bootsel: M1: ...: stock clocks` console line, LED latch `turbo`.
- Supported values and apply order: docs/DEFAULT-BOOT.md#clocks-by-mode-46; limits: docs/OVERCLOCK.md.
- No setting for the network window: M2 turns it on.

## M2 network window (#80)

- Before the autoboot window U-Boot opens the switch network quietly (no cage), then scans cages, one lit at a time (#222): the cage that linked in the last window first (RAM word `0x0e000018`, lost at power-off), then 1-8 (#114); empty cages (MOD-DEF0) skipped; fibre cages with DDM and no far-end light (read once, all lasers off) skipped, logged `N no light` (#114; DAC/copper/no DDM always tried); per cage laser mask + other ports admin-disabled + SerDes + copper PHY init, wait for link, dark again on expiry. First cage with link is kept (env `ethport` set to it); none = cage 1 lit as before. Sets 192.168.1.1/24, sends its console text as a broadcast (255.255.255.255) and listens on UDP :6666 for a 6 s window (far bridge forwards 4 s after link-up + ESC reaction).
- Per-cage link wait: 2.5 s fibre/DAC (stock fixed link settle 2 s, x1.25), 3 s when the module PHY is a readable 88E1111 (copper attach to link 2.4 s, #178 2026-11-20, x1.25). Expiry: cage dark, next; `netwin:` line lists each failed cage with elapsed ms and limit. Worst case = populated cages not skipped x 3 s (no link anywhere).
- Copper 88E1111: the MAC link bit reads up with no partner, so link = MAC up and module PHY BMSR link up (`rtk_sfp_phy_link`).
- Pin: stock env `netwin_cage` 1-8 = that cage only, no scan, no last-cage order, no light check (`./dev.py uboot-chain-env netwin-cage set N|off|show --ssh --ip A.B.C.D`); invalid value = scan.
- U-Boot-only (`bootsel.c`, `rtk_net.c`); no Linux twin. The Linux side lights every cage itself.
- ESC sent to UDP :6666 stops autoboot; `./dev.py netboot IMAGE` does that from the host and boots an image from RAM, no serial cable.
- Cost: only in M2 (M1/M3 unchanged unless the one-shot request below is set).
- One-shot window in any mode (#114): Linux writes `0x4e575251` ("NWRQ") to phys `0x0e000014` (the reserved record page, survives the reset: `devmem 0x0e000014 32 0x4e575251; reboot -f`); U-Boot clears it at the next boot and opens the network window even in M1/M3. No flash write. `./dev.py netboot --reboot ssh` does this itself. Measured 2026-11-20T23:0x+11:00 on sw2 (U-Boot 20261120-224023): plain M1 boot = 13.1 s from the banner to `Starting kernel` (turbo applied at 3.5 s, image copy ~9.5 s); M1 with the one-shot request = 20.2 s (network on 2.6 s, window 6 s); request word reads 0 afterwards. M1 and M3 boots are unchanged.
- Details, guards, host side: docs/UBOOT-MAINLINE.md#power-up-network-window-80-2026-11-17.

### M2 boot observed, no cabling (#178)

- 2026-12-10T21:39+11:00, sw2 slider M2 (was running an M1 boot), no cable in cage 1 (no peer), no SFP changes; `scripts/m2_boot_observe.py` = `reboot` from OpenWrt, daemon policy `pass`, console log `logs/serial/st1008-console.ts.log`. Times below = ms on the stock-banner clock of that boot.
- Chain: stock banner 0 ms -> CRC32 `5bf73ca1` of the 960 KiB slot (matches build 20261208-14:01:03, slot md5 `9cbccd89...`, = current, docs/DEFAULT-BOOT.md) -> ours at 1.27 s.
- `Mode:  M2 isolated, pins 17/18/19 = 1/0/1` at 1.34 s; `Boot: good (slot b good)`.
- Window: `rtk network on` done 2591 ms (ends 4.02 s), `netwin: cage 1 up, 192.168.1.1, netconsole broadcast 255.255.255.255` at 4.09 s (2.8 s after our banner), `Autoboot in 6 s` 4.32 s, `bootsel: M2: stock clocks` at 10.36 s. `rtk: cage 1: copper PHY 88E1111: SGMII, autoneg restarted` (cage 1 holds a GLC-T, no partner, so no link: `rtl930x-eth: cage 1 (port 0) only, link up` is the MAC side).
- Window cost: our banner to `Booting kernel` 9.1 s; `Starting kernel` at 20.3 s, OpenWrt console prompt at 29.6 s, Linux `netconsole: network logging started` at kernel 12.2 s.
- Clocks: kernel `LX 175000 kHz, CPU 800000 kHz`, 531.66 BogoMIPS (stock, no turbo). Image: OpenWrt r39096-a16b5d82d7, Linux 7.4-rc6, slot b.
- Linux in M2: `position` = M2, `/var/run/st1008f-mode` = `m2 good isolated cmdline`; 7 of 8 ports `isolated on`, one off (lan2, the US-48 `st1008f_open` port). Bridge state read-only over ssh; no port changes.
- `./dev.py check-log --boot -1`: Linux stages clean, 64 UNKNOWN lines in stage `uboot-mainline`, all from the M2 window path: `rtk network on` init trace (56 lines), `Disable port (0,N)`, `netwin:` / `rtk: cage 1:` lines, `rtl930x-eth: TX slot N not fetched after 115 us` (x4) and `stop: TX slot N ...` (x2). Not allowlisted on purpose; cause to fix in U-Boot: #221.
- Not tested: netboot from a host in cage 1, M1 vs M2 turbo comparison (slider back to M1).

### Scan and quiet window (#222, #221)

- U-Boot 20261211-092146, sw2, soft reboot, no cabling or SFP change. The slider read M1 at that time, so the window was opened with the one-shot request (`devmem 0x0e000014 32 0x4e575251; reboot -f`, same code path as M2).
- 2026-12-11T09:22+11:00: `netwin: cage 5 up, link after 0 ms (limit 2500); 1 no link in 3008 ms (limit 3000); 2 ... 3 ... 4 no link in ~3001 ms (limit 3000)`. Cage 1 = GLC-T with no partner: no link (module PHY BMSR), scan moved on; cages 3-4 no link (partner SerDes dark); cage 5 linked at once. Linux booted.
- Pin, 2026-12-11T09:23+11:00, `netwin_cage=1`: `netwin: no link, cage 1 lit; 1 no link in 3008 ms (limit 3000)`, no scan; reverted (`netwin-cage off`, read back unset).
- #221, M2 boot 2026-12-10T21:57+11:00 (build 20261210-215653, cage-1-only window): UNKNOWN lines 64 -> 2 (`netwin:` line, `Autoboot in 6 s`); no `rtk network on` trace, no `Disable port`, no `TX slot ... not fetched`.
- TX warning cause: bootm calls `eth_halt()` (netconsole build), `rtl930x_eth_stop` turns the CPU-port MAC off, netconsole then sends with state-only init (no `start()`), so every slot stays owned. Fix: `stopped` flag, sends return -ENETDOWN silently until `start()`.
- #223 (2026-12-11, sw2, M1 one-shot window, U-Boot 20261211-092146 -> 20261211-173243, no cabling change):
  - Cause: the DRAM clock step (600 -> 662 MHz, 2 ms SRAM routine with refresh off) stalls the NIC's TX DMA; first `TX slot 2 not fetched` lands right after the routine, ~90 ms before the swcore step, and every later send stays owned (~37 lines to `Starting kernel`). Not swcore, and not M2-only-clean by design: M2 never changes clocks.
  - Fix (U-Boot only, no Linux twin: Linux never changes DRAM clock under a live NIC): `turbo_run` calls `rtl930x_eth_clock_pause()` (DMA off, sends dropped silently) before and `rtl930x_eth_clock_resume()` (NIC reset + fresh rings via `start()`) after the change.
  - After: 0 `TX slot` lines, `rtl930x-eth: NIC reset` once after `turbo OK`, `check-log --boot -1` CLEAN, Linux booted. Netconsole TX after resume not verified from a host listener.
  - Test: `scripts/m2_boot_observe.py --oneshot`.
- Open: the two remaining status lines need allowlist entries or a decision; none added.

## How to read the position

- Linux: `cat /sys/bus/platform/devices/mode-switch/position` = `M1`, `M2`, `M3` or `invalid` (driver 300-06). A slider move sends a uevent `change` with `POSITION=M2`. debugfs `/sys/kernel/debug/st1008f-mode-switch/state` is the diagnostic dump only (pins, cage table).
- Console at power-up: `Mode:  M1 switch, pins 17/18/19 = 0/1/1`.
- Kernel command line: `st1008f.mode=m1` (`/proc/cmdline`); state file `/var/run/st1008f-mode`.
- Units: sw2 = M1 (cmdline 2026-11-18). sw1 = not known (no console).

## Linux side

- `/etc/init.d/st1008f-mode` (every image since 2026-11-19, #173; before `network`): reads the mode from `st1008f.mode` / `st1008f.boot`, sets uci `isolate` per port, `uci commit` only on a change. Details: docs/DEFAULT-BOOT.md#modes.
- Clocks, A/B slots, power-up chain: docs/DEFAULT-BOOT.md.
