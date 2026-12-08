# OpenWrt path for the turbo clocks (design, #152)

Design only; no code. Status 2026-12-07. Prior art: #152 comments (nobody documents an RTL930x switch-core clock change; vendor SDK never programs it).

## Today
- Clock writes are U-Boot only: `clocks.c` (CPU PLL from SRAM, DDR, SRAM select, `swc_pts[]`, LX/NOR). Profile source: built-in `TURBO_DEFAULT` or stock-env `st1008f_turbo` ([MODE-SWITCH.md](MODE-SWITCH.md)), applied by `bootsel fast` in M1/M3.
- Linux only reads: `300-05` (CPU from `0xbb00e208/e210`) and `300-23` (LX from `0xbb00e214/e220`) patch the DT fixed-clocks in `board-realtek.c` before drivers probe.
- NOR rate is not read by Linux; SPI is set by U-Boot (122.5 MHz at VCO 2450, per-VCO code otherwise, [SPI-LINUX.md](SPI-LINUX.md)).
- Formulas and fields: [CLOCKS.md](CLOCKS.md) (VCO/divider, `e220` [8:5] SWCORE, [12:9] LXB, [16:13] NOR).

## Goals and non-goals
- Goal 1: one read-only clock provider replaces two board-file fixups; DT consumers use `clocks = <&clk N>`.
- Goal 2: the profile is chosen from OpenWrt (uci) and lands in the U-Boot `st1008f_turbo` env; U-Boot applies it at the next boot.
- Non-goal: runtime `set_rate` in Linux. Clock writes stay in U-Boot (SRAM routines, DDR retrain, relock, revert-on-fail are U-Boot-only; a Linux write hung both there and in Linux, #160).
- Non-goal now: upstream submission (needs the owner's second approval first).

## 1. Read-only clk provider (`clk-rtl930x`)
- Driver: `drivers/clk/realtek/clk-rtl930x.c`, `compatible = "realtek,rtl9300-clock"` (same string as the U-Boot driver, UCLASS_CLK, [CLOCKS.md](CLOCKS.md)).
- Registers (syscon/regmap on the `0xbb00e2xx` switch-core block): `e208/e210` (CPU), `e214` (SW VCO), `e220` (dividers), `0xb8000700` bit 1 (SRAM select, PLL_SRAM_CTRL).
- Ops: `recalc_rate` only; no `set_rate`, no `round_rate`. Rates decoded on every call (no cache), as U-Boot `otto_clocks_read()`.

| Cell | Clock | Rate formula |
|---|---|---|
| 0 | CPU | 25 MHz x (4 if SEL_DIV4) x (NCODE + 2) x 2 / 2^PREDIV / (DIVN2 + 2) |
| 1 | MEM | not provided (DDR decoded only in U-Boot; no Linux consumer) |
| 2 | LXB | SW VCO / (2 x (`e220[12:9]` + 2)) |
| 3 | SPI NOR in | SW VCO / (2 x (`e220[16:13]` + 2)) |
| 4 | SWCORE | SW VCO / (2 x (`e220[8:5]` + 2)) |

- Numbering 0/2/3 matches U-Boot and OpenWrt `rtl83xx-clk.h`; 4 is new; 1 reserved.
- SW VCO = 50 MHz x (`e214` NCODE + 2) (same layout as CPU_CTRL0).
- Consumers: UART (`clocks = <&clk 2>`), timer, watchdog (LX); CPU node `clocks`; `spi-rtl` (NOR, only to compute SCK). Fixed-clock nodes in `rtl930x.dtsi` go away.
- SWCORE has no Linux consumer; it exists for `/sys/kernel/debug/clk/clk_summary` and sfpwatch/selftest reporting.

## 2. uci profile -> `st1008f_turbo`
- Stored in the stock env as `st1008f_turbo=cpu=..,ddr=..,lx=..,sram=..,swcore=..` (MHz decimal, any subset; missing = keep/stock; max 63 chars, 4 digits per value).
- Writer today: `./dev.py uboot-chain-env turbo set PROFILE [--ssh --ip A.B.C.D]`; on the box `fw_setenv` (u-boot-env write; `st1008f-selftest` already does this for `st1008f_turbo_bad`).
- uci file `/etc/config/st1008f_clocks` (proposal):

| uci option | env key | Valid values |
|---|---|---|
| `profile` | (preset name) | `stock`, `fast`, `custom` |
| `cpu` | `cpu` | 800 1000 1050, or 1100-1425 step 25 |
| `ddr` | `ddr` | a `mem_bins` entry (600, 650, 662 used; 675/700 need `ddr-retrain`) |
| `lx` | `lx` | 175 204 245 306 (204 panics the 7.3 image, #149) |
| `sram` | `sram` | 250 or 500 |
| `swcore` | `swcore` | 245 306 408 508 575 608 658 (612 = `swcore_xp=1`, wedges forwarding) |

- Preset `fast` = final settings: swcore 608, CPU 1325, DDR 662, LX ~304 (follows swcore 608, so `lx` omitted), SRAM 500 ([FASTEST-SETTINGS.md](FASTEST-SETTINGS.md#final-settings)). 1350 passes only the plain kernel (fails the OpenWrt image at core 575/608, #160): not offered in the OpenWrt preset.
- Preset `stock` writes (an unset `st1008f_turbo` means the built-in default, not stock) `cpu=800,ddr=600,lx=175,sram=250,swcore=408`.
- Validation in the uci helper = the same checks as `otto_turbo_check()`: refuse before writing (an invalid env value makes U-Boot boot stock clocks and latch the `turbo` LED, so a bad value is safe but silent).
- Applies at the next reboot only; helper prints the stored profile and the live clocks (provider values).
- M2 (slider) keeps stock clocks whatever the uci profile says.

## 3. Failure and thermal fallback
- Already present (no new mechanism needed):
  - U-Boot: watchdog covers the turbo change; `REC_CLK` magic still set at the next boot = the change never finished, that boot stays stock, the next retries. Any failed step reverts to the starting clocks; invalid value = stock + LED latch.
  - M2 slider position = stock clocks and network window, always reachable.
  - Linux `st1008f-sfpwatch`: SFP/PHY temperature WARN 90 % / ERR 100 % of rated, resets hung or silent links; does not touch SoC clocks.
  - `st1008f-linkcheck`: keeps looped cages out of the bridge at boot.
  - SoC `cpu-thermal` zone: critical 105 C = emergency power-off (a halt here).
  - `st1008f-selftest`: `--mark-turbo-bad` writes `st1008f_turbo_bad`.
- Gaps (proposal; owner decisions in section 5):
  - U-Boot does not read `st1008f_turbo_bad` yet ([SELFTEST.md](SELFTEST.md)): a profile that boots but fails selftest persists. Needs bootsel to treat a matching `_bad` value as stock.
  - No SoC-temperature throttle: no clock is lowered at runtime (no `set_rate`). Option: a SoC-thermal trip at a temperature below 105 C that writes `st1008f_turbo=<stock>` and logs, taking effect at the next boot (no live action).
  - sfpwatch has no clock action; temperature stays log-only (no abort, owner 2026-11-07).

## 4. Minimal patch list

| # | File (OpenWrt tree) | Change |
|---|---|---|
| 1 | `drivers/clk/realtek/clk-rtl930x.c` + `Kconfig`/`Makefile` | read-only provider, `recalc_rate` for CPU/LXB/NOR/SWCORE |
| 2 | `include/dt-bindings/clock/realtek,rtl930x-clk.h` | cell IDs 0 CPU, 2 LXB, 3 NOR, 4 SWCORE |
| 3 | `Documentation/devicetree/bindings/clock/realtek,rtl9300-clock.yaml` | compatible, `#clock-cells = <1>`, regmap/syscon phandle |
| 4 | `arch/mips/boot/dts/realtek/rtl930x.dtsi` | `clock-controller` node; UART/timer/watchdog/CPU `clocks` use it; delete the fixed-clock nodes |
| 5 | `arch/mips/generic/board-realtek.c` | drop the CPU and LX fixups = revert `300-05`, `300-23` (UART `clock-frequency` fixup goes with them) |
| 6 | `target/linux/realtek/config-*` | `CONFIG_COMMON_CLK_RTL930X=y` (name proposal) |
| 7 | package `st1008f-clocks` (uci helper + `/etc/config/st1008f_clocks`) | writes `st1008f_turbo` via `fw_setenv`; checks = `otto_turbo_check()` |

- Order: 1-4 first (consumer parity with 300-05/300-23: same rates in `clk_summary` and `bogomips`), then 5, then 7.
- Check for 1-5: `/sys/kernel/debug/clk/clk_summary` equals the U-Boot `clocks` output at the same boot; kernel timer, UART baud and watchdog timeout unchanged.
- Later, only if wanted: `set_rate` for SWCORE (`e220` -> `e214` -> `e200` bit 30 relock, readback, revert). Prerequisite: forwarding stays alive during the relock (not measured).
- Boards: other RTL930x boards (Zyxel XGS1210-12, Hasivo S1100WP, Keeplink KP-9000-8XM, SiriVision SR-ST3808F, D-Link DGS-1250-28X by DTS filename) would share the provider; RTL931x has a different SW PLL layout and is not covered.

## 5. Open decisions (owner)
- Pursue the provider upstream, or keep it in the local patch set only (needs a second approval before anything is sent)?
- Put the profile in uci (section 2) or leave it to `dev.py uboot-chain-env turbo`?
- Make U-Boot honour `st1008f_turbo_bad` (stock clocks for that boot)?
- A SoC-temperature trip that rewrites the env to stock: yes/no, and at what temperature?

## Needs hardware
- Provider vs U-Boot readout on a live unit (patches 1-5).
- `fw_setenv` of `st1008f_turbo` from OpenWrt on the bench unit and the next-boot profile.
