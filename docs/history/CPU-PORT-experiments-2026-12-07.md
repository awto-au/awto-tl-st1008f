# CPU port experiments

- Moved unchanged from [CPU-PORT.md](../CPU-PORT.md) on 2026-12-07; the source keeps the conclusions.
- Dated experiments: each section carries its own conditions; not comparable across sections.

## Measured rate: 1.66 Gbit/s at core 408 (~1.9 Gbit/s now)
- Current (core 608, CPU 1325): 1400 B x 170 kpps = ~1.9 Gbit/s of payload ([NAT.md](../NAT.md)). The 1.66 figure below is the core-408 measurement.
- 1400 B UDP + NAT, one direction, picks clocks, core 408: 143.7 kpps x 1446 B x 8 = 1.66 Gbit/s (1446 = 1400 + 8 UDP + 20 IP + 14 Ethernet + 4 FCS). Each frame crosses the CPU port twice (RX + TX): 3.3 Gbit/s total.
- Size dependence: the same CPU (94-96 % busy) forwards 490.7 kpps at 64 B (2 us/packet) and 143 kpps at 1400 B (6.6-6.9 us/packet); a bare receive-and-drop (`rxdrop`, NAT-HISTORY.md) also tops out at 137 kpps at 1400 B. The extra ~4.6 us scales with frame size, so the ceiling is a byte-dependent path (NIC DMA, bus/DDR contention or the chip feeding the CPU queue), not forwarding work. Clock sweep below.

## Frame-size sweep (2026-11-07, UDP + NAT, fast path, `--napi irq1`, picks clocks, 10 s per size)

| UDP payload | kpps | Mbit/s (script, on the wire) | us/packet |
|---|---|---|---|
| 64 B frame | 490.7 | - | 2.0 |
| 200 | 409.6 | 806 | 2.4 |
| 500 | 313.6 | 1370 | 3.2 |
| 800 | 225.6 | 1527 | 4.4 |
| 1100 | 173.0 | 1586 | 5.8 |
| 1400 | 142.5 | 1649 | 7.0 |

- Not a flat byte-rate cap: Mbit/s keeps rising with size, and 5/3 Gbit/s (1.667) is only where 1400 B lands (no constant 5/3 pipe).
- Cost model: ~1.5-2 us fixed per packet + ~4 ns per byte (~2 Gbit/s asymptote); the extra cost is proportional to frame size.
- Forwarding VPE busy 97-99 % at every size, so the per-byte time is spent on the CPU (stalls on bytes crossing the NIC/RAM), not idle waiting for the chip.

## CPU queue 1 drop threshold (300-40, 2026-11-06, picks clocks, iperf3 TCP P4 through NAT, fast path, `--napi irq1`)
- Queue 1 (fast-path ring) peaked at 82 pages / 17 packets under load against ON = 78: the chip drops there (egress-queue drops), not in our 128-entry ring.
- A/B, one variable (queue-1 ON/OFF pages), forward / reverse:

| ON/OFF | Goodput | Retransmits |
|---|---|---|
| 52/36 | 1117 / 1178 Mbit/s | 21.7k / 22.6k |
| 78/68 (boot) | 1257 / 1295 Mbit/s | 15.1k / 15.3k |
| 1024/1008 (300-40 default) | 1517 / 1519 Mbit/s | 1.9k / 2.0k |
| 4095/4080 | 1507 / 1504 Mbit/s | 1.3k / 1.3k |

- 4095 buffers up to 3634 pages in queue 1 for no goodput gain, so 1024 is the default; queue 0 (control plane) unchanged.

## Clock sweep at 1400 B (2026-11-06, UDP + NAT, fast path, `--napi irq1`, one variable at a time, others at picks)

| Changed | Value | kpps | vs 143 |
|---|---|---|---|
| none (CPU 1350, DDR 662, LX 306) | - | ~143 | - |
| LX bus | 245 MHz (-20 %) | 138.4 | -3 % |
| DDR | 500 MHz (-25 %) | 136.2 | -5 % |
| CPU | 1000 MHz (-26 %) | 132.3 | -7.5 % |

- Cutting any one clock by a quarter costs 3-8 %: the 1400 B ceiling is almost independent of CPU, DDR and LX clocks, so it sits in a fixed-rate path outside them (switch core to NIC / CPU-queue transfer). `rxdrop` (receive and drop) stops at the same 137 kpps.
- Switch-core clock (`0xbb00e220` DIVN2_SWCORE 8:5) is the 1400 B limit: 306 MHz (-25 %) gives 108 kpps rx-only / 110 forwarding, 245 MHz (-40 %) 87 kpps, 408 MHz (stock) 143.5 / 144.8, 612 MHz (+50 %) 182 kpps rx-only (+27 %). 64 B unaffected. Table: docs/CAMPAIGN-PLAIN-7.4.md 'Switch-core clock vs the 1400 B ceiling'.
- Result: 612 MHz via divider code 0 wedges CPU-port DMA (lan1 silent after rx runs); 608 via VCO 3650 code 1 is the maximum usable step: [CAMPAIGN-PLAIN-7.4.md](CAMPAIGN-PLAIN-7.4.md). The 'almost independent of CPU, DDR and LX' line above stays true because those clocks are not the limit.
- LX 204 MHz: the 7.3 RX path panics in `gro_list_prepare` (2/2, #149); 245 and 306 are stable.
- Valid `turbo` steps: LX 175 / 204 / 245 / 306; CPU 800 / 1000 / 1050 / 1100-1425 step 25; an invalid value rejects the whole profile ('nothing changed', board stays at stock clocks).

- zc cache maintenance (2026-11-07): TX writeback was already 128 B; header-only recycle invalidate (300-42, `zc_rx_part`) and full-frame TX writeback both change 1400/500 B by < 0.3 %, 64 B -1.5 % / 0 %. Cache ops are not the size-dependent cost: docs/CAMPAIGN-PLAIN-7.4.md.

- Two-ring split (2026-11-07, #146, 300-43): PIE CPU-queue rule steers by source-port parity, ring share 50 / 50, tag QID verified; 124-128 kpps with both VPEs busy vs 143.3 on one: FAIL, shared 34Kc pipeline.
- Details and table: docs/CAMPAIGN-PLAIN-7.4.md "Two-ring receive split".
- Old options re-tested at the 608 MHz core (2026-11-07): ring split par 123.8 vs rt0 163.6 kpps, NAPI split / threaded -3 to -11 %, tx_by_cpu / noqueue / queue thresholds tie at 169 kpps; no option makes VPE1-free forwarding faster.
- Second CPU still not useful: forwarding 97-99 % busy on VPE1, every variant that loads VPE0 is slower; best 608 numbers zc+nat 169-171 kpps, NAT TCP P4 1634 / 1631 Mbit/s.
- Details and the table: docs/CAMPAIGN-PLAIN-7.4.md "Old options re-tested at 608 MHz".
- Cache variants (300-42 `zc_sync_bytes`, `zc_rx_part`) at 608 MHz (2026-11-07): no gain, 1400 B 165.1-165.8 kpps across all variants (+-0.4 %), 64 B -1.4 % rxpart / -5.8 % both; VPE1 stays 99 %.
- Details: docs/CAMPAIGN-PLAIN-7.4.md "Cache variants at 608 MHz".
