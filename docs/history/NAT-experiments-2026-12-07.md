# NAT tunables and hazards with raw effects

- Moved unchanged from [NAT.md](../NAT.md) on 2026-12-07; the source keeps the conclusions.
- Dated experiments: each section carries its own conditions; not comparable across sections.

## Runtime tunables
| Tunable | Default | Effect |
|---|---|---|
| `rx-gro-list` on eth0 + lan1 | on (image sets it at boot) | off: -29 to -41 % on the stack path |
| fw4 `flow_offloading` | 1 | off: -74 % |
| eth0 `rps_cpus` | 0 (image: uci `network.globals.packet_steering=0`, `91_st1008f_steering`) | netifd default 1 cost 12-16 % on `nat-ft` (#161) |
| eth0 IRQ affinity | default (both CPUs; no pin) | no effect: zc 1673-1679 Mbit/s and stack 530-590 Mbit/s with the IRQ on CPU0 or CPU1 (matrix below, 2026-11-23); the pin default was removed |
| eth0 qdisc | `mq` / `pfifo_fast` (image `fq_codel`) | `noqueue`: +12-15 % on the stack at stock clocks, ties on zc |
| `tx_by_cpu` (rteth) | 0 | stack path with pinned NAPI only (#145) |
| `cpuq_drop_pages` (rteth, read at open) | 1024 | queue-1 ON pages, OFF = ON - 16; 0 keeps the chip value (78) |
| `zc`, `zc_*` (rteth, runtime) | 0 | in-place fast path and its match / rewrite fields; do not change `zc_ring` under load |
| `sram_rings` (rteth) | 0 | any non-zero value gives no traffic |
| `rx-udp-gro-forwarding` | off | on: worse |
| storm control unknown-unicast | off (#111) | on at 20000 pps capped NAT at ~19 kpps |
| clocks | stock on the flash chain | final settings via `ramload ... --pre "turbo cpu=1325,ddr=662,lx=304,sram=500"` after the core is set, or the M3 profile (#109) |

- `turbo` steps: LX 175 / 204 / 245 / 306; CPU 800 / 1000 / 1050 / 1100-1425 in steps of 25; an invalid value rejects the whole profile.

## Hazards
- #149: the 7.3 OpenWrt RX path panicked in `gro_list_prepare` (NULL deref) at LX 204 / 245 and with `perf record -a` (2/5 boots at CPU 1350); not seen on plain 7.4 (0/9). Use LX 245 or higher; no `perf -a` on sw2 at the final settings.
- #160: CPU 1350 at core 575 / 608 on the OpenWrt image corrupts computation (xz decode errors, Oops at 32-53 s). Use CPU 1325 there.
- #163: the OpenWrt boot selftest resets the SoC when `st1008f-stx` is missing; `build_openwrt` now fails without the helper.
- LX 204 and LX 304 under Linux print garbage on the flash console (UART rate mismatch, #159).
- Writing `MAC_FORCE_MODE_CTRL(28)` speed bits drops the CPU port; restore `0x217` over the console.
- `300-12` doorbell writes 0 into the other ring's `TX_FETCH`; whether that cancels a pending fetch is undocumented (risk on SMP).
- Fast path: prototype, no soak; ASIC egress-queue drops show as TCP retransmits at saturation.
- Receive floods can go dead after 1-3 runs (#156). Tooling flakes at the final profile (#162). Cage loops and fast SPI: see CLAUDE.md hazards.
