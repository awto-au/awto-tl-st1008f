# CPU port (RTL9303 port 28): registers and measured rate

Facts only. Where we are: [NAT.md](NAT.md). Experiments and results over time: [NAT-HISTORY.md](history/NAT-HISTORY.md). Issue #148.

## What it is
- Port 28 = internal CPU port: DMA to RAM through `rtl838x_eth`, no SerDes, no PHY. 2 RX rings, 2 TX rings, ring chosen by RX reason (`QM_RSN2CPUQID`).
- `MAC_L2_CPU_PORT_CTRL` (`0xC70C`) `INTF_P28_SEL` / `CPU_PORT`: 0 = CPU is port 28 (internal NIC); 1 = port 27 (external CPU interface, 10G). Here port 27 is cage 8 and the strap pin S0 is not wired, so the external mode is not available.
- Datasheet has no CPU-port speed or DMA figures. No public source found (2026-11-06, NAT-HISTORY.md).
- Ports on this board: cages 1-8 = switch ports 0, 8, 16, 20, 24, 25, 26, 27 (SerDes 2-9); 28 = CPU. Other port numbers unwired.

## Registers (offsets in the switch block; physical = `0x1b000000` + offset; `devmem` wants the physical address)
- 64-bit registers are two words; the word at the lower address holds bits 63:32.

| Register | Offset | Fields | sw2 value |
|---|---|---|---|
| `MAC_FORCE_MODE_CTRL(28)` | `0xCA8C` (`0xCA1C + 4*port`) | SPD_SEL 6:3 (2 = 1G, 4 = 10G, 5 = 2.5G, 6 = 5G), DUP 2, FORCE_LINK 1, MAC_FORCE 0, FC 9 | `0x217` |
| `MAC_L2_CPU_PORT_CTRL` | `0xC70C` | INTF_P28_SEL 1, CPU_PORT 0 | `0` |
| `MAC_L2_PORT_MAX_LEN_CTRL(28)` | `0x396C` | two 14-bit lengths: 1G+ [13:0], 10/100M [27:14] | `0x017E85FA` (1530 / 1530 + flags) |
| `MAC_L2_CPU_MAX_LEN_CTRL` | `0xA3A0` | max length | `0x5FA` (1530) |
| `EGBW_PORT_CTRL(28)` | `0x7820` (base `0x7660`, 16 B stride) | EN 52, RATE 51:32, BURST 15:0 | `0x000FFFFF` (EN off) |
| `IGBW_PORT_CTRL(28)` | `0x80D8` | BW_EN, rate | `0x000FFFFF` |
| `EGBW_CTRL` | `0x78E4` | INC_IFG 1, RATE_MODE_CPU 0 | `0` |
| `EGBW_CPU_PPS_LB_CTRL` | `0x78E8` | TKN 31:24, TICK 23:0 | `0x01000185` |
| `EGBW_CPU_Q_MAX_LB_CTRL[q]` | `0x7CB8 + 8*q` | EN 52, RATE 51:32 (word at `+0`), BURST 15:0 (word at `+4`) | q0/q1: RATE max, EN off, BURST `0x8000` |
| `SCHED_CPU_Q_CTRL[q]` | `0x7F44 + 4*q` | STRICT_EN 7, WEIGHT 6:0 | weight 1, not strict (equal) |
| `QM_CPUQID2QID_CTRL` | `0xA324` | 3 bits per CPU queue | identity |
| `QM_CPUQID2XGQID_CTRL` | `0xA334` | 4 bits per CPU queue | identity (`0x76543210`, `0xBA98`) |
| `FC_CPU_Q_EGR_DROP_CTRL` | `0xC468` | EN, 1 bit per queue | `0xFFFFFFFF` (all on) |
| `FC_CPU_Q_EGR_DROP_THR[q]` | `0x7DC0 + 4*q` | ON 27:16, OFF 11:0 (pages) | `0x004E0044` (ON 78, OFF 68 pages) on the 7.3 boot; `0x00340024` (52/36) on a flash boot; queue 1 = `0x040003F0` with 300-40 |
| `FC_CPU_Q_EGR_PAGE_CNT[q]` | `0x7E40 + 4*q` | PEAK 30:16, CUR 14:0 (clear on read) | |
| `FC_CPU_Q_EGR_PKT_CNT[q]` | `0x7EC0 + 4*q` | PEAK 28:16, CUR 12:0 (clear on read) | |
| `FC_CPU_Q_EGR_FORCE_DROP_CTRL` | `0xC4DC` | EN, 1 bit per queue | `0` |

- Dump: `scripts/cpuport_regs.py` (read-only), log `tmp/logs/cpuport_regs.log`. Same values on the flash OpenWrt (6.18) and the 7.3 image.
- No rate limiter is enabled on port 28 or on CPU queues 0/1.

## SPD_SEL writes (2026-11-06, `scripts/cpuport_speed_ab.py`)
- `0x227` (10G), `0x22F` (2.5G), `0x237` (5G) written alone: CPU-port traffic stops; restoring `0x217` over the console recovers it.
- No rate measured at any setting but 1G.

## Rate
- Current (core 608, CPU 1325): 1400 B x ~170 kpps = ~1.9 Gbit/s of payload ([NAT.md](NAT.md)). Each frame crosses the CPU port twice (RX + TX).
- Cost model: ~1.5-2 us fixed per packet + ~4 ns per byte. The ceiling is byte-dependent (NIC DMA / bus), not forwarding work; the forwarding VPE is 97-99 % busy at every size.
- The switch-core clock (`0xbb00e220` DIVN2_SWCORE 8:5) is the 1400 B limit; CPU, DDR and LX clocks are not. 608 MHz (VCO 3650, code 1) is the maximum usable; code 0 (612) wedges CPU-port DMA ([CLOCKS.md](CLOCKS.md)). 64 B is unaffected.
- CPU queue 1: egress drops happen in the chip at the ON threshold; `300-40` sets ON/OFF = 1024/1008 pages (chip default 78/68); 4095 buys nothing.
- LX 204 MHz: the 7.3 RX path panics in `gro_list_prepare` (#149); 245 and 306 are stable.
- Valid `turbo` steps: LX 175 / 204 / 245 / 306; CPU 800 / 1000 / 1050 / 1100-1425 step 25; an invalid value rejects the whole profile (board stays at stock clocks).
- Second CPU, ring split (`300-43`), NAPI split / threaded, cache variants (`300-42`): no gain; shared 34Kc pipeline, VPE1 stays 99 % busy.
- Frame-size sweep, queue-1 A/B, clock sweep, re-tests at 608: [history/CPU-PORT-experiments-2026-12-07.md](history/CPU-PORT-experiments-2026-12-07.md).
