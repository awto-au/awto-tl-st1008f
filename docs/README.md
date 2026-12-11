# Docs index

- Reference docs are facts, present tense. Run/verify/recover steps live in the matching `*-OPS.md`.
- Narrative, timeline and dead ends: [HISTORY.md](HISTORY.md); old experiments: [history/](history/README.md). Owner decisions: [DECISIONS.md](DECISIONS.md).
- Issues link here; results live in these docs, not only in issue comments.

## Board and hardware

- [hardware.md](hardware.md) — identity, UART, cage↔port↔SerDes map, GPIO/I2C, lasers, bench rig, hazards.
- [BOM.md](BOM.md) — component list from board photos: parts, markings, rails, flash IO2/IO3 wiring (#87, #61).
- [HARDWARE-INVENTORY.md](HARDWARE-INVENTORY.md) — every SoC block: on chip, wired, who uses it (#62).
- [BUS-SCAN.md](BUS-SCAN.md) — I2C/SPI bus scan; no undocumented devices (#77).
- [DATASHEET-AUDIT.md](DATASHEET-AUDIT.md) — RTL9303 datasheet features vs stock/OpenWrt/ours (#69).
- [HIDDEN-FEATURES.md](HIDDEN-FEATURES.md) — undocumented/unused RTL9303 hardware (#68).
- [CRYPTO.md](CRYPTO.md) — SoC crypto engine (#62, #78).

## Clocks and memory

- [CLOCKS.md](CLOCKS.md) — clock tree, PLLs, overclock results. Ops: [CLOCKS-OPS.md](CLOCKS-OPS.md).
- [DRAM.md](DRAM.md) — DRAM theory vs measured; per-speed init steps and leads above 650 MHz (#48).
- [SPI-NOR.md](SPI-NOR.md) — SPI-NOR controller fields, flash limits, Linux read opcode (#50).
- [OVERCLOCK.md](OVERCLOCK.md) — overclock method, ratio-dependent register rules, per-unit settings (#101, #103). Ops: [OVERCLOCK-OPS.md](OVERCLOCK-OPS.md).

## U-Boot

- [UBOOT-REFERENCE.md](UBOOT-REFERENCE.md) — stock U-Boot: source match, `rtk` commands, bring-up path, datapath registers.
- [UBOOT-FUNCMAP.md](UBOOT-FUNCMAP.md) — SDK function addresses in the stock loader.
- [UBOOT-MAINLINE.md](UBOOT-MAINLINE.md) — our mainline U-Boot port (#23).
- [UBOOT-LINUX-SHARED.md](UBOOT-LINUX-SHARED.md) — U-Boot/Linux shared source: what is shared, what is duplicated, register-header sharing plan (#83, #102).
- [RTK-COMMANDS.md](RTK-COMMANDS.md) — `rtk` command parity, stock vs ours.
- [SW-DEFAULTS.md](SW-DEFAULTS.md) — stock switch defaults in our `rtk network on`: reg-diff vs stock, per-row verdict (#80).
- [SDS-TOOLS.md](SDS-TOOLS.md) — SerDes test tools `rtk sds` (#74).

## Boot and OS

- [DEFAULT-BOOT.md](DEFAULT-BOOT.md) — OpenWrt on 7.3 as default boot + recovery (#73). Ops: [DEFAULT-BOOT-OPS.md](DEFAULT-BOOT-OPS.md).
- [MAINLINE-PORT.md](MAINLINE-PORT.md) — Linux 7.3 port of the OpenWrt RTL930x drivers (#16). Ops: [MAINLINE-NET-OPS.md](MAINLINE-NET-OPS.md).
- [BOOT-TIME.md](BOOT-TIME.md) — power-on to forwarding: per-stage timeline from the console logs, long waits and cut candidates (#114).
- [OPENWRT-BUILD.md](OPENWRT-BUILD.md) — local OpenWrt build (#73). Ops: [OPENWRT-BUILD-OPS.md](OPENWRT-BUILD-OPS.md).
- [STORM-PROTECTION.md](STORM-PROTECTION.md) — storm control + loop detection in the switch hardware, U-Boot and Linux defaults (#111). Ops: [STORM-PROTECTION-OPS.md](STORM-PROTECTION-OPS.md).
- [MONITORING.md](MONITORING.md) — 1 s trends in Prometheus + Grafana on lizard: SNMP + switch sensor daemon, costs (#115).
- [SYSLOG.md](SYSLOG.md) — remote syslog to TrueNAS (decommissioned 2026-12-07): receiver app, file layout, `openwrt-syslog` flow (#115).
- [CANARY.md](CANARY.md) — `./dev.py canary`: regression run on sw2 (flash image + plain kernel), baseline, what each check protects, what is not covered.
- [PORT-LEDS.md](PORT-LEDS.md) — port LED capability, speed-to-LED map and per-cage status policy under Linux (#120).
- [SELFTEST.md](SELFTEST.md) — boot self-test `st1008f-selftest` under Linux: memory, CPU, SRAM, clocks, registers, mode switch, ASIC, flash (#108).
- [FIRMWARE-ANALYSIS.md](FIRMWARE-ANALYSIS.md) — stock flash/kernel/initramfs; related managed firmware.
- [MANAGED-FEATURES.md](MANAGED-FEATURES.md) — TL-ST5008F v2 managed feature inventory vs ours (#79).

## Routing, NAT, NIC

- [NAT.md](NAT.md) — NAT live state: final settings, data path, tunables, hazards, open issues (#65). Ops: [NAT-OPS.md](NAT-OPS.md).
- [FINDINGS.md](FINDINGS.md) — one page: NAT verdict, limits, what does not help, final settings, owner decisions, open items.
- [history/README.md](history/README.md) — old campaigns and experiments, kept unchanged (NAT-HISTORY, NAT-STACKS, CAMPAIGN-PLAIN-7.4, old results of FASTEST-SETTINGS / OVERCLOCK / NAT); not comparable.
- [CPU-PORT.md](CPU-PORT.md) — CPU port 28 registers, 1400 B ceiling, frame-size and clock sweeps (#148).
- [GRO-CORRUPTION-149.md](GRO-CORRUPTION-149.md) — #149 `gro_list_prepare` panic: reconstructed RX/GRO paths, opt-in diagnostics (300-45), board plan.
- [RESET-REASON.md](RESET-REASON.md) — the black box: why the last boot ended (panic text, clean, hang), kept across resets; ops: [RESET-REASON-OPS.md](RESET-REASON-OPS.md) (#144).
- [ROUTING-OFFLOAD.md](ROUTING-OFFLOAD.md) — HW L3 routing offload (#59). Ops: [ROUTING-OFFLOAD-OPS.md](ROUTING-OFFLOAD-OPS.md).
- [UPSTREAM-L3.md](UPSTREAM-L3.md) — upstream path for L3 offload: survey of router/flowtable offload code, shared `fib_offload` helper proposal (#85).
- [UPSTREAM-FIB-OFFLOAD-PITCH.md](UPSTREAM-FIB-OFFLOAD-PITCH.md) — DRAFT, not sent: upstream pitch to reuse kernel FIB-offload infrastructure for RTL930x L3 (#85).
- [VENDOR-NIC-TUNING.md](VENDOR-NIC-TUNING.md) — vendor CPU-NIC tuning vs OpenWrt `rtl838x_eth` (#60).

## Realtek SDK

- [SDK-SOURCES.md](SDK-SOURCES.md) — public Realtek switch SDK drops with Longan code.
- [REGISTERS.md](REGISTERS.md) — every register our code touches: SDK name, fields, writers; where we differ from the SDK (#102).
- [SDK-FEATURE-MAP.md](SDK-FEATURE-MAP.md) — SDK API/feature groups vs users (#76).
- [SDK-LEFTOVERS.md](SDK-LEFTOVERS.md) — debug/test/disabled SDK features (#74).

## Other

- [stock-flash-layout.json](stock-flash-layout.json) — stock flash partition table.
- [photos/](photos/) — board photos (CC BY-SA 4.0).
