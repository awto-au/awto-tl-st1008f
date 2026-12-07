# SPI-NOR under Linux above 25.5 MHz (#50, #61)

Status: cause hypothesised from code and datasheet (2026-12-07), not bench-confirmed. No rule forbids fast SPI under Linux; the failure is a bug to fix. Controller / flash facts: [SPI-NOR.md](SPI-NOR.md). Measured ladders: [CLOCKS.md](CLOCKS.md#spi-nor-read-path).

## Facts

| Path | Command on the wire | Rated | Passes |
|---|---|---|---|
| U-Boot / Linux dirmap, mmio window | BBh dual I/O (SFCR2 `bbc14a00`), mode + 4 dummy clocks | 133 MHz | U-Boot whole-chip CRC at 122.5 MHz |
| Linux PIO (`transfer_one`), spi-nor default | 13h (4-byte Read), 0 dummy | **50 MHz** | 87.5 MHz; 102.1 bulk md5 only; 122.5 fails |
| Linux PIO + `m25p,fast-read` / patch 300-56 | 0Ch, 8 dummy clocks | 133 MHz | not tested |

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
| `openwrt/patches-parked/300-56` | spi-mem `exec_op`: 03h/13h -> 0Bh/0Ch + 8 dummy clocks (param `fastread`, default 1); `sfcr2` param (window read mode, e.g. quad I/O, kept only if the self-check passes); `sfrdr` param (sample delay) | compiled (`scripts/spi_objcheck.py`, 7.4 flags, 0 warnings), `git apply --check` OK, not booted |

- `fastread`, `dirmap` are runtime parameters (`/sys/module/spi_realtek_rtl/parameters/`); `sfcr2`, `sfrdr` are read-only at runtime (set on the kernel command line `spi_realtek_rtl.sfcr2=0x...`).
- Promote 300-56 into `openwrt/patches/` only after the ladder passes at one clock above 25.5 MHz with `pio0c` or `win`.
- Default on for every flash (owner 2026-12-07); opt-out `realtek,no-fast-read;` in the flash node or `fastread=0`. `m25p,fast-read;` gives the same 0Ch.

## Ladder (not yet run)

- `./dev.py spi-linux [D:CODE ...]` ([scripts/spi_linux_ladder.py](../scripts/spi_linux_ladder.py)): steps 25.5 / 38.3 / 76.6 / 87.5 / 102.1 / 122.5 MHz, then the baseline clock again.
- Per step three read modes: `pio13` (dirmap 0, fastread 0), `pio0c` (dirmap 0, fastread 1), `win` (dirmap 2). Per mode: md5 of the 29 MiB firmware mtdblock; md5 of 4 MiB as 65536 x 64 B reads; md5 of 1.3 MB as 100000 x 13 B reads (mtd char device, one flash command per read).
- References = the first mode at the stock clock. The ladder stops after the first failing step and prints every mismatching test.
- Read-only on the flash (RAM-loaded kernel); the doc-level backup is `./dev.py backup`. Exact run order: [CLOCKS-OPS.md](CLOCKS-OPS.md#spi-nor-leads-50).
- Reading the result:
  - `pio13` fails, `pio0c` and `win` pass -> cause 1; ship the upgrade, run Linux at the window's limit.
  - `pio0c` fails too, `win` passes -> cause 2; fix the PIO handshake or keep reads on the window.
  - everything fails above one clock -> cause 3/4; sweep `sfrdr`, then SR3 drive.
- Not covered: a JFFS2 mount at speed (needs a flash-resident OpenWrt; the 64 B / 13 B reads stand in). Do it once after a pass, on sw2 only.
