# Hidden / undocumented hardware in the RTL9303 (Longan)

Catalogue of RTL9303 hardware that the datasheet omits, the SDK leaves unused, or the board does not enable. Issue #68 (catalogue, probes, experiments). Related: #62 ([HARDWARE-INVENTORY.md](HARDWARE-INVENTORY.md)), #70 (SPG), #74 ([SDK-LEFTOVERS.md](SDK-LEFTOVERS.md)), #75 (eFuse enable decision), #76 ([SDK-FEATURE-MAP.md](SDK-FEATURE-MAP.md): API and feature-group map).

## Sources

- **[GPL]** Realtek SDK `github.com/reyalo/Realtek` `sources/rtk-xgs1210` and `rtk-dms1250`: `include/hal/chipdef/longan/*`, `src/hal/chipdef/longan/rtk_longan_{reg,regField,table,tableField}_list.c`, `system/include/private/drv/swcore/swcore_rtl9300.h`, `src/hal/mac/drv/drv_rtl9300.c` (table access), `src/hal/chipdef/chipdef.c` (SKUs), `src/dal/longan/dal_longan_construct.c`. Both trees: same 1308 registers, 35 tables.
- **[BIN]** stock TL-ST1008F `rtk.ko` and ST5008F v2 1.2.0 `core` (private): both embed `rtk_longan_reg_list` (148-byte entries with names) and `rtk_longan_table_list` (152-byte entries).
- **[SOC]** SDK U-Boot `uboot-xgs1210/arch/otto40/plr/src/platform/9300/register_map.h` (SoC side `0xb8xxxxxx`).
- **[DS]** `sources/rtl9303-cg-brief.pdf` Rev 1.1-1, `rtl9301-cg-datasheet-rev1.1.pdf`, `rtl9302d-cg-datasheet-excerpt-anoatech.pdf`.
- **[8390]** Realtek SDK 2.1.4 U-Boot `board/Realtek/switch/rtk/mac/rtl8390/rtl8390_init.c` (`github.com/tobyw121/Openwrt_RTL`): eFuse read sequence.
- **[MANGO]** same SDK, `chipdef/mango`, `dal_mango_openflow.c`. **[8686]** same SDK, `uboot-xgs1210/arch/otto/cpu/rlx5281/rtl8686/asicregs.h` (RTL865x-derived gateway ALE).
- **[LIVE]** measured on this board 2026-10-12 (details: [Measured](#measured-2026-10-12)).
- Offline scans: `scripts/hidden_sdk_scan.py` -> `tmp/hidden/sdk_scan.json`; `scripts/sdk_leftovers_scan.py` (#74). Live: `./dev.py hidden-probe`, `./dev.py hidden-write-probe`.

## Catalogue

### Smart Packet Generator (SPG) (#70)
- **What:** per-port line-rate traffic generator, `SPG_*` regs, `SMART_PACKET_GENERATOR` feature (Longan only)
- **Evidence:** GPL diag driver; absent from DS
- **Measured:** `SPG_GLB_CTRL/TX_GRP_CTRL/GLOBAL_STS` 0x7AB0 = 0 (idle) [LIVE]
- **Use:** port/link stress test without a host; cage-loop test traffic; 10G test traffic for the all-port test (#22) without a second 10G host
- **Risk:** transmits frames: storm risk on the house LAN
- **Capability (SDK):** 2 streams per port; frame template, count, length sweep, incrementing MACs, payload pattern (zero/incr/decr/fix/repeat), optional bad CRC, inter-packet gap (rate), per-port sent counters. Not in either datasheet; stock never uses it.
- **Status:** on `main` (merge `abaf5e7`); tested on sw2 2026-10-13T12:30-12:37 with `./dev.py spg-test stage1|2|3`.
- **Safety in code:** `rtk network on` first; 8 cage ports only; count 1-100000 mandatory; lit cage (laser on, MAC link, copper/DAC incl. PN ending `-T`, RX light, unreadable) refused unless `allow-lit`; broadcast/multicast DA refused; plan printed before sending (with the caps that apply); auto-stop on the count or 1.25× expected time.
  - Caps (#111, owner 2026-11-07): dark = count ≤ 100000, expected run ≤ 10 s. `allow-lit` = count ≤ 16000000 and 1.25× limit ≤ 2 s (count × (len + 8 + max(IPG,12)) × 8 / link Mb/s); 2 s ≈ 16 Mframes of 128 B at 10G, enough for CPU/NAT-path load, and bounds the console block (Ctrl-C polled). Expiry = `TIMEOUT`, TX paused. Ceiling check is derived, not a count: a slower link or longer frame lowers the allowed count.
  - Unchanged: one cage lit (host tooling), cage ports only (CPU port 28 never a target), storm_watch and loop guards.
  - U-Boot transport needs the serial console (sw2 only; sw1 has none): `spg_test.py` says so and points at `--transport linux`.
- **From Linux (any unit, OpenWrt running, no kernel change):** `./scripts/spg_linux.py --target sw1|sw2 status | stop | send --port N --count C [--len B] [--ipg I]`; same via `./dev.py spg-test --target sw1 stage1 | send --port N ...` (`--transport auto`: linux on sw1, uboot on sw2; stage4/5 also run on linux, stage2/3 need the U-Boot console).
  - Mechanism: ssh + busybox `devmem` on `/dev/mem` at phys `0x1B000000` (= U-Boot `0xBB000000`), no python on the box; template load, verify, burst, stop run as one detached `sh` script on the box (`tmp/logs/spg_linux.log`, `.jsonl`).
  - Caps as U-Boot allow-lit: count <= 16M, 1.25x expected run <= 2 s, one named lanN, link must be up, group DA/SA refused. DA defaults to the partner unit's bridge MAC (read live; lands in its CPU, not flooded), partner must be the other unit per LLDP (`cabling_map.py`; `--partner-ok`/`--da-ok` override). Receiver counted by a sampler on the partner (in-ucast of the receiving port + other-port out-ucast flood check). Stop + verify idle always runs on exit.
  - **`SPG_MODE=1` stops all normal forwarding and the unit stays deaf after it is cleared** (host ping to the unit dies; links flap): only `/etc/init.d/network restart` (~30 s) restores it, `ip link set switch down/up` and `eth0` down/up do not. The template load (PB access) also needs the mode on. The script therefore holds mode on for load + burst only and restarts the network at the end (from an EXIT trap: also on failure).  The unit is off the network ~5-45 s per send (restart only runs when a gateway ping from the box fails, which it does every time).
  - Cause not isolated (#251, sw1, `scripts/spg_mode_probe.py`, 2026-12-15): `SPG_GLB` reads 0 after the clear, so the mode is off. Even ~10 ms of mode on leaves the unit deaf. After it the ASIC still receives on lan8 and still sends CPU frames out (port MIB), but delivers nothing to CPU port 28 (egress MIB flat, eth0 IRQ stops). Diff of the 16 K-register regmap dump before/after: `DMA_IF_RX_RING_CNTR` 0x7C8C and `DMA_IF_INTR_RX_RUNOUT_STS` 0xE01C stuck non-zero, FC page counters 0xD8FC/0xD920/0xD96C non-zero, `DMA_IF_INTR_TX_DONE_STS` 0xE024 = 0xF; a network restart restores them.
  - Recoveries that did NOT work: `ip link set lanN down/up` (all), `ethtool -r`, `eth0` down/up (driver "RESETTING CPU_PORT 28"), `switch` down/up, `network reload`, bridge VLAN re-add, FDB flush, STP state cycle, bridge port rejoin, `vlan_filtering` toggle, writing the pre-mode values back for 8 register groups, RX ring counter release + RUNOUT W1C. The burst itself needs the mode on (mode off before the burst: 0 frames sent).
  - U-Boot has no equivalent problem: nothing forwards there, the mode stays on.
  - Results (2026-12-15, sw2 lan7 <-> sw1 lan8 fibre, 128 B unless noted; `tmp/logs/spg_linux.log`): sw2 -> sw1 4M frames, sw1 in-ucast 4000001; sw1 -> sw2 4M frames, sw2 in-ucast 4000000; 4M x 64 B and 1M x 1500 B sw2 -> sw1 all received. Polled elapsed 0.50-0.52 s for 4M x 128 B (line rate 0.474 s; poll lag adds, so the rate is a lower bound: ~7.7-8.0 Mfps). Sent counter = port MIB, 0-6 frames above count seen (background unicast).
  - Routed bounce (SPG on sw1 -> sw2 routes in the ASIC -> back to sw1): [ROUTING-OFFLOAD.md](ROUTING-OFFLOAD.md#spg-routed-bounce-asic-routing-at-10g-line-rate-2026-12-15-250-251), `./scripts/spg_bounce.py`.
  - Not exercised by SPG: frames leave the port directly; they bypass the sending unit's ingress, L2/L3 lookup and CPU path. Routed/NAT throughput needs the frames to arrive on a port (see below), and a unicast DA = the unit's own MAC goes to its CPU.
  - U-Boot on sw2 2026-12-15: `rtk spg` 1M x 128 B out of cage 7 DONE in 118403 us (expected 118400); `./dev.py spg-test stage1` PASS. Stage2/3 not reproducible on the current cabling (cage 1 is the host 10G copper link, no dark cage with a link).
  - CPU-port queue: frames looping back to the CPU overflow its queue (`EGR_QUEUE` drops; U-Boot does not drain the NIC); counted, harmless, logged by stage5.
- **Measured:**
  - stage1: generator idle, register views agree; IPG_LEN reset 12 on every cage port.
  - Frames **leave the port directly**: port 0 MIB `ifOutUcastPkts` +100 / +1000 and `ifOutOctets` +128 B per frame, no ingress counts, our CPU-only isolation does not stop them. Host (via the house switch) captures every frame, 124 B + FCS, payload intact.
  - IPG_LEN unit = byte times: 128 B frames, IPG 10000 at 10G: 809-814 µs per 100 frames, plan 810 µs.
  - Sent counters `SPG_PORT_PKT_CNT_DBG` read 0; `TX_DONE` stays latched across stop/pause and later runs. `rtk spg` counts with the port MIB (`ifOutUcastPkts`, `STAT_PORT_MIB_CNTR` 0x664 + port × 0x100, word 11).
  - Link down (dark cage): nothing is sent, also with `force-link`.
  - First 1-2 stage3 runs within ~30 s of boot: switch sent all, host got 0 — the house switch port forwards only after its STP delay; later runs deliver all.
- **Through a cage loop** (sw2 7 ↔ 8 fibre, #110; `./dev.py spg-test stage4`, our U-Boot, cages isolated to the CPU port, 2026-10-13T13:1x):
  - 100 frames out of port 26, 100 in on port 27 (`ifInUcastPkts`), no drop reason.
  - 1000 × 128 B at IPG 12 (line rate): 125 µs (8.0 Mfps, 8.2 Gbit/s), 1000 back in; `EGR_QUEUE` 774 = the CPU-port queue overflowing (U-Boot does not drain the NIC).
  - Laser on → MAC link 0.3 s.
- **Traffic source for the NAT bench / all-port test:** SPG → loop → switch ingress works at line rate. A CPU/NAT-path rate needs bursts longer than 1000 frames (0.1 ms at line rate): lit cap now 2 s (#111), `./dev.py spg-test stage5`, not yet run on sw2. Linux with the loops fitted also needs STP and the pairs kept out of the bridge first.
- **Registers** ([GPL] `rtk_longan_reg_list.c`; base `0xBB000000`; ports 0-27; strides from SDK `macPpInfo`):

| Register | Offset | Fields |
|---|---|---|
| `SPG_GLB_CTRL` | 0x7AB0 | `GRP_TX_CMD[2:1]` start/stop/pause/nop, `SPG_MODE[0]` |
| `SPG_PORT_TX_GRP_CTRL` | 0x7AB4 | `GRP_TX_PORT[27:0]` port mask |
| `SPG_GLOBAL_STS` | 0x7AB8 | `TX_DONE_PORT[27:0]` |
| `SPG_PORT_IPG_CTRL` | 0x328C + 0x40p | `IPG_LEN[19:0]` |
| `SPG_PORT_PKT_CNT_H/L`, `_DBG_H/L` | 0x67E4 + 0x60p | 64-bit sent counters |
| `SPG_PORT_STREAM0_CTRL0-4` | 0x67F4 + 0x60p | stream 1 at +0x14 |
| `SPG_PORT_INDEX_CTRL0` | 0x681C + 0x60p | per-stream packet-buffer index |
| `SPG_PB_ACCESS_CTRL0-2`, `SPG_GLOBAL_INDEX_CTRL0` | 0xDCF0-0xDCFC | template load into the packet buffer |

  - Stream `CTRL0`: `BAD_CRC_EN`, `STREAM_DA_MOD`, `STREAM_SA_MOD`, `STREAM_LEN_TYPE`, `STREAM_CONTENT_OFFSET`, `STREAM_CONTENT_MOD`; `CTRL1` `STREAM_PKT_CNT`; `CTRL2` `STREAM_LEN_RNG_START[29:16]` / `_END[13:0]`; `CTRL3` DA/SA repeat counts; `CTRL4` `STREAM_REPEAT_CONTENT`.
  - Template (SDK): stream id = port × 2 + s, packet-buffer page 0x800 + id × 36, 90 B cells, first word = 2 B at byte index 88. `rtk spg load` uses ethertype 0x88b5, length 64-1518, read-back verify.
  - Reference driver: GPL `system/linux/rtdrv/ext/rtdrv_netfilter_ext_9300.c` (template load, payload patterns) and `src/app/diag_v2/src/ext/diag_ext_9300.c`. RTL9310 lacks SPG.

### `ROUTER_SMAC_SEL` + 48-bit SMAC (#68)
- **What:** ECO knob: `DMY_REG1_PKT_ENCAP` 0xCF0C bit 16 + SMAC[47:32], `DMY_REG0_PKT_ENCAP` 0xCE20 SMAC[31:0]; SDK never references it
- **Evidence:** [GPL] field names
- **Measured:** live flops: 0xCE20 r/w 32 bits, 0xCF0C r/w mask `0x0001ffff`; reset 0 [LIVE]
- **Use:** override router source MAC on routed frames (untested)
- **Risk:** low (volatile)

### `DMY_REG0_EGRESS_CTRL` 0x7918 (#68)
- **What:** ECO knobs `STRIC_WFQ_JUMBO`[17], `SPD_UP_REFILL`[16], `AMP_FACTOR`[15:0]
- **Evidence:** [GPL]
- **Measured:** reset `0x00030200` (both flags 1, AMP_FACTOR 0x200); dummy bits [31:18] r/w [LIVE]
- **Use:** egress shaper tuning (jumbo WFQ, token refill)
- **Risk:** changes scheduling

### `DMY_REG0_CHIP_MISC` 0x78 (#68)
- **What:** `CFG_VOL_PRB_SEL`[4:2] (voltage probe select), `DSS_SEL`[1:0] (die speed sensor select)
- **Evidence:** [GPL]
- **Measured:** reset `0x1c` (VOL_PRB_SEL 7, DSS_SEL 0); dummy [31:5] r/w; named fields not written [LIVE]
- **Use:** on-die voltage / speed observation (#38 overclock margins)
- **Risk:** analog test mux: unknown

### `DMY_REG0_CHIP_MISC_R` 0x230 "SS-501" (#68)
- **What:** ECO enable written by SDK `dal_longan_construct.c` = `0xfffffff`
- **Evidence:** [GPL]
- **Measured:** 0 after reset; `0x0fffffff` after stock `rtk network on` [LIVE]
- **Use:** already applied by stock; check OpenWrt/mainline do it too
- **Risk:** none (SDK default)

### Other `DMY_REG*` (#68)
- **What:** 90 dummy registers across all blocks
- **Evidence:** [GPL]
- **Measured:** 72/80 tested fully r/w flops, all 0 at reset; HSA/HSM dummies 0xB578, 0xB90C-0xB918 read-only 0; 0xA370 bits 30:5 r/w (+ `FORCE_ALL_PORT_SECOND_EGR_DROP`[31], `SFLOW`[4:0]); PLL/AFE dummies 0xE234/0xE288/0xE294 not written [LIVE]
- **Use:** unknown ECO knobs; none has a documented effect
- **Risk:** writes may enable unknown ECO logic

### CHIP_MODE / bonding (#68)
- **What:** SKU select (RTL9301/9302x/9303 port + SerDes configuration)
- **Evidence:** `BONDING_REDEFINE_REG` 0x7C, `MAC_EFUSE_CTRL` 0xC6FC, `BOND_DBG` 0x228 [GPL]; SDK picks SKU from `MODEL_NAME_INFO` only
- **Measured:** CHIP_MODE 14, BONDING_DEFINE_EN 1; writes of 15 and 0 to both regs ignored, whole-window diff 0 words: read-only reset-time copy [LIVE]
- **Use:** none: no software SKU change
- **Risk:** -

### eFuse / OTP (#62, #75)
- **What:** 256 x 16-bit, indirect `EFUSE_ACCESS_*` 0xC698-0xC6A4; SDK never reads it; RTL8390 stores SerDes (reg, value) patches in its eFuse
- **Evidence:** [GPL], [8390]
- **Measured:** autoload at reset (`CTRL_DONE` 1); SW read path returns 0 for all 256 words with `EFUSE_ACCESS_EN` = 0; loaded copies: `CALIB_CTRL_2-4` `033c03f1 81308128 00000188`, `CODE_PROTECT_STATE` 0 [LIVE]
- **Use:** trim/patch values, unique ID
- **Risk:** programming is permanent; `ACCESS_EN` meaning unknown (read-unlock, program-enable or key)
- **Decision:** owner 2026-10-12: leave the eFuse unread; `EFUSE_ACCESS_EN` never written (#75)

### `CHIP_INFO` 0x08 (#62)
- **What:** extra ID register behind `CHIP_INFO_EN` = 0xA
- **Evidence:** [GPL]
- **Measured:** `0x100a6487`: RL_VID 1, MCID 0, RL_ID 0x6487 [LIVE]
- **Use:** rev/variant identification
- **Risk:** none

### Unused table codes (#68)
- **What:** free codes on the indirect table controllers: L2 3, CTRL_0 9-15, L3 6-7, HSB/HSA 1
- **Evidence:** no BIST memory for them [GPL]
- **Measured:** no RAM behind any: L2 3 and L3 6/7 complete with data untouched; CTRL_0 9-15 and HSB 1 never complete (controller locked until power cycle); HSA path unusable even for code 0 [LIVE]
- **Use:** none
- **Risk:** a stuck controller blocks VLAN/ACL/meter access until power cycle

### Register gaps (unnamed decode) (#68)
- **What:** 44 holes >= 16 words in the 64 KiB switch window outside per-port blocks
- **Evidence:** [GPL] scan
- **Measured:** every word of 43 holes reads 0; 0xE300-0xE91C was a scan miss (SET1 queue arrays); whole window readable, no hang; outside it (0xBB010000, 0xBB100000, 0xBB800000) the bus hangs [LIVE]
- **Use:** none found
- **Risk:** reads safe in-window; out-of-window reads hang the CPU

### Stock-only registers 0x98 / 0xD0 (#68)
- **What:** link-fault mask / status, written by stock `LinkFaultMonIsrThread`; no name in SDK 4.0.2 `swcore_rtl9300.h` or 3.6.9 `rtk_longan_reg_list.c`
- **Evidence:** [BIN]
- **Measured:** both 0 [LIVE]
- **Use:** link-fault interrupt
- **Risk:** low

### ALE loopback re-entry (#63)
- **What:** `ACL_LB_ACT`, `LB_TTL`, `LB_PKT`, `TEST_MODE_ALE_LOOPBACK_CTRL` 0x7AAC: recirculate a frame through the pipeline
- **Evidence:** [GPL]
- **Measured:** 0 [LIVE]
- **Use:** two-pass lookups (#63)
- **Risk:** loop if misconfigured

### HSB/HSA/HSM snapshots (#68)
- **What:** parser output, modifier input and mid-pipeline state of the last frame, readable
- **Evidence:** [GPL]
- **Measured:** hold the last LAN frame after `rtk network on` [LIVE]
- **Use:** per-frame pipeline debugging
- **Risk:** none (read-only)

### OCP / LX bus-timeout monitors (#62)
- **What:** `TO_CTRL` 0xb8005100, `LB*TCR` 0xb8005200; GIMR `OCPTO`/`LXMTO`/`LXSTO`
- **Evidence:** [SOC]
- **Measured:** present, `0x1c000000` / `0x70000000`, enable bit 31 off (hw-probe 2026-10-11, [HARDWARE-INVENTORY.md](HARDWARE-INVENTORY.md#measured-2026-10-11-hw-probe)) [LIVE]
- **Use:** turn a hung bus access (as above) into an IRQ with the address
- **Risk:** low

### CPU-port NIC: CRC / checksum / packet offloads (#148)
- **What:** survey of the SDK (`rtk-dms1250`, only tree with the Longan NIC) for CRC, checksum, segmentation and DMA-tuning hardware on the CPU port; 2026-11-07
- **Evidence:** [GPL] `swcore_rtl9300.h`, `nic_rtl9300.[ch]`, `nic.c`; our driver `rtl838x_eth.c` (7.3 build copy). Source-only, nothing run
- **Present, already used:**
  - RX CRC check `MAC_L2_PORT_CTRL(28)` bit 4 `RX_CHK_CRC_EN` (set in `rtl930x_nic_enable`)
  - TX FCS generated by the ASIC: driver adds `ETH_FCS_LEN` to the length (`BYP_TX_CRC` bit 2 untouched)
  - `FC_CPU_Q_EGR_DROP_THR` (300-40)
- **Present, unused, no gain for the byte cost:**
  - RX tag bits `L2_ERR_PKT` (byte 3 bit 6; driver `crc_error`) and `L3_ERR_PKT` (bit 5, IPv4 header checksum): the second is not decoded; the stack checks the IP header itself
  - `CRC_CPU_RC_EN` `MAC_L2_GLOBAL_CTRL0` 0xC700 [24:23]: no SDK writer on 930x; reads 1 (hw_probe, date unknown)
  - `IP4_CHKSUM_ERR_ACT` / `L2_CRC_ERR_ACT` `SPCL_TRAP_CTRL` 0xA238: drop/trap/forward choice for bad frames
  - `DMA_IF_CTRL` 0xE028: `RX_TRUNCATE_LEN[29:16]`, `RX_TRUNCATE_EN[6]`, TX/RX enable, fetch/busy; no burst, threshold, byte-swap or prefetch field
  - `DMA_IF_PKT_CTRL` 0xCE00 (original vs modified frame, CPU tag), `DMA_IF_PHYSICAL_ADDR_MSK` 0xE02C, `MAC_L2_PADDING_SEL` 0xC708: no rate effect
- **Absent on this die:** RX/TX L4 checksum offload, TSO/LSO/LRO, FCS strip (SDK strips in software), cut-through/store-and-forward select, interrupt coalescing, scatter-gather; descriptor has only owner (bit 0) and wrap (bit 1). RTL9310 has none of these either; L4 rewrite hardware exists only in RTL865x/8686 and 9310 OpenFlow
- **Use:** none for the 1400 B ceiling; forwarded payload is never read by the CPU, so a checksum engine would remove no work
- **Risk:** -
- **Cost lead (inferred, unmeasured):** per-byte time is cache maintenance (RX invalidate + TX write-back, ~44 lines each way) plus DMA/DDR contention; software lever = sync only each frame's real length instead of the page_pool 4096 B sync ([CPU-PORT.md](CPU-PORT.md))

### GDMA / bus traffic generator (#62)
- **What:** `LX0/1/2_GDMA_CTRL` 0xb8144000 / 0xb800a000 / 0xb8018000 + BTG regs; not in DS
- **Evidence:** [SOC]; survey 2026-11-07 (#148): 9300 headers (`register_map.h:2630-2718`, `rtl9300_soc_reg.h:3165-3242`) define only CTRL +0x00, IM +0x04, IS +0x08, ICVL +0x0C, then BTG write block +0x100 and read block +0x200
  - Block pointers/lengths (SBP/SBL, DBP/DBL, ICVR) exist only in an old Otto test tree (`rtk_soc/test/gdma/asicregs.h`) and a 2007 software model: not shown on the 9300, probe read-only first
  - Functions (old layout): 0 memcpy, 1 checksum (Internet 16-bit sum into 32-bit ICVL, CPU folds), 2 TCAM, 3 memset, 9 XOR, 0xA memcmp, 0xB byte swap, 0xC pattern; no CRC; 8 src + 8 dst blocks, <= 8191 B each
  - SDK has no 9300 driver (`gdma_driver.o` named in the Makefile, file in no tree; `mgdma_test` compiled out); only sequence: memset, polled on `IS` bit 31, full D-cache flush first
  - No Linux/OpenWrt/dmaengine driver, no public throughput figure (web search 2026-11-07)
- **Measured:** `IP_EN_CTRL` = `0x40000f88`: GDMA0/1 enabled at reset, GDMA2-6 off (`NEW_IP_EN_CTRL` 0) [LIVE]
  - 2026-11-07 (sw2 7.3 image, picks clocks, `scripts/gdma_probe.py`, `scripts/gdma_test.py`, `kmod/gdma_test`): all three blocks read without a bus hang; LX1/LX2 have the old Otto registers: CTRL, IM full flops, SBP0-7 (+0x20, +0x28..) and DBP0-7 (+0x60, +0x68..) 32-bit, SBL/DBL (+0x24.., +0x64..) bit 31 (last block) + 13-bit length; ICVL/IS not plain flops; BTG blocks +0x100.., +0x200.. read/write
  - memcpy one block, polled on IS bit 31, `dma_map_single` for cache handling: 0 bytes differ on LX1 and LX2 at 64 / 1400 / 4096 / 8000 B; IS = `0x88800000` (comp, rd_pkt, wr_pkt)
  - 4096 B time vs CTRL burst field [7:6]: 0 -> 47.4 us (87 MB/s), 1 -> 27.8 us (147 MB/s), 2 -> 18.2 us (225 MB/s), 3 -> 13.8 us (298 MB/s); 1400 B at burst 1: 10.6 us; 64 B: 1.3 us
  - checksum (func 1): ICVL = 32-bit unfolded sum of big-endian 16-bit words, equals the software sum exactly (1400 B in 4.8 us); result must be read before CTRL is cleared
  - LX0 block (0x18144000): completes but 2960 of 4096 bytes differ: unexplained, do not use
  - 2026-11-07 (plain 7.4-rc1 bench kernel, in-tree driver `drivers/dma/rtl9300-gdma.c`, `kmod/gdma_bench`, burst 3, iters 200, 3 runs, LX1 channel; method docs/CAMPAIGN-PLAIN-7.4.md): dmaengine prep + submit + issue + `dma_sync_wait` of one transfer (inline poll for <= 16 KiB): 64 B 1.7 us / 4096 B 15.0 us at picks (1350/306/662), 64 B 2.8 us / 4096 B 23.5 us at stock; 0 bad, 0 fails; `dma_map`/`unmap` cache maintenance adds ~50-80 us per 4 KiB on top (bench loop 66 / 101 us)
- **Use:** memcpy/checksum helper (U-Boot, kernel dmaengine). Not for the NAT fast path: forwarded frames move switch core <-> NIC ring in place, the CPU copies nothing
- **Risk:** DMA writes RAM; bad pointer hangs the LX bus; competes with the CPU under LX arbitration; 34Kc is non-coherent (flush/invalidate by range)

### Speed sensors (ring osc) (#62)
- **What:** `SPD_SENSOR0-8` 0xb8000618-0xb8000638
- **Evidence:** [SOC] `register_map.h:1055-1200`: SENSOR0 = per-sensor reset (`genr0/mini0-2_rst_n`, bits 31:28, SDK reset value `0xf0000000`) + ring-oscillator/wire select (`*_ro_sel` 3 bits, `*_wire_sel`); SENSOR1.. = `*_dss_ready`, `*_wrost_go` (start), `*_dss_cnt_out` (20-bit count)
  - No SDK code drives them; no start sequence, count units or count-to-speed mapping in the SDK or on the web (2026-11-07)
- **Measured:** all nine words read `0x00000000`: sensors held in reset, not running (read-only, sw2 7.3 image 2026-11-07) [LIVE]
- **Use:** die speed for overclock limits (#38); needs reset release + `wrost_go` writes, sequence found by trial
- **Risk:** low-medium: write to an unknown test block

### Timer TC5 (#62)
- **What:** sixth timer; DS shows "Timer*5", SDK lists TC0-TC5 0xb8003200
- **Evidence:** [DS], [SOC]
- **Measured:** 6 timer sets read back (hw-probe 2026-10-11) [LIVE]
- **Use:** spare timer
- **Risk:** low

### Thermal comparators + max/min latch (#74)
- **What:** high/low threshold interrupts, temperature latch; SDK unused
- **Evidence:** [GPL]
- **Measured:** sensor 0x60-0x70 used; comparators not probed
- **Use:** over-temperature IRQ (#13)
- **Risk:** low

### ASIC drop-reason counters (#74)
- **What:** `0xBB00B5B8 + 4*n`, 85 x 16 bit, 82 named in `mac_debug.c`
- **Evidence:** [GPL], [LIVE] 2026-10-13
- **Measured:** clear-on-read (second read right after the first = 0). Idle after boot: `L3_BAD_IP` 1, `SRC_PORT_FILTER` 6, `PORT_ISOLATION` 4, `EGR_LINK_STATUS` 7. nic-bench at the base clocks: TCP P4 `EGR_QUEUE` 1640, UDP 64 B (100 Mbit/s offered, 60 % loss) `EGR_QUEUE` 32873, nothing else.
- **Tool:** `./dev.py drop-counters snap | diff -- CMD` (Linux, `devmem`; kernel `CONFIG_DEVMEM`); nic-bench logs the per-test counts (`asic_drops` in `tmp/logs/nic_path_bench.jsonl`).
- **Use:** explain L3 traps/drops (#59, #65)
- **Risk:** read-only, but each read clears: one reader at a time

### SerDes test tools (#74)
- **What:** eye monitor, PRBS9/31, TX eye params, loopback, error counters (`dal_longan_sds.c`)
- **Evidence:** [GPL], [HW] 2026-10-12
- **Measured:** ported as `rtk sds` ([SDS-TOOLS.md](SDS-TOOLS.md)); PRBS31 near loopback 0 errors / 10.3 Gbit on cages 2/6/8; cage 1 eye centre width 17/64 PI steps (~0.55 UI)
- **Use:** cage link quality (#25)
- **Risk:** PRBS/loopback disrupt the link (refused on a live link without `force`); eye monitor does not

### Packet-buffer auto-recover (#74)
- **What:** HW error flags + SW queue reset (`dal_longan_waFunc.c`), in stock `rtk.ko`, not in OpenWrt
- **Evidence:** [GPL], [BIN]
- **Measured:** not probed
- **Use:** robustness fix for OpenWrt/mainline
- **Risk:** writes: use the SDK sequence

### Crypto engine (#62)
- **What:** `IPSEC_*` 0xb800c000: AES-128/192/256 ECB/CBC/CTR, DES, 3DES, MD5, SHA1, HMAC
- **Evidence:** [DS], [SOC], LIVE 2026-10-12
- **Measured:** 25/25 KATs pass; AES-128 29 MB/s, 3DES 22, SHA1 45 (clock = LX); [CRYPTO.md](CRYPTO.md)
- **Use:** AES offload for legacy IPsec suites; hashing is slower than the CPU
- **Risk:** low

### MAC EEPROM autoload (#76, #77)
- **What:** reset-time register load from a serial EEPROM (unmanaged-switch mode): `MAC_EEPROM_DOWN_LOAD_CNTRL` 0xC6E4, `_STS` 0xC6E8, `_MAC/SERDES/PHY/GROUP_MAC_POS` 0xC6EC-0xC6F8
- **Evidence:** [GPL] names only; not in DS, no SDK code
- **Measured:** `_STS` NOEEPROM 0, EEPROM_COMPL 1, VALID_FAIL 1 (2026-10-12, [BUS-SCAN.md](BUS-SCAN.md)): the engine runs at every reset, something answers (likely the cage-1 SFP EEPROM on the shared SDA), the content is rejected, nothing loaded [LIVE]
- **Use:** none on a CPU-managed board
- **Risk:** harmless today; a module EEPROM with a valid signature would be loaded (SPEC)

### I2C / SPI slave register interface (#76, #77)
- **What:** `MAC_SLV_I2C_CTRL` 0x360-0x368: I2C slave register access, undocumented (DS has SPI slave only)
- **Evidence:** [GPL]
- **Measured:** all 0, slave interfaces unused (2026-10-12) [LIVE]
- **Use:** none (no external CPU)
- **Risk:** -

### NAT / IP or L4 rewrite (#68)
- **What:** hardware NAT or header rewrite fused off or undocumented
- **Evidence:** see [below](#nat--ip-rewrite-hardware-none)
- **Measured:** none exists
- **Use:** -
- **Risk:** -


## NAT / IP rewrite hardware: none

- Answered: no. The egress modifier has no input that could carry a new IP address or L4 port, its memories are all accounted for, and no free table code has RAM behind it (measured). NAT stays on the CPU path ([NAT.md](NAT.md)).
- Pipeline (clock-gate bits `PS_GATCLK_EN` 0xC7A4 `[5:0]`): IGR_CTRL -> PKT_PRS (output HSB) -> ALE (output HSA) -> EGR_CTRL -> PKT_ENCAP (modifier) -> MAC. `[31:6]` reserved.
- **HSB** (30 words, 0xB4A0): `SIP`, `DIP`, `SPORT`, `DPORT`, `IPV4_CHKSUM_OK`, `L4_HDR_CHK` = match keys only.
- **HSA** (modifier input, 22 words, 0xB520): 601 of 704 bits named. Edit inputs: `L3_SA_IDX`, `L3_DA_IDX`, `TTL_DEC`, `ROUTED_PKT`, `IP_RSVD_INVERT`, `INT_DSCP`, tag/VID fields, `CTX_*` (CPU TX tag). Largest unnamed run 15 bits `[63:49]`. No checksum/TSO field (CPU-port offload: none).
- **HSM2/HSM3 `DATA27`** (0xB898 / 0xB908): egress-edit flags `L3_DA_REP`, `L3_SA_REP`, `L3_TTL_DEC` only.
- **Encap RAMs** (`ENCAP_SRAM_CTRL0/1` 0xC7CC/0xC7D0): `ENCAP_TCAM`, `ENCAP_ACT`, `ENCAP_UT`, `ENCAP_MAC`, `ENCAP_SMAC`, `ENCAP_RMKOPRI`, `ENCAP_RMKIPRI` = VLAN_EGR_CNVT, UNTAG, L3_EGR_INTF_MAC, REMARK.
- Vendor builds: stock `rtk.ko` and ST5008F `core` have 1308/1308 regs, 35/35 tables, 0 offset/field differences vs GPL [BIN]; decompiled direct writes outside the map: only 0x98, 0xD0.
- SKUs: one reg/table list and one `rtl9300_capacityInfo` for RTL9301/9301H/9302A-F/9303 [GPL]; RTL9301 and 9303 same PBGA533, identical L3 text [DS].
- Rewrite exists in other dies only: **RTL9310 Mango** [MANGO] (`IP_TUNNEL`, `L2_TUNNEL`, `MPLS_VPLS`, `OPENFLOW`, `FLOW_BASED_COUNTER`; OpenFlow set-field `IP4_SIP`, `IP4_DIP`, `L4_SPORT`, `L4_DPORT`, `IP_TTL`, `IP_DSCP`, `SA`, `DA`, `VLAN_*`, `MPLS_*`; tables `TUNNEL_START*`, `VXLAN_*`, `MPLS_*`, `FT_*`, `ACTION_BUCKET`) and **RTL865x / RTL8686 gateway ALE** [8686] (tables `L4_TCP_UDP`, `L4_ICMP`, `EXT_INT_IP`, `SERVER_PORT`, `ALG`, `PPPOE`; regs `EnL4ChkCal`, `NAPTF2CPU`, `NATTM`, `L4TOCR`; switch core at `0xBB800000`, which does not decode on this die).

## Table index space (`drv_rtl9300.c` `rtl9300_table_read`)

| Controller | Addr | TBL bits | Used codes | Free |
|---|---|---|---|---|
| `TBL_ACCESS_L2_CTRL` | 0xB320 | `[17:16]` | 0 L2 hash, 1 L2 CAM, 2 MC_PORTMASK | 3 |
| `TBL_ACCESS_CTRL_0` | 0xB340 | `[15:12]` | 0 IVC/MAC/IP VLAN, 1 VLAN, 2 IACL/VACL, 3 LOG, 4 MSTI, 5 METER, 6 PORT_ISO, 7 LAG, 8 SRC_TRK_MAP | 9-15 |
| `TBL_ACCESS_CTRL_1` (L3) | 0xB3A0 | `[15:13]` | 0 ROUTER_MAC, 1 HOST, 2 PREFIX, 3 NEXTHOP, 4 EGR_INTF, 5 EGR_INTF_LIST | 6, 7 |
| `TBL_ACCESS_CTRL_2` (egress) | 0xCE04 | `[13:12]` | 0 UNTAG, 1 VLAN_EGR_CNVT, 2 L3_EGR_INTF_MAC, 3 REMARK | none |
| `TBL_ACCESS_HSB_CTRL` / `HSA_CTRL` | 0xD600 / 0x7880 | `[6]` / `[8]` | 0 | 1 |

- L3 BIST memories: `L3MEM` (x12), `L3MEM_HIT`, `L3TCAM` (x8), `CAMACT`, `MACTCAM`, `NXH`, `OIL`, `OTG` = the 6 used L3 codes.
- Unnamed bits per entry: no 32-bit unnamed run except the IPv4 formats of shared v4/v6 L3 tables. `L3_NEXTHOP` `[31:22]`, `L3_EGR_INTF` `[31]`, `[63:53]`.

## Probes (`scripts/hidden_probe.py`, `./dev.py hidden-probe`)

- Default: named registers only, `md.l`, 1 s per read: IDs/bonding, eFuse status, clock gates, encap block, table-access ctrl, HSB/HSA/HSM snapshots, L3 lookup-test regs, SPG ctrl, stock-only 0x98/0xD0, all `DMY_REG*`.
- `--holes`: first/middle/last 4 words of each of the 44 holes.
- `--alias`: 0xBB010000, 0xBB100000, 0xBB800000. Each one hangs the bus; recover: `./dev.py stock`.
- `--list` prints the `md.l` commands only.
- Snapshot values mean something only after traffic: run after `rtk network on` and a test flow.

## Write-probes (`scripts/hidden_write_probe.py`, `./dev.py hidden-write-probe`)

- Owner-approved (#68). Writes only to an allowlist of volatile switch-core registers; each write journaled (addr, old, new, readback) in `tmp/hidden/hwp-*.json` and restored; power cycle recovers.
- Never written: eFuse `WDATA` 0xC6A0, `RWOP`=1, `EFUSE_ACCESS_EN` (decision: #75), PLL/AFE 0xE200-0xE2FF, DDR/SPI/GPIO/reset/WDT.
- `snapshot`/`diff`: whole 64 KiB window, 0x100 words per `md.l`, ~29 s at 115200.
- `chipinfo`, `efuse`, `chipmode <n> [--reg 7c|c6fc] [--snap]`, `tables [--ctl C --codes N]`, `dmy`.

## Measured 2026-10-12

Base commit `ef7f00e`; our U-Boot from flash, stock clocks, no `rtk network on` unless noted.

- **Bus decode**: `md.l` of 0xBB010000, 0xBB100000, 0xBB800000 each hangs the CPU (no output, no exception; power cycle). The switch core decodes 64 KiB only.
- **Whole window** 0xBB000000-0xBB00FFFF: readable, no hang; 3212 of 16384 words nonzero; two snapshots in one boot identical. Between boots only power-up SRAM differs (`SPI_DATA` 0x460-0x65C, 0x31D4-0x31E0) plus thermal 0x6C.
- **Holes** (`--holes`, 3 x 4 words per hole): all 0 except 0xE300-0xE91C = `EGBW_PORT_Q_*_SET1` / `SCHED_PORT_Q_CTRL_SET1` (ports 24-27, 12 queues; two-index arrays `hidden_sdk_scan.py` missed; real hole 0xE298-0xE2FC only) holding 0x000FFFFF / 0x8000 / 1 (rate/burst/sched defaults). Whole-window snapshot: every word of the other 43 holes = 0.
- **IDs**: `MODEL_NAME_INFO` `0x93030001`; `CHIP_INFO` (EN = 0xA) `0x100a6487`.
- **Bonding**: `BONDING_REDEFINE_REG` `0x0001fffe`, `MAC_EFUSE_CTRL` `0x0003fffe` (BONDING_DEFINE_EN 1, CHIP_MODE 14, EN_DRAM 1, DUMMY_BONDING 0xfff), `BOND_DBG` `0x00ffffff`, `VOIP_BONDING_CTRL` 0xB8000040 = 0.
- **CHIP_MODE writes**: 14 -> 15 and 14 -> 0 on 0x7C and on 0xC6FC: readback unchanged, whole-window diff 0 words.
- **eFuse**: `CTRL_DONE` = 1 at power-up. Read sequence (`CTRL` = CMD[9] + ADDR[8:1], RWOP 0): CMD self-clears, ADDR latches, BUSY 0, `RDATA` = 0 for all 256 addresses with `EFUSE_ACCESS_EN` = 0. `ACCESS_EN` not written (#75).
- **Free table codes** (read command, ADDR 0, data regs pre-filled `0xA5A5A5A5`):

| Controller | Code | EXEC | Data | Verdict |
|---|---|---|---|---|
| L2 0xB320 | 0 (ref) | clears | overwritten | RAM |
| L2 | 3 | clears | pattern kept | no RAM |
| CTRL_0 0xB340 | 1 (ref, VLAN) | clears | overwritten | RAM |
| CTRL_0 | 9-15 (one per boot) | **stuck** | pattern kept, data regs then read-only | no RAM; controller locked until power cycle |
| CTRL_1 (L3) 0xB3A0 | 0 (ref) | clears | overwritten | RAM |
| CTRL_1 | 6, 7 | clears | pattern kept | no RAM |
| CTRL_2 0xCE04 | 0 (ref) | clears | overwritten | RAM |
| HSB 0xD600 | 0 (ref) | clears | power-up noise | RAM |
| HSB | 1 | **stuck** | pattern kept | no RAM |
| HSA 0x7880 | 0 (ref), 1 | **stuck** both, also after `rtk network on` | data regs ignore writes, read power-up noise | access path unusable; code 1 inconclusive |

- **DMY**: see catalogue rows; per-register results in `tmp/hidden/hwp-dmy-b1.json`.
- **After stock `rtk network on`** (cage 1 lit): `DMY_REG0_CHIP_MISC_R` 0x230 = `0x0fffffff`; HSB/HSA/HSM0-2 hold the last LAN frame; `TBL_ACCESS_CTRL_0` = `0x0001601b` (last access: PORT_ISO write, entry 27).

## IP / L4 rewrite: adversarial re-audit (2026-10-13, #58 #68)

Owner asked to re-test the "no hardware NAT" conclusion. Every avenue re-checked against the SDK headers/register lists, datasheets and the managed TP-Link firmware:

- Routing tables (host, prefix, nexthop, egress interface): IP fields are lookup keys; writes = MACs, VID, TTL, IPv4 header checksum (DS §7.14). Not possible.
- Tunnels/encap (tunnel, VXLAN, MPLS, BPE, OpenFlow, ERSPAN): no Longan module; encap RAMs = egress VLAN conversion, untag, router MAC, remark. Not possible.
- VLAN translation, OAM, DHCP/ARP/IGMP, RSPAN, sFlow: VLAN tags, OAM MAC swap, trap/drop only. Not possible.
- ACL/PIE actions: widest data fields 12 bit (VID) and 11 bit (port/nexthop); IP-header writes = TOS/DSCP/precedence + the IPv4 reserved-flag flip. Not possible.
- Egress modifier (HSA): 601 of 704 bits named; largest unnamed gaps 15 bit, between VLAN-tag slots. Not possible.
- Indirect: loopback re-entry repeats the same edits; no per-flow state for "rewrite the first packet, ASIC the rest"; SPG only sends CPU-loaded templates; NPTv6 has no address write path. Not possible.
- Managed firmware: no NAT in the TL-ST5008F v2 `core`. SX3008F = RTL9310 (OpenFlow set-field), does not carry over.
- Unknown, low odds: spare `DMY_REG2-5_PKT_ENCAP` (32-bit R/W in the egress modifier; `DMY_REG0/1` hide a router-SMAC override). Even if live: one global value, no per-flow select, so no usable NAT. Test: pattern into each, route a known frame between two VLANs, diff against a baseline capture, restore.
- What works in hardware instead: routing a public prefix (ISP v4 block or IPv6 PD); PIE policy routing of NAT flows to an external NAT box.
