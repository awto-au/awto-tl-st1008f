# README performance snapshot (2026-10-12) and per-row numbers

- Moved unchanged from [README.md](../README.md) on 2026-12-07; the source keeps the conclusions.
- Dated experiments: each section carries its own conditions; not comparable across sections.

## What we improved: CPU / RAM row

| CPU / RAM | 800 MHz, DDR3 600, prefetch off | inherits U-Boot clocks | 1 GHz, DDR3 650, DRAM prefetch (RAM write +68 %, read +49 %) |

## What we improved: NAT and L3 rows

| NAT + flowtable (TCP) | none (unmanaged) | 243-248 Mbit/s | 365-370 Mbit/s; UDP 1400 B ~750 Mbit/s |
| L3 offload | — | gateway routes only | + on-link hosts, default route v4/v6: 9.1-9.25 Gbit/s measured on 7.3 (opt-in, `300-17`, #59) |

## What we improved: IPv6 / NAT ceiling line

- IPv6 routed in the ASIC: 9.08 Gbit/s at 0 % CPU (#65). IPv4 NAT ceiling on this CPU ≈ 1 Gbit/s; 2.5G NAT not reachable (#65).

## Speed and performance: where we are (2026-10-12)

| Area | Stock / OpenWrt | Now | State |
|---|---|---|---|
| CPU | 800 MHz | 1 GHz | default, every power-up |
| DRAM | DDR3 600, prefetch off | DDR3 650, prefetch on | default; 675+ fails the memory bench |
| IPv4 NAT, TCP | 248 Mbit/s (OpenWrt 6.18) | 365-370 Mbit/s | NIC path + HIGHMEM fixes |
| IPv4 NAT, UDP 1400 B | ~445 Mbit/s | ~750 Mbit/s | no collapse under overload |
| L3 routing v4/v6 | CPU, 330-560 Mbit/s | 9.1-9.25 Gbit/s in the ASIC, ~0 CPU | on-link + default routes offloaded (`300-17`, #59) |
| Second CPU (VPE) | not used | on, NIC IRQ on CPU1 | no packet gain; keeps CPU0 free (#73) |
| SPI flash reads | stock 25.5 MHz | stock | faster clock corrupts Linux reads; fast read path fails self-check (#61) |

- **Ceiling:** IPv4 NAT: 544 Mbit/s TCP on the skb stack, 1.25 Gbit/s TCP and 1.66 Gbit/s UDP (1400 B) on the in-place fast path; 2.5 Gbit/s is not reached and there is no NAT hardware in the chip ([docs/NAT.md](../NAT.md)).
- **Interrupt latency:** idle worst case 26 µs on one CPU, 43-95 µs with two; the CPU running the NIC reaches ms-scale under load ([docs/MAINLINE-PORT.md](../MAINLINE-PORT.md) §9).
- **Next:** remaining #59 checks (MAC change, local /32, policy rule, source-specific v6 default, 120 s neighbour refresh, martian DIPs), fast flash reads (#61), NAT path review (#71), CPU-port 10G setting once the CPU path nears 1 Gbit/s.
- Details: [docs/NAT.md](../NAT.md), [docs/CLOCKS.md](../CLOCKS.md), [docs/ROUTING-OFFLOAD.md](../ROUTING-OFFLOAD.md).

## Compared with managed firmware: CPU packet path row

| CPU packet path | NIC driver in userspace; CPU port capped at 600 pps | kernel NAPI driver, ~65 kpps forwarded |

## Compared with managed firmware: clocks row

| Clocks | 800 MHz, DDR 600 | 1 GHz, DDR 650 |
