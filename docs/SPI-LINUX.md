# SPI-NOR under Linux above 25.5 MHz (#50, #61)

Status: cause confirmed on the bench (2026-12-08, RAM-booted rc6e on sw2): 13h at 102.1 / 122.5 MHz corrupts small reads; 0Ch + 8 dummy clocks (300-59) and the mmio window read clean at 122.5 MHz. Fix = 300-59 in the series (owner go 2026-12-08); U-Boot sets 122.5 MHz in the fast profile. Controller / flash facts: [SPI-NOR.md](SPI-NOR.md). Measured ladders: [CLOCKS.md](CLOCKS.md#spi-nor-read-path).

## Facts

| Path | Command on the wire | Rated | Passes |
|---|---|---|---|
| U-Boot / Linux dirmap, mmio window | BBh dual I/O (SFCR2 `bbc14a00`), mode + 4 dummy clocks | 133 MHz | U-Boot whole-chip CRC at 122.5 MHz |
| Linux PIO (`transfer_one`), spi-nor default | 13h (4-byte Read), 0 dummy | **50 MHz** | 87.5 MHz; 102.1 bulk md5 only; 122.5 fails |
| Linux PIO + `m25p,fast-read` / patch 300-59 | 0Ch, 8 dummy clocks | 133 MHz | 122.5 MHz (ladder below) |

- Flash W25Q256JVFIQ: every read opcode except 03h/13h is rated 133 MHz ([SPI-NOR.md](SPI-NOR.md#flash-w25q256jvfiq-ds)).
- Linux failures (#50) ran flash OpenWrt 25.12.4: PIO driver only, no dirmap, 13h. Symptoms: 122.5 MHz = SQUASHFS errors, wget I/O error, bulk md5 mismatch; 102.1 MHz = bulk md5 pass, JFFS2 node CRC errors.
- On the 7.4 base `300-07` dirmap is active (cached window, 2026-10-12) and routes spi-nor reads through the window. The Linux ladder has not been re-run on that path (#61 step 2).
- SCK is set outside the driver (SFCR clk_div + NOR source in U-Boot); the driver ignores `spi-max-frequency`. The DT value has no effect on the clock or the opcode.
- PIO: per word RDY poll + SFCSR read-modify-write + SFDR access; 1-byte tails use LEN1. Window reads add CS release + RDY|IDLE|CSB_STS wait first.

## Causes, ranked

1. **13h/03h has no dummy clocks and is rated 50 MHz.** The flash gets half a clock to fetch the first byte after the address; every later byte has 8 clocks.
   - Fits 122.5 failing bulk reads and 102.1 failing only under JFFS2: error probability per command, not per bit; JFFS2 issues one command per 12-68 B node read, bulk md5 one per 4 KiB.
   - Fits the window passing at 122.5 MHz: same pads, same SFRDR, same drive, but BBh with dummy clocks.
   - Prediction: corrupt bytes sit in the first 1-4 bytes after each command start.
2. **PIO handshake differences from the window path** (CS raised without CSB_STS/IDLE wait, LEN1 tails, SFCSR rewritten per word). Also per-command; fits JFFS2 > bulk. Separated from 1 by `pio0c`: passes -> 1, fails while `win` passes -> 2.
3. **Read sample delay / output drive** (SFRDR = 0, SR3 DRV 25 %). Same pads pass in window mode at 122.5 MHz, so margin exists there; first limit moves at 153.1 MHz (window CRC fails). Not the cause of the PIO split.
4. **NOR source 245 MHz at code 3** (SDK ceiling 204 MHz): affects the window too, which passes. Not a cause at 122.5.
- Ruled out: DT `spi-max-frequency` (ignored); CS timing (TCS 31 SCK, far above the flash minima).

## Patches

| Patch | What | Status |
|---|---|---|
| `openwrt/patches/300-07` | spi-mem dirmap through the window (stock SFCR2, BBh) | in series; active on 7.4 (2026-10-12), self-check falls back to PIO on failure |
| `openwrt/patches/300-50` | no unaligned u32 on transfer buffers | in series |
| `openwrt/patches-bump35f/300-59` (also `openwrt/patches/`: applies after 300-07 + 50, not built there) | spi-mem `exec_op`: 03h/13h -> 0Bh/0Ch + 8 dummy clocks (param `fastread`, default 1); `sfcr2` param (window read mode, e.g. quad I/O, kept only if the self-check passes); `sfrdr` param (sample delay) | in series; `scripts/spi_objcheck.py` 7.4 flags 0 warnings; RAM ladder passes 122.5 MHz (rc6e); flash image rc6f |

- `fastread`, `dirmap` are runtime parameters (`/sys/module/spi_realtek_rtl/parameters/`); `sfcr2`, `sfrdr` are read-only at runtime (set on the kernel command line `spi_realtek_rtl.sfcr2=0x...`).
- DT opt-out `realtek,no-fast-read` is documented in `realtek,rtl-spi.yaml` (hunk inside 300-59, `flash@` child).
- Default on for every flash (owner 2026-12-07); opt-out `realtek,no-fast-read;` in the flash node or `fastread=0`. `m25p,fast-read;` gives the same 0Ch.

## Ladder result (2026-12-08)

Conditions: sw2, RAM-booted `openwrt-ours-rc6e` (rc6d + 300-59) via `./dev.py spi-linux 2:6 0:5 0:4 0:3 --image openwrt-ours-rc6e`, our U-Boot sets SFCR D / NOR code, `turbo cpu=1325,ddr=662,lx=306,sram=500` (switch-core VCO stays 2450 MHz: the D:CODE clocks assume it; `swcore=608` re-codes NOR and the turbo refuses SPI above stock). Read-only; reference md5 = `pio13` at 25.5 MHz. Tests per mode: md5 of firmware_a + firmware_b (29 MiB, page cache dropped), 65536 x 64 B and 102400 x 13 B reads from the end of firmware_b (the slot's JFFS2 overlay area), compared with the 25.5 MHz reference.

| SPI MHz (D:code) | pio13 (13h) | pio0c (0Ch + 8 dummy) | win (mmio) |
|---|---|---|---|
| 25.5 (2:6) | ref | pass | pass |
| 87.5 (0:5) | fail: 13 B reads | pass | pass |
| 102.1 (0:4) | fail: 13 B reads | pass | pass |
| 122.5 (0:3) | fail: md5, 64 B, 13 B | pass | pass |
| 25.5 restore | - | pass | pass |

- Fastest viable = **122.5 MHz** (rated 133; 153.1 corrupts the window in U-Boot, not retried). Bisection skipped 38.3 / 76.6 (87.5 passes).
- Cause 1 confirmed: only the 13h path fails, and small reads fail first (13 B at 87.5 MHz, bulk md5 only at 122.5). `pio0c` = same PIO engine and handshake with 0Ch, so cause 2 is ruled out; sample delay / drive (causes 3, 4) not needed at 122.5.
- Read throughput, md5 of 29 MiB: pio13 18.6 s at 25.5 -> 11.1 s at 122.5 (PIO-bound); pio0c 6.9 s; win 3.1 s.
- Not covered: JFFS2 mount at speed (the overlay lives inside firmware_b, a RAM boot has no split partition to mount). Identical md5 of the overlay area stands in; the real mount test is one flash-slot boot after the owner's go.

## SPI clock per profile

- Set by U-Boot only (`spi_set` in `clocks.c`, last step of `turbo` / `clocks fast` / `bootsel fast`); Linux has no clock provider yet and never writes it. Key `spi=122` (default) / `spi=25` (stock).
- SPI = NOR / 2(D+1), NOR = sw VCO / 2(code+2) (e220 16:13). Fast: D 0, lowest code with SPI <= 122.5 MHz = ceil(VCO / 490 MHz) - 2.

| VCO | Fast code | NOR | SPI |
|---|---|---|---|
| 2450 (swcore 245/306/408) | 3 | 245 | 122.5 |
| 3650 (swcore 608) | 6 | 228.1 | 114.1 (read live under Linux 2026-12-08) |

- swcore 608 re-codes NOR to 11 (stock: 3650/26/6 = 23.4 MHz); without its own code SFCR D 0 would give 70 MHz and the old guard refused it. `swc_set` drops SPI to stock D around the VCO change (no transient above target) and restores it.
- Self-check: sample of two 128 KiB window regions at stock, again after the change; any difference -> stock SPI, boot goes on (`clocks: SPI stays at 25.5 MHz`), the profile is not reverted.

## End-to-end result (2026-12-08, sw2, flash boots)

- Conditions: chained U-Boot with `spi=122` (default), env profile `cpu=1325,ddr=662,sram=500,swcore=608`; flash image rc6g (300-59 + 300-61), both slots; software reboots; SPI read back by `st1008f-selftest` from SFCR/e220 on Linux: 114.062 MHz.
- U-Boot `spi_set` self-check: no `differs` line on any boot (fast taken); boot line `spi 122`, result `spi 122 MHz`.
- Linux: `fastread` Y, JFFS2 overlay mounts, no CRC / squashfs errors in dmesg.
- Reads at 114.1 MHz, first 0xAB0000 bytes (kernel + squashfs, before the overlay) of `firmware_a` and `firmware_b`, 3 reads each: md5 equal to the same bytes of the sysupgrade image on the host (rc6f `aa128ddc...`, rc6g `192f5f64...`), both slots.
- `st1008f-selftest` PASS (clocks, flash); its SPI limit is now 122.6 MHz (was 25.6, which failed the clocks check and skipped flash).
- `check-log` CLEAN (0 UNKNOWN, 0 ERROR) on fresh boots of slot a and b; ESC window (`uboot-chain-env prompt`) stops our autoboot; at the prompt clocks are stock (profile applies at autoboot only).
- `SerDes N powered down` (upstream `dev_info`, printed on every port disable) is `dev_dbg` in 300-61.

## Boot time at SPI 25.5 vs 114.1 MHz

- Measured 2026-12-08, sw2, flash slot b (good b), image rc6g, profile `cpu=1325,ddr=662,sram=500,swcore=608`, same U-Boot; n=3 per condition, interleaved A B A B A B, software `reboot` at uptime >= 150 s, nothing else running.
- A (SPI 25.5) = `st1008f_turbo` = profile + `spi=25`; B (SPI 114.1) = profile only (default). Switched with `./dev.py uboot-chain-env turbo set PROFILE --ssh --ip 192.168.25.56` before each reboot; boot line `spi 25` / `spi 122` confirmed on every boot.
- Times from the console ts log, s since the stock U-Boot banner (reset to banner is not in the log). Tool: [scripts/boot_ab.py](../scripts/boot_ab.py) (`run`, `table`); raw per-boot data `tmp/boot-ab/boots.json`.

| Stage | A median | B median | Delta | % |
|---|---|---|---|---|
| stock banner -> our U-Boot (stock SPI in both) | 1.27 | 1.27 | 0.00 | 0 |
| our U-Boot -> kernel start | 12.63 | 5.73 | -6.90 | -54.6 |
| - kernel read + checksum | 2.00 | 0.53 | -1.47 | -73.3 |
| - uncompress | 8.17 | 2.57 | -5.61 | -68.6 |
| kernel start -> init | 2.02 | 1.99 | -0.03 | -1.6 |
| init -> procd init | 6.02 | 5.59 | -0.43 | -7.2 |
| init -> first lan up | 25.13 | 21.93 | -3.20 | -12.7 |
| init -> bridge up | 30.25 | 27.13 | -3.13 | -10.3 |
| stock banner -> bridge up (total) | 46.17 | 36.09 | -10.08 | -21.8 |

- Spread (min-max, s): total A 44.82-47.28, B 36.01-36.49; U-Boot -> kernel A 12.62-12.63, B 5.73; init -> bridge up A 28.96-31.36, B 27.02-27.47. Host-side reboot -> ssh up: A 63.4 / 69.0 / 69.4 s, B 60.8 / 57.5 / 60.7 s.
- Bulk read, md5 of firmware_a + firmware_b (29 MiB, cold page cache, once per condition): A 12.76 s, B 5.52 s (-57 %). firmware_a md5 equal in both; firmware_b differs (JFFS2 overlay written between the two boots).
- 6.9 of the 10.1 s gain is in U-Boot (the LZMA decompress reads the compressed image through the SPI window); 3.1 s is Linux userland flash reads (init -> bridge up).
- A runs at 23.397 MHz, not 25.5, with swcore=608 (nor 140.384 MHz / 6; `spi=25` = stock SFCR divider). A selftest line `SPI 23.397` is A-condition data.
- Anomaly (selftest printed SPI 23.397 on the B3 boot, 20 s after the bulk read): no clock drop. The boot-time init.d selftest still held the lock, so `st1008f-selftest` exited "already running" and `scripts/selftest.py` fell back to `/etc/st1008f-selftest.last.json`, the previous (A3) boot's persisted result (JSON time 15:49:28, uptime 79.7 s, before the B3 reboot at 15:50:40). Selftest after the lock cleared: 114.062. Fixed: selftest.py discards the fallback when the run did not start.
- Not measured: sysupgrade write time (write path unchanged by the read clock).

## Fallback

- `spi_set` read-back (above) covers a bad window at speed; the U-Boot DT also has `m25p,fast-read` so its PIO `sf read` uses 0Ch.
- Attempt record >= 2 (2nd unconfirmed trial boot, good-slot fallback after it): `bootsel fast` runs `spi=25`. The stock-SPI boot then confirms or not like any boot; the next boot is fast again.
- A slot image without 300-59 (rc6d and older) corrupts at 122.5 MHz: both slots must carry 300-59 before the U-Boot with `spi=122` is installed. M2 and `st1008f_turbo=...,spi=25` (stock env) stay at 25.5 MHz.

## Ladder tool

- `./dev.py spi-linux [D:CODE ...]` ([scripts/spi_linux_ladder.py](../scripts/spi_linux_ladder.py)): steps 25.5 / 38.3 / 76.6 / 87.5 / 102.1 / 122.5 MHz, then the baseline clock again.
- Steps default 25.5 / 38.3 / 76.6 / 87.5 / 102.1 / 122.5 MHz; `--ramload-arg` passes ramload options (cage, `--pre`); `--gate` = modes that stop the ladder (default `pio0c,win`).
- Per step three read modes: `pio13` (dirmap 0, fastread 0), `pio0c` (dirmap 0, fastread 1), `win` (dirmap 2). Per mode: md5 of the firmware_a + firmware_b mtdblocks; md5 of 4 MiB as 65536 x 64 B reads; md5 of 1.3 MB as 102400 x 13 B reads (mtd char device, one flash command per read).
- References = the first mode at the stock clock. The ladder stops after the first failing step and prints every mismatching test.
- Read-only on the flash (RAM-loaded kernel); the doc-level backup is `./dev.py backup`. Exact run order: [CLOCKS-OPS.md](CLOCKS-OPS.md#spi-nor-leads-50).
- Reading the result:
  - `pio13` fails, `pio0c` and `win` pass -> cause 1; ship the upgrade, run Linux at the window's limit.
  - `pio0c` fails too, `win` passes -> cause 2; fix the PIO handshake or keep reads on the window.
  - everything fails above one clock -> cause 3/4; sweep `sfrdr`, then SR3 drive.
