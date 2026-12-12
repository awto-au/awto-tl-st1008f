# Counters, errors and interrupt sources: what is visible, what is not

Audit 2026-12-11/12, RTL9303 (RTL930x). Read-only: code reading + live reads on the lab unit sw2 (`ethtool -S/-m`, `ip -s link`, `/proc/interrupts`, debugfs, `logread`). Plan issue: #235 (US-48 side: awto-unifi-us48#219 SER/MMU masked, #220 MIB, #225 S-channel/PCIe errors, #227 link polling; cross-repo tracker #234).

- Code read: build tree `tmp/openwrt-build/build_dir/target-mips_24kc_musl/linux-realtek_rtl930x/linux-7.4-rc6/drivers/net/{dsa/rtl_otto,ethernet/realtek}` (7.4-rc6 + our `openwrt/patches/`).
- Register names: SDK 4.0.2.55154 `swcore_rtl9300.h` (`private/tplink-gpl-sg3218xp-m2-v2/.../sdk/system/include/private/drv/swcore/`), [SDK-SOURCES.md](SDK-SOURCES.md), [REGISTERS.md](REGISTERS.md).
- Image on sw2 at audit time: 7.4-rc6; ethtool 7.2 on the box.

## Summary

| Area | State |
|---|---|
| Per-port MAC MIB | read and exposed: `ethtool -S` (28 vendor + 4 DSA), `--groups eth-mac/eth-phy/eth-ctrl/rmon`, `--include-statistics -a` pause, `ip -s link` stats64. Mapping to stats64 is thin (below) |
| Per-port MAC error flags (FIFO overflow, TXERR, descriptor/token errors, AUTO_REC flags, learn discards) | polled read-only at 1 s, **default on** (300-70): `ethtool -S lanN` `mac_*`, `ip -s` fifo errors, debugfs `mac_errors`. Parser drop reason raw in debugfs `port_counters` |
| Global drop-reason counters (85) | debugfs `realtek_otto_stats/drop_counters`, not per port, not in ethtool |
| Per-queue egress drops | read for `tc -s` only |
| Switch-core IRQ (ISR_GLB) | link change counted per port (`link_irq_up/down`); fault sources counted per port with `glb_irq` on (300-69, **default off**): `serdes_link_fault`, `serdes_rx_sym_err`; the others global in debugfs `glb_irq` |
| CPU-port NIC IRQ | `ethtool -S eth0` / debugfs `rteth/stats`: runs, rx-done vs rx-runout per ring (300-68) |
| Spurious IRQ | debugfs only (300-48/49) |
| SER / parity / ECC | no such registers in the RTL9300 SDK header: nothing to enable (differs from US-48 #219) |
| Link up/down counts | generic `carrier_up_count`/`carrier_down_count` in sysfs; PHY/PCS-level events not counted |
| sfpwatch resets, module changes, DOM flag rising edges | per-port files `lanN.nres/nmod/ndom` in `/tmp/st1008f-sfpwatch/` (**default on**), statsd gauges `sfp_resets`, `sfp_module_changes`, `sfp_dom_flag_events` via `st1008f-metricsd` |
| DOM alarm flags (level) | `ethtool -m` + hwmon `*_alarm`; transitions counted as above, not in `ethtool -S` |

## 1. Per-port MAC MIB

### What the driver reads (`otto_stats.c`, `otto_stats_930x_mib_desc`)

- Std block `STAT_PORT_MIB_CNTR` 0x664 + port*0x100, private block `STAT_PORT_PRVTE_CNTR` 0x2364 + port*0x80.
- Poll: `OTTO_STATS_COUNTERS_POLL_INTERVAL` 60 s; every `get_*` call refreshes (rate-limited 100 ms) and accumulates 32-bit counters into u64; octets are native 64-bit.
- Every std register 0x2c-0xfc and every private register 0x30-0x7c has an item. The MIB set is fully read; the gaps are in how it is presented.

### `ethtool -S lanN` (no group flag): 32 lines on sw2 lan1

- First 4 = DSA core software counters of the user netdev (`tx_packets`, `tx_bytes`, `rx_packets`, `rx_bytes`): CPU-path only; offloaded traffic is absent. Seen: 1800 tx while `ip -s link` showed 107589.
- Next 28 = vendor-named list `otto_stats_930x_mib_list`: ifOutDiscards, dot1dTpPortInDiscards, DropEvents, tx_Broadcast/MulticastPkts, tx_CRCAlignErrors, tx_Undersize/OversizePkts, tx_Fragments, tx_Jabbers, tx_Collisions, rx_UndersizeDropPkts, tx/rx_PktsFlexibleOctets(CRC)Set0/1, LengthFieldError, FalseCarrierTimes, UndersizeOctets, FramingErrors, ParserErrors, rx_MacDiscards, rx_MacIPGShortDrop.
- These are raw 32-bit register reads (`otto_stats_get_ethtool`), not the accumulated u64: they wrap (4.29 G packets = about 4.8 min at 14.88 Mpps on 10G; flexible-octet counters faster). `ip -s` and the groups use the accumulated values.
- `tx_*` prefixes are the driver's labels for the std-block registers at 0x5c-0x8c; rx twins are in the groups below.

### Group stats (`ethtool -S lanN --groups ...`, verified on sw2 lan1)

| Group | Provided | Missing from the kernel struct (chip has the counter) |
|---|---|---|
| `eth-phy` | SymbolErrorDuringCarrier | - |
| `eth-mac` | FramesTransmitted/ReceivedOK, octets, mcast/bcast rx/tx, single/multiple/late/excess collisions, deferred, FCS errors | `FrameTooLongErrors` (rx_oversize), `InRangeLengthErrors` (LengthFieldError), `OutOfRangeLengthField`, `CarrierSenseErrors` (FalseCarrierTimes), `AlignmentErrors` (merged into FCS now), `FramesLostDueToIntMACRcvError` (rx_MacDiscards) |
| `eth-ctrl` | UnsupportedOpcodesReceived | `MACControlFramesTransmitted/Received` |
| `rmon` | undersize/oversize/fragments/jabbers (rx only), 8 rx + 8 tx size buckets | - |
| pause (`-a --include-statistics`) | tx/rx pause frames | - |
| `ethtool --all-groups` | not accepted by ethtool 7.2 here ("bad command line argument"); groups work one flag at a time. Passing several at once failed with "bit name not found (offset 120)": ethtool/kernel stringset mismatch, check on the next image | |

- Registered ops (`otto_dsa.c`): `get_strings`, `get_ethtool_stats`, `get_sset_count`, `get_eth_phy_stats`, `get_eth_mac_stats`, `get_eth_ctrl_stats`, `get_rmon_stats`, `get_pause_stats`, `get_stats64`. All upstream-style; the structure is already what upstream expects.
- `eth-mac` FramesReceivedOK counts pause frames, `stats64.rx_packets` does not (inconsistent by design, documented in the code comments).

### `ip -s link` / `rtnl_link_stats64` (`otto_stats_update_link`)

Populated from hardware (offloaded traffic included): lan1 107322 rx packets vs the CPU-ring counter. Mapping:

| rtnl field | Today | Should also include |
|---|---|---|
| rx_errors | = rx_crc_errors only | + rx_length_errors + rx_frame_errors + rx_over_errors |
| rx_crc_errors | crc_align_errors | ok |
| rx_length_errors | never set | rx_undersize + rx_oversize + rx_fragments + rx_jabbers (RFC2819 length class), LengthFieldError |
| rx_frame_errors | never set | FramingErrors (PRV 0x3c), symbol_errors |
| rx_over_errors / rx_fifo_errors | never set | MAC rx FIFO overflow flags (not read, section below) |
| rx_dropped | DropEvents | + rx_MacDiscards, dot1dTpPortInDiscards are policy drops: keep out, or decide (owner) |
| rx_missed_errors | never set | candidate: rx_UndersizeDropPkts / ParserErrors |
| tx_errors | aborted + window | + tx_fifo, tx_carrier (FalseCarrierTimes) |
| tx_dropped | ifOutDiscards | ok (tx_packets already subtracts it) |
| collisions | collisions | ok |
| multicast | if_in_mcast_pkts | ok |
| rx_packets | ucast+mcast+bcast + over-max pkts | ok |

- #224: lan4 at 1G gained 8.1M `rx_MacDiscards` in one iperf3 pair; `ip -s link` showed none of it (field not mapped): decision 1 below.
- Live: sw2 lan5 shows RX dropped 40, errors 0; lan1 all zeros. The error columns can never go non-zero except CRC, which hides length/framing/symbol errors from `ip -s`.
- `eth0` (CPU port, `rtl838x_eth`): `ip -s link eth0` = software counters only (rx errors/dropped from NAPI, tx_errors on skb pad failure); `ethtool -S eth0` = "no stats available" (`supports-statistics: no`); ethtool_ops has only `get/set_link_ksettings`.

### Counters in the chip that nothing reads (RTL9300 SDK register map)

- MAC FIFO flags per port: `RXFIFO_OVERFLOW_STS/ERR` 0x3BDC/0x3BE0, `RXFIFO_RDEMPTY_ERR` 0x3BE8, `TXFIFO_OVERFLOW_STS/ERR` 0x3BEC/0x3BF0, `TXFIFO_RDEMPTY_ERR` 0x3BF8 (one bit per port, sticky; read for the nominal `rx_fifo_errors`/`tx_fifo_errors`).
- `TXERR_CNT(port)` 0x3290 + port*0x40, `PARSER_DROP_REASON(port)` 0x3288 + port*0x40 (per-port parser drop reason).
- Descriptor/token errors: `RXPORT_DSC_ERR` 0xDD70, `LD_TX_DSC_ERR` 0x7AC0, `PINGPONG_PLUS_ERR` 0x7ACC, `TOKEN_ERR` 0xDDF0, `AUTO_RECOVER_EVENT_FLAG_ERR_{INGRESS,EGRESS,MAC}` 0xDDFC/0x7AD8/0x3C04; flow-control page-count errors `ETE_FC_*_PAGE_CNT_ERROR` 0xDCD4-0xDCE8.
- `STAT_BRIDGE_DOT1DTPLEARNEDENTRYDISCARDS` 0x660 (L2 learn discards; also the #226 station-move/learn-limit signal).
- `STAT_PORT_E_DROP_CNTR0/1/2` 0xB9A4/0xBCA4/0xBD64 per-queue egress drops: read by `otto_qos_930x_queue_drops_update` for `tc -s` only; the update does `drops += (u16)(val - drops_hw)`: a delta above 65535 between polls is truncated (check).
- Drop-reason counters `STAT_PRVTE_DROP_COUNTER0..84` 0xB5B8..: 85 named in `otto_stats_930x_drop_counters`, exposed only as global debugfs `realtek_otto_stats/drop_counters` (live on sw2: MSTP_SRC_DROP_DISABLED_BLOCKING 7502, L3_BAD_IP 7, PORT_ISOLATION 13, SRC_PORT_FILTER 6, MSTP_DESTINATION_DROP 1, EGR_LINK_STATUS 1). Not per port, no reset, no ethtool.
- Storm-control EXCEED flags (`rtl930x_storm.h`, 0x8B5C family): debugfs `rtl838x/storm` rates; exceed counts not exported ([STORM-PROTECTION.md](STORM-PROTECTION.md)).

## 2. Interrupt sources

### Switch core (`ISR_GLB` 0xC658 / `IMR_GLB` 0xC628)

SDK bit map of `ISR_GLB`; driver state in the last column (`otto_dsa.c` probe: `isr_glb_src` bits 0-1 cleared, `IMR_GLB` = 1, `IMR_PORT_LINK_STS_CHG` = all ports; one shared IRQ, `rtldsa-link-state`, hwirq 23).

| Bit | Source | Mask reg | Driver |
|---|---|---|---|
| 0 | LINK_CHG (port link status) | IMR_PORT_LINK_STS_CHG 0xC62C | enabled, handled (`otto_dsa_switch_irq` -> phylink/phy); 55 events on sw2 since boot, no counter |
| 2 | SERDES_LINK_FAULT_P | 0xC634 | masked |
| 10 | OAM_DYGASP (dying gasp) | 0xC63C | masked |
| 12 | EXT_GPIO | 0xC640/0xC644 | masked (GPIO via realtek-otto-gpio IRQs 14-21 for SFP mod-def0) |
| 13 | TERMAL_DETECT (TM_HIGH/TM_LOW, RLFD) | 0xC648 | masked; temperature comes from polling hwmon |
| 14 | SMI_CHECK | 0xC64C (AUTO_REC reg) | masked |
| 16 | AUTO_REC (auto recovery of MAC/ingress/egress) | 0xC64C | masked; flag regs unread (above) |
| 17 | SDS_UPD_PHYSTS | 0xC650 | masked |
| 19 | ROUT_PBUF | 0xC654 | masked |
| 20 | ROUT_L2_NTFY_BUF | 0xC654 | masked |
| 21 | SDS_RX_SYM_ERR | 0xC638 | masked |

- `IMR_GLB` has one SDK field (`IMR_EXT_CPU`, bit 0); the per-source masks above are separate registers, all left at reset (0).
- SER/parity/ECC: no register in the RTL9300 `swcore` header (the `ser` API module exists only for 9311B/9330, [SDK-SOURCES.md](SDK-SOURCES.md)). The US-48 gap #219 does not map; the closest chip-side error signals are the MAC/ingress FIFO and token/descriptor flags and AUTO_REC above.
- MMU / queue overflow: no interrupt; visible only as drop counters (`EGR_QUEUE`, `HSM_RUNOUT`, per-queue drops) and FC page-count error flags.

### CPU-port NIC (`DMA_IF_INTR_*`, IRQ 24 `eth0`)

| Register (930x) | Meaning | Driver |
|---|---|---|
| `RX_RUNOUT_MSK/STS` 0xE010/0xE01C | rx ring out of descriptors | enabled with rx-done, but `rteth_93xx_confirm_disable_irqs` OR-s runout with done into one ring mask: runout events are indistinguishable, not counted |
| `RX_DONE_MSK/STS` 0xE014/0xE020 | rx ring has packets | enabled per ring, NAPI |
| `TX_DONE_MSK/STS` 0xE018/0xE024 | tx descriptors done | not used (reclaim in NAPI/xmit; `tx_by_cpu` reclaim, #158) |
| `L2_NOTIFY_IF_INTR_MSK/STS` 0xE04C/0xE050 | L2 notification buffer (learn/age) | not used; learning notifications arrive as CPU-ring frames with reason `l2_ntfy` (debugfs `rteth/rxq`) |

- `ndo_tx_timeout` only schedules the reset work (`rteth_tx_timeout`); no counter, no log line besides the work's own message. Core counter: `/sys/class/net/eth0/queues/tx-N/tx_timeout` (set by the watchdog before the ndo).
- "Ring contention": string in the field logs of 2026-10-10 ([hardware.md](hardware.md), [HISTORY.md](HISTORY.md)); not present in the current driver source (the print is gone, no counter replaced it).
- `rtl930x_nic.h` ring size/space tracking: rx release via `rtl930x_nic_rx_release`; no count of "ring full".

### Other IRQ lines and spurious

- `/proc/interrupts` on sw2: timers, IPIs, `realtek-otto-wdt` (12, 0 events), SFP mod-def0 GPIO 14-21 (all 0), `rtldsa-link-state` 23 (55), `eth0` 24 (9472), `ttyS0` 30; `ERR: 8`.
- No I2C or SMI/MDIO interrupt exists (polled, completion by status register).
- Spurious: debugfs `realtek_intc_spurious` (per CPU and parent IP: count, GIMR/GISR both banks, mask, cause, status) and `mips/spurious_interrupt` (300-48/300-49, [SW1-PANICS.md](SW1-PANICS.md)). Live on sw2: ip3 x2, ip4 x2, ip5 x4 = 8, equal to `ERR`. Sources are unattributed; the SoC intc `GIMR`/`GISR` dump shows none pending at read time.
- Per-source interrupt counts exist already for lines with a handler (`/proc/interrupts`); they are missing for sub-sources behind one IRQ (link change per port, runout vs done).

## 3. Per-ring / NIC counters

- debugfs `rteth/rxq` (patch 300-38 and later): ring0/1 frame counts, tx pending, foreign reclaims, zero-copy counters (fwd/miss/busy/flowtable), per-reason rx counters (`l3_host_route`, `arp`, `nd`, `dhcp`, `l2_ntfy`, `new_sa`, `ipuc_ttl`, ...). Debugfs only, not ethtool.
- Missing: rx ring full/runout events, rx alloc failures, skb pad failures (counted only in `tx_errors`), tx busy waits (`netdev_warn`, not counted), DMA ownership errors, tx timeouts, reset-work runs, per-ring packets/bytes/drops, napi budget exhaustions.
- Standard hooks not implemented on `rtl838x_eth`: `get_ethtool_stats` (`supports-statistics: no`), `get_ringparam`, `get_coalesce`, `get_drvinfo` fields beyond name. `rx_dropped`/`rx_errors` come from software counts in the NAPI loop and fold several causes.

## 4. SFP / PHY link counters

- sysfs per lan: `carrier_changes`, `carrier_up_count`, `carrier_down_count` (generic netdev; sw2 lan5/lan7 = 5/3/2 after link events; lan3/lan4 0 = no module). Latched per netdev, so they miss PCS/PHY flaps shorter than one phylink poll and are zero on reset.
- No counter for: SerDes link faults (`ISR_SERDES_LINK_FAULT_P`), PCS rx-cal retries (300-62 has debugfs counters under `rtl-otto-pcs`/`realtek_otto_serdes`), SFP state-machine retries (debugfs `sfp-pN/state`: "Module probe attempts", "Fault recovery remaining retries"), MDIO errors.
- `st1008f-sfpwatch` (`openwrt/linkcheck/files/usr/sbin/st1008f-sfpwatch`, 60 s temperature, 5 s hung-link): events to syslog (`daemon.warn`, live on sw2: lan2 phy 63-64 degC of rated 70 degC WARN) and per-port state files in `/tmp/st1008f-sfpwatch/` (`nres`, `lastreset`, `lv_*`, `c_*`). Not exported through ethtool/sysfs/SNMP.
- DOM: `ethtool -m lanN` prints flags (bias/power/temp/vcc high/low alarm and warning); hwmon `sfp_pN` has `*_alarm` files (20 per module on sw2 lan2). Level only, nothing counts alarm transitions.
- Link-state IRQ: link change on the 8 SFP cages is interrupt driven (IRQ 23) with phylink/PHY poll as the second path; unlike US-48 #227 the polling gap is smaller here. Latency per port type is unmeasured.

## 5. Plan (ranked)

Status: items 1-8 in `openwrt/patches/300-66`..`300-70` plus `st1008f-sfpwatch`/`st1008f-metricsd` (rc6y); see "Implemented" and "Test" below. Item 9 open.

Order = value per effort. "Upstream" = shape accepted by netdev/DSA reviewers (standard ops/fields) vs vendor names.

| # | Item | Effort | Risk | Upstream |
|---|---|---|---|---|
| 1 | stats64 mapping: rx_length_errors, rx_frame_errors, rx_errors sum, tx_carrier, rx_over/fifo from FIFO flags; decide `rx_dropped` content | S (one function, `otto_stats_update_link`) | low (display only) | yes: standard fields |
| 2 | eth-mac extra fields (FrameTooLong, InRangeLength, OutOfRangeLength, CarrierSense, IntMACRcvError), eth-ctrl MAC control frames, fix `get_ethtool_stats` to use accumulated u64 | S | low | yes: already the upstream otto driver structure |
| 3 | Global per-source IRQ counters: handler counts per ISR_GLB bit and per DMA_IF_INTR bit (runout split from done), shown in debugfs and as global stats on the CPU port (`eth0` `get_ethtool_stats`, strings `irq_link_chg`, `irq_rx_runout[n]`, `irq_rx_done[n]`, `irq_spurious`) | M | low (counters in existing handlers; runout split changes the ring mask logic: keep behaviour) | partly: vendor names under `ethtool -S eth0`; the count of ring events is common practice |
| 4 | Unmask and count the ISR_GLB sources that matter: SERDES_LINK_FAULT_P, SDS_RX_SYM_ERR, AUTO_REC, OAM_DYGASP, ROUT_PBUF/L2_NTFY_BUF, TM_HIGH/LOW; handler only counts and logs rate-limited, no recovery | M | medium: new IRQ sources on a shared line where sw1 has unexplained spurious IRQs and panics (#186); test on sw2 first, mask again on any new ERR | vendor-specific |
| 5 | Poll-and-count the MAC error flags (FIFO overflow/rdempty, TXERR_CNT, token/descriptor errors, AUTO_REC flags, 0x660 learn discards) at 1 s into debugfs and `ethtool -S` private list | M (per-port bit decode, W1C semantics unknown: read-only first, check if sticky) | medium (clear-on-read unknown) | vendor-specific names |
| 6 | Per-port drop reasons: PARSER_DROP_REASON + drop counters tied to the port that saw them; fix u16 truncation in queue drops; export queue drops in `-S` | M | low | vendor names |
| 7 | `eth0` counters: ring runout, alloc failures, tx busy/timeout/reset-work, per-ring packets/drops through `get_ethtool_stats` + a `get_stats64`; mirror existing `rxq` debugfs counters | M | low | `get_ethtool_stats` yes; names vendor |
| 8 | Link events: per-port counters for phylink link down/up from IRQ (not carrier), SerDes fault count, SFP retries, sfpwatch resets/warnings as sysfs or SNMP; DOM alarm transition counters | M | low | sysfs vendor; SNMP via `openwrt/snmp-pass` |
| 9 | Interrupt latency/polling measurement for link (US-48 #227 analogue) before any change | S | none | n/a |

- Items 1-2 are upstream candidates for the otto DSA driver ([UPSTREAM-L3.md](UPSTREAM-L3.md) shows the route); the rest stays vendor-patch (`300-xx`) until shape is agreed.
- Item 4 interacts with #186 (shared-line spurious IRQ source unknown): keep behind a debugfs switch, default masked, until the 8 spurious IRQs are attributed.
- Every counter added: one source of truth (the driver struct), shown by ethtool -S, mirrored by debugfs, and the `ip -s` fields filled only from standard classes.

### Implemented (rc6u)

- **300-66** (items 1, 2; `otto_stats.c/h`):
  - stats64: `rx_length_errors` = undersize + oversize + fragments + jabbers + LengthFieldError; `rx_frame_errors` = FramingErrors + symbol errors; `rx_errors` = crc + length + frame. `rx_dropped` unchanged (DropEvents).
  - eth-mac: FrameTooLongErrors, InRangeLengthErrors, FramesLostDueToIntMACRcvError (= rx_MacDiscards). eth-ctrl: MACControlFramesTransmitted/Received.
  - `ethtool -S` vendor list: accumulated u64; names unchanged.
  - Not mapped: FalseCarrierTimes (RX PHY event, not TX carrier sense); OutOfRangeLengthField and AlignmentErrors (no separate counter); `rx_missed_errors`.
- **300-67** (items 3 switch side, 6, 8 link part; `otto_dsa.c/h`, `otto_stats.c`, `otto_tc.c`, `otto_qos.c`):
  - Switch IRQ: `irq`, `irq_no_link_chg`, `irq_link_chg` on the CPU port: `ethtool -S eth0` as `s00_p28_*`.
  - Per lan: `link_irq_up`, `link_irq_down` (IRQ bits by latched link state), `tx_queueN_drops`.
  - Queue drops: counter is 16 bits (SDK mask 0xFFFF); the 50 ms drops poll now runs for every port, not only offloaded qdiscs.
  - debugfs `realtek_otto_stats/port_counters`: same counters + per-port `PARSER_DROP_REASON` raw code. Drop-reason counters have no per-port selector: stay global.
- **300-68** (items 3 NIC side, 7; `rtl838x_eth.c/h`): `ethtool -S eth0` + debugfs `rteth/stats`: NIC IRQ runs, per ring rx-done vs rx-runout, frames, alloc failures, dropped, errors, NAPI budget-full polls, zc and foreign-reclaim mirrors; per TX ring packets, bytes, busy, pad/map failures, pending; tx timeouts (now also a warning line), reset runs/failures.
- **300-69** (item 4, **default off**): `rtl_otto_dsa.glb_irq=1` or debugfs `realtek_otto_stats/glb_irq` (write 1/0; read: per source enabled, count, last, held mask, storms, live ISR/IMR).
  - Sources: SERDES_LINK_FAULT_P, OAM_DYGASP, TM_HIGH/LOW, AUTO_REC, ROUT_PBUF, ROUT_L2_NTFY_BUF, SDS_RX_SYM_ERR; count + rate-limited warning per new event; a source over 100/s is masked again (storm guard stays).
  - ISR bits of the per-port sources are levels, not pulses: write-1-to-clear leaves them set while the state holds (serdes_link_fault = every port without link, 0x1fefefe on sw2; ISR also reads set with IMR = 0). The old handler re-read the same bits until the storm guard fired (101 counts).
  - Now: W1C, re-read; bits still set are "held" (IMR bit cleared, not counted again). A 1 s re-arm poll runs only while a bit is held; a bit that dropped is unmasked, its next rise is an event. State at enable = baseline.
  - Per-port counters `serdes_link_fault` (bit = port) and `serdes_rx_sym_err` (bit = SerDes number, mapped to the port through the DTS `pcs-handle`) in `ethtool -S lanN` and debugfs `port_counters`. A SerDes link fault edge = SerDes link down (admin down or cable); it duplicates `link_irq_down` by design, the sym-err edge is the extra signal.
  - Default stays off: shared link-state IRQ, #186/#226 spurious source unattributed; `ERR:` rises about 1 per 1-2 min on sw2 with or without it.
- **300-70** (item 5, **default on**): 1 s read-only poll of FIFO/descriptor/token flags (per-port 0->1 edges, `mac_*` in `ethtool -S lanN`, always listed), TXERR_CNT (`mac_tx_err_cnt`), AUTO_REC flags and 0x660 (debugfs `mac_errors`); FIFO overflow edges fill `rx/tx_fifo_errors`. Switch: debugfs `realtek_otto_stats/mac_err_poll` (0/1) or boot arg `rtl_otto_dsa.mac_err_poll=0`. Registers only read, never written.
- **Item 8 remainder** (`st1008f-sfpwatch`, default on): per port files `/tmp/st1008f-sfpwatch/lanN.nres` (link down/up resets), `lanN.nmod` (module identity changes), `lanN.ndom` (DOM `*_alarm` flag 0->1 edges, checked every 60 s; flags set at the first look are the baseline). `st1008f-metricsd` sends them as gauges `<node>.lanN.sfp_resets|sfp_module_changes|sfp_dom_flag_events` (shell builtin reads, no forks; mapping in `lizard/st1008f-statsd-mapping.yml`). Files appear on the first count (nres/nmod/ndom absent = 0, gauge not sent).
  - Fixed on the way: the `fp=` fingerprint `eval` in `nic_check` ran its `|` as a pipe (fingerprint always empty, `modcheck` = `ethtool -m` on every cage every 5 s, "Permission denied" from the eval).
- Not exposed: SFP state-machine retries (debugfs `sfp-pN/state` only), PCS rx-cal retries (debugfs, 300-62), MDIO errors, parser drop reasons per port (raw code in debugfs), drop-reason counters per port (chip has no per-port selector).

### Test rc6u, sw2 (2026-12-12)
Conditions: sw2, rc6u slot a, uptime 1-8 min, 300-69/300-70 default off. Commands read-only except the glb_irq toggle.
- `ethtool -S eth0`: 45 counters (NIC IRQ, per-ring done/runout/frames/drops/zc, per-TX-ring, `s00_p28_irq*`); was "no stats" before.
- `ip -s -s link show lan5`: `RX errors: length crc frame fifo overrun` filled (length 1 after the rc6u0 loop boot).
- `ethtool -S lanN --groups eth-mac`: FramesLostDueToIntMACRcvError, InRangeLengthErrors, FrameTooLongErrors present; `--groups eth-ctrl`: MACControlFramesTransmitted/Received present.
- `ethtool -S lanN`: `link_irq_up/down`, `tx_queue0..7_drops`; debugfs `realtek_otto_stats/{drop_counters,glb_irq,port_counters}`, `rteth/stats`.
  - `link_irq_up` 6-17 per port at uptime 8 min (boot + `network restart` link bounces; not compared with link events yet).
- `/proc/interrupts` `ERR`: 5 and 8 on two boots (same order as the 8 per boot of #186); 300-66..68 add no IRQ source.
- 300-69, one bounded run: `echo 1 > glb_irq`, 60 s, read, `echo 0`:
  - serdes_link_fault: 101 counts at once (status `0xfffefe`), storm guard masked it (storms 1); serdes_rx_sym_err: 101 (status `0x424`), masked. Both fire at once on unmask: the per-SerDes status is not cleared by the handler (needs the SerDes-side W1C before item 8 can count faults).
  - oam_dying_gasp, thermal_high_low, auto_recover, rout_pbuf, rout_l2_ntfy_buf: 0.
  - IRQ 23 (`rtldsa-link-state`, shared) +101; `ERR` 8 -> 10; 12 rate-limited warning lines; `echo 0` disables all. Stays default off.

### Test rc6y, sw2 (2026-12-13)
Conditions: sw2 slot a/b, uptime 5-10 min, links: lan1,2,3,4,6,7,8 up. Registers read only through debugfs; no devmem.
- 300-69 (glb_irq on, 60 s, no link change): 0 events, 0 storms, `held` = every port without link, IRQ 23 +0. Link bounce of sw2-lan3 (down 3 s, up): `serdes_link_fault` 1 (port 16 bit), `serdes_rx_sym_err` 1 (SerDes 4 -> lan3), held bit cleared by the re-arm poll and unmasked; `ethtool -S lan3` shows 1/1, others 0. `ERR:` rose 4 -> 5 during the 60 s window and 5 -> 6 in the next 120 s with glb_irq off: not caused by it.
- 300-70 (poll on, boot default; debugfs 0/1 toggled): all flags 0 and TXERR_CNT 0 over about 10 min with a link bounce and normal traffic, `polls` 430 after 7 min; dmesg, `ip -s` and link counters unchanged by the reads. Sticky vs clear-on-read: not decided, no flag was ever set (needs a real overflow; the poll counts edges either way).
- CPU cost (`scripts/counter_poll_cost.py --window 30 --rounds 3`, /proc/stat busy ticks, both VPEs, 100 Hz): poll off 12.63 ticks/s (388, 356, 393 per 30 s), on 11.90 (362, 355, 354). Difference below the run-to-run spread (about 1 tick/s): not measurable; about 45 register reads per second.
- `ethtool -S lanN`: `mac_*`, `serdes_*` present; `--groups eth-mac|eth-ctrl` lines present; `ethtool -S eth0` 45+ counters; `/proc/interrupts` `rtldsa-link-state` +6 per bounce.
- Decision: 300-70 default on (quiet, no cost); 300-69 default off (cost is nil but the shared IRQ question is open).
- Item 8 files: `sfpwatch once dry-run` on sw2 with a scratch state dir: `alm` baseline silent on first look; `nmod/ndom` absent until a count; metricsd output with the shim `nc` showed `lan2.sfp_resets:3`, `sfp_module_changes:1`, `sfp_dom_flag_events:2` from test files.

## Decisions for the owner

Decided 2026-12-12 (#235 coordinator comment): 1 = DropEvents only; 2 = sw2 first, count + log only; 3 = keep vendor names and add the standard fields.

1. `rx_dropped` today = DropEvents. Add policy drops (`dot1dTpPortInDiscards`, `rx_MacDiscards`) to it, or keep policy drops out of `ip -s`?
2. Unmask the masked ISR_GLB sources (plan item 4) on sw2 before the sw1 spurious-IRQ source is known?
3. Vendor-named counters stay in `ethtool -S` (current practice), or only standard group fields upstream-style and the rest in debugfs?
