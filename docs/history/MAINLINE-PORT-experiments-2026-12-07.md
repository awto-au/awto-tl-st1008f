# Mainline port experiments

- Moved unchanged from [MAINLINE-PORT.md](../MAINLINE-PORT.md) on 2026-12-07; the source keeps the conclusions.
- Dated experiments: each section carries its own conditions; not comparable across sections.

## Compile experiment (7.3-rc6 + OpenWrt realtek set), 2026-10-10

`scripts/mainline_patch_check.py --build`, 2026-10-10. Patches applied in order on a scratch copy; result = strict (fuzz 0) / fuzz / fail. Build: stage-0 config + `RTL930X`, DSA, tagger, eth, PCS, MDIO otto + SerDes, otto_table, thermal.

| Patch / piece | Result on 7.3-rc6 | Note |
|---|---|---|
| `generic/pending 737-01..08` (phylink fwnode PCS) | `737-02` fuzz3 (hand-merge); rest apply | `struct phylink_config` gained WoL fields (`wol_phy_legacy`, `wol_phy_speed_ctrl`, `wol_mac_support`), moving the context of `pcs_interfaces` / `num_possible_pcs` / `fill_available_pcs` |
| `031-25..34` (MDIO 7.4 set) | apply; `031-29` (page tracking) fuzz3 | Applies to in-tree `mdio-realtek-rtl9300.c`, not to the OTTO fork |
| `039-01/02`, `040` | apply | 7.4 items; not needed for this board |
| `300-01` | fuzz | `MACH_REALTEK_RTL` select list differs |
| `300-02`, `300-03`, `309`, `330`, `331`, `718` | apply | |
| `700` (`DSA_MAX_PORTS` 12 to 56, `u32` to `u64` port masks) | fuzz3 | RTL930x has ports 0..28; u32 masks suffice with a limit of 32 |
| `721` (tag enum) | fuzz3 | Enum value 32 is taken by `DSA_TAG_PROTO_MXL862` in 7.3; use 36 (next free) |
| `722` (trapped flag in `dst_metadata.h`/`net/dsa/tag.c`) | fuzz | |
| `716` (eth Kconfig hook) | hunk 1 fails | `PARPORT` dependency gone from `NET_VENDOR_REALTEK`; trivial |
| `730` (PCS Kconfig hook) | fuzz3 | Placement checked, correct |
| `806`, `808` (MDIO Kconfig hooks) | fuzz3 misplaced | Landed inside the `MDIO_THUNDER` entry (duplicate-help Kconfig error); hand-replayed |
| `drivers/net/dsa/rtl83xx/*` | compiles | 1 error: `l3.c` parameter `at_least` collides with `#define at_least static` in `compiler_types.h`; rename (trivial) |
| `rtl838x_eth.c`, `pcs-rtl-otto.c`, `mdio-realtek-otto*.c`, `otto_table.c`, `realtek-thermal.c`, `tag_rtl_otto.c` | compile unchanged | No `dsa_switch_ops`, phylink MAC/PCS ops, page_pool or NAPI signature break at compile level |

## First boots (#16)

Stage 0, 2026-10-10 (RAM boot from stock U-Boot, stage-0 DTS/config): reached rootfs mount. Checker findings:
- `Failed to request irq 7 (timer)` x2: CP0 timer IRQ; fixed by the 2-cell intc (section 9).
- gpio-keys `BTN_0..2` with `EV_SW`: `input_set_capability: invalid code` WARN x3; fixed (EV_KEY), node since replaced by the mode-switch driver.
- `gpio-wdt` on GPIO21 reset the board at probe (GPIO21 low = board reset): node disabled (#18).
- `Kernel command line: earlycon earlycon`: `CONFIG_CMDLINE` + DT `bootargs` both add it.

Network, 2026-10-12 (commit b02ed5f; 1 GHz via our U-Boot and 800 MHz via stock):
- host ↔ switch ping 0 % loss, ARP both ways, SSH.
- iperf3 host ↔ switch, untagged lan1, CPU 800 MHz: host→switch 329 Mbit/s, switch→host 272 Mbit/s.
- `./dev.py check-log`: 0 UNKNOWN / 0 ERROR on the kernel part of both boot paths.

### Throughput (one run each)

| Build | tcp-P4 Mbit/s | udp1400-900 kpps | udp64 kpps |
|---|---|---|---|
| UP | 346 | 60.5 | 66.9 |
| SMP, eth0 CPU0 | 322-325 | 55.8-57.6 | 64.4-64.9 |
| SMP + 300-18, eth0 CPU1 | 334 | 59.3 | 67.9 |


linux-next vs 7.3-rc6 (2026-10-12T14:28-14:35+11:00, sw2, same main tree ec17cd4+, SMP default (eth0 CPU0), host via sw1 lan5 -> sw1 lan4 -> sw2 cage 1 with VLAN 991/992 trunked on sw1 (#96), 3 runs each; tags `73-sw2`, `next-sw2`):

| Kernel | tcp-P4 Mbit/s | udp1400-900 kpps | udp64 kpps |
|---|---|---|---|
| v7.3-rc6 | 325 | 58.8-60.3 | 65.9-67.4 |
| next-20261009 | **358-360** | 61.3-63.2 | 67.5-70.2 |

- next: tcp +10 %, udp1400-900 +4 %, udp64 +3 %; ns/pkt 21.6 k vs 23.9 k (tcp). 600/700 Mbit/s offered: equal (no loss either).

### Parked 300-14 (both-ring doorbell + TX NAPI) on SMP, 2026-10-12
Same conditions as Throughput, 300-18, eth0 on CPU1, one run each. 300-14 stays parked: it lowers throughput.

| 300-14 setting | tcp-P4 Mbit/s | udp1400-900 kpps | udp64 kpps |
|---|---|---|---|
| without 300-14 | 334 | 59.3 | 67.9 |
| `tx_cpu=-1` (inline reclaim) | 290 | 53.6 | 60.6 |
| `tx_cpu=0` (TX NAPI on CPU0) | 146 | 24.8 | 26.4 |

### Latency (`build-kernel --latency`: timerlat + irqsoff tracers)
timerlat per CPU, 10 s idle / 12 s under nic-bench tcp-P4. irqsoff = max IRQs-off section in a separate window of the same length; with the function tracer active it is an upper bound.

| Build / state | CPU | IRQ min/avg/max us | thread min/avg/max us | irqsoff max us |
|---|---|---|---|---|
| UP idle | 0 | 6.1 / 8.6 / 25.6 | 32.6 / 35.3 / 315 | 181 |
| UP load | 0 | 4.5 / 19.3 / 4571 | 32.6 / 1162 / 7934 | 321 |
| SMP idle | 0 / 1 | 7.4 / 17.5 / 95 ; 9.3 / 17.0 / 43 | 42 / 64 / 519 ; 55 / 76 / 244 | 446 |
| SMP load, eth0 CPU0 | 0 / 1 | 10.6 / 39.1 / 5929 ; 12.5 / 42.9 / 111 | 56 / 1628 / 9728 ; 58 / 138 / 562 | 935 |
| SMP load, eth0 CPU1 | 0 / 1 | 5.4 / 39.0 / 106 ; 9.6 / 40.5 / 5920 | 47 / 133 / 327 ; 56 / 1631 / 9408 | 584 |

- The CPU running the NIC softirq sees ms-scale timer IRQ and thread latency under load (NAPI/softirq); the other VPE stays at ~0.1 ms IRQ / ~0.5 ms thread max.
- SMP idle IRQ latency is about 2x UP (two VPEs share one pipeline).
- irqsoff worst: `__schedule`->`finish_task_switch` (rcu_sched, idle) and `_raw_spin_lock_irqsave` in ksoftirqd (load).
