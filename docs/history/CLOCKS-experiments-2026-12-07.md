# CLOCKS experiments and measurements

- Moved unchanged from [CLOCKS.md](../CLOCKS.md) on 2026-12-07; the source keeps the conclusions.
- Dated experiments: each section carries its own conditions; not comparable across sections.

## `clocks fast` hang on sw2 (#101), 2026-10-12

- **`clocks fast` hang on sw2 (#101), 2026-10-12+11:00, `./dev.py clocks-cycle` (one power cycle + one step per cycle, ours RAM-loaded):**

| Step (order) | Result |
|---|---|
| `clocks fast` old (CPU 1000, then DDR 650), TFTP / `--from-flash` | 16/20 / 16/20, rest hang |
| CPU 1000 only | 20/20 |
| DDR 650 only (CPU 800) | 25/25; 600, 625, 650, 662.5: 5/5 each; 675: 5/5 FAIL detected + reverted |
| `set cpu` then `set mem 650` | 18/20 |
| old order + burst canary, second PHY FIFO clear, NIC quiesce (6f3a9cf) | 17/20: **not the fix** |
| `set mem 650` then `set cpu` | **20/20** |
| `clocks fast` reordered (DDR first, then CPU) | 5/5 |

  - Hangs: marks `MSPXDC` (routine done, hang after the return), or earlier (`MS`, `M`). Only a DDR change made at CPU 1000 hangs.
  - **Suspect (code reading): our CPU change never wrote `0xb80040f8`.** Stock rule: [1:0] = CPU/2 class (0 < 250, 1 < 500, 2 ≥ 500 MHz), bit 6 = CPU/2 ≤ 250. 800 MHz = class 1 (boot value `0x85`); **1000 MHz = class 2** (`0x86`), the first rate in our ladder where it changes; ours left 1. Other leads ruled out by reading: delay loops use the live CPU rate (`otto_clocks_read` after the CPU change, ≥ 2 cycles per loop); the whole routine is I-cache locked; SE_DRAM (OCP vs MEM) does not flip between 800 and 1000; stock/SDK make DDR changes only at SPL init, at the final CPU rate.
  - Fix 2 (f13672d): the CPU SRAM routine writes `CPU_SRAM_ASY_TIMING` (`0x40f8`) for the new rate (SDK `cg.c` rule: ocp = CPU/2 vs SRAM 250) once the CPU is back on the PLL; `clocks: locked …` prints it. Old order (CPU then DDR) with it: **20/20** (2026-10-13T09:07+11:00; was 18/20 without) = root cause. The DDR-first order stays as well.
  - Installed 2026-10-13 (jffs2-log only, md5 `436e8f9b…` read back): sw2 via `uboot-chain-install`, chain env re-applied, power-up → ours (`bootsel fast`: wdt 13 s, CPU_SRAM_ASY_TIMING `0x86`, 1000/650) → flash OpenWrt, switch-check PASS. sw1 via `./dev.py uboot-chain-install-ssh --ip 192.168.25.48` (no console), switch-check PASS before/after; takes effect at sw1's next power-up (not power-cycled).
  - Fix: `clocks fast` changes DDR at CPU 800, then the CPU. Also `bootsel fast` arms the watchdog (13 s) before the change and skips the overclock on the boot after an unfinished change (the old bootcmd armed it only after `clocks fast`; legacy boots had none).
  - dqshift sweep at 650 on sw2 (CPU 1000, probe): −12…+6 pass, +7 up fail (DQ23/DQ2 first). sw2 DRAM marking not read (no sw2 photo).

## UART rates (2026-10-10, #32)

- Conditions: `./dev.py serial-speed [--stock]` (`scripts/serial_speed_test.py`), 2026-10-10 (dda6fff); 16 KiB `md.b` dump (~81 KB text) per step, byte-exact vs a 115200 baseline; host PL2303HX clone (`067b:2303`, bcdDevice 3.00), Linux pl2303 driver. Ours = mainline U-Boot RAM-loaded; stock = stock U-Boot 2011 (markers via `printenv`): 9/9 rates pass, same host requests.

| Div | Board baud | Host request that decodes | Ours char/s | Stock char/s |
|---|---|---|---|---|
| 95 | 115,131 | 115200 | ~10.6 k | — |
| 47 | 232,713 | 232,713 | 20.7 k | 20.7 k |
| 24 | 455,729 | 455,729 | 39.6 k | 39.7 k |
| 12 | 911,458 | 875,000 (921600 fails) | 77.2 k | 76.5 k |
| 6 | 1,822,917 | 1,604,167 | 140.9 k | 141.8 k |
| 5 | 2,187,500 | 1,837,500 | 166.0 k | 166.1 k |
| 4 | 2,734,375 | 2,187,500 | 194.8 k | 199.5 k |
| 3 | 3,645,833 | 2,770,833 | 244.7 k | 249.7 k |
| 2 | 5,468,750 | 3,718,750 | 313.5 k | 335.2 k |
| 1 | 10,937,500 | 5,129,688 (5,468,750 also works) | 425.1 k | 465.8 k |

- Above ~3.6 MBd char/s is below line rate: polled putc + USB full-speed bulk.
- Ours ~9 % slower than stock at the top rate: per-character LSR polling in the DM ns16550 path (filling the 16-byte TX FIFO per THRE is the candidate fix).

## Benchmarks (U-Boot `bench`, 2026-10-11, mainline U-Boot RAM-loaded, heatsink off)

| Test | 800/175/600 stock | 1000 CPU | + SPI 76.6 MHz | + LX 204 |
|---|---|---|---|---|
| cpu_loop Mops/s | 72.7 | 90.9 (+25 %) | 90.9 | 90.9 |
| crc_l1 MB/s | 100.0 | 125.0 (+25 %) | 125.0 | 125.0 |
| mem_write MB/s | 237.7 | 237.7 (0) | 237.7 | 237.7 |
| mem_read MB/s | 298.8 | 336.3 (+13 %) | 336.3 | 336.3 |
| memcpy MB/s | 158.2 | 163.8 (+4 %) | 163.8 | 163.8 |
| mem_read_uc MB/s | 54.7 | 60.7 (+11 %) | 60.7 | 60.7 |
| flash_uc MB/s | 2.0 | 2.0 | 4.8 (+138 %) | 4.8 |
| flash_c MB/s | 5.0 | 5.0 | 13.9 (+177 %) | 13.9 |

- Throughput is miss-latency bound: random cached miss 120 ns (800 MHz) / 109 ns (1000 MHz) per 32 B line; DDR 600 → 650 moves it ≤ 2 %. Software prefetch: `pref 30` stores 1286.6 MB/s, `pref 0` reads 763.3 MB/s (stock clocks).
- **DRAM controller prefetch (MCR `ip_ref`/`dp_ref`, off in stock) fixes plain code** (#52):

| Test MB/s | 800 stock | 800 + prefetch | 1000 | 1000 + prefetch |
|---|---|---|---|---|
| mem_write | 237.6 | 382.8 (+61 %) | 237.7 | **400.1 (+68 %)** |
| mem_read | 291.4 | 366.4 (+26 %) | 336.3 | **433.0 (+49 %)** |
| memcpy | 158.2 | 149.9 (−5 %) | 162.4 | 156.3 |
| mem_read_pf (sw prefetch) | 763.3 | 694.1 (−9 %) | 983.5 | 732.7 |

- Prefetch on: 16 MiB CRC kept, `highmem test` 0 errors; flash OpenWrt rootfs hash identical to stock, 0 SQUASHFS errors. OpenWrt never writes MCR (only reads DCR), so Linux runs with it.
- DDR 650 (2026-10-11, CPU 1000, `--nosr`): mem_read 342.7 (+2 % vs DDR 600), mem_read_uc 63.0 (+4 %), mem_write 237.0, memcpy 162.4.
- SPI-NOR ladder (whole-chip CRC vs a /6 baseline, 2026-10-11): SFCR /6 25.5 MHz 16.7 s, /4 38.3 MHz 11.9 s, /2 76.6 MHz 7.0 s; then /2 with NOR source e220[16:13] code 5 (87.5 MHz) 6.2 s, code 4 (102.1 MHz) 5.3 s, **code 3 (122.5 MHz) 4.4 s, flash_uc 7.7 / flash_c 22.3 MB/s**; code 2 (153.1 MHz, rated 133) **CRC mismatch**. Flash limit between 122.5 and 153 MHz. Dual/quad read not tried.

- LX 204.2 MHz (`clocks set lx 4 force`): console, I2C/SFP/DDM, lasers, sf, highmem, timer all pass; no bench test depends on LX.

## SPI-NOR Linux reads (2026-10-11/12)

- Ladder (2026-10-11, `./dev.py spi-linux`; our U-Boot sets SFCR D / NOR code, then RAM OpenWrt `md5sum` of the 29 MiB `firmware` mtdblock vs a stock-clock reference, #50):

| SPI MHz (D:code) | md5 | Time | MB/s |
|---|---|---|---|
| 25.5 (2:6) stock | reference | 17.6 s | 1.73 |
| 38.3 (1:6) | match | 14.3 s | 2.12 |
| 76.6 (0:6) | match | 11.1 s | 2.73 |
| 87.5 (0:5) | match | 10.9 s | 2.79 |
| 102.1 (0:4) | match | 9.9 s | 3.07 |
| 122.5 (0:3) | **mismatch** | 8.9 s | 3.40 |

- 122.5 MHz with flash OpenWrt 6.18.55 (power-up chain, 2026-10-11): `wget: I/O error`; from +67 s repeating `SQUASHFS error: Unable to read fragment cache entry` / `Unable to read page` (#50).
- 102.1 MHz with flash OpenWrt (2026-10-11T21:20+11:00): JFFS2 overlay `jffs2_get_inode_nodes: Node header CRC failed`, `read_dnode: node CRC failed`, `crccheck of ino #462`; /etc/config/network read as default (LAN at 192.168.1.1). Same flash at 25.5 MHz next boot: 0 CRC errors, config intact. The bulk md5 passed; JFFS2's small node reads did not (#50).

- **linux-next (next-20261009, has the SFCSR init fix): dirmap active** (2026-10-12T14:10+11:00, sw2, stock ramload, SPI 25.5 MHz, `./dev.py spi-dirmap-test`): `dirmap: 0x0+0x2000000 via window, SFCR2 0xbbc14a00, op 0x13, mode 2`; md5 of the 29 MiB `firmware` equal in all modes.

| dirmap mode | MB/s | dd s |
|---|---|---|
| 0 PIO | 2.23 | 13.6 |
| 2 cached window (default) | **4.73** | 6.4 |
| 1 uncached window | 1.95 | 15.6 |

## CPU overclock: measured (2026-10-10, mainline U-Boot RAM-loaded, heatsink off, stock core voltage)

- Method: stock sequence from SRAM with the lines I-cache locked (`clocks_sram.S`). Relock = `e200` bit 30 (chip `0x93030001`, bit 4 = 0). SRAM/UMSAR window remapped for the call, restored after. Real rate = decoded x 5 s / host-timed `sleep 5` (CP0 Count = CPU/2).
- DIVN2 code 1 = /3 confirmed (rates match the formula within the timer's usual -0.3 %).

| CPU MHz | e208 | e210 | result |
|---|---|---|---|
| 775 | `0x3c8` | `0x6b439e23` | real 772.9 |
| 800 (stock) | `0x3e8` | `0x6b439e23` | real 797.6 |
| 816.7-983.3 | `0x2f8`-`0x398` | `0x6b439e13` | all PASS |
| 900 | `0x348` | `0x6b439e13` | uboot-test 39/40 (only the old cpu-800 pin failed), 78 C |
| 1000 | `0x3a8` | `0x6b439e13` | uboot-test **40/40**, highmem 12.4 s (14.3 s at 800), 79 C |
| 1016.7 / 1033.3 / 1050 | `0x3b8` / `0x3c8` / `0x3d8` | `0x6b439e13` | PASS (timer only) |
| 1066.7 | `0x3e8` | `0x6b439e13` | **hang** after the PLL write (VCO 3200 = stock's own max at /4, so the CPU, not the PLL) |

- Ceiling ~1050 MHz. 1000 MHz chosen: uboot-test 40/40 and Linux load (2026-10-11, #38): OpenWrt 25.12.4 initramfs from our U-Boot, 2x `md5sum /dev/zero` (0 % idle on both VPEs), STP on, 824 s, no reboot/oops, 68 → 75 C then flat from +580 s, heatsink off; Linux sees 512 MiB.

## Switch core above 608 MHz, live from Linux (2026-11-22T22:48-22:54+11:00, sw2, OpenWrt dee2ff6a77 image, 7.4-rc3)
- `scripts/swcore_live.py` writes e220 / e214 / relock over ssh from the 608 profile (no ramload), then `zc_bench.py --nat --len 1400` (zc+nat kpps, payload checksums), always restores 608 (console fallback at the baud that LX implies).
- All steps code 1 (/6), LX code 5 (4250-4750 VCO: LX 304-339 MHz), NOR code 12-15 (SPI <= 25.3 MHz). One 8 s run per point:

| Core MHz | VCO | LX MHz | zc+nat 1400 B kpps | Result |
|---|---|---|---|---|
| 608 | 3650 | 304 | 164.5 (earlier run) | pass |
| 708 | 4250 | 304 | 165.3 | pass, checksums ok |
| 733 | 4400 | 314 | 167.7 | pass |
| 767 | 4600 | 329 | 171.2 | pass |
| 783 | 4700 | 336 | 173.1 | pass |
| 792 | 4750 | 339 | - | hang at the PLL write |
| 800 | 4800 | 343 | - | hang (also with LX 300 MHz, code 6) |

- Limit between 783 and 792 MHz (VCO 4700-4750); not LX (800 hangs at LX 300). VPE1 stays 99 % busy at every passing point: +5 % at 783 vs 608 because the CPU binds, not the core.

## CPU above 1325 MHz at core 608 on the OpenWrt image (2026-11-22T23:04-23:32+11:00, #160)
- `scripts/cpu_probe.py`: sets the chain profile `cpu=N,ddr=662,sram=500,swcore=608`, software reboot, applies one live knob over devmem, then loops the selftest xz decode (`cpu.xz` vs `cpu.md5`) at nice 19 on both CPUs for 90-120 s; FAIL = a wrong decode, an Oops or 25 s of ssh silence; the 1325 profile is always restored.
- Image 7.4-rc3 on OpenWrt dee2ff6a77, sw2, core 608, DDR 662, SRAM 500, LX 304, 57 C:

| CPU MHz | Knob (live) | Result |
|---|---|---|
| 1325 | none | pass, 352 decodes ok in 90 s |
| 1350 | none | 1 wrong decode at 40 s (94 ok) |
| 1350 | `CPU_SRAM_ASY_TIMING` 0x85 -> 0x86 (pulse up) | 1 wrong decode at 111 s (470 ok) |
| 1350 | `CPU_SRAM_ASY_TIMING` 0x85 -> 0x84 (pulse down) | hang at 44 s |
| 1325 | `CMUCR_OC0` 0xb8000388 bit 9 cleared (SE_DRAM) | ssh dead within 10 s: the flip kills a running system, even at the known-good CPU |

- Open: the SE_DRAM bit (MEM >= CPU/2 is false at CPU 1350 / DDR 662: OCP0 675 > 662) can only be tested set from U-Boot before Linux starts (RAM boot, blocked while ramload is, #184), or with DDR 675+ retrained (DRAM.md).
- SE_DRAM from U-Boot (2026-11-23T01:02-01:18+11:00, new `sedram=0|1` turbo key, clocks.c `sedram_set`): a plain SRAM-routine write of CMUCR_OC0 hung the board in U-Boot (watchdog reset, next boot stock clocks). Written through the DDR routine's register override (clk_oe = 0, DRAM idle, as the SDK does) it applies (`0x200 -> 0x0`, "turbo OK" at CPU 1350 / DDR 662 / core 608) and the board then resets during the flash-to-RAM copy before the kernel starts. SE_DRAM stays 1: clearing it does not make CPU 1350 work, with either method. CPU 1325 stays the maximum.
- Still open for CPU > 1325: DDR 675+ retrained (MEM >= CPU/2 honest at 1350), needs ramload (#184).
