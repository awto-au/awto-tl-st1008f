# Default boot: OpenWrt on our 7.3 kernel, recovery OpenWrt fallback (#73)

Design + code 2026-10-12 (modes: owner 2026-10-12); nothing run on the board. Flash writes: standing approval except the stock U-Boot area (CLAUDE.md). Steps: [DEFAULT-BOOT-OPS.md](DEFAULT-BOOT-OPS.md).

## Goal and constraints

- Default = OpenWrt userspace (uci, netifd, fw4, overlay, sysupgrade, failsafe) on our 7.3 kernel, built in the local OpenWrt buildroot (#73 track 1).
- An OpenWrt fallback that boots without a host.
- Loop safety (#19, storm 2026-10-10): bridge STP on before a second port forwards.
- Mode switch picks switch or isolated-management behaviour (owner 2026-10-12, [Modes](#modes)).
- Boot selection without per-boot flash writes.

## Today

- Power-up: stock U-Boot → saved `bootcmd` → CRC check → our U-Boot from `jffs2-log` (0x200000) → 1 s ESC window (2 s before 2026-12-12, #114) → `bootsel fast` (clocks by mode, [below](#clocks-by-mode-46)) → `bootm 0xb4300000` → flash OpenWrt.
- `firmware` 0x300000-0x2000000 (29 MiB), split by OpenWrt `mtdsplit` (boot log 2026-10-11):

| Part | Flash | Size |
|---|---|---|
| kernel (uImage, magic 0x93030000) | 0x0300000-0x0630000 | 3.19 MiB |
| rootfs (squashfs) | 0x0630000-0x0870000 | 2.25 MiB |
| rootfs_data (JFFS2 overlay) | 0x0870000-0x2000000 | 23.56 MiB |

- The installed OpenWrt cannot stay as the fallback bit for bit: its DTS gives `firmware` all 29 MiB and its overlay owns everything after the squashfs, so any second image there gets overwritten by JFFS2 writes and GC.

## Power-up chain

Chain-load from stock (#47 option A, live since 2026-10-11, fd16464).

- Stock env (`./dev.py uboot-chain-env apply`, one `saveenv`, 0.7 s; #105):
  - `bootcmd_stock=boota` (stock's own flash boot)
  - `ub_ld=cp.b 0x94200000 0x81000000 0xf0000` (960 KiB slot from the mmio window, both units; [growing](#growing-the-chain-slot-155))
  - `ub_ck=crc32 0x81000000 0xefffc 0x80ffff00; cmp.l 0x80ffff00 0x810efffc 1` (slot CRC vs its last word; sw1 `0x7fffc` / `0x8107fffc`)
  - `ub_go=mw.l 0xa0f80000 0xa5a51008; go 0x81000000` (marker, run)
  - `bootcmd=run ub_ld ub_ck ub_go; run bootcmd_stock`
  - Stock has no hush and no `crc32 -v`: `run` stops at the first var whose last command fails (`cmp.l` rc 1, U-Boot 2011.12 `do_run`), `;` goes on → mismatch = stock `boota` = flash OpenWrt at stock clocks, not a hang. Not yet verified on the board: `uboot-chain-env test-bad` ([OPS](DEFAULT-BOOT-OPS.md#chain-slot-check-105)).
  - Stock `crc32` = zlib CRC32 (whole-flash `dd984f95` matched the host, 2026-10-08).
  - Each var ≤ 14 words (stock `CONFIG_SYS_MAXARGS` 16).
  - `bootdelay=1` kept: stock's 1 s Esc window is the only serial path in if our U-Boot or its env breaks; `bootdelay=0` dropped (owner 2026-10-12, #81; [UBOOT-REFERENCE.md](UBOOT-REFERENCE.md#boot-timing-before-the-countdown-81)).
- Slot (`tmp/tftp/uboot-mainline-chain.bin`, `scripts/uboot_chain_image.py`): 960 KiB default (`UBOOT_CHAIN_SLOT=0x80000` / `--chain-slot` for sw1's 512 KiB, one definition in `scripts/uboot_chain_layout.py`); `u-boot.bin` at 0, 0xff pad, trailer at SLOT-0x40 (0xeffc0) = magic `ST1008F-UBOOT` + v1, image size, image CRC32, build name; last word = CRC32 of bytes 0..SLOT-5 (0-0xefffb).
  - Image ≤ SLOT-0x40 (0x7ffc0) B (build fails above).
  - Code at offset 0: the pre-#105 env (`cp.b …; go`, no check) still boots a new slot; the new env falls back to `boota` on a pre-#105 raw image (its last word is erased flash). Install and env apply work in either order.
- Our U-Boot: `./dev.py uboot-chain-install` → `jffs2-log` (mtd4, 0x200000-0x2fffff, unmounted by OpenWrt; overlay is `rootfs_data`); host checks the slot CRCs before sending; blank check before the first write; read-back md5 (console) or read-back + CRC re-check on the host (SSH).
- `uboot-chain-env apply` checks the flash slot with the stock commands before `saveenv`; refuses on a mismatch unless `--allow-fallback`.
- `uboot-chain-env apply|revert|turbo --ssh --ip A.B.C.D` (no console, e.g. sw1): checks `/etc/fw_env.config` = the single `u-boot-env` copy (`/dev/mtdN 0x0 0x10000`, #86) and that `fw_printenv` reads (ethaddr present); `apply` also pulls the jffs2-log slot and checks its CRCs on the host; one `fw_setenv -s` write; `fw_printenv` read-back of every var + `ethaddr` unchanged. board_guard is skipped for `--ssh` (SSH only, no console or relay).
- Marker `0xa5a51008` @ `0xa0f80000` (cleared on read) = chained boot → autoboot; RAM-loaded (no marker) = prompt.
- Our U-Boot accepts the Realtek uImage magic, so `bootm 0xb4300000` boots the flash OpenWrt directly.
- Timing (2026-10-11, `uboot-chain-env boot`, real power cycle): ours up 2.4 s after power-on; `clocks fast` (CPU 1 GHz) 1.1 s later; flash OpenWrt console 23.2 s later; bridge STP on. Re-verified 2026-10-11T21:30+11:00.
- SPI 122.5 MHz in the fast profile (M1/M3), stock in M2; both slots must carry 300-59 ([SPI-LINUX.md](SPI-LINUX.md#fallback)).
- Stock U-Boot does chain-load only (#81): every flow is to work as if stock never ran, with no dependency on stock `rtk network on` (#80, #51).
- Undo: `./dev.py uboot-chain-env revert` (`bootcmd=boota`, `ub_*` cleared). Interrupting the stock countdown still gives the stock prompt.
- Options not taken (#47): B = replace the stock U-Boot payload in `u-boot`, keeping the stock SPL (must match the SPL's hard-coded copy length `0xc1c78`; a bad write bricks without an external programmer); C = own SPL (DDR/PLL init), needed for DDR overclock at boot. Both write `0x0`-`0xDFFFF`, which is banned.

### Growing the chain slot (#155)

- Decision: owner 2026-11-07 ([DECISIONS.md](DECISIONS.md)); 512 KiB -> 960 KiB (`0xF0000`) inside `jffs2-log`, `jffs2-cfg` later if needed. Image 515,769 B vs limit 0x7ffc0 (~8 KB slack) is why.
- One parameter: `UBOOT_CHAIN_SLOT` or `--chain-slot` (`uboot_chain_layout.py`; used by image builder, env, installer, build, flash guard, `ramload --from-flash`). Default 0xF0000; both units migrated (sw2 2026-11-20, sw1 2026-11-21: `uboot-chain-install-ssh`, then `uboot-chain-env apply --ssh` straight after, no reboot between: the old 512 KiB env would load a truncated image).
- Migrated: sw2 2026-11-20T09:12-09:14+11:00 (backups of u-boot-env, u-boot-env2, jffs2-log in `private/backup-155/`): install over ssh (read-back PASS), `uboot-chain-env apply --ssh`, warm reboot: stock CRC `3b9471ea` over 0x81000000-0x810efffb, our U-Boot ran, kernel started; `test-bad` PASS (check failed -> stock `boota` -> flash OpenWrt). Image 522,569 B, 460,407 B below the 0xeffc0 limit.
- Refused: not 64 KiB aligned; end past 0x2EFFFF (`bootstate` 0x2F0000); RAM copy past stock U-Boot (0x83f00000); env/image length mismatch (host pre-check in `uboot-chain-env test|test-bad|apply`, before any board contact); `apply --allow-fallback` at a non-default size.
- 960 KiB env: `ub_ld=cp.b 0x94200000 0x81000000 0xf0000`, `ub_ck=crc32 0x81000000 0xefffc 0x80ffff00; cmp.l 0x80ffff00 0x810efffc 1`.
- sw2 slot carries `SYS_BOOTM_LEN=0x3000000` since 2026-12-08 (#202): `uboot-chain-install-ssh` read-back md5 `82d6aad3`, u-boot `20261208-102307`; warm `reboot` chains to it, ESC at the 2 s window gives the prompt, flash OpenWrt rc6d boots slot b, check-log clean. sw1 still the old limit.
- Installed 2026-12-13 on sw1 (.48) and sw2 (.56), no reboot: `uboot-chain-install-ssh` read-back PASS, md5 `80f01efcde6ffcb97bc87c27a64b5336` (960 KiB slot), slot CRC32 `b8cf3092`, image 536,180 B, u-boot `20261213-082654` (`2026.07-st1008f-91c9010-dirty`). Contains the RX_LOS bit fix (91c9010, #236) and SFP I2C `clock-frequency=<50000>` on sfp_i2c0..7 (#241); takes effect at the next reboot of each unit (banner shows the build id).
- Both units same chained U-Boot since 2026-12-11 (#73, owner: make both switches the same): build `20261211-173243` (e72de84, #223 NIC pause across the DRAM clock step), slot md5 `c1003739527554329eeffc793d4b7bd5` (960 KiB, slot CRC32 `3ddb8665`), read back from `mtd4` over ssh on both (sw2 17:32, sw1 17:43+11:00, no reboot). Saved env (`fw_printenv`) identical on both: `bootcmd`, `ub_ld`, `ub_ck`, `ub_go`, `st1008f_turbo=cpu=1325,ddr=662,sram=500,swcore=608`, `bootdelay=1`; no `netwin_cage`. Only difference: `ethaddr` (per unit, must differ). `uboot-chain-env` has no `show` mode: read with `fw_printenv`.
- Check: `python3 scripts/uboot_chain_layout.py --selftest` (default strings byte-equal to the live env; default rebuild of the live slots byte-identical; 960 KiB build + cross-length failures).
- Migration (sw2 only; sw1 needs the owner's go), all with `UBOOT_CHAIN_SLOT=0xF0000`:
  - 1 back up env (`fw_printenv`) and `jffs2-log` (`head -c 0x100000 /dev/mtdblock4`) to `private/`.
  - 2 `./dev.py build-uboot` -> 960 KiB `uboot-mainline-chain.bin`.
  - 3 `./dev.py uboot-chain-install --overwrite` (or `uboot-chain-install-ssh`): host checks the image at 960 KiB, flash guard 0x200000+0xF0000, read-back.
  - 4 old 512 KiB env + new image: slot CRC fails -> stock `boota` -> OpenWrt (safe window, not a brick).
  - 5 `./dev.py uboot-chain-env apply` (refuses unless the flash slot verifies at 960 KiB), cold power cycle, check banner + `bootm` slot a (`uboot-chain-env boot`).
  - 6 `uboot-chain-env test-bad` must end in stock `boota` (verified at 960 KiB on sw2, 2026-11-20).
- Rollback: ESC in stock's 1 s countdown -> `./dev.py uboot-chain-env revert` (`bootcmd=boota`). To go back to 512 KiB: build + install a 512 KiB slot with `UBOOT_CHAIN_SLOT=0x80000`, then `apply` with the same variable.
- Open: stock use of `jffs2-cfg`/`jffs2-log` (`flerase`); boot-time cost of the 960 KiB `cp.b` at 25.5 MHz SPI.

## Stock U-Boot area protection (#81)

Layered gates against writing `0x0`-`0xDFFFF` (stock LOADER):

- U-Boot SPI driver (0c8e150): refuses program/erase starting in `0x0`-`0xFFFFF`, chip erase, WRSR1/2/3, block lock/unlock ([UBOOT-MAINLINE.md](UBOOT-MAINLINE.md#spi-nor-stage-3-read-only)).
- DTS: mainline `tplink-tl-st1008f-v2.dts` has every partition `read-only`; upstream OpenWrt DTS has `u-boot` and `u-boot-env2` `read-only`, `u-boot-env` writable (`fw_setenv` needs it). Checked in the built DTBs (mainline 7.3, `openwrt-ours-initramfs`, upstream `openwrt-initramfs`).
- `scripts/flash_guard.py` (`./dev.py flash-guard` selftest, 74/74):
  - `check_chain_slot` (#155): chain-slot writes only inside 0x200000-0x2EFFFF, 64 KiB aligned (never `bootstate` 0x2F0000).
  - `check_range`: refuses any overlap with `0x0`-`0xDFFFF`, empty or off-chip ranges.
  - `check_mtd`: refuses unknown names and mtd0 (upstream, stock-label and split layouts).
  - `check_cmd`: `sf write/update/erase`, OpenWrt `mtd write/erase/-e`, `flashcp`, `flash_erase`, `dd of=`, `> /dev/mtd`, rw `mount` of an mtd, U-Boot `cp`/`mw`/`erase` into the flash window, `flerase`, `upgrade loader|rom`, `*force`, `sysupgrade`, `fw_setenv`, `saveenv`.
  - Called by `Console.send`/`send_checked`, by the console daemon on every completed line (refused line → Ctrl-C on the board + error reply; `policy` op too), and up front in `uboot-chain-install`, `uboot-chain-env`, `default-boot install|revert`.
  - Limit: U-Boot `$vars` in `cp`/`mw` are not resolved; in `sf` they are refused (fails closed).
- Open: W25Q256 status-register block protect (BP/TB) for the bottom region. Power-of-two granularity also covers the env sectors, so it is last, once the env is final.

## A/B slots

Chosen 2026-10-14 (#117, owner): two full slots. Replaces option A (22 MiB primary + 7 MiB recovery initramfs); the old options table is in git history.

| MTD | Flash | Size | Holds | Written by |
|---|---|---|---|---|
| u-boot, u-boot-env, u-boot-env2 | 0x0000000 | 1 MiB | stock | - |
| jffs2-cfg | 0x0100000 | 1 MiB | stock data | - |
| jffs2-log | 0x0200000 | 960 KiB | our U-Boot (960 KiB slot, both units since 2026-11-27, #155) | `uboot-chain-install` |
| bootstate | 0x02f0000 | 64 KiB | good + trial slot | Linux (`st1008f-slot`) |
| firmware_a | 0x0300000 | 14.5 MiB | uImage + squashfs + overlay | sysupgrade |
| firmware_b | 0x1180000 | 14.5 MiB | uImage + squashfs + overlay | sysupgrade |

- Slots = stock TP-Link `runtime1` / `runtime2` (same offsets and size, `scripts/flash_guard.py`).
- Per-slot overlay, not shared: `rootfs_data` = the slot after its image. sysupgrade's keep-config writes the config into the new slot; a rollback boots the old slot with the config that went with it. No fstools change.
- Slot use, 2026-10-14 image (6,816,425 B), sw2: kernel 0x310000 (3.1 MiB), squashfs to 0x650000 (3.3 MiB), `rootfs_data` 0x830000 (8.2 MiB); overlay used 368 KiB (config + our files).
- Only the booted slot is split: `openwrt,cmdline-match` on both slot nodes, honoured by the uImage splitter (`openwrt/patches/300-33`). Slot a = `!st1008f.slot=b` (default: stock `boota` passes no slot), slot b = `st1008f.slot=b`.
- Image: `IMAGE_SIZE := 14848k`, `DEVICE_COMPAT_VERSION := 2.0`; board.d sets the device to 2.0. A 1.0 image (single 29 MiB `firmware`) is refused without `-F`: written into a slot it would split slot a's range.
- Migration from a 1.0 image: `./dev.py openwrt-sysupgrade-ssh --ip IP --force` once (image lands in slot a, config kept).

### bootstate record

- One line at the start of `bootstate`: `S1AB g=<a|b> t=<a|b|-> c=<crc32 hex of the first 12 bytes>`. No valid record = slot a, as before A/B.
- Written only by Linux: `/lib/st1008f-slot.sh` (CRC32 from the gzip trailer; `mtd write`, read back). U-Boot only reads it (mmio window), so U-Boot still writes no flash.
- sysupgrade (`/lib/upgrade/st1008f-ab.sh`, `platform.sh` hook): writes the slot not running, then `g=<running> t=<new>`. A failed record write leaves the running slot booting next.
- `/etc/init.d/st1008f-slot` (START 99, every image): bridge `switch` with STP on within 15 s → `st1008f-slot mark-good`: `g=<booted> t=-`, attempt record 0. A trial that never confirmed is logged (`trial slot X did not confirm`).
- By hand: `st1008f-slot` (show), `st1008f-slot boot a|b` (trial on next boot).

### Boot selection (our U-Boot, `uboot-port/board/tplink/tl-st1008f/bootsel.c`)

Chained boot only (`ramload` boots never autoboot). First match wins:

| # | Condition | Boot |
|---|---|---|
| 1 | ESC during the 1 s `bootdelay` | prompt, no idle reset |
| 2 | Stock env `st1008f_boot=prompt` | prompt |
| 3 | No valid bootstate | legacy: slot a, watchdog off before `bootm` |
| 4 | Good slot uImage header bad, other slot fine | other slot |
| 5 | No trial, or stock env `st1008f_boot=good` | good slot |
| 6 | Trial slot header bad | good slot (LED `trial-bad`) |
| 7 | Attempt record ≥ 2 | good slot (LED `unconfirmed`) |
| 8 | else | attempts + 1, trial slot; its `bootm` falls through to the good slot |

- `bootargs`: `st1008f.mode=m1|m2|m3 st1008f.slot=a|b st1008f.boot=good|trial|legacy`.
- `bootm 0xb4300000` (a) / `0xb5180000` (b) from the mmio window.
- The mode switch picks clocks, not the slot (owner #46): [Clocks by mode](#clocks-by-mode-46).

### Measured on sw2 (2026-10-14T21:25-21:41+11:00)

- Our U-Boot with no bootstate, old 1.0 image: `Boot: legacy (no bootstate record: slot a as before A/B)`, boots as before.
- `--force` migration: slot a split (`firmware_a` → kernel, rootfs, `rootfs_data` 0x830000), config kept, `slot a marked good`. First-boot overlay erase 23.3 s (131 blocks, 178 ms each: blocks carry old JFFS2 cleanmarkers, so 300-32 skips none).
- Upgrade from a: `A/B: running slot a, writing slot b` → `Boot: trial (trial slot b attempt 1/2, fallback slot a)` → `st1008f.slot=b`, only `firmware_b` split, config kept, `slot b marked good`.
- Rollback: `st1008f-slot boot a`, two boots stopped at our prompt (unconfirmed) → attempts 1/2, 2/2 → `Boot: good (2 trial boots of slot a not confirmed by Linux)` → slot b logs `trial slot a did not confirm: back on slot b`, record `good b, trial -`, attempts 0.
- First run of the hook failed safe: stage2's ramdisk lacked `head`, the record write failed, the board stayed on slot a (`RAMFS_COPY_BIN += head`).
- Hang during a trial (2026-10-15T01:07-01:10+11:00): `st1008f-slot boot a`, then `./dev.py uboot-chain-env hang-test --slot a` (attempt 1/2, `init=/bin/sh`). Slot a held the pre-#138 image (no `watchdog.open_timeout`): no reset in 60 s, as before #138. After a warm reboot: `Boot: trial (trial slot a attempt 2/2, fallback slot b)`, normal boot, `slot a marked good`. Same test on the #138 image (slot b): SoC reset 6 s after `/bin/sh`.

### Autoboot stop and prompt (#46, #105)

- Countdown `Autoboot in 1 s, ESC for the prompt` (2 s until owner 2026-12-12, #114): ESC (0x1b) only (`CONFIG_AUTOBOOT_KEYED`, stop string `\x1b`); other bytes are ignored, so line noise cannot stop an unattended boot. Owner 2026-10-13.
- Always on: the build fails without `AUTOBOOT_KEYED` / `BOOT_RETRY` (`#error` in `bootsel.c`); `bootsel` sets `bootdelay=1` (6 in the network window) and clears `bootstopkey` / `bootdelaykey` (env is RAM-only, `ENV_IS_NOWHERE`).
- Ctrl-C is ignored while `bootcmd` runs (keyed autoboot without `AUTOBOOT_KEYED_CTRLC`).
- Prompt after a failed autoboot: `bootcmd` sets `bootretry=300` first, so the prompt resets the board after 300 s without console input (`CONFIG_RESET_TO_RETRY`); each command restarts the 300 s. ESC never runs `bootcmd`, so a stopped prompt never times out. `BOOT_RETRY_TIME=-1` = off for `ramload` sessions.
  - Waits for: a person at the console to start typing. Expected ≤ 240 s, x1.25 = 300 s (owner accepted 2026-10-13). Expiry: `Timeout waiting for command`, reset → attempt count → good slot after 2.
- Not covered: env flag `st1008f_boot=prompt` (owner-chosen prompt, no timeout).
- Stock env flag: read-only from `u-boot-env` (0xe0000, 64 KiB, big-endian CRC32 over 0x10000 − 4 at offset 4, checked against the 2026-10-08 backup). Setting it is a flash write: `fw_setenv st1008f_boot fallback` (uboot-envtools, default package) or stock `setenv` + `saveenv`.
- `bootsel` command: slots, flag, record, WDT state, what a chained boot would do now + its `st1008f.mode`; `bootsel clear`; `bootsel wdt on|off|<ms>`.

### Attempt record (RAM)

- Phys `0x0e000000` (KSEG1 `0xae000000`), 3 words: magic `0x5b007ec0`, attempts, ~attempts. Invalid (cold boot: DRAM content random) = 0.
- Above `bootm` decompression (0x00100000 + ≤ 16 MiB) and below relocated U-Boot (top of 256 MiB). `reserved-memory` `no-map` in both kernels' DTS.
- Confirmed by Linux: `st1008f-slot mark-good` (every image, [bootstate record](#bootstate-record)) and, in `--default-boot` images, `/etc/init.d/st1008f-bootok` (START=99), which also checks `isolated` mode. Both write magic + 0 via `devmem`. O_SYNC `/dev/mem` = uncached mapping, so the write is in DRAM before any reset.
- Unconfirmed boots: panic (`CONFIG_PANIC_TIMEOUT=1` in OpenWrt: reboot after 1 s), watchdog reset, hang, no bridge, STP off (switch), a port not isolated (isolated; forced on), no mode state. Two in a row on a trial slot → good slot.
- A power cycle loses the record (DRAM): the trial slot gets 2 fresh attempts.
- DRAM keeps the record across a SoC watchdog reset and a switch-core reset through the stock preloader and stock U-Boot (sw2, 2026-10-13T10:05-10:07+11:00: `5b007ec0 00000000 ffffffff` read back at the stock prompt after each, #105).

### Watchdog

- SoC watchdog `WDTCNTRR` `0xb8003260`, `WDTINTRR` `+4`, `WDT_CTRL` `+8` (Linux `realtek_otto_wdt`; `WDT_RESET_MODE` 0 = SDK "full chip"). Tick = 2^(25+prescale) / LX kHz; LX 175 MHz → 192/383/767/1534 ms, max 33 ticks = 50.6 s.
- `bootsel fast` arms it on every mode (re-armed after a turbo change, at the new LX); the primary's fallback `bootm` re-arms it (`bootsel wdt on`); disarmed only before the prompt or the legacy `bootm`.
- `bootsel wdt on` = 12 s (prescale 2, 16 ticks of 767 ms). Covers `bootm` → kernel watchdog probe: chain log 2026-10-11 = ~23 s ours → console, of which kernel 14.3 s and bootdelay 1 s → ~8 s `bootm` (flash read + LZMA at stock SPI) + ~1 s to probe ≈ 9 s, x1.25 → 12 s. Expiry = SoC reset → counted attempt.
- `openwrt/patches/300-15`: probe used to write `CTRL_DEFAULT` (watchdog off). Now an enabled watchdog stays on, `WDOG_HW_RUNNING`: the core pings until procd opens `/dev/watchdog` (procd: 30 s timeout, 5 s ping). Without it, probe (~1 s) → procd (~13 s) is uncovered. The recovery kernel (6.18) needs the same patch.
- `bootsel fast` (#101) arms it (13 s) before `clocks fast`; legacy boots disarm before `bootm`.
- Warm resets come back by themselves (sw2, 2026-10-13, chain on, #105):
  - flash OpenWrt (W25Q256 in 4-byte mode), procd feeding stopped (`ubus call system watchdog '{"stop":true}'`): SoC reset 30 s later → stock → ours (`bootsel fast`, 1000/650) → OpenWrt console, no relay;
  - our U-Boot after `sf probe` (EN4B): `reset` (switch-core RST_GLB_CTRL) → stock banner, SPL reads flash fine;
  - our U-Boot `bootsel wdt 1000`: SoC reset after ~1.2 s → stock banner.
- `watchdog.open_timeout=92` (OpenWrt board DTS bootargs, #138): after it the kernel no longer feeds the running SoC watchdog while userspace has `/dev/watchdog` closed, so a hang before or between procd's opens resets the board instead of sitting until power is cut (2026-10-15 boot-link-check: console silent ~30 s after `Run /sbin/init` until the relay).
  - Sizing: the deadline also governs procd's close/re-open (preinit -> init). Last `procd: - watchdog -` over 182 logged 6.18 boots (2026-10-15): 5.73-73.38 s, median 12.38 s; the 73 s boots are first boots after a sysupgrade with the pre-300-32 overlay erase. 73.38 x 1.25 = 92 s.
  - 5 s (first attempt, sized from procd's first open only, 1.89-3.28 s over 204 boots) reset sw2 at procd's re-open at 5.73 s in 1 of 8 rounds.
  - Not in the mainline DTS: its initramfs `/init` is a shell and never opens the watchdog.
- Not measured: LX at boot.

## Modes

Owner decision 2026-10-12 (#73, #46); U-Boot side changed 2026-10-13 (#46): the switch no longer selects the recovery image.

What each position does (clocks, Linux switching, network window): [MODE-SWITCH.md](MODE-SWITCH.md). Implementation below.

- Management (all modes): bridge `switch` stays one bridge with lan1-lan8, STP on; isolation = per-port `isolated` flag. Plug a host into any cage → management.
- Fault fallback in M1 = isolated: the recovery image is a management image. One-line change in `st1008f-mode` (`want=` rule) if switching should continue.
- `/etc/init.d/st1008f-mode` (START=19, before `network` at 20):
  - mode from `/proc/cmdline` `st1008f.mode` / `st1008f.boot`; none (RAM boot, legacy U-Boot) → debugfs `/sys/kernel/debug/st1008f-mode-switch/state` `position` (300-06); none → `unknown` = isolated.
  - sets uci `isolate` 1/0 on each port's `device` section (02_network creates one per lanN for its MAC; created if missing); `uci commit` only when it changed = flash write only on a mode change.
  - state → `/var/run/st1008f-mode` (`<mode> <image> switch|isolated cmdline|gpio`).
- netifd (`device.c` `isolate`, `system-linux.c`) writes `brport/isolated` right after `SIOCBRADDIF`; with STP on the port is still listening, so no frame forwards before isolation.
- Mode is read at boot only; moving the switch at runtime changes nothing until the next boot (the 1G/2.5G speed pattern still follows at runtime, 300-06).
- Legacy boot (no recovery image, flash OpenWrt 25.12.4 on 6.18 upstream): kernel ignores `bootargs` (`MIPS_CMDLINE_FROM_DTB`), no `st1008f-mode` → M2 = switch as today, STP saved (#43).

### Clocks by mode (#46)

- `bootsel fast` in `bootcmd`: M1 and M3 → turbo profile (built-in default `cpu=1350,ddr=662,lx=306,sram=500`, or the `st1008f_turbo` override); M2 and invalid → stock clocks (CPU 800, DDR 600, LX 175, SPI 25.5). Linux mode per [MODE-SWITCH.md](MODE-SWITCH.md). Message: `bootsel: M2: stock clocks (turbo profile in M1 and M3)`.
- M2 stays stock on purpose: the slider position that is always safe. Every failure path below still gives stock clocks; a reset during the change gives stock on the next boot.
- Override profile in the stock env (CRC-checked, read-only), stored like `ethaddr`; absent or empty = the built-in default: `st1008f_turbo=cpu=1100,ddr=650,lx=175`.
  - Keys `cpu`, `ddr`, `lx`, `sram`, `swcore` in MHz, any subset (missing = keep); `swcore_xp=1` unlocks experimental swcore values; `spi=25|122` (missing = 122; the 2nd unconfirmed trial boot and the good-slot fallback after it run `spi=25`). ≤ 62 chars, values ≤ 4 digits.
  - Supported: cpu 800 (stock /4), 1000, 1050 (/3), 1100-1425 step 25 (/2, VCO 2200-2850; 1450+ hung, [OVERCLOCK.md](OVERCLOCK.md)); ddr = a `clocks set mem` bin; lx 175 204 245 306; sram 250 500; swcore 245 306 408 (stock VCO 2450, default: absent = register untouched), 508 575 608 658 (code 1, higher SW VCO; 608 = recommended maximum; 575/658 put LX at 246/247 and 508/608 at 305/304, an `lx=` key must match within 1 %), 612 only with `swcore_xp=1` (code 0, wedges forwarding) (table `swc_pts` in clocks.c, host copy `TURBO_SETS`/`SWCORE_LX` in uboot_chain_env.py; #148). Longest profile (all keys + `swcore_xp=1`) is 57 chars, one env word.
  - Bad env CRC (override unreadable → default), unknown key, bad number, unsupported value → stock clocks, one `bootsel: M1: …: stock clocks` line, LED fallback latch `turbo`.
  - Apply (`otto_turbo`, clocks.c): raising = DDR (nosr) first, CPU (+ SRAM select, same re-lock) last; lowering CPU = CPU first (#101: DDR changes at the lower CPU rate); tREFI 4608 clk if DDR > 600; DRAM prefetch with an overclock; swcore (e220 + e214 + e200 bit 30 relock, read back; refuses NOR/SPI above stock and LX outside the LX set; never in the SRAM routines), then LX (skipped while a VCO point holds LX). Whole change sits inside the REC_CLK magic + armed watchdog: a hang resets to stock clocks next boot. Any failure → revert to the starting clocks, `clocks: turbo reverted = …` with the reason above it.
- `turbo` command at our prompt, any mode (M1/M2 too): `turbo` = stored profile, `turbo show` = profile + live clocks, `turbo cpu=1400 ddr=662 lx=306 sram=500` (or one domain) = ad hoc, env untouched. Same checks. Host: `./dev.py turbo [PROFILE|show] [--no-cycle]` (power-cycle, ESC, command).
  - Written only by `./dev.py uboot-chain-env turbo set PROFILE [--ssh --ip A.B.C.D]` (host checks it with the same rules first); `apply` and the installers never write one.
- **Default = the built-in turbo profile in M1 and M3, stock clocks in M2** (owner 2026-11-18: turbo is proven; supersedes the 2026-10-13 stock-everywhere default). An invalid override profile gives stock clocks.
  - sw2: M1 (console log, every chained boot through 2026-10-13T10:23+11:00, `Mode:  M1 switch, pins 17/18/19 = 0/1/1`).
  - sw1: not known (no console; flash OpenWrt 6.18 has no mode readout). Owner to check the slider before its next power-up.
- Unfinished change (watchdog reset during it): record word `REC+3` still set → next boot stock clocks, the one after retries.
- CPU PLL no lock: re-lock at the previous values; still off the PLL → `reset` with the record word set (next boot stock); a reset that returns → the armed watchdog fires.
- `clocks fast` (prompt) = `turbo cpu=1000 ddr=650`, as before.

### Clock-change bounds (#105)

- CPU PLL lock: `CPU_PLL_READY` poll bounded by SoC timer TC5 (1 MHz from LX, `0xb8003250`), not the CPU clock. Expected ≤ 200 us (no datasheet lock time; assumed worst), x1.25 = 250 us (owner accepted 2026-10-13). READY was set on the first poll in 415 logged changes. Expiry: CPU stays on the alternate clock, `clocks: CPU PLL not locked after 250 us`.
- `clocks: locked after N us (routine M us)`: M comes from TC5 = proof the time base counts.
- UART drain before a change: 17 chars x 10 bits at the console baud, x1.25 (1.8 ms at 115200), `timer_get_us`; expiry logged, the change goes ahead.
- CPU on the alternate clock: `get_tbclk()`, `clocks`, `ft_board_setup` use a measured rate (2 x CP0 Count over 1000 us of TC5, once per episode). TC5 not counting (1000 us not reached within 750000 Counts = 1.25 ms at 1.2 GHz) → logged, PLL-decoded rate kept.

### Hardware offload of isolation

- rtl83xx (`files-6.18` and our 7.3 copy, identical): `port_pre_bridge_flags` accepts `BR_ISOLATED`; `port_bridge_flags` stores it and calls `rtldsa_update_port_member()`.
- `rtldsa_update_port_member()`: two ports forward to each other only if not both isolated; CPU port always in the mask; written with `traffic_set()` = RTL930x `PORT_ISO_CTRL` table (per source port: allowed egress mask). Hardware-enforced for forwarded and flooded frames, no patch needed.
- Bridge (software) also drops isolated → isolated (`br_skb_isolated`), for frames that reach the CPU.
- Not measured on the board: test in [DEFAULT-BOOT-OPS.md](DEFAULT-BOOT-OPS.md) "Mode tests".

### Kernel command line

- OpenWrt realtek default `MIPS_CMDLINE_FROM_DTB` ignores U-Boot `bootargs`. Both images use `MIPS_CMDLINE_DTB_EXTEND`: DT `bootargs` (`earlycon`) + U-Boot argv (`fw_init_cmdline()` in `realtek_fixup_fdt`).
  - 6.18 (recovery): `openwrt/backport-6.18/openwrt-tree.patch` (`config-6.18`).
  - 7.3 (primary): `PORT73` in `scripts/build_openwrt.py`; needs `build-openwrt --kernel mainline --regen-config` (the overlay logs a WARN while `config-7.3` lacks it).
- Stock U-Boot `bootargs` is empty (`ramload` paths): nothing added. `MTD_CMDLINE_PARTS=y`: a `mtdparts=` in `bootargs` would override the DT layout; neither U-Boot sets one.

### Mode switch hardware

- Stock meaning (`rtk.ko`, our 300-06 driver): speed pattern for 1G/2.5G modules (M2 = cages 1-4 1G, 5-8 2.5G); M3 = pattern 3. 10G optics and copper modules are untouched. Boot/isolation meanings are on top; the speed pattern still applies under both images.
- Runtime switch moves under the 300-06 driver (2026-10-11T23:25+11:00, 7.3 minimal kernel 8914a2d, RAM boot, #64): boot M1 pattern 1 (pins 0/1/1); M2 pattern 2 (1/0/1), split works (cage 3 GLC-T media 2, cage 7 GLC-T `will not set because of unmatched pattern`); M3 pattern 3 (1/1/0), both GLC-T refused; back to M1 pattern 1. 10G modules unaffected; no reset, no oops.
  - Mid-travel M1 → M2 reads 1/1/1 (no pin grounded between detents) → a full re-apply at pattern 3 (stock would reset the switch here). No debounce beyond the stock 30 ms settle; open (#64).
  - Classification (M1 smoke boot, 80ab8df): GLC-SX-MM (1G) is classed `10G fiber insert` / media 5 (its EEPROM sets 10G compliance bits; same as stock); PTB3370553 matches no vendor class → media 7, untouched.
  - Speed changes themselves not yet tested (need switch netdevs).

## Config (primary and recovery)

`openwrt/default-boot/files/etc/uci-defaults/90-st1008f-defaults`, on top of OpenWrt's generated defaults for this board (`02_network`: bridge device `switch` = lan1-lan8, bridge-vlan 1, interface `lan` on `switch.1`, per-port `device` sections with MACs from env `ethaddr` `16:b0:46:e9:0d:c0`):

| uci | Value | Why |
|---|---|---|
| `network.switch.stp` / `stp_proto` | 1 / `rstp` | loop safety (#19); RSTP via ustpd (owner 2026-12-12, #114) |
| `network.switch.forward_delay` / `max_age` | 4 / 6 | ustpd minimums; legacy-STP peer forwards 8 s after link |
| `network.lan.proto` | dhcp | house LAN: reservation `.48` (below) |
| `network.lan_fb` | static 192.168.0.1/24 on `switch.1` | always-present fallback, TP-Link convention |
| `network.lan6` | dhcpv6 on `switch.1`, `reqprefix no` | SLAAC (+ DHCPv6 if offered); link-local is automatic |
| `dhcp.lan` | `ignore 1`, `dhcpv6`/`ra`/`ndp` disabled | never a DHCP/RA server on someone's LAN |
| firewall zone `lan` | + `lan_fb`, `lan6` | input accept on the fallback |

- Bridge name stays `switch` (OpenWrt realtek default; `ramload`, `st1008f-bootok`, `default-boot` rely on it), not `br-lan`.
- Aliases bind to `switch.1` directly, not `@lan`: an alias on a DHCP interface stays down until a lease.
- DHCP reservation (owner action): `.48` (registry block `st1008f-1`) for the `switch.1` MAC (expected `16:b0:46:e9:0d:c0`; check `ip link show switch.1`). Until then `ramload`/`mode-watch` tools that use `.48` need it, or reach `192.168.0.1` from a host with a 192.168.0.x/24 address.
- Fallback address change: edit `network.lan_fb.ipaddr`/`netmask` (`uci set …; uci commit network; /etc/init.d/network reload`) on the primary (persists, sysupgrade keeps it); for both images edit `90-st1008f-defaults` and rebuild. Avoid the house subnet 192.168.25.0/24 (clash).
- uci-defaults run in `/etc/init.d/boot` (START=10), before `st1008f-mode` (19) and `network` (20): the bridge is created with STP on; ustpd (START=15) runs RSTP on it (`stp_state` 2): RSTP peer forwards after the handshake (< 1 s), host port after edge detection (3 s), legacy-STP peer after 2 x 4 s. No ustpd = kernel STP, same timers. rtl83xx offloads the port state.
- SSH: dropbear defaults, root with blank password = today's flash OpenWrt. fw4: default lan zone.
- Recovery: same config (tmpfs: uci-defaults every boot = immutable known-good).
- Primary: `90-st1008f-defaults` changes `lan` only while it is still the factory lan (c402392, #191). It used to rerun on every new A/B overlay and replace the kept config with DHCP + 192.168.0.1.
- `99_fwenv-store-ethaddr` (OpenWrt realtek) writes `u-boot-env` when `ethaddr` is empty or `00:e0:4c:00:00:xx`; ours is set (#36), so no write.
- Build additions (`openwrt/default-boot/diffconfig`): `KERNEL_DEVMEM`, BusyBox `devmem`; files dir `openwrt/default-boot/files/` (uci-defaults, `st1008f-bootok` + `rc.d` links).

## Loop safety

- Power-on → Linux: the chain never runs `rtk network on`; lasers stay off (PCA9534 power-on = inputs); DSA setup isolates every port.
- Linux: STP on from bridge creation (uci-defaults), all modes. Isolated modes: ports isolated in hardware from bridge join → no loop through the switch at all.
- `st1008f-bootok` forces STP (switch) or `isolated` (isolated) on if found off and does not confirm the boot.
- Cages 3 ↔ 7 (GLC-T copper loop, if cabled; #43 says uncabled since 2026-10-11): switch mode → STP blocks one; isolated → no path between them.
- `ramload openwrt-ours` keeps its own STP enforcement (relay off on failure).

## Code

| File | What |
|---|---|
| `uboot-port/board/tplink/tl-st1008f/bootsel.c`, `board.c` | Selection, record, watchdog, `bootsel`; builds warning-free (`./dev.py build-uboot`) |
| `openwrt/patches/300-15-watchdog-realtek-otto-keep-running.patch` | Kernel watchdog hand-over; compile-checked on 7.3-rc6 |
| `openwrt/default-boot/0001-*.patch` | OpenWrt DTS/image layout; `cpp` + `dtc` clean, applies to OpenWrt `e5ec5e1` |
| `openwrt/default-boot/files/`, `diffconfig` | uci-defaults, `st1008f-mode`, boot confirmation, build options |
| `openwrt/backport-6.18/openwrt-tree.patch`, `scripts/build_openwrt.py` `PORT73` | `MIPS_CMDLINE_DTB_EXTEND` (mode on the cmdline) |
| `scripts/default_boot.py` (`./dev.py default-boot`) | `check`, `test`, `status`, gated `install primary|recovery`, gated `revert` |

## Measured: modes on OpenWrt-on-7.3, RAM boot (2026-10-12)

Image: `./dev.py build-openwrt --kernel 7.3 --default-boot` (OpenWrt main e5ec5e1, our 7.3 port SMP with 300-18/300-19, mainline DTS with `bootrec@e000000`). Boot: `./dev.py ramload uboot-mainline --then openwrt-ours --bootargs "st1008f.mode=mN st1008f.boot=primary"` (simulates bootsel; mode switch physically at M1). One 10G SR in cage 1 to the house switch.

| Check | M1 | M2 (cmdline) |
|---|---|---|
| `/proc/cmdline` | `earlycon st1008f.mode=m1 st1008f.boot=primary` | `... m2 ...` |
| `/var/run/st1008f-mode` | `m1 primary switch cmdline` | `m2 primary isolated cmdline` |
| `brif/*/isolated` | all 0 | all 1 (8 ports) |
| bridge STP | 1 | 1 |
| bootok | confirmed (switch) | confirmed (isolated) |
| IPv4 on `switch.1` | 192.168.0.1/24 + DHCP 192.168.25.138 | same |

- DHCP lease .138 is from the pool: the `.48` reservation does not exist yet (owner action).
- No DHCP/RA server in the image: no dnsmasq/odhcpd, no `/etc/config/dhcp`; the `dhcp.lan.*` lines of `90-st1008f-defaults` do nothing.
- Mode-switch sysfs: `power_total_mw` 1000, `power_cage_mw` `1000 0 0 0 0 0 0 0`, budget 15000; debugfs `position ... = M1`.
- Bridge appears 21-24 s after the shell; first-boot dropbear key generation delays rc S19/S20 (one boot: `st1008f-mode` ran at 42 s uptime). ramload's STP wait is 45 s.
- Not run: two-host isolation ping and `PORT_ISOLATION` drop counter (one fitted module; `drop_counters` debugfs path not found on 7.3); M2->M1 change commit; M3/recovery image.

### Fixed for this test
- Mainline DTS had no `reserved-memory`: `st1008f-bootok`'s `/dev/mem` write hit kernel RAM. Added `bootrec@e000000` (no-map).
- `300-19`: bootloader args were in `/proc/cmdline` twice without a space (`...primaryst1008f.mode=m1 ...`): OpenWrt's realtek `fixup_fdt()` and generic `plat_mem_setup()` both run `fw_init_cmdline()`. `st1008f-mode` parsed garbage and bootok reported "no mode".
- `build-openwrt --default-boot` copies `openwrt/default-boot/files` + `diffconfig` into the buildroot; without the flag no overlay is included.

## Open

- Owner decisions: #73 comment of 2026-10-12.
- Measure: DRAM record across reset, watchdog board reset, `bootm` → probe time, image sizes from the 7.3 OpenWrt build, hardware isolation (M2).

## 7.4 A/B flash image on sw2, 2026-11-08

- Not flashed. Image `tmp/openwrt-7.4-sysupgrade.bin` (compat 2.0, host-built) left untouched; sw2 stays on its flash 6.18 slot a, `good`, chain profile unchanged.
- Reasons:
  - Its RAM twin (7.4 + 300-17 fixes initramfs) reset the SoC within 32 s in 5 of 5 boots ([NAT-HISTORY.md](history/NAT-HISTORY.md#l3-offload-fixes-on-the-74-base-59-2026-11-08)); the same build sources are in the flash image.
  - `scripts/openwrt_sysupgrade_ssh.py` has a fixed image path (`tmp/openwrt-build/bin/.../sysupgrade.bin`) and no image argument: flashing the 7.4 file needs an unscripted step.
- To resume: fix the 7.4 boot hang first; add `--image` to the sysupgrade flow; flash the idle slot (b) and use the trial/fallback mechanism above.

## Config slots (#118)
- `jffs2-cfg` (1 MiB, writable in the flash DTS since #118) holds two 512 KiB slots; `st1008f-cfgslot save|restore|status|erase`.
- Slot = 256 B header (`ST1008FCFG1 seq len sha cfg`) + `sysupgrade -b` tarball. Save writes the older slot, reads it back and verifies the SHA-256; the valid slot with the higher seq is active. A cut during a write leaves the new slot invalid and the old one active.
- `st1008f-cfgslot` init (START=05): no marker `/etc/.st1008f-cfgslot` in the overlay and a valid slot = restore before `network`; then a save. Triggers: `uci commit` of network, system, dhcp, firewall, dropbear, uhttpd, rpcd, snmpd, lldpd. Unchanged content (md5 of the kept files) writes nothing.
- `firstboot` alone is undone by the next boot's restore: run `st1008f-cfgslot erase` first.
- The marker `/etc/.st1008f-cfgslot` is in `keep.d/st1008f`: after sysupgrade the kept config wins over an older slot (c402392, #191).
- Reload-trigger saves run detached, with rc.common's lock fd 1000 closed (3d1b9cd, #191). A save inside the lock deadlocked `sysupgrade -b`, which waits on the same lock through `init.d enabled`: 11 queued saves on sw2 on 2026-12-05.
- Verified 2026-12-05 with image `7.4cfgfix` on sw2: b→a and a→b flashes came back on .56 with the config kept (51-57 s, 0 slot restores).
- Tested on sw2 (2026-11-21, real jffs2-cfg after flashing the image with the writable partition): save alternates slots, unchanged content skipped, `uci commit system` triggers a save within seconds (procd reload trigger on an idle instance), restore to `/` with no marker works, file-backed cut-mid-write and both-corrupt cases (CFGSLOT_FILE). Not tested: a real power cut (relay offline, #184), `sysupgrade -n` boot restore.

## Saved switch state at power-on: guard design (#168, not implemented)

State today (read from code 2026-12-07): no saved-state record exists and U-Boot never lets a cage forward to another cage.
- M1/M3: U-Boot does not start the network; ports forward when Linux (DSA + STP) says so.
- M2 / one-shot window: `network_on()` (`rtk_net.c`) ends with `rtk_iso_guard()` (every cage forwards to the CPU port only, PORT_ISO table type 6) + `rtk_storm_defaults()`; the same guard runs in `rtl930x_eth.c` start and `rtk_linkcheck.c`. This is the guard the restore keeps as its base.

Guard design for the restore (the restore itself is the missing feature):

| Step | Rule |
|---|---|
| 1 | Always run `rtk_iso_guard()` + `rtk_storm_defaults()` first (as now). Restore never runs before them. |
| 2 | Restore only in M1 with no one-shot window. M2, M3, fallback and invalid slider: guard only, so the M2 window (cage 1, 192.168.1.1, ESC on UDP :6666) is unchanged. |
| 3 | Record = magic + CRC + cage-presence bitmap (from the presence pins) + per-cage role (forwarding / blocked) + isolation masks. Bad CRC or a different presence bitmap (cabling changed) = no restore, guard stays. |
| 4 | Apply only forwarding roles: widen `iso_set()` masks for forwarding cages among themselves; blocked cages keep the CPU-only mask. Done after link-up of the forwarding cages, not before. |
| 5 | Loop fuse: a REC word (as `REC_NETWIN`) is set before the restore and cleared when Linux marks the boot good; found set at the next boot = skip restore once (wdt reset or hang during it). The boot watchdog stays armed. |
| 6 | Linux twin (same change, [UBOOT-LINUX-SHARED.md](UBOOT-LINUX-SHARED.md)): record layout in `shared/`, save side on every network `uci commit` and STP change, DSA probe skips the reset when the cmdline says `st1008f.restored=1`. |

Open items needing an owner decision:
- Storage: U-Boot has no JFFS2 reader, so the record is a raw block outside `jffs2-cfg` (new mtd partition or a sector next to bootstate at 0x2F0000, which Linux owns); flash-layout change.
- STP roles can be stale after a topology change while off: bounded by storm control (CPU-independent) until Linux STP runs (~20 s).
- Hitless handover needs DSA changes (rtl83xx probe resets the switch); until then one short drop.
- Hardware tests (after the sw2 session): M1 boot with a cage loop cabled and a saved "blocked" role: no storm in `storm_watch`; M2 window still answers ESC; restore skipped with one cage moved.

## sw1 state 2026-12-09 (#202)

- Installed on sw1 (lab unit, 192.168.25.48), owner request:
  - Linux 7.4-rc6 rc6h (r38814-35f268a4d4, image md5 e9ce986f1da1effd08592b6dc0d6bd7a) in both slots; first 11,000,000 B of firmware_a and firmware_b read back = image (md5 c83476fa9b452eac214f3343781baf3a). Both carry 300-59.
  - Chained U-Boot 20261208-140104: 960 KiB slot md5 9cbccd89cb1c60cc55f33358b81546f5 (CRC32 5bf73ca1) in jffs2-log, read-back PASS. Nothing in 0x0-0xDFFFF written.
- After one software reboot: bootstate good a, trial -, cmdline `st1008f.mode=m1 st1008f.slot=a st1008f.boot=good` (set by our U-Boot), BogoMIPS 875.72 (fast profile, same as sw2), SPI dirmap SFCR2 0xbbc14a00 (same as sw2), firmware reads back intact at the fast clock, switch-check rc 0.
- Boot selftest init not enabled on sw1 (no `/etc/rc.d/*selftest`), selftest not run (lab-unit guard). Env `st1008f_turbo=cpu=1325,ddr=662,sram=500,swcore=608`; the U-Boot note prints built-in cpu 1350.


## State 2026-12-09, rc6i on both units (#202)

- Standing rule (owner 2026-12-09): both units run the latest Linux in every A/B slot and the latest chained U-Boot.
- Both units carry Linux 7.4-rc6 rc6i (r38814-35f268a4d4, image md5 2e52d095170a94833477908d36871c70, adds 300-63 IPv6 zc forward) in slot a and slot b. First 11,000,000 B of firmware_a and firmware_b read back on each unit = image prefix (md5 9a70b0987adacb9c1f9b9912c8ed16c3).
- Chained U-Boot 960 KiB slot (jffs2-log) md5 9cbccd89cb1c60cc55f33358b81546f5 on both units; nothing in 0x0-0xDFFFF written.
- sw2 (bench): rc6i slot b then slot a (booted a); selftest PASS, switch-check rc 0.
- sw1 (lab): rc6i slot b then slot a (`--pull`, booted a); bootstate good a, BogoMIPS 875.72, switch-check rc 0 (the in-script check hit one SSH timeout right after boot, re-run rc 0).


## State 2026-12-09, rc6j on both units (#209)

- Both units carry Linux 7.4-rc6 rc6j (r38814-35f268a4d4, image md5 3ae00003b9ceb80e63b45e969168d414, rc6i + `st1008f-policy` service, no kernel change) in slot a and slot b; chained U-Boot unchanged, nothing in 0x0-0xDFFFF written. `st1008f-policy` md5 0c8a1db62d2b5f4132d49338ad8f87e6 on both units; `list` identical (ATK x4 on, dst-0/8 8 rules in_hw).
- sw2 (bench): slot b then slot a (booted a), selftest PASS after a normal reboot (24 s); the first boot of the fresh slot a showed `FAIL [asic]` (3 s step limit hit twice, first-boot flash writes); the same step passed by hand (1.5 s) and on the next boot. switch-check rc 0.
- sw1 (lab): slot b then slot a (`--pull`; the first slot-a attempt hit `sysupgrade -b` before `/tmp/sysupgrade.conffiles` existed, 1 min after boot, rerun fine); booted a, bootstate good a, selftest by hand over ssh PASS (storm warn), switch-check rc 0. The dst-0/8 drop rule is installed on sw1 lan7 ingress too (no traffic touched).
- RAM key `openwrt-ours-rc6j` (initramfs md5 94486ec5973efad563ef8910b9206660).

## State 2026-12-09, rc6k on both units (#210)

- Both units carry Linux 7.4-rc6 rc6k (r38814-35f268a4d4, image md5 b72606b99f0de67091323449b5f612c3, rc6j + `300-64` AQR113C copper modes only) in slot a and slot b; chained U-Boot unchanged, nothing in 0x0-0xDFFFF written.
- sw2 (bench): slot b then slot a (booted a), good a, selftest PASS (32 s), switch-check rc 0, `st1008f-policy list` unchanged. `ethtool lan3`/`lan4` supported and advertised: 1000/2500/5000/10000baseT/Full only; lan4 stays 10000 Mb/s.
- sw1 (lab): slot b then slot a (`--pull`; no conffiles race this time), good a, selftest by hand over ssh PASS (21 s), switch-check rc 0, `list` unchanged.
- RAM key `openwrt-ours-rc6k` (initramfs md5 6a2d226a42893c18d4dfd4a676d1f16d).

## State 2026-12-09, rc6l on both units (#79)

- Both units carry Linux 7.4-rc6 rc6l (r38814-35f268a4d4, image md5 c966efdf093c8b889259e3987b4b4fed, rc6k + `300-65` sfp hwmon cache + Rust snmp helper) in slot a and slot b; chained U-Boot slot md5 9cbccd89cb1c60cc55f33358b81546f5 unchanged on both.
- Both: bootstate good a, BogoMIPS 875.72, `st1008f-selftest` PASS (clocks cpu=1325,ddr=663,lx=304,sram=500), `st1008f-snmp-pass` on box md5 = built overlay, 5 `pass` entries registered.
- Overlay `jffs2_scan_eraseblock` text-byte ERRORs at 0x2000c..0x2002c (first seen with the rc6l flashes): cause = the image's fwtool metadata trailer (JSON, 688 B at image offset 0xb00000 = overlay block 2) written into the new overlay by `default_do_upgrade`. Fix: `st1008f-ab.sh` writes the image through `fwtool -T -i /dev/null` (trailer stripped; fwtool in the stage2 ramdisk); `openwrt_sysupgrade_ssh.py` sizes the overlay pre-erase from the trimmed length. Verified on sw2 (slot b, `check-log` CLEAN, no text lines). The two `0xdead` lines (squashfs end markers in the image padding) stay allowlisted (#185). The box-side script change ships with the next image build; until then older images still print the text lines on the first boot (sw2 carries the new script as an overlay file).

## State 2026-12-09, rc6m on both units (#79, #212)

- Both units carry Linux 7.4-rc6 rc6m (r38814-35f268a4d4, image md5 7ff86ccec61e934a429f7d952163658f, rc6l + `st1008f-ab.sh` trailer trim + `st1008f-optics` slow-dir cadence) in slot a and slot b (first 11,000,000 B of both slots md5 f5176c435fa31affecf8ba184f5a7856 on both units); chained U-Boot slot md5 9cbccd89cb1c60cc55f33358b81546f5 unchanged.
- Both: BogoMIPS 875.72, `st1008f-selftest` PASS, 5 `pass` entries, `snmp_pass_walk.py` rc 0 (10 subtrees), `lizard_metrics.py verify` PASS.
- Sysupgrade writes the image without the fwtool trailer and without its last 4 bytes (`deadc0de` end marker): the `0xdead` line at overlay 0x20000 is gone; one `0xdead` line at 0x10000 remains (allowlisted, #185). Pre-erase in `openwrt_sysupgrade_ssh.py` sized to match. A flash run from an rc6l box still uses the old script, so the first rc6m flash is followed by a second.
- First boot: sw2 `check-log` CLEAN (no new allowlist entries); sw1 dmesg shows only the allowlisted `0xdead` line.

## State 2026-12-10, sw2 on rc6o (#215)

- sw2: rc6o in slots a+b (md5 of the image in [OPENWRT-BUMP.md](OPENWRT-BUMP.md)); sw1 untouched (rc6m). Profile off: nothing new running (no dnsmasq/odhcpd, no rc.d links, UCI unchanged), but the NAT helper modules (ftp, h323, pptp, sip) autoload at every boot, so those protocols' flows are helper-tracked in any boot.
- sw2's kept config has no `network.lan_fb` (config predates the alias; uci-defaults run on first boot only).

## Pins 2026-12-10 (#204)

- Default build pin = OpenWrt `a16b5d82d7` + Linux v7.4-rc6; series `openwrt/patches/` (a16b rebase). No flash-layout, U-Boot or A/B change.
- sw1 + sw2: rc6x (slots a+b, md5 `03fda34b`, 2026-12-12, #241: SFP I2C 50 kHz code, collectd boot race). Details: [OPENWRT-BUMP.md](OPENWRT-BUMP.md#build-rc6x-sw2-and-sw1-flashed-2026-12-12t22251100-241). Supersedes rc6w (md5 `ffc382f9`, #240); rc6v (md5 `4112998a`, #237, [hardware.md](hardware.md#watchdog)).
- sw2 chained U-Boot `20261212-100625` (1 s ESC window, netwin last-cage-first + dark-fibre skip, #114), slot md5 `6e27a93602460d2673ec9e554c41d4a3`, read-back PASS. sw1: `20261211-232341` (GLC-T 1000BASE-X twin, slot md5 `0d560e334aa8ae22b43b0fdd63dcb8e5`, #227). Supersedes `20261211-210216` (md5 `d72e7334`) and the `20261211-173243` pin above.

## Verify chained U-Boot 20261211-210216 on sw2, 2026-12-11 (#227, #223, #221)

- Conditions: slider M1, sw2 software `reboot` x2 via `scripts/m2_boot_observe.py` (plain, then `--oneshot` for the network window); image 300-57 (rc6r); sw1 untouched; no relay, no cabling change.
- Banner `U-Boot 2026.07-st1008f-e72de84-dirty (Dec 11 2026 - 21:02:15 +1100)`; `TX slot` lines: 0 in both boots (#223).
- `check-log --boot -1`: CLEAN both boots (ok 419 / 422, UNKNOWN 0, ERROR 0); `Mode:`, `Boot:`, `netwin:` (oneshot boot), `bootsel:` lines allowlisted (#221).
- Linux: slot b, bootstate good b, trial none; `lost SGMII` in dmesg: 0 on both boots.
- Links, plain boot: lan1 1G, lan2 1G, lan5/lan7/lan8 10G, all up.
- Links, oneshot boot: lan2 1G, lan5/lan7/lan8 10G up; **lan1 (GLC-T MTC106630, Marvell 88E1111 PHY) stays `lowerlayerdown`** 3+ min after boot and after `ip link set lan1 down/up`; U-Boot `netwin` scan also reported cage 1 "no link in 3009 ms". Only 2 boots, 1 of each kind: not yet attributable to the oneshot path vs GLC-T flakiness.
