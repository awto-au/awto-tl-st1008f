# TL-ST1008F v2 hardware

Narrative & dead ends: see [HISTORY.md](HISTORY.md). Evidence paths under `private/` are local-only (gitignored); public excerpts are in [../artifacts/](../artifacts/).

## Identity and storage

- Hardware revision v2 (label and PCB).
- SoC RTL9303, CPU 800 MHz, LX 175 MHz, DDR 600 MHz, 512 MiB RAM (one 4 Gbit x16 DDR3 die, under the heatsink). Clock tree: [CLOCKS.md](CLOCKS.md).
  - OpenWrt reports `SoC Type: Realtek RTL9303 rev B`; `0xBB000004 = 0x93030001` = production part → SerDes construct list `a`, not `bT` ([UBOOT-REFERENCE.md](UBOOT-REFERENCE.md#chip-revision)).
- Flash: Winbond `EF4019`, 32 MiB SPI NOR, single chip. Mapped at `0xb4000000`-`0xb5ffffff`.
- U-Boot `2011.12.(3.6.6.55087)`, built 2022-01-19; toolchain Realtek MSDK-4.8.5p1 Build 2536.
- Saved env: `boardmodel=RTL9303_8XGE`, `bootcmd=boota`, `bootdelay=1`, `baudrate=115200`, `ipaddr=192.168.0.100`, `serverip=192.168.0.145`.
  - `ethaddr` is the Realtek OUI with placeholder NIC bytes (not a unique factory MAC). `printsys` → `Invalid system information`; no unique MAC location found.
- UART: 115200 8N1, U-Boot and stock Linux alike.
- SFP modules: no vendor lock found in SDK source, the loader, or the sibling `cli_server`. Which modules are fitted and where they are cabled is not recorded here: live view `rtk sfp` / `ethtool -m`; cabling map (awto-terminal `scripts/network/cabling_map.py`; map of what is cabled where: awto-terminal `network/st1008f-cabling.md`).
- Partition map: [stock-flash-layout.json](stock-flash-layout.json); `flshow` output: [../artifacts/uboot-flshow.txt](../artifacts/uboot-flshow.txt).
- Board photos: [photos/README.md](photos/README.md). Component list (every identified part, rails, markings): [BOM.md](BOM.md).

### Loopback detection and DAC cages (#110, #112)

- `linkcheck` (U-Boot `rtk linkcheck` and Linux `st1008f-linkcheck`) finds cage-to-cage loops two ways: fibre by the laser probe (our light seen on another cage), passive DAC by the same vendor + serial at two cages (a DAC has no DDM and no laser). Verdict LOOP.
- DAC cages: our U-Boot sets the DAC media from A0 byte 18 (length; 5 m → `dac500cm`) and unforces the MAC link, so a DAC loop links at 10G and the frame probe sees it both ways. As fibre 10G (old mapping) or still MAC-forced: pcs up / mac down.

### 10GBASE-T modules: AQR113C, no 2.5G/5G (#90)

- FS SFP-10G-T (sn G2210210056, F2220688305), PHY `Aquantia AQR113C` over SFP I2C (`smbus:sfp-pN:11`, RollBall), OpenWrt 6.18.55, host side 10GBASE-R; 1G links use pause rate matching (no SerDes change, `flow control rx/tx`).
- `ethtool` (2026-10-12T14:20+11:00, `./dev.py switch-check`, read-only): **Supported** = 100baseT Half/Full, 1000baseT/Full, 10000baseT/Full, 1000baseKX/Full: **no 2500baseT/5000baseT**. Link partners advertise up to 1000baseT.
- Source audit (6.18 tree): MAC caps include 2500/5000/10000FD + pause; PCS accepts every interface; `aqr_gen2_get_rate_matching(10GBASER)` = PAUSE. So the missing modes come from the PHY's own abilities (PMA 1.11/1.21) or the module firmware's per-speed provisioning words, not from phylink.
- `aqr_gen1_read_status failed: -145` (-ETIMEDOUT): sw1 OpenWrt r36962 2026-10-12, and twice on sw2-lan3 on kernel 7.4-rc4 (2026-12-06/07; the link dropped each time, plus 1G flaps without the error) (#127). Source path not yet traced on 7.4. RollBall poll today 11 x `msleep(20)` (220-330 ms at HZ 100) vs 70 ms documented worst case.
- **Fixed by newer OpenWrt** (2026-10-12T16:03-16:09+11:00, sw2 cage 2, same module sn F2220688305 that showed no NBASE-T in sw1 lan8; partner Selwyn enp6s0f1, 1G):
  - OpenWrt main 1daf141, 6.18.55, both with our overlay and stock (`build-openwrt --no-overlay`): Supported **and** Advertised include 2500baseT/Full and 5000baseT/Full (plus 10000baseKX4/KR). sw1 r36962: neither.
  - Provisioning words (parked patch 727 log): `global cfg 10M 0100 100M 0100 1G 0100 2.5G 0100 5G 0100 10G 0000` = XFI with pause rate adaptation below 10G. 727 changes nothing on this module (no `adding pause rate adaptation`); 713 (RollBall 90 ms bound) built and booted, effect unmeasured (no -145 seen).
  - Upstream diff r36962 → 1daf141 touching the PHY path: only `hack-6.18/726` (Aquantia USXGMII provisioning, ea3d1aeb5d). Not proven to be the cause.
- **2.5G link works** (2026-10-13T09:35+11:00, sw2 flash OpenWrt main 1daf141 / 6.18.55, cage 2 FS SFP-10G-T ↔ Selwyn enp5s0 RTL8125): `lan2: Link is Up - 2.5Gbps/Full - flow control rx/tx` 40 s after boot (host side 10GBASE-R, pause rate matching); host `Speed: 2500Mb/s`. No link while sw2 sits in U-Boot (the module powers its PHY down with TX-disable asserted).
  - iperf3 host ↔ sw2 over IPv6 link-local (`%enp5s0`, no routing change): host→sw2 350 Mbit/s (41 retrans), sw2→host 222 Mbit/s = sw2's CPU path ceiling, not the link. A wire-speed 2.5G test needs a second host behind sw2 (#90).
- **Mode list (#210, 2026-12-09T11:50+11:00, sw2 lan3/lan4 on 7.4-rc6, `ethtool` read-only):** Supported/Advertised = 1000/2500/5000/10000baseT/Full (no 10/100/half, masked by 300-56) **plus** 1000baseKX, 10000baseKX4, 10000baseKR from the AQR113C PMA abilities. The reported "1000baseT/Full only" did not reproduce; the defect is the three backplane modes.
  - Fix: 300-64 `aqr113c_get_features()` clears KX/KX4/KR and 10/100. Only the AQR113C entry; GLC-T (88E1111) and fibre unchanged. Verify after flash: `ethtool lan3`.
  - U-Boot: no module mode list exists (`cmd_rtk.c` handles only the 88E1111 reg 4 10/100 clear), no twin needed.
- **lan4 10G perf via nat_bench (#210, 2026-12-09T12:55+11:00, sw2 flash rc6k, 7.4-rc6, `./dev.py nat-bench` with `NAT_SW_PORT=lan4`, helper `scripts/lan4_nat_perf.py`, logs `tmp/logs/nat_bench.log`, `tmp/logs/lan4_nat_perf.log`, one run each, no repeats):**
  - Path: selwyn enp6s0 (RTL8127, r8169, 10000 Mb/s, MTU 1500) only NIC, VLAN 991 (netns natlan) and 992 (netns natwan) subifs on it, no host bridge -> sw2 lan4 (FS SFP-10G-T, AQR113C, 10000 Full, MTU 1500). Each direction of the 10G link carries the full stream (hairpin through the switch). `mode route`, iperf3 -P4 -t 10.
  - L3 offload on (`offload --onlink 1 --default-v4 1 --default-v6 1`; `10.99.1.2/32`, `10.99.2.2/32` `fwd` via lan4): forward 9369 Mbit/s, 8 retransmits; reverse (-R) 9377 Mbit/s, 7 retransmits. eth0 (CPU port) 14-15 pps rx, VPE busy 1-2 %.
  - CPU path (all offload parameters 0, same boot and clocks): forward 218 Mbit/s, 321 retransmits; reverse 244 Mbit/s, 218 retransmits. eth0 21-23 kpps each way, CPU0 95 % (softirq 94 %).
  - lan4 before/after the four runs: 10000 Mb/s Full, link up. CRC (`rx_PktsFlexibleOctetsCRCSet0/1`) 0 / 0, `ParserErrors` 0 / 0, `rx_MacDiscards` 0 -> 24 (all added during the offloaded runs). `aqr_gen1_read_status` lines in dmesg 0 before and after. `st1008f-policy list` states unchanged.
  - Conditions: selwyn load1 31 before setup, 28 before and 19 after the offloaded runs, 17 before and 14 after the CPU-path runs on 16 CPUs (above the ~2 per 16 CPUs bound): all rates uncontrolled host-side. At the time `top` showed a 420 % `image_crop_match.py` python plus a pytest run; not touched. TCP goodput ceiling at MTU 1500 is about 9.4 Gbit/s.
- **lan4 NBASE-T (2.5G/5G) works with this module (#213; 2026-12-11T09:50-10:03+11:00, sw2 rc6p / 7.4-rc6, FS SFP-10G-T F2220688305, selwyn enp6s0 RTL8127 `1c:86:0b:3a:96:ba`; `./dev.py nat-bench` route + L3 offload as the 10G run above, iperf3 -P4 -t 10, one run per point, no repeats):**
  - Module does advertise 2.5G/5G to the switch: lan4 Supported = Advertised = 1000/2500/5000/10000baseT/Full (no 10/100/half, no KX/KR; 300-64 holds); link partner (selwyn) advertised 10/100/1000/2500/5000/10000. Before: 10000 Mb/s Full, `ethtool -m` case 76.7 C, PHY (`smbussfpp411`) 87.9 C. UCI has no speed/advertise settings for lan4.
  - Method: switch side only, runtime `ethtool -s lan4 autoneg on advertise <one mode + pause>`; selwyn untouched (its `ethtool -s` needs root, sudo for it was refused). The AQR113C autonegotiates the partner down to the single offered mode in 5-10 s; both ends read the same speed each time.
  - Results (route, L3 offload on, hairpin so each direction carries the stream; selwyn load1 1.5-2.3 on 16 CPUs):

| lan4 speed | forward | reverse | retrans | PHY / case after |
|---|---|---|---|---|
| 2.5G | 2344 Mbit/s | 2344 Mbit/s | 0 | 77.8 / 72 C |
| 5G | 4688 Mbit/s | 4688 Mbit/s | 0 | 76.8 / 70.3 C |
| 1G | 933 Mbit/s | 934 Mbit/s | 0 | 70.9 / 68.8 C |

  - Rates are the line rate minus framing (about 94 %). CRC (`rx/tx_PktsFlexibleOctetsCRCSet0/1`), `ParserErrors` 0 at every point; no link flap while a speed was held; `aqr_gen1_read_status` lines in dmesg 0. PHY temperature at 2.5G/5G (76-78 C) is not lower than 10G idle (84-92 C above) by more than about 10-15 C; case 68-72 C vs 77-82 C. Readings taken once per point, not settled.
  - 1G: `rx_MacDiscards` rose by 8.1 M during the 1G pair (0 at 2.5G/5G). Read-only diagnosis (#224, 2026-12-11T23:00+11:00, sw2 rc6p, FS SFP-10G-T on sw2-lan2 at 1G, house traffic, no port touched): `rx_MacDiscards` = `rx_pause_frames` + `ParserErrors` + 2 (356513 = 356491 + 20 + 2; 359222 = 359200 + 22 ten seconds later, about 270 pause frames/s idle); sw2-lan1 (copper, no rate matching) `rx_pause_frames` 0, `rx_MacDiscards` 2. So the counter counts received PAUSE frames from the module's PHY (1G pause rate matching), not lost data; TCP 933 Mbit/s, 0 retransmits. 8.1 M in ~20 s = ~400 kpps XOFF/XON under load fits. Load confirmation at 1G on lan4 still needs the module + a 10G-T partner cable on a free port. `ethtool -a` shows RX/TX negotiated off while pause frames are still counted: the MAC counts them regardless of rx pause enable.
  - Gotchas: a speed change drops the link ~5-10 s; the nat_bench VLAN 991/992 path then passes no traffic (ARP FAILED on the SVIs) although untagged traffic works at the new speed, and `nat-bench setup` + `mode` + `offload` restores it. Code reading (#225, 2026-12-11, `otto_mac.c` link_up/link_down, `otto_dsa.c`): link events only touch the MAC force/pause/speed registers; no VLAN, PVID, egress or FDB write; the bridge port goes disabled -> listening -> learning -> forwarding (about 4 s, forward_delay 2 s) and `fast_age` + `otto_l3_fast_aged()` clear dynamic FDB/L3 state. A driver-side VLAN loss is not visible in the code; selwyn-side state (enp6s0 VLAN subifs/neigh in the netns after its own link bounce) is untested. Open: reproduce on a free 10G-T port with plain `bridge vlan` + SVI + ping, compare `bridge vlan show`, `bridge fdb`, switch-side `ip neigh` and selwyn-side `ip -n natlan neigh` before and after. check-log (#226): `Link is Up - 5Gbps` allowlisted with the other NBASE-T speeds; `clear_route_hits: cleared N entries` is a `dev_info` from nat_bench's route-hit reset (allowlist pinned the pre-7.4 device name `ethernet-switch`, now matches `switch`); the #186 spurious-interrupt diagnostics (300-48/300-49) are debugfs counters, not log lines.
  - Restored: lan4 advertising 1000/2500/5000/10000 + pause as found, back at 10000 Mb/s both ends, nat_bench torn down, UCI unchanged, selwyn enp6s0 untouched (192.168.25.34/24 kept).
- **lan4 temperature and the 2026-12-09 "self-reboot" (#211; sw2, FS SFP-10G-T F2220688305, 10G link, rc6l-rc6m, idle: lan4 TX 15 MB in 3.8 h; syslog on lizard, Prometheus `st1008f_sensors` 02:30Z-11:20Z, `ethtool -m`/hwmon read-only 11:17Z; box clock is UTC):**
  - Reboots in `2026-12-09.log`: 7 uptime resets, each directly after `upgrade: Commencing upgrade` (sysupgrade from the dev host, 01:43Z, 01:46Z, 03:06Z, 03:09Z, 03:28Z, 07:23Z, 07:26Z). No reset without one; Prometheus scrape gaps (03:05-03:15Z, 03:25-03:35Z, 07:20-07:30Z) coincide with the same upgrades. The logged `phy 85136mC ... ERR` (03:30:56Z) is the first sfpwatch pass ~85 s after the 03:28Z sysupgrade boot. No unexplained reboot found; if one happened it is not in this log.
  - Reset cause is recorded only for the last boot ([RESET-REASON.md](RESET-REASON.md): `lastreset=`, `blackbox last`); its kernel line (1.4 s) is before logread connects (~40 s), so syslog never has it. Now: `boot=111 state=clean up_s=176 msg=restart`. Hardware watchdog `realtek-otto-watchdog` active (29 s), `bootstatus` 0; a hang would read `unclean`, a panic `panic`.
  - Temperatures, 12 h to 11:20Z: PHY (`smbussfpp411`) 84-91.6 C, flat 89-90.5 C from 04:10Z, no rise before any reset; case (`sfp_p4`) 76.9-81.8 C; CPU 60.9-63.5 C (trip 105 C). Same module model on lan3 (link down): case 38.5 C, PHY 56.5 C.
  - Limits read from the module: PHY `temp1_crit` 70 C (crit alarm 1), `temp1_max` 60 C (alarm 1), both PHY-provisioned, flags set continuously; DDM case high warning 75 C (On), high alarm 80 C (Off at 78.5 C, case touched 81.8 C). The 80 C alarm is the EEPROM's; the 10G-T case range used above is 0-70 C. No downshift was seen; `crit_alarm` stays set with the link at 10G. Context below.
  - **10GBASE-T SFP+ module heat in context (#211; research 2026-12-09, web sources read that day; forum posts are anecdotes, one unit each, ambient/cage mostly unstated):**
    - Ours vs typical vs limit: case 77-82 C and PHY 84-92 C at 10G idle, passive, vs forum passive-cage 30 m modules 65-89 C case; FS case limit 70 C (exceeded by 7-12 C), Cisco -X 85 C and WaveSplitter AQR113C `-F` 85 C (inside), DDM alarm 80 C (touched), AQR113C die rating 108 C (PHY reads 16-24 C below).
    - Vendor limits (case unless noted):
      - FS SFP-10G-T-30 / -80 datasheets (`/vendors/fs/sources/`): operating 0-70 C case; 700 mA typ / 900 mA max at 3.3 V = "3.0W max"; sheet says power exceeds the SFP MSA; chip not named; no DDM thresholds.
      - Cisco SFP-10G-T-X (`/vendors/cisco/sources/`, 10GBASE SFP+ datasheet c78-455693, Table 1/8): 2.5 W at 10G 30 m (Cat6A/7), 1.5 W at 100M/1G, range EXT -5 to 85 C; chip not named.
      - Ubiquiti UACC-CM-RJ45-MG (`/vendors/ubiquiti/`): 1.9 W max, 0-70 C, 100 m Cat6A; chip not named. Forum report (Level1Techs 2025-03): 100 m modules 1.8-1.9 W; FS SFP-10G-T-100 said to be Broadcom-based (unverified).
      - MikroTik S+RJ10 (Marvell 88X3310P; help.mikrotik.com "S+RJ10 general guidance", 2025-04-30): 2.7 W average at 10G / 30 m, 0-70 C, "can heat up to 90 C"; advises one empty cage or optic between modules, extra cooling in passive devices.
      - WaveSplitter WST-SFP+CuRM (AQR113C): `-C` 0-70 C, `-F` -5 to 85 C.
      - Reach: 30 m variants draw 2.5-3.0 W; 80/100 m variants are newer chips at 1.8-2.0 W; the 80 m units read cooler in the posts below.
    - Measured by third parties:
      - STH 2020-03-27 buyer's guide: nine 30 m modules, +2.9 to 3.3 W at the wall (MikroTik CRS317, 10 m cable). STH FS SFP-10G-T review 2022-03-29: +2.7-3.0 W at 10G / 30 m.
      - r/mikrotik 2021-10, CRS326, 1.5 m cable: S+RJ10 over 85 C and shut down; EDGEOptic 80 m ~56 C module reading, same switch.
      - STH forum 2022-06-08 (Ubiquiti switch): Fiber Mall 80 m 50 C vs S+RJ10 65 C+; Wiitek and S+RJ10 30 m report temperature, Ipolex does not.
      - Netgate forum 2024-05-07: QSFPTEK 30 m 73 C in a passive Netgate 6100, 20 C room, no airflow.
      - r/Ubiquiti 2024-04: MikroTik copper SFP 89 C without a fan, 59 C with one.
      - STH forum 2025-09: XICOM module ~56 C average at both 2.5G and 10G; other posters report no cooling at 2.5G, "hot with nothing plugged in", and a 14 mm heatsink "helps a lot".
      - Speed dependence: no controlled 1G/2.5G/5G vs 10G case-temperature measurement found for a 30 m AQR113C module; Cisco's sheet puts 1G at 1.5 W vs 2.5 W at 10G. Ours: lan3, link down, case 38.5 C / PHY 56.5 C.
    - Chip limits:
      - AQR113/AQR113C datasheet Rev 1.0.7, Oct 2018 (`/vendors/marvell/aqr113c/`, p.18, Table 4.2, Table 5.1): die rated to 108 C junction, 110 C short-term; on-chip thermal sensor "with alarm and warning thresholds"; theta-JA 23.51 C/W (7x7 mm, still air 55 C), theta-JC 0.11 C/W. The text names no automatic throttle, downshift or shutdown, only the alarm/warning flags. Our `temp1_max` 60 C / `temp1_crit` 70 C are module-firmware values far below 108 C.
      - SFF-8472 defines the A2h temperature high/low alarm and warning fields but no default values; the module vendor programs them (ours: warning 75 C, alarm 80 C).
  - Nothing wires module or PHY temperature to a SoC reset (GPIO21 is stock software reset only); sfpwatch only logs (ERR does not act). Passive cooling, no fan.
  - Options (none applied): (a) accept, log only; (b) sfpwatch ERR action: advertise <= 2.5G while case >= alarm (declared draw 3.0 W at 10G vs 1.2 W at 1G, table above; temperature effect unmeasured); (c) airflow or heatsink on cage 4, or move the module to a cooler cage (lan3 case 38.5 C idle-link); (d) log `lastreset` + blackbox via `logger` once logread is up so the next reset is visible in syslog.
- Suspect second defect: `rtldsa_93xx_phylink_mac_link_up` sets `RTL930X_FORCE_EN` only for the CPU port and phy-handle ports, so SFP ports may ignore rate-matching pause at 10G.

### SFP module behaviour (observed 2026-10-10 to 2026-10-13; our U-Boot `rtk sfp`)


- All 8 pass both EEPROM checksums and declare power level 1 (≤ 1 W).
- GLC-T: no DDM, no TX-disable (laser bit has no effect), connector byte `0x07` (LC) is wrong for RJ45, made 2007-08-17, Marvell 88E1111 PHY at 0x56; EEPROM emulated by an MCU that stretches the clock → reads need 50 kHz and a few seconds after power-on.
  - Boot-time config loss (#188): the module PHY can revert to power-on HWCFG `0x9088` ~2.5-3 s after Linux's SGMII init, boot only, only seen on sn MTC106627 (CISCO-FINISAR GLC-T rev 8.0, date code 2007-08-17, same EEPROM and batch as the clean MTC106630) (4 of 10, then 3 of 8 boots, then 0 of 8 since 2026-12-05 18:12). A warm reboot (SoC reset) keeps the module's SGMII config; EEPROM reads (held or live) change nothing; cage-2 bring-up and bouncing six cages at once change nothing. Runtime TX-disable holds of 22-90 s reset it once in six (2026-12-07). Resets come in bursts (two within 3 s of each other at boot, the second ~2.6 s after a re-init). Healed by 300-53 / `sfp_phy_check`; per-boot data: `scripts/glct_boot_stats.py`, `scripts/glct_boot_trace.py`.
  - MTC106627 retired (owner 2026-12-07): faults at boot in 3-5 of 10 boots, MTC106630 never; no programming path removes it (docs/GLCT-PROBE.md). Do not use it in a cage; 1000BASE-X route: docs/GLCT-1000BASEX.md (#188).
  - Module swap (#197, 2026-12-07): MTC106627 moved to lan2, MTC106630 to lan1. 10 flash-OpenWrt boots after the swap (7 Linux `reboot` via `scripts/glct_reboot_loop.py` and manual, 3 U-Boot/chain boots; trace per boot): lost SGMII / `0x9088` on lan2 in 5 boots (two `lost SGMII` lines in 2 of them), clean in 5; lan1 never. The fault follows module MTC106627 to lan2 (before the swap: lan1 with MTC106627, 4 of 10 then 3 of 8 boots; MTC106630 never faulted).

| Boot (13:46-15:10) | lan1 MTC106630 | lan2 MTC106627 |
|---|---|---|
| 1, 5, 6, 8, 9 | clean | `0x9088` at 30.4-31.9 s, self-healed |
| 2, 3, 4, 7, 10 | clean | clean |

  - PHY registers from the box without phylib: the cage I2C controller does SMBus only (no `i2ctransfer`). Reg 27 of cage 1 = `i2cget -f -y 0 0x56 0x1b w`, bytes swapped (`scripts/glct_reset_probe.py --hold-watch`).
- GLC-T-TX (sn ZZ170727123; module positions move, check with `ethtool -m`, dc 2017-07-26; sold as "TurboX GLC-T-TX", 1 Gbps, no datasheet found): vendor `CISCO-EQUIV` OUI 0, rev 2.0, connector `0x00`, 1000BASE-T 100 m, TX_DISABLE implemented, no DDM/A2 page, power level 1; `0x80` holds a Cisco CLEI + PN `30-1410-04 V04` copy, `0xC0` the string `GLC-T`. Marvell 88E1111 `0x01410cc2` at 0x56 (power-on reg0 `0x0140`, reg `0x1b` `0x9088`); answers I2C only with TX-disable released; a TX-disable cycle resets it (#178).
- GLC-SX-MM: binary fields space-padded (bytes 3-19, 36-39, 64-65); `rtk sfp` zeroes them. Connector byte says "Fibre Channel Style 2 copper" (vendor error, reported as-is).
- PTB3370553: no compliance code (described from rate/wavelength/reach); vendor `rtk.ko` classes it "unknown media"; on 2026-10-12 it had RX signal, no link, symbol-error counter saturated ([SDS-TOOLS.md](SDS-TOOLS.md)).
- DDM at the stock U-Boot prompt, lasers off (2026-10-10, `scripts/st1008_sfp_ddm.py`, #11):

| Cage | Temp °C | Vcc V | Bias mA | RX dBm |
|---|---|---|---|---|
| 1 | 33.4 | 3.335 | 0.002 | -2.36 |
| 2 | 33.0 | 3.322 | 0.002 | -2.46 |
| 8 | 28.7 | 3.317 | 0.002 | -2.15 |

  - TX power -40 dBm (off); status byte 110 = `0x80` (TX_DISABLE asserted); alarm byte 112 = `0x05` (bias low + TX power low).
  - SR modules: FS `SFP-10GSR-85`, 850 nm, 10.3 GBd, date code 211223, internal calibration.

### SFP EEPROM/DOM read errors (2026-12-12, sw2 + sw1, OpenWrt 7.4-rc6)

- Issue #241. Check: `scripts/sfp_dom_compare.py <ip>...` (read-only; kernel `ethtool -m hex on` vs single-byte `i2cdump -y N 0x5x b`, bus N = lanN+1). Both units, all cages, one pass.
- Result: A0 identical on every cage. A2 identical on every module except sw2-lan3 (FS SFP-10G-T sn G2210210056, A2 vendor string `COUIA8NCAA10-241`): 205 of 240 compared bytes differ, all by bit 7 only.
- Pattern: in each 16-byte kernel block read the first byte is right, bytes 1..15 have bit 7 forced to 1. Byte-mode reads of the same A2 are sane and stable (3 reads) and give:

| Field | Raw A2 (byte reads) | ethtool/hwmon |
|---|---|---|
| temp high warn | 0x4b00 = 75.0 C | 0xcb80 = -52.5 C |
| bias hi/lo alarm | 0x1d4c / 0x01f4 = 15.0 / 1.0 mA | 15.256 / 66.536 mA |
| rx power hi/lo alarm | 0x2bd4 / 0x00c7 = 1.122 / 0.0199 mW | 1.122 / 3.297 mW (lo inverted) |
| bias live | 0x0bb8 = 6.0 mA | 71.5 mA |
| tx / rx power live | 0x1388 / 0x0fa0 = 0.50 / 0.40 mW | 3.78 / 3.68 mW |
| vcc live | 0x7f76 = 3.26 V | 0xfff6 = 6.55 V |
| temp live | 0x2d40 = 45.25 C | 45.75 C (hwmon 46.5) |

- The module EEPROM holds sane values (a copper module reports a fake tx/rx power and bias of its own; 0.5/0.4 mW, 6 mA are the module's numbers). The kernel read corrupts them: our read path, not the module data.
- Cause (inferred): module A2 is an MCU emulation (not a real EEPROM) that cannot present bit 7 of the next byte in a sequential read at our SCL. `LX frequency from PLL: 304166 kHz` vs 175 MHz stock; i2c-rtl9300 SCL scales with LX (docs/CLOCKS.md), so the "100 kHz" channels run ~174 kHz. Same module model on sw2-lan2 (sn F2220688305) reads clean at the same clock. Single-byte reads give the MCU a restart+address gap per byte.
- Kernel path: `i2c-rtl9300` is SMBus-only with `I2C_FUNC_SMBUS_I2C_BLOCK`; `sfp_smbus_read()` (sfp.c) issues 16-byte `I2C_SMBUS_I2C_BLOCK_DATA` reads (`SFP_EEPROM_BLOCK_SIZE`); controller max 16 (`RTL9300_I2C_MAX_DATA_LEN`). No byte swap, wrong page or wrong address found; code decode (ethtool, `sfp_hwmon`) matches the raw bytes it was given.
- Other modules: SFP-10GSR-85 (sw1 lan1/6/7/8, sw2 lan5-8), 850 nm, DDM internally calibrated (A0[92] = 0x68), thresholds sane (temp 80/-10/70/0 C, rx 1.26/0.065 mW). GLC-T (sw2 lan1, lan4): A0[92] = 0x00, no DDM, no A2 (ethtool prints A0 only).
- Consequence: `sfp_p3` hwmon values and alarms are wrong for this module (rx power alarm, temp warning, bias). `st1008f-sfpwatch` case temperature error is <= +0.5 C (bit 7 of the temp LSB); its rated limit for sfp_p3 = `temp1_crit` 80.5 C (true 80.0).
- Fix (rc6x, applied): `clock-frequency = <50000>` (slowest SCL code, ~87 kHz at LX 304 MHz) on all eight SFP channels `i2c0_0..7` (`mainline/tplink-tl-st1008f-v2.dts`) and `sfp_i2c0..7` in the U-Boot DTS (`uboot-port/arch/mips/dts/tplink_tl-st1008f.dts`, same effective rate at turbo LX 306; U-Boot only reads A2 in `rtk_linkcheck.c`/`rtk` commands, no DDM decode).
  - SCL assumption: the controller holds only a 2-bit code (`SCL_FREQ` = CTRL2[1:0]; read-only `devmem 0x1b000370` after an A2 read: 0x5104, code 0 = "100 kHz"); there is no divider or frequency register, so the LX scaling cannot be read back. Proven by outcome: code 3 (50 kHz) removes the corruption on sw2-lan3 (below).
  - Result sw2 rc6x (`scripts/sfp_dom_compare.py`, 2026-12-12 22:3x +11:00): A2 byte diffs per cage 0 on lan2/3/5/6/7/8 (lan3 was 205, bit 7 only); lan1/lan4 GLC-T have no A2. sw1 (lan1/6/7/8) 0 before and after.
  - `ethtool -m lan3` after: temp high warning 75.00 C / alarm 80.00 C, bias alarms 15.000 / 1.000 mA, tx/rx alarm thresholds sane, vcc 3.3035 V, bias 6.000 mA, temp 38.5 C. `rx power low alarm/warning On` is the module's own flag byte (A2[0x71] = 0x40) on a copper module with no optical rx.
  - Kernel path unchanged (16-byte block reads); no byte-read quirk needed.
- sfpwatch "phy 65 C of rated 70 C" source: AQR113C PHY temperature (`smbussfpp<N>11` `temp1_input`, `temp1_crit` = 70 C), not DOM. Case temperature comes from `sfp_pN`.

### SFP detection timings (2026-12-12, sw2 rc6w, 7.4-rc6, I2C SCL ~174 kHz, hand swap of FS SFP-10G-T sn G2210210056 into lan1 / lan3)

| Phase | Measured | Who waits | Cut? |
|---|---|---|---|
| Insert -> `sfp: module` line | <= 0.8 s (not resolvable) | kernel: I2C presence poll `T_PROBE_PRESENT` 500 ms + `T_SERIAL` 300 ms (`sfp.c`, no MOD_DEF0 GPIO) | Poll 500 -> 100 ms saves ~0.4 s; low value |
| Module log -> PHY bound | 10.5 s (lan3 reinsert 413.6 -> 424.1), 10.6 s (lan1 470.4 -> 481.0), 13.6 s (lan3 2122.5 -> 2136.1) | module MCU/PHY boot (not ready for ~9 s); kernel adds a 4 s floor + retry quantisation | Up to ~1-3 s: see below |
| Bound -> link up 10G | 8.4 s (lan1), 6.9 s (lan3) | AQR113C 10GBASE-T auto-negotiation + training (peer: Realtek 10G NIC) | No; 1G on same PHY 5.7 s (lan2 boot) |
| Link up -> forwarding | 2.8 s | RSTP edge/point-to-point, forward_delay | No (fine) |
| Total insert -> forwarding | ~22 s (lan1), ~23 s (lan3 earlier) | | |

- Fast classes (same unit, boot or insert, module log -> link): fibre SFP-10GSR-85 link up 1.4 s after `configuring` (lan5 22.1 -> 23.5); GLC-T (Marvell 88E1111, no RollBall) PHY bound within 0.5 s of `configuring`, 1G up ~10 s after at boot (lan4 25.8 -> 35.3, AN to a 1G peer + load). Only RollBall copper modules (FS SFP-10G-T, AQR113C) wait for module boot.
- Phase 1 constants in our 7.4-rc6 tree (`drivers/net/phy/sfp.c`):
  - `sfp_fixup_fs_10gt` -> `sfp_fixup_rollball_wait4s`: `module_t_wait` = 4000 ms before the first PHY access (FS PHY returns non-0xffff garbage while initialising).
  - `sfp_fixup_rollball`: `phy_t_retry` = 1000 ms, `R_PHY_RETRY` = 25 -> 25 s budget (upstream comment: RollBall may refuse PHY access up to 25 s).
- The measured 10.5-13.6 s is not a constant: it is the retry loop plus the cost of each failed probe (inferred from the code, not measured; dyndbg not run):
  - One failed probe (`get_phy_c45_ids`) walks MMD 1..31, 2 reads each, + MMD 0: ~66 RollBall reads.
  - `mdio-smbus.c` `__smbus_rollball_mii_poll()` does `msleep(20)` before every check (HZ=100: 20-30 ms), so every read costs >= 20 ms even when the module answers at once.
  - Failed attempt ~1.3-2 s + 1 s `phy_t_retry` = one attempt every ~2.5-3 s: bind times land on 4.3 s + n x ~3 s (first probe at 4.3 s: 4 s wait + 0.3 s `T_HPOWER_LEVEL`).
  - Module ready time is unknown (FS datasheets `/vendors/fs/` give no boot time). Bind overshoots module-ready by up to one attempt (~3 s).
- I2C SCL: byte transfers cost ~0.2-0.5 ms (174 -> 87 kHz at rc6x, ~66 x 8 transfers x ~0.2 ms = +0.1 s per failed attempt); the `msleep(20)` dominates. rc6x SCL cut does not materially change detection.
- Proposed (not applied; firmware):
  - Applied (`openwrt/patches/713-net-mdio-smbus-rollball-poll-bound.patch`, rc6z): poll 1-2 ms, limit 150 ms = 1.25 x the 119 ms worst case measured on sw2 rc6z 2026-12-13 (the documented 70 ms gave 90 ms and fired at 91-119 ms): failed probe ~66 x ~3 ms = ~0.2 s.
  - `sfp_fixup_rollball`: `phy_t_retry` 1000 -> 250 ms, with a per-module retry count 100 (25 s budget unchanged; `R_PHY_RETRY` is a global `u8`, make it a field set by the fixup). With 713, attempt period 0.45 s -> bind <= 0.5 s after module-ready.
  - Keep `module_t_wait` 4 s (first probe after module boot is not the limiter; the garbage-ID reason stands). Test: reinsert with `sfp.c` dyndbg to log the first non-0xffff read; if module-ready < 4 s, lower the wait.
  - Expected: bind 10.5-13.6 s -> ~10 s (ready + <= 0.5 s), saving ~0.5-3.5 s; link up 7-8 s is the PHY and stays.
- Advertised modes already only 1000/2500/5000/10000baseT full (300-64); fewer modes would not shorten 10GBASE-T training. `phy_state_machine` polls at 1 s (module has no IRQ): <= 1 s of the 8.4 s.
- PHY temperature at 10G (fact, 2026-12-12, hwmon after ~11.5 min uptime, ~3.4 min after link-up): sw2-lan1 `smbussfpp111` 73.48 C (`temp1_crit` 70 C, sfpwatch ERR logged 11:42:15); sw2-lan2 (same module model F2220688305, 1G) 70.24 C now, 68.07 C at 11:35 (WARN); DDM case lan1 `sfp_p1` 50.5 C. #232 closed (owner: ignore for now).

### Module swap leaves stale link settings (#243, 2026-12-13, sw2 rc6y, 7.4-rc6)

- Symptom: FS SFP-10G-T (AQR113C) in sw2-lan4 never reached carrier (cc stayed 2), AQR `MMD7 0xc800` alternating 0x0000 <-> 0x0005 every 2-4 s; same module/cable/partner in sw1-lan1 stable at 1G.
- Baselines on the same module + replacement-switch cable: hot insert into an empty sw2-lan4 = 1G up 5 s, stable (cc 1); soft reboot with it present = up, stable. Failing history = GLC-T in the cage before.
- Cause (syslog on lizard, 2026-12-12): 300-06 `st_apply()` ran with the old GLC-T decision after `sfp: module removed` and before its own `outsert` (`ST_REMOVE_MISSES` polls): `lan4 1000base-x, autoneg on (0)` 0.1 s after the removal (10:30:00Z), `lan1 ...` 0.5 s after (11:41:26Z). On the empty cage that ethtool set reaches `phylink_ethtool_ksettings_set` (no PHY): `link_config.interface` = 1000base-x, major_config, speed/duplex/autoneg kept for the next module.
- Fix (rc6z): 300-06 drops the override at the first missed presence poll; 300-72: media removal powers the SerDes off and caches mode OFF (next insert runs the full config / PLL select / rx-cal), phylink resets `link_config` speed/duplex/autoneg on `module_remove`. U-Boot twin: none.
- rc7a (713 limit 150 ms) on sw1, both slots, 2026-12-13T01:55-02:02+11:00: gates PASS (check-runtime-log UNKNOWN 0, ERROR 0), 0 `RollBall MDIO poll` lines, sw1-lan2/6/8 up, DOM compare 0 diffs. sw2 held for the woomera rsync.
- rc7a on sw2 both slots, 2026-12-13T04:53-05:07+11:00: links 8/8 up, 0 RollBall poll warnings, DOM compare 0 diffs except lan1 A2 bytes 129-133 (differ per run, 0 on the third run: module-written user area, not a regression). sw2-lan4 (FS 10G-T test port) taken out of the bridge by config (`uci del_list network.lan_vlan.ports=lan4`, still linked 1G, not forwarding): re-add it to restore. Gates still list `received packet on lan2 with own address` (x6-8 per boot, ring cabling through US-48, appears with lan4 out too) and one ustpd `Port 'lan7' should be up` at boot. First slot-a write fell back on U-Boot `Bad Data CRC` once (#245).
- sw2-lan1 capped to 1G (`ethtool -s lan1 advertise 0x20`) with the AQR: stable 24 s, restored. SerDes dump: `scripts/sfp_cage_state.py`.

### Runtime SFP watch

- `st1008f-sfpwatch` (procd, START 19, every local image): per cage `lanN`, temperature limits, module-change line, DOM-flag and reset counters. Replaced `st1008f-linkwatch` (boot window only, #116).
- Sensors: DDM case `sfp_pN` (`temp1_input`, `power2_input`), copper PHY `smbussfpp<N>11` (`temp1_input`, `temp1_crit`); rated = the sensor's own critical limit (owner 2026-12-07). EEPROM DDM limits read wrong before rc6x (#241, cage 3 high warning -52.5 °C): an own limit still counts only inside 40-110 °C.

| Sensor | Rated used | Source | WARN | ERR |
|---|---|---|---|---|
| PHY (AQR113C) | `temp1_crit` (70 °C) | own, else 70 | 90 % | 100 % |
| DDM case (10G-T, 0-70 °C case) | `temp1_crit`, else 70 | own, else default | 90 % | 100 % |
| DDM case (fibre, e.g. crit 80: 72 / 80) | `temp1_crit`, else 70 | own, else default | 90 % | 100 % |

- Edge-triggered, clears 5 % of rated below the level; reminder every 10 cycles (10 min) while above.
- Reset triggers moved into phylink on 2026-12-13 (300-73, [below](#sfp-watch-in-the-driver)); the script no longer resets a port. History: script triggers (a) PHY unreadable and (b) light without carrier, 5 s x 3 checks, back-off after 4 resets (#200); no rx-silence trigger in the script (owner 2026-12-07, #206: an idle but healthy port, US-48 ge1 partner, was reset every ~25 s).
- Module change (#200, 2026-12-12): per port the EEPROM identity (`ethtool -m`: vendor, PN, SN; `none` when unreadable) is re-read when the hwmon fingerprint (`sfp_pN`, `smbussfpp<N>11` dirs) changes (5 s) and every 60 s. First read is silent; a different identity logs `info lanN module changed: <old> -> <new>` and clears that port's `lv_*`, `rm_*`, `alm` (`nres` stays: since boot). Rated temperature is re-read every cycle already.
  - Before: nothing keyed on the module. A hand swap (sw2-lan3 GLC-T-TX -> FS SFP-10G-T, 2026-12-12) logged nothing; stale script state made a copper -> fibre swap with carrier up read as `PHY unreadable` (reset); the back-off on sw1-lan2 outlived its module. The driver clears its state on module insert/remove.
  - Also fixed: hwmon name -> dir map was never cleared, so with hwmonN index reuse a removed module's name aliased another port's sensors (sw1-lan2 counted lan1's RX: `lan2.c_opt` 204 while lan2 had no module).
- Cannot: tell a dead partner from a failed module; power-cycle a module.
- Light-but-no-carrier loop on a partner-down port (#208): sw2-lan6 (SR, partner woomera enp0s2 10G, MAC in FDB when up) while the partner cycled (awto-unvr ddr-boot-sweep), captures 2026-12-08 15:11-15:44 +11:00, rc6g:
  - 56 SerDes 7 reconfigures in 1190 s (baseline), gaps 15.5-16.6 s (median 16.2); 55 of 56 follow `port 3(lan6) entered disabled` by 0.15-0.29 s (= `ip link down/up`); the other is boot. Cadence = 15 s detection + 5 s poll phase. sfpwatch log lines of the capture are lost (logread RAM, reboot 15:52); the timing match is the evidence.
  - Link-up windows (partner booting, ~7 s each, ~80 s apart) end in `disabled` with no reconfigure (carrier loss); none is a reset.
  - Harm: dmesg ~8 lines/min per such port; no STP change while carrier 0 (port stays disabled); no counter errors; reset never lands in a link-up window shorter than 15 s. lan4 flaps have no phase to it (#207).
  - Quiet state 2026-12-08 06:01Z: partner up, lan6 10G forwarding, `lan6.nres` absent (no resets since boot), DDM tx 583 uW / rx 567 uW, 45.7 C.
  - Repeat 2026-12-11 (sw2 rc6, 30 resets in 5 h 41 up): every lan6 down matches a woomera shutdown within ~2 s (03:50Z-06:16Z, woomera ~40 reboots since 03:28Z); link back 1-2 s after woomera boots; DDM both ends healthy, no CRC errors, no sw2 reboot, no lan1/lan2 correlation. #208 comment 7612110133.
  - Options (owner pick, none applied): (a) keep; (b) reset only if the port was carrier-up since boot (no reset for a never-linked port; risk: a module that never links after insert is not recovered); (c) back-off spacing 15 s doubling to 300 s, restart on carrier-up (risk: a hung link recovers up to 5 min late); (d) both b and c.
- GLC-T `0xffff` / `0x9088` config loss stays with 300-53 (#188). Ops: [MAINLINE-NET-OPS.md](MAINLINE-NET-OPS.md#sfp-watch-st1008f-sfpwatch).

### SFP watch in the driver

Owner decision 2026-12-13: build the driver version of the script's reset triggers (#200). Patch 300-73, U-Boot twin `rtk sfpwatch`.

- Owner of the state: `phylink` (`drivers/net/phy/phylink.c`).
  - It holds carrier, the module PHY (`pl->phydev`), the netdev and the SFP bus (module insert/remove, EEPROM/DDM via `sfp_get_module_eeprom_by_page`).
  - Not `sfp.c`: no carrier, no netdev. Not the otto PCS: SerDes only; a down/up restarts it through the normal path.
- Decisions live in `shared/sfp-watch/sfp_watch.h` (no I/O, host test `scripts/sfp_watch_host_test.py`); Linux and U-Boot include the same file.
  - `shared/sfp-core` is vendored from `awto-sfp-core` (`sync_sfp_core.py` gate), so the core is a new directory instead.
- One delayed work per phylink with an SFP bus, one step per second; the step reads carrier, admin state, PHY probe, rx packets (`dev_get_stats`) or DDM RX power (A2h 104, internal calibration only).
- Reset = `dev_close()` + `dev_open()` under rtnl (link restart; no module power cycle, same limit as the script, #189).

| Trigger | Condition | Verdict |
|---|---|---|
| (a) PHY unreadable | carrier up, module PHY seen readable since insert, ID register read fails or reads 0xffff 3 probes in a row | 3rd probe (2 s span) |
| (b) light, no carrier | DDM RX >= 5 uW, carrier 0, no module PHY, 3 samples 5 s apart | 3rd sample (10 s span) |
| (c) rx silent | previous 60 s window had >= 60 rx packets (>= 1 pkt/s) and no 10 s silence, carrier up, then no rx packet for 10 s | 10 s silence |

- Timing sources (each: waits for / number from / multiple / expiry):
  - Step 1 s = phylib `PHY_STATE_TIME` (the PHY is polled at that rate anyway). A failed (a) probe is one MDIO-over-I2C transaction, bounded 150 ms (713) with a 250 ms retry (300-71); 3 probes span 2 s = 13x the bound. Expiry: reset (script: 15 s).
  - (b) sample period 5 s and 3 samples = the script's NIC_S x STUCK, kept. The partner link-up windows seen on sw2-lan6 were ~7 s (#208), 15 s = 2.1x. No time-to-carrier after light is measured for fibre, so (b) is not made faster than the script; measure first. Expiry: reset, rate-limited below. A DDM read is 2 bytes of I2C at 50 kHz (#241), ~1 ms.
  - (c) silence 10 s = owner value (2026-12-13). `dev_get_stats()` on rtl930x reads the MAC counters live (`stat_update_counters_atomically`), so 10 s = 10 steps of 1 s. Active = 60 packets per 60 s window (owner: >= 1 pkt/s) with no 10 s gap inside it. The first window after carrier up is settle time and never active: sw2-lan5 (US-48 link) reset at 72 s uptime-after-link in rc7c and rc7d, 60+ packets of link-up churn (RSTP/ARP/LLDP) then ~0.2 pkt/s (2026-12-13, rx_packets 121 frozen at the reset in rc7c). A partner that is steady for a full window and then goes quiet still resets: owner rule, #206 class.
  - Hold = 15 s = (b) detection time: carrier must stay up that long, with no trigger pending, before the reset count clears.
- Back-off: after 4 resets of one port without a hold, one `info` line `SFP watch: giving up ...` and no more resets until the carrier holds, admin down/up, or a module change. 4 = the script's GIVEUP.
  - (b) is rate-limited harder: the k-th reset waits 2^(k-1) detection times (15, 15, 30, 60 s). Reason: (b) with the far end down (sw2-lan5 vs US-48, 2026-12-13: 8 resets, no effect) is not fixed by this side. The reset only helps when our end hung.
- (a) is skipped while rx packets arrive (last 3 s): the link works and only the register read fails; a reset would cut traffic. This replaces the script's management-path guard (the kernel has no default-route view).
- Module change: `module_insert`/`module_remove` of the SFP bus clears the port's PHY-seen flag, counts and back-off (the script compared vendor/PN/SN). Counters since boot stay.
- Logging: `warn` per reset with the running count (`link down/up #k since boot`), `info` for give-up (the runtime gate stays strict, `scripts/runtime_log_allowlist.txt`).
- Counters: `/sys/kernel/debug/phylink-sfp-watch/<ifname>`: `resets`, `reset_phy_unreadable`, `reset_rx_light_no_carrier`, `reset_rx_silent`, `giveups`, `gaveup`.
- U-Boot twin `rtk sfpwatch <cage> [secs]` (`rtk_linkcheck.c`): (a) and (b) on one operator-named cage for 1-600 s, reset = SerDes off/on. (c) is absent: U-Boot has no rx counters. No U-Boot code runs the watch unattended: U-Boot never idles on a cage.
- Results (sw2, 2026-12-13, 7.4-rc6 images rc7c/rc7d/rc7e, bench: healthy 8-port ring, short runs):
  - rc7c, rc7d: (c) reset sw2-lan5 once per boot (72-95 s after link-up): link-up churn counted as an active window, then ~0.2 pkt/s. Fixed by the gap rule (rc7d) and the settle window (rc7e).
  - rc7e: 7 min uptime, 8 ports linked, 0 resets on every port (`phylink-sfp-watch/*`); `check-runtime-log --ip` CLEAN (UNKNOWN 0, ERROR 0), `check-log` CLEAN; no new allowlist entry besides the (b) line.
  - Not exercised on hardware: (a), (b), (c) firing and give-up (no fault injection; logic covered by `sfp_watch_host_test.py`). W=1 on phylink.c: 0 warnings. `rtk sfpwatch` builds (`build-uboot`), not flashed or run.
  - Flash note: one sysupgrade attempt was refused by procd (`Firmware image is invalid`, `-T` ok) and one stayed on slot a after the box-side read-back; both retried clean (#245 area).
- Script after the move: (a)/(b) reset code, the management guard and the back-off are gone; temperature log, module-change line, DOM counters stay. `nres` mirrors the driver counter (metricsd).

## Network identity

- **No factory MAC.** Stock `printsys` → `Invalid system information`; stock env `ethaddr` was a Realtek-OUI placeholder (#36).
- **No per-unit data in flash.** sw2 (st1008f-2) full-flash backup 2026-10-12 is byte-identical to sw1's stock backup of 2026-10-08 (every MTD and `full-flash.bin` sha256 equal; env `ethaddr=00:E0:4C:00:00:00`). Each unit needs its own MAC written at install (#91).
- **No MAC anywhere else either** (sw2, 2026-10-12, `./dev.py mem-dump` at our prompt after stock `rtk network on`): on-chip SRAM (64 KiB, 64304 non-zero bytes) holds no MAC; RAM-resident stock U-Boot holds only `ethaddr=00:E0:4C:00:00:00` (from the env); its text matches the flash loader for the first `0x922a5` bytes (rest = runtime data). No case-sticker MAC recorded yet.
- **Per-unit MACs and addresses are not recorded here.** Tool constants: `scripts/boards.py`; registry boxes `st1008f-1`, `st1008f-2` and the bench relay: awto-terminal `docs/network/ip-registry.toml`.
- Unit MACs are locally administered and stored in `u-boot-env` `ethaddr` (written by `sysupgrade` or `uboot-chain-env set-mac`); the bridge `switch`, `switch.1` and lan1 share the base MAC, lan2-lan8 count up from it.

## Unit guard (#91)

- `./dev.py` runs `scripts/board_guard.py` before every hardware/check command except host-only and read-only network ones (`switch-check`, `mode-watch`, `check-log`, ...). Exit 5 = refused.
  - args naming sw1's IP (`scripts/boards.py`) → refused;
  - console log, last boot (since the last stock `U-Boot 2011.12` banner), contains sw1's MAC (`scripts/boards.py`) → refused (the console is on sw1);
  - ARP cache maps the bench IP to sw1's MAC → refused.
- Relay tripwire (`scripts/switch_power.py off|cycle`): sw1 pinged before and after `off`; answered before, silent after → relay back on at once, exit 4; `ramload` aborts on it.
- Verified 2026-10-12: `power off` on sw2 kept sw1 answering (rc 0); `switch-net-clean` with sw1's IP refused; a synthetic console log with sw1's MAC after the banner refused.
- `switch-net-clean` / `openwrt-luci` default to the bench IP.

## Bench power relay (#84)

- ESPHome node `office-bench-lights` (ESP8266, HA entity `Office Bench Lights relay`), address in the registry; switches the board's 12 V supply. No power metering.
- **A relay reboot leaves the board unpowered:** `restore_mode: RESTORE_DEFAULT_OFF` without `esp8266: restore_from_flash: true`.
- Seen 2026-10-12: relay OFF unprompted at 10:24:30+11:00 and between 10:26:58 and 10:27:42, each 25-60 s after a `dev.py` power-on (10:24:06, 10:26:40). ESPHome `sensor/uptime` read 64 s at ~10:29 = the relay itself had rebooted.
  - Not Home Assistant: no automation references the entity; `light.office_lights` does not include it.
  - Suspect: ESP8266 reset (brownout or EMI) when the relay switches the board load on. HA `sensor.office_bench_lights_reset_reason` would confirm; not yet read.
  - After that: relay uptime 2164 s at 11:03:53+11:00, so no reboot from 10:27:50 through the #59 session's power cycles. Intermittent, not every switch-on.
- Detection (`scripts/switch_power.py`): every on/off logs relay uptime before/after (`tmp/relay_uptime.json`); `check` flags a reboot (uptime < recorded + elapsed − 30 s), exit 3; `check --fix` powers on once if a reboot left it OFF. `ramload` (end) and `nic-bench boot` run it.
- Not done (config in the private awto-terminal repo, `hass/esphome/office-bench-lights.yaml`): `restore_from_flash: true` + `RESTORE_DEFAULT_ON`; snubber or separate ESP supply; entity rename.
- **Managed-switch convention** (applies when routing goes live):
  - one base MAC per box; management interface, ports and VLAN interfaces share it (base+1… only for extra MACs such as VRRP);
  - the ASIC holds an L2 entry for its own MAC pointing at the CPU port (frames to the switch trap to the CPU; broadcast/ARP copied);
  - one management IP on the management VLAN (VLAN 1 untagged); IPv6 by SLAAC;
  - routing mode: one SVI (L3 interface) per VLAN, all sharing one router MAC held in the RTL9303 router-MAC table; VRRP virtual MACs go in the same table (SDK hardware VRRP, [SDK-FEATURE-MAP.md](SDK-FEATURE-MAP.md));
  - firewall for ASIC-routed traffic = ACLs (#66).

## UART

- Header silkscreen `DH GND RX TX`. `DH` function unknown; leave it and adapter VCC disconnected.
- 3.3 V TTL. Adapter TX → board RX, adapter RX → board TX, common GND. No RS-232 levels, no 5 V TX.
- Max rate = LX / 16 = 10.9375 MBd (divisor 1). Every integer divisor passes byte-exact on stock U-Boot and ours (2026-10-10, #32); ours ~9 % slower in chars/s at the top rate. The datasheet and TP-Link manual give no UART clock or limit.
  - Host adapter PL2303 (`067b:2303`, clone) runs faster than its requested rate (request 5.13 M → 10.94 M actual); scripts sweep the host request per rate (`tmp/serial-cal.json`).
  - Above ~3.6 MBd chars/s fall below line rate (one-char-at-a-time output + USB adapter).
  - Long command lines drop characters (no flow control): scripts send in chunks, check the echo, then send CR (#31).
- Autoboot: `Hit Esc key to stop autoboot`, `bootdelay=1` → one ESC byte gives `RTL9300#`. Window is ~1 s; use the console daemon's auto-catch (`scripts/switch_console_daemon.py`).
- PL2303 adapter: `tio` drops it when stdin is not a terminal; pyserial (the daemon) holds it.

## Front-panel cage → SoC port → SerDes

From the OpenWrt v2 DTS (`SWITCH_PORT_SFP(p,l,s,c,g)` = SoC port, label, SerDes, LED set, cage); corroborated by the stock loader's packed hardware profile.

- **1**: SoC/SDK port 0; SerDes sds2; SFP I2C channel i2c0; MOD-DEF0 GPIO (active-low) gpio0 pin 0; PCA9534 tx-disable pin 0
- **2**: SoC/SDK port 8; SerDes sds3; SFP I2C channel i2c1; MOD-DEF0 GPIO (active-low) gpio0 pin 1; PCA9534 tx-disable pin 1
- **3**: SoC/SDK port 16; SerDes sds4; SFP I2C channel i2c2; MOD-DEF0 GPIO (active-low) gpio0 pin 2; PCA9534 tx-disable pin 2
- **4**: SoC/SDK port 20; SerDes sds5; SFP I2C channel i2c3; MOD-DEF0 GPIO (active-low) gpio0 pin 3; PCA9534 tx-disable pin 3
- **5**: SoC/SDK port 24; SerDes sds6; SFP I2C channel i2c4; MOD-DEF0 GPIO (active-low) gpio0 pin 4; PCA9534 tx-disable pin 4
- **6**: SoC/SDK port 25; SerDes sds7; SFP I2C channel i2c5; MOD-DEF0 GPIO (active-low) gpio0 pin 5; PCA9534 tx-disable pin 5
- **7**: SoC/SDK port 26; SerDes sds8; SFP I2C channel i2c6; MOD-DEF0 GPIO (active-low) gpio0 pin 6; PCA9534 tx-disable pin 6
- **8**: SoC/SDK port 27; SerDes sds9; SFP I2C channel i2c7; MOD-DEF0 GPIO (active-low) gpio0 pin 7; PCA9534 tx-disable pin 7

- SoC port 28 (`port@1c`, phy-mode internal, fixed 1G) = internal CPU port, not a cage.
- All 8 cages are integrated RTL9303 10G SerDes (10GBASE-R); no external PHY (`phy_idx = HWP_NONE`).
- Cages 1/2 = SDK ports **0 and 8**, not 0 and 1. Stock Linux `port 0 media 5` / `port 1 media 5` messages use logical module indices, not SDK ports (one fewer line after removing the cage-2 module).
- Verified live: cage 1 and cage 2 each TFTP an image with only that laser lit.

### Cage presence pinmux (#29)

- MOD-DEF0 cages 4-8 = GPIO3-7 share pins with the switch-core SPI master. `SPI_CTRL1` `0xbb0003a0` muxes them:
  - bit 13 `GPIO_SPI_SEL` = GPIO3-5 (cages 4-6) as SCK/MISO/MOSI.
  - bit 11 `GPIO6_CSB1_SEL` = GPIO6 (cage 7) as CS1; bit 10 `GPIO7_CSB0_SEL` = GPIO7 (cage 8) as CS0.
- Stock `rtk network on` ("SPI Master init") writes `0x0000e000` (bit 13 + `CLK_DIV`): reads `0035e000` after it, `00340000` without it (reg-diff).
- Bit 13 set: GPIO3-5 read 0 = "present" on empty cages; Linux sfp then fails the EEPROM read (`-EIO`). Seen in RAM boots after stock network on (`ramload` flows).
- Nothing uses the switch-core SPI master on this board (#77). The pins are always GPIO in our code:
  - Our U-Boot clears bits 13/11/10 in `board_late_init` (`board_init` never runs: `CONFIG_BOARD_INIT` unset, 4b33960) and in `rtk network on` (`rtk_presence_pins_gpio()`, `rtk.h`).
  - Linux DTS: `pinmux@1b0003a0` (`pinctrl-single`, nodes as OpenWrt `rtl930x.dtsi`), applied by `&gpio0` `pinctrl-0` (mainline DTS, OpenWrt 6.18 tree patch).
- OpenWrt's TL-ST1008F v2 DTS does not apply `pinmux_disable_spi0` (upstream fix: draft, not posted).

### Switch fabric

- One chip: the RTL9303 package holds the CPU (1× MIPS 34Kc, 800 MHz, 2 hardware threads → Linux shows 2 CPUs), the switch core, 8 SerDes, GPIO/I2C/SPI/LED/thermal blocks. No separate processor on the board. External: DDR3, SPI NOR, TCA9534A, 74HC164s.
- CPU ↔ switch core = internal CPU port (SDK port 28, `eth0` 1G-class under OpenWrt). Software routing tops out there (issue #15).
- All 8 SFP+ ports are switched by the RTL9303 L2/L3 ASIC (store-and-forward, line rate per port). Not a software bridge.
- The CPU only programs the ASIC (VLAN/STP/forwarding tables via SDK or DSA) and handles control-plane / CPU-port traffic.
- Managed vs unmanaged = which software programs the ASIC tables, not where switching happens.

### Port LEDs

- 3 LEDs per port, 24 total, via 3× 74HC164 shift registers (serial-LED output) — [svanheule.net](https://www.svanheule.net/switches/tl-st1008f).
- Driven by the RTL9303 hardware LED engine (`RTL930X_LED_GLB_CTRL` `0xCC00`; 3 LED sets), no CPU involvement.
- v2 DTS `led_set0`: set 0 = 1G/100M/10M, set 1 = 2.5G, set 2 = 10G, each LINK + ACT, active-high.
- Stock loader profile `RTL9303_8XGE` set 0 (what stock `rtk network on` programs): LED0 `0x0A01` = 10G link/act, LED1 `0x0A08` = 2.5G, LED2 `0x0BA0` = 1G/100M/10M. Selector bits: 0 = 10G, 1 = 5G, 3 = 2.5G, 5 = 1G, 7 = 100M, 8 = 10M, 9 = link, 11 = activity (#9).
- After stock `rtk network on`: `0xcc00` = `01452651`, cage LEDs in software mode (`SW_EN` `0xf`). Our `rtk network on` matches every register `0xcc00-0xccc8` (reg-diff, 0 diffs, 2026-10-11, #9). Register detail: [RTK-COMMANDS.md](RTK-COMMANDS.md#port-leds).
- ST5008F (managed sibling) uses other set-0 values and `0xCC00`; SDK env `ledModeInitSkip=1` keeps the bootloader's LED setup in Linux: [MANAGED-FEATURES.md](MANAGED-FEATURES.md).
- Activity is combined RX+TX (no directional indicator in the HW engine).

## SFP power

- **No per-cage limits.** Our DTS sets `maximum-power-milliwatt = <2000>` on all 8 cages (SFF-8472's top level; Linux treats anything ≥ 2.0 W as 2.0 W). #30.
  - Replaced OpenWrt's borrowed split (cages 1/8 = 2.9 W, 2/3/6/7 = 1.5 W, 4/5 = 2.0 W): a level-3 (2.0 W) module stayed in level 1 in cages 2/3/6/7, so behaviour depended on the cage.
  - Split origin: XikeStor's "≤ 2.9 W per port, ≤ 15.8 W total" for *their* SKS8300-8X (OpenWrt commit 0dc0b98295), copied unchanged across RTL9303 8×SFP+ DTS files. Nothing from TP-Link.
- **Board budget check instead (warn only, never blocks or disables a module).**
  - Budget default **15.0 W** (declared module power) = (24 W input (PSU 12 V 2 A) − 6 W board draw) × ~0.85 3.3 V regulator.
  - Measured by owner 2026-10-12 at the 12 V input: no SFPs fitted ≈ 0.5 A (≈ 6 W); each SFP with laser disabled adds ≈ 0.1 A (≈ 1.2 W input ≈ 1.0 W at the module).
  - Unknown: 3.3 V SFP rail(s) and regulator rating on this PCB; per-module draw with laser on / link up. #30.
  - Check 2026-10-12 (one 10G SR in cage 1): U-Boot `rtk sfp power` 1.0 W by 1 module, budget 15.0 W; Linux `power_total_mw` 1000, `power_cage_mw` `1000 0 0 0 0 0 0 0`.
  - No vendor precedent: the managed ST5008F firmware has no power-level (A0 byte 64) handling or budget (#30).
  - Third-party input measurement (ServeTheHome review, 2022-06-26, TL-ST1008F **v1**, stock firmware): 3.1 W idle with no modules; ~22 W with SFP+-to-10GBASE-T modules + 10 km LR optics, of the 24 W adapter. Ubiquiti UF-RJ45-10G did not work in it. https://www.servethehome.com/cheapest-10gbe-8-port-switch-tp-link-tl-st1008f-review/2/
  - sw2 load 2026-11-28 (declared/table, not measured): 2 x 10GBASE-T 6.0 W + 3 x 1000BASE-T 3.6 W + 3 x 10G SR 3.0 W = 12.6 W of the 15.0 W budget; with the 6 W board draw ~20.8 W input of 24 W (87 %), before the fast clock profile's extra draw (unmeasured).
  - GLC-T (copper): declares level 1, no DDM (no A2 page), so nothing measurable; real 10GBASE-T modules draw 2.5-3 W and commonly still declare level 1.
- **Counted power per module** (same rules in U-Boot and Linux):
  - A0 byte 64: bit 5 → level 3 = 2.0 W; else bit 1 → level 2 = 1.5 W; else level 1 = 1.0 W. Linux `sfp.c` also gates these on byte 94 (SFF-8472 rev ≥ 10.2 / 11.4) and needs DDM (byte 92 bit 6) to switch levels; the count ignores those gates (a module may draw its declared level regardless).
  - Space-padded EEPROMs (GLC-SX-MM: `0x20` in bytes 3-13, 14-19, 37-39, 64-65): padding, not flags. U-Boot `rtk_sfp_read_id` and the mode-switch driver (`st_unpad`) zero them, so power counts level 1 (1.0 W) and the module classifies 1G. The kernel sfp driver gets the same via a quirk (patch 300-47): without it byte 3 reads as 10GBASE-LR and the host side is set to 10GBASE-R for a 1000BASE-SX module.
  - Checked 2026-11-19T16:05+11:00, sw2 cage 6 (GLC-SX-MM sn H33A650), image `7.4sfpfix` in slot a vs the previous image in slot b: before = `unknown connector id 0x03`, `lan6: switched to inband/10gbase-r`, `port 5: 10G fiber insert`, 6000 mW total; after = no warning, `port 5: 1G fiber insert`, `lan6` supports and advertises `1000baseX/Full`, port FIBRE, `power_cage_mw` 1000 for cage 6, 5000 mW total (U-Boot 5.0 W).
  - Linux `sfp_quirks[]` ID fixups run first (awto-sfp-core `sfp_fixup()`, U-Boot `rtk_sfp_power_mw`, kernel `st_fixups[]` in 300-06): FS SFP-10G-T and Walsun HXSX-ATRC-1/ATRI-1 -> RJ45 + ECC 10GBASE-T_SR; OEM SFP-10G-T / RTSFP-10 / RTSFP-10G -> ECC 10GBASE-T_SFI. FS SFP-10G-T's EEPROM claims 10GBASE-SR + LC; without the fixup it counted 1.0 W (#30). `why` = `copper table, quirk`.
  - Copper modules cannot declare > 2.0 W, so they are raised to a datasheet table (max of declared and table):

| Module (how detected) | Counted | Source |
|---|---|---|
| 1000BASE-T (byte 6 bit 3, or RJ45 `0x22` + rate < 2.5G) | 1.2 W | FS SFP-GE-T: 350 mA × 3.47 V |
| 2.5GBASE-T (byte 36 `0x1e`, or RJ45 + rate 2.5-9.9G) | 2.0 W | FS SFP-2.5G-T: "< 2 W" |
| 5G/10GBASE-T (byte 36 `0x16`/`0x1c`/`0x1d`, or RJ45 + rate ≥ 10G) | 3.0 W | FS SFP-10G-T-30: 3.0 W max |

  - Datasheets: [sources/README.md](../sources/README.md).
  - EEPROM unreadable = not inserted: 0 W, cage reported empty, in U-Boot and Linux (#29).
  - GLC-T declares level 1 and has connector byte `0x07` (not RJ45), so it is counted 1.2 W via byte 6.
- **U-Boot** (`rtk_sfppower.c`):
  - `rtk sfp power`: per cage counted W + source, then total vs budget.
  - `rtk network on` and `rtk port` print `rtk: SFP power X.X W declared by N modules, budget 15.0 W (env sfp_budget_mw)`.
  - Over budget: `rtk: WARNING: SFP declared total X.X W > budget 15.0 W (board input 24 W) (#30)` (fails `check-log` until reviewed).
  - Budget: env `sfp_budget_mw` (mW, default 15000).
- **Linux** (mode-switch driver, `openwrt/patches/300-06`; in our 7.3 kernel and the OpenWrt build):
  - Recomputed on every insert/remove (500 ms poll). Info line on every change of the total; `dev_warn` once on going over (`SFP declared total X.X W > budget 15.0 W (board input 24 W)`), info when back under.
  - sysfs on the `mode-switch` platform device: `power_total_mw`, `power_cage_mw` (8 values, cage 1 first, 0 = empty), `power_budget_mw` (rw, re-checks at once).
  - Module param `power_budget_mw` (built-in: `tplink_st1008f_mode.power_budget_mw=` on the kernel command line).
  - debugfs `st1008f-mode-switch/state`: total + per-port `power_mw` and source.

## Other GPIO / I2C

- SFP data I2C = `i2c_mst1`, SDA0-7 = GPIO9-16. SDK formula per SoC port: `scl_pin = 8 + 9*(port/4)`, `sda_pin = port/2`, `interface = 1-(port/4)`, 8-bit reg, random read. EEPROM `0x50`, DOM `0x51`.
  - Verified from stock U-Boot (after `rtk network on`): cage N = `rtk i2c init hw <id> 0 <N-1> 8 <0x50|0x51> 0 0` (7-bit addr, intf 0, sda = N-1). `0xa0` or intf 1 → `FAIL (-1)`.
  - DDM readable from U-Boot: `scripts/st1008_sfp_ddm.py` (issue #11).
- SFP power: [SFP power](#sfp-power).
- USB EHCI (`0xb8021000`, little-endian regs): readable at the U-Boot prompt without hanging; at reset: halted, CONFIGFLAG 0, PORTSC1 `0x2000` (port power off, no connect, companion-owned). Issue #5.
- TX-disable: expander @ `0x38` on an `i2c-gpio` bus, SCL GPIO22 / SDA GPIO23 (`delay-us = 2`). Pin N = cage N+1, **active-high**.
  - Part is a TI TCA9534A (svanheule.net); "PCA9534" in these docs = same register map. The `A` variant's base address `0x38` matches.
- 3-position mode switch M1/M2/M3 on gpio0 pins 17/18/19. OpenWrt v2 DTS: `gpio-keys` (`BTN_0/1/2`, EV_SW, active-low, 50 ms debounce); our mainline DTS: the mode-switch driver ("Linux driver (#64)" below). Stock behaviour: see "Mode switch (stock firmware)" below.
  - Read with raw `md.l 0xb800330c 1` (`PABCD_DAT`), bits 17-19 (bank C bits 1-3). Not `rtk pinGet` before `rtk network on` (hangs the console).
- GPIO21: DTS external-watchdog toggle pin (1.2 s, always-running). Found static output-high at the U-Boot prompt; board does not reset. Low = board reset (stock `switch_reset()`). Unexplained as a watchdog: the managed ST5008F has no `<wtd>` board section and never uses GPIO21; TP-Link's watchdog support is generic (`insmod <wtd> enGpio= feedGpio=`, 500 ms feed) (#18).
  - Board: supervisor U7 (SGM706-S / PT7A7514, MAX706 pinout). Static high safe + low = instant reset fits GPIO21 → MR, not WDI; trace not visible ([BOM.md](BOM.md#u7-supervisor), #87).
- USB: RTL9303 has a USB 2.0 host (EHCI `0x18021000`, irq 28, 1 port); **not wired on this board** (issue #5, closed).
  - Chip: datasheet Rev 1.1-1 sec 6.10 — DM = ball F4, DP = G4, RREF J4 (12 kΩ to GND), AVDDH_USB 3.3 V, AVDDL_USB 1.1 V. Copy: `sources/README.md`.
  - Board photos (top and bottom): no USB connector or footprint, no D+/D- pads, no VBUS switch, no ESD array. Only headers: J14 UART (`DH GND RX TX`) and 5-pad JTAG on the bottom.
  - Live: PORTSC1 `0x2000` (PP=0, CCS=0, companion-owned); stock boot logs a root hub with nothing attached.
  - Firmware: stock initramfs has `ehci-hcd`, `usb-storage`, `usbtmc`, `r8152` (generic SDK kernel config); managed ST5008 rootfs carries a `USB_DEPLOYMENT` feature stub (config include only). No USB use found for this board.
  - OpenWrt realtek: no `ehci`/`usb` node in `rtl930x.dtsi` or any RTL9303 DTS; the only "usb" strings are the GPIO18 `usb_led` pinmux (reused as I2C SDA/mode switch on other boards).
  - Not tested: any rework to the BGA balls (F4/G4) — no pads, impractical.

## Bus devices (full scan, #77)

Read-only scan 2026-10-12 (`./dev.py bus-scan`, details: [BUS-SCAN.md](BUS-SCAN.md)). No device beyond those listed exists on any scanned bus.

- I2C MST1 SDA0-7 (cage N = SDA N-1), 0x08-0x77 at 100 + 50 kHz: only the fitted module.
  - 0x50 ID EEPROM (all cages); 0x51 DDM (SR/SX/PTB modules); 0x56 88E1111 PHY (GLC-T copper).
- Expander bus (bit-bang SCL GPIO22 / SDA GPIO23): only 0x38 TCA9534A. No temp sensor, RTC, EEPROM or PMIC.
- I2C MST2: not scanned (SCL1 = GPIO17 = mode switch); idle (CTRL2 `0x5003`).
- SPI-NOR controller: CS0 = W25Q256 (JEDEC `ef 40 19`); CS1 reads `ff`, nothing attached.
- Switch-core SPI master (`SPI_CTRL1` `0xbb0003a0` = `0035e000` after stock network on): GPIO3-5 muxed as SPI, no CS routed, idle; nothing attached. Our code muxes the pins back to GPIO ("Cage presence pinmux" above).
- MAC EEPROM autoload (`MAC_EEPROM_DOWN_LOAD_CNTRL` `0xbb00c6e4..`): runs at every reset; STS NOEEPROM 0 / COMPL 1 / VALID_FAIL 1 → something answers (likely cage-1 SFP EEPROM on the shared SDA), content rejected, nothing loaded.
- I2C/SPI slave register interface (`MAC_IF_CTRL`, `MAC_SLV_I2C_CTRL`, `MAC_SLV_TIMEOUT` `0xbb000360-0368`): 0, unused.

## Mode switch (stock firmware)

Source: static RE of stock `rtk.ko` (TP-Link additions, `TP_CHKPATTERN` thread). Addresses = Ghidra VA of `rtk.ko` (ELF symbol value = VA - 0x14290). Issue #8.

### Behaviour by position

| Pattern | Pins 17/18/19 (1 = high) | Intended position (one-hot) | Stock behaviour |
|---|---|---|---|
| 1 | 0 / 1 / 1 | M1 grounds pin 17 | "1G mode": 1G modules up at 1G; 2.5G modules forced down to 1G (`media 2 for auto speed down`); 10G modules unaffected |
| 2 | 1 / 0 / 1 | M2 grounds pin 18 | split: SoC ports 0-3 (cages 1-4) as pattern 1, ports 4-7 (cages 5-8) as pattern 3 |
| 3 | anything else | M3 grounds pin 19 | "2.5G mode": 2.5G modules up at 2.5G; 1G modules left down (`will not set because of unmatched pattern`); 10G unaffected |

- Pattern decode (`custom_judge_pattern_mode`, `0x0020c240`): `(p17,p18,p19) == (0,1,1)` -> 1; `== (1,0,1)` -> 2; anything else -> 3. The decode is one-hot: each position grounds one pin.
- Measured live 2026-10-11 under flash OpenWrt (debugfs gpio, `./dev.py mode-watch`), full M1→M2→M3→M1 cycle: **M1 0/1/1 → pattern 1, M2 1/0/1 → pattern 2, M3 1/1/0 → pattern 3**. One-hot as designed; pin 17 works. The earlier "pin 17 low everywhere" record (M2 0/0/1, M3 0/1/0) was wrong.
- Not yet read at M2/M3 under our U-Boot (`rtk mode`).
- Global: `check_pattern_thread_func` stores one pattern, `sfpPatternSet` fans it out to the 8 per-port bytes at `0x00396838..3f`. Per-port values differ only in pattern 2.
- 10G modules (type 5) never consult the pattern. The switch only chooses 1G vs 2.5G for modules that SFP EEPROM-classify as 1G/2.5G.

### Decision chain

- `init_module` (`0x0020e8b0`) starts 3 kthreads: `TP_CHKMEDIA` (`check_media_thread_func` `0x0020b834`), `TP_CHKPATTERN` (`check_pattern_thread_func` `0x0020c490`), `TP_CHKELECP`.
- `check_pattern_thread_func` loop: `custom_get_pattern_mode` -> if first iteration (`DAT_003576f0` = 1 in .data) print `cur pattern = %d`, latch `DAT_00396840`, call `sfpPatternSet`.
- `custom_get_pattern_mode` (`0x0020c29c`): for each of `gpio_pin[] = {17,18,19}` (rodata `0x0022078c`): `osal_time_usleep(30000)` then `drv_generalCtrlGPIO_dataBit_get(0,0,pin,&v)` -> `rtl9300_gpio_dataBit_get` (`rtcore.ko` `0x00014550`) = raw read of `PABCD_DAT` `0xb800330c` bit n, no inversion.
- `sfpPatternSet` (`0x0020c394`): 1 -> all 8 bytes = 1; 3 -> all = 2; 2 -> bytes 0-3 = 1, 4-7 = 2; then sets `DAT_0039680c` = 1.
- `tpSfpSetType` (`0x0020b07c`, run by `TP_CHKMEDIA`) first spins `while (DAT_0039680c == 0) osal_time_sleep(1)`: no port is configured before the first pattern read.
- Per port, module class from SFP EEPROM (`tpSfpGetType` / `tpSfpGetTypeOnce`, `rtcore.ko` `0x000151bc` / `0x000157a4`): 2 = `1G fiber insert`, 3 = `2.5G fiber insert` (EEPROM byte 12 nominal bit rate 0x19..0x20 = 2.5-3.2 GBd), 5 = `10G fiber insert` (10G compliance bits in byte 3). Presence = MOD-DEF0 pins 0-7 (not 17-19).
- Pattern value p (per port) x class:
  - class 3, p = 1: `rtk_port_10gMedia_set(2)`, `phy_speed_set(2)`, nway force-link on, autoneg on (runs as 1G).
  - class 3, p != 1: `rtk_port_10gMedia_set(3)`, `rtk_port_phyForceModeAbility_set(5,1)`, nway off, autoneg off (2.5G forced).
  - class 2, p != 2: media 2, `phy_speed_set(2)`, autoneg on.
  - class 2, p = 2: port not configured (`unmatched pattern`).
  - class 5 and other: media = class, `phy_speed_set(7)`.
- Copper SFP-T modules (`tpSfpIsElec`) read the same per-port byte: p = 1 -> speed mask `0x04` / media 5, p = 2 -> mask `0x08` / media 2. Lower confidence (decompile only).

### Timing

- Read when: once at module init (first iteration latches), then polled every loop of `TP_CHKPATTERN`.
- Poll period ~1 s + 3 x 30 ms settle: `osal_time_sleep(1)` = `schedule_timeout(100)` (HZ = 100, 1 s).
- Debounce: none beyond the 30 ms settle before each pin read; a single changed sample counts.
- Between detents no pin is grounded: pins read 1/1/1 = pattern 3 (seen M1 → M2 under our 300-06 driver, 2026-10-11, #64). Stock would reset the switch on that transient.
- On change: prints `pattern changed switch reset`, drives gpio0 pin 21 low (`drv_generalCtrlGPIO_dataBit_set(0,0,0x15,0)`) = `switch_reset`; presumably reboots and re-latches the new pattern.
  - Pin 21 is the DTS "external watchdog" pin; the stock code calls the pin-21-low write `switch_reset` (`0x0020c374`). Effect on the board not observed live.
- A GPIO read error leaves the stack value stale (error path prints `gpio read failed ret=%d` and continues).

### Notes

- The `10G/2.5G/1G fiber insert` lines are EEPROM classification, not the switch. A 1G module logged as `10G fiber insert` under M1 means its EEPROM claimed 10G compliance bits; it is not evidence of a global mode.
- `gpioInit` (`0x0020c6dc`) is dead code (no caller).
- Stock U-Boot never reads pins 17-19.
- Stock decode separates all three positions (measured above). Pins 18/19 alone do too.

### Boot policy (our U-Boot, #46)

- Meanings (owner decision 2026-10-12, #73): M1 = switch mode (bridge + STP), M2 = isolated management, M3 = recovery image with isolated management. [DECISIONS.md](DECISIONS.md).
  - Implemented (a518790): U-Boot `bootsel.c` + `board.c`; Linux side `openwrt/default-boot/` (`st1008f-mode`). Install/test status: [DEFAULT-BOOT.md](DEFAULT-BOOT.md).

- `board_late_init` reads DAT bits 17-19 twice, 30 ms apart (stock settle), decodes pins 18/19 only: 1/1 = M1, 0/1 = M2, 1/0 = M3. Both low or the two reads differ = invalid -> M1.
- Prints `Mode:  Mx <name>, pins 17/18/19 = a/b/c` (names: M1 `switch`, M2 `isolated`, M3 `recovery`); sets env `boot_mode=Mx`, `bootcmd_m1=clocks fast; bootm 0xb4300000`.
- Chainloaded from flash (marker `0xa5a51008` @ `0xa0f80000`, cleared on read): `bootsel` picks the image and passes `st1008f.mode=mN` in `bootargs` (#73, [DEFAULT-BOOT.md](DEFAULT-BOOT.md) "Boot selection", "Modes").
  - M1 / M2 / invalid: primary (with fallback), `bootdelay=1`. Linux: M1 = switch, M2 = isolated management.
  - M3: recovery image (isolated management); no recovery image yet → prompt.
- RAM-loaded (no marker): prompt at every position, `boot_mode` still set.
- Live check: `rtk mode` (stock pattern + `boot policy:` line). Mapping/verify: `./dev.py mode-map live | boot --expect Mx`.
- Unattended power-up reaches OpenWrt at every position once `recovery` holds an image; until then M3 stops at the prompt.

### Linux driver (#64)

- `openwrt/patches/300-06-realtek-rtl930x-tplink-mode-switch.patch`: platform driver `tplink,st1008f-mode-switch` (`CONFIG_TPLINK_ST1008F_MODE_SWITCH`), port of the stock flow above; vendor decode incl. pin 17, not the 18/19 boot-policy decode.
- DT node `mode-switch` (mainline DTS): `gpios` = pins 17/18/19 `GPIO_ACTIVE_HIGH` (raw, like stock), `port@N { sfp = <&sfpN>; }`. Replaces the gpio-keys M1/M2/M3 node (same pins, one owner).
- Per-port action via `set_link_ksettings` on the netdev whose `sfp_bus` is the cage's: media 2 = 1000BASE-X AN on, media 3 = 2500BASE-X AN off, unmatched = admin down; 10G/DAC/unknown untouched; modules with a PHY untouched.
- Pattern change: logs `pattern changed`, re-reads every module under the new pattern. No GPIO21 write.
- Presence = I2C probe of EEPROM 0x50 (not MOD-DEF0); removal after 2 failed probes. 0x50 answers but the ID read fails = empty (0 W, no media decision), retried each pass, logged once (#29).
- State: `/sys/kernel/debug/st1008f-mode-switch/state`. Mainline (no DSA ports): decisions only, `no netdev on this cage`.

## Thermal

- Stock U-Boot / stock Linux: no thermal handling at all; the meter is never enabled. Passive cooling, no fan; PT7A7514 is a voltage supervisor only. Details: issue #13.
- OpenWrt 25.12.4: `CONFIG_REALTEK_THERMAL=y` + `CONFIG_THERMAL_HWMON=y` → `/sys/class/thermal/thermal_zone*/temp`, hwmon (`sensors`). SoC `cpu-thermal` zone (`rtl930x.dtsi`): critical 105 °C, `THERMAL_EMERGENCY_POWEROFF_DELAY_MS=0` → emergency power-off (a halt on this board). Board DTS adds `sfp-thermal` (8 module sensors, critical 110 °C).
- On-die meter (switch-SDK `swcore_rtl9300.h` layout; the U-Boot-header addresses are 8 bytes off):
  - **Off at power-on**: `CTRL_2.TM_ENABLE` (`0xBB000068` bit 16) = 0; `RESULT_0` holds a reset value with `TEMP_VALID` clear. Do not read it as a temperature.
  - Enable (as OpenWrt's `rtl9300_thermal_init`): `CTRL_1` (`0xBB000064`) bits 31:16 `SAMPLE_DLY` = `0x0800`; `CTRL_2` bit 16 = 1. RMW; no flash involved.
  - Read `RESULT_0` (`0xBB00006C`): `TEMP_VALID` = bit 24, `TEMP_OUT` = bits 23:16. `RESULT_1` (`0x70`): `TEMP_MAX` 14:8, `TEMP_MIN` 6:0, latched since enable.
  - **Conversion: °C = 1.29 × `TEMP_OUT` − 10** (Realtek SDK 3.6.9 `dal_longan_switch_thermalTemp_get`, ST5008F `core`: `TM_ENABLE` = 1, 10 ms, `TEMP_OUT × 129 − 1000` in 0.01 °C). No Realtek datasheet documents the meter; the SDK is the only Realtek source, so it is used everywhere (#13): DT `coefficients = <1290 (-10000)>` (mainline DTS; OpenWrt `rtl930x.dtsi` via the 6.18 tree patch), U-Boot `rtk temp` (prints raw too), selftest. Upstream OpenWrt reads raw as °C (`<1000 0>`): its 105 °C trip fires at ~125 °C real.
  - Readings below dated before 2026-10-13 are raw `TEMP_OUT` (raw 73 = 84.2 °C).
  - No vendor over-temperature handling in either firmware (diag CLI only).
  - U-Boot one-liner (RMW values from a stock boot): `mw.l 0xBB000064 0x08000007; mw.l 0xBB000068 0x00034cd7; md.l 0xBB00006C 2`.
- 2026-10-08, heatsink off, idle at U-Boot after `rtk network on`, one laser on, ~7 min after power-on: **73 °C** steady (3 reads); min/max since enable 55/73. Not yet checked against an external probe.
- Flash OpenWrt, `./dev.py switch-check` (raw kernel values: SoC zone = `TEMP_OUT` as °C, see above; SFP = module DDM):

| Unit | When | SoC raw | SFP modules °C |
|---|---|---|---|
| sw1 (in service, ~2 h up) | 2026-10-12T13:58+11:00 | 64 | 43.8-70.0 (~70 = the two AQR113C) |
| sw2 (bench, 4 min after power-up) | 2026-10-12T15:57+11:00 | 45 | 26.9-56.0 (56.0 / PHY 56.6 = AQR113C cage 2) |

## SFP lasers are OFF in stock U-Boot (root cause of "no 10G in U-Boot")

- PCA9534 power-on: all pins input (reg3 = `0xff`) → tx-disable pulled high → all 8 lasers off.
- U-Boot never drives it. Its `SFP insert init` stage (`FUN_83f212b8`) only configures GPIO0-7 (MOD-DEF0) as inputs. The EEPROM/media/`tx dis set` strings in the loader are unreferenced (Linux-only code).
- No TP-Link laser command exists in the loader; none is needed.
- Lasers off looks like: switch RX sees far-end light (sds2 page5 reg0 = `0x100D`), far end sees nothing; MIB TX = 0; `tftpboot` → `Loading: *T T` timeouts.

### Method A (use this): native `rtk i2c` device 8

```
rtk network on                 # first: registers I2C devices 0-8 (dev 0-7 = SFP EEPROMs, dev 8 = PCA9534)
rtk i2c write 8 1 0xfe         # output reg; bit N=1 keeps cage N+1 laser off; 0xfe = cage 1 only
rtk i2c write 8 3 0            # config reg: all pins output
rtk i2c read 8 1               # readback
```

- PCA9534 regs: 0 input, 1 output, 2 polarity, 3 config (1 = input). Power-on `0xff/0xff/0x00/0xff`.
- `rtk i2c read 0 0` / `read 1 0` = `0x3` (real SFP EEPROM byte 0). `rtk i2c read 9 1` → `FAIL (61455)` (`0xf00f`, no device 9).
- `rtk i2c init sw 5 0 22 0 23 8 0x38 1 0 0` + device 5 also works; device 8 makes it unnecessary.
- PCA9534 state survives warm `reset`, not a power cycle.
- Env macro (`setenv` has a 16-arg limit, so split): `setenv laser1 rtk i2c write 8 1 0xfe`; `setenv laser2 rtk i2c write 8 3 0`; `setenv laser run laser1 laser2`; `run laser`. Not saved (`saveenv` = flash write).

### Method B: GPIO bit-bang with `md.l`/`mw.l`

- Pure MMIO, works with no SDK init. Script: [../scripts/st1008_pca9534.py](../scripts/st1008_pca9534.py) (`probe|read|enable-tx --out 0xNN`, ~40 s per enable, ACK-checked).
- RTL9300 GPIO block `0xb8003300` (OpenWrt `gpio0`, `ranges 0x18000000`): `+0x00` pin enable (`0x00ffffff`; SDK: no name), `+0x08` `PABCD_DIR` (1 = out), `+0x0C` `PABCD_DAT`, `+0x10` `PABCD_ISR`, `+0x14/+0x18` `PAB_IMR` / `PCD_IMR`, `+0x38` `PABCD_C0_IER`. Bit n = GPIO n.
- Live at prompt: DIR `0x00e00000` (GPIO21/22/23 out), DAT `0x00ec00c4` (21/22/23 high; bits 0/1 low = cages 1/2 present; bit 17 low = mode switch M1). Keep GPIO21 out+high in every write.
- Open-drain emulation (board pull-ups): line low = DIR bit set with DAT bit 0; line high = DIR bit clear. Clear DAT bits 22/23 once; then each edge is one DIR write: both released `0x00200000`, SDA low `0x00a00000`, SCL low `0x00600000`, both low `0x00e00000`. Sample SDA = `md.l 0xb800330c 1` (`PABCD_DAT`) bit 23.
- I2C framing: START = SDA low, SCL low; bit = set SDA, SCL high, SCL low; ACK = release SDA, SCL high, sample, SCL low; STOP = SDA low, SCL high, SDA high. Write `0x70`, reg, data. Up to 6 `mw.l` per U-Boot line (joined by `;`) worked.
- Writing reg1 = `0x00`, reg3 = `0x00` lights all 8 lasers (cage-loop hazard below).

## Link and traffic checks

- **Use MIB counters.** `md.l 0xBB000700 8` (port 0), `md.l 0xBB000F00 8` (port 8). General formula (OpenWrt `stats.c`): `addr = 0x0664 + (port+1)*256 - 4 - offset`, base `0xBB000000`. Port 0: TX ucast `0xBB000708`, RX ucast `0xBB00070C`, TX mcast `0xBB000710`, TX bcast `0xBB000718`.
- `rtk sdsreg get 0 <sds> 1 30` (block-lock, low 9 bits `0x1ff`) is **not** a usable link indicator here: it read `0x0000`/`0x0100` while millions of frames flowed.
- `MAC_LINK_STS` `0xBB00CB10` reflects force-mode bits, not real link.
- RX light: `rtk sdsreg get 0 <sds> 5 0`, bit `0x1000` set = signal detect (lit `0x100D`, dark `0x000C`).
- Our U-Boot `rtk port` / `rtk sds status`: PCS link (10GR block lock, 1G BMSR), MAC link + speed (`0xcb18`). Cage 1 on the house fibre reads `pcs up, mac up 10G` after our `rtk network on` (2026-10-11, #51).
- SerDes mode for SGMII / 100BX / 1000BX / 2500BX / 10GBASE-R is forced inside the SerDes: page `0x1f` (WDIG) reg 9, `FRC_SDS_MD_ON` bit 6, mode bits 11:7. The MAC-side `SDS_MODE_SEL` (`0x194/0x2a0/0x2a4/0x198`) then stays `0x1f` ("off"); only XSGMII/USXGMII/QSGMII are MAC-driven. All 8 cages read `0x1a` (10GBASE-R) after stock `rtk network on` (2026-10-11, #42).
- Open (#44): with the stock network on and cage 1 lit, `MAC_LINK_STS 0xcb10` showed cage 2 "mac up" (laser off) and cage 1 "mac down" (2026-10-10/11).
- Port counters (#94): `/proc/net/dev` (`get_stats64`) of a DSA port = the switch hardware MIB, CPU path included. sw1 lan5 2026-10-12T14:51+11:00: rx 25,320,515,134 B / 31,444,618 pkts = MIB `rx_PktsFlexibleOctetsSet0`; tx likewise. Read with `./dev.py switch-vlan stats --ports P --ip A` (read-only).

## Watchdog

Stalls and hung reboots end in a reset, every image from rc6v (#237). Check a unit: `./dev.py stall-check --ip IP`.

- SoC WDT `realtek-otto-watchdog`: kept running from U-Boot, max 29 s (300-24), fed by procd every 5 s. Phase 1 IRQ -> panic governor, phase 2 = reset; pretimeout is 0 (1 tick, ~1.75 s), the S11 script that sets 5 s is a no-op (#238).
- Panics: `kernel.panic=3` (OpenWrt `10-default.conf`), `PANIC_ON_OOPS=y`.
- `/etc/sysctl.d/11-st1008f-panic.conf` (from `openwrt/linkcheck/files`, applied by `/etc/init.d/sysctl` at S11, so not during preinit):
  - `kernel.panic_on_rcu_stall=1`: an RCU stall (stall timeout 60 s, `RCU_CPU_STALL_TIMEOUT`) panics. #237 livelock: first stall report at 137 s uptime.
  - `kernel.hung_task_panic=1`, `hung_task_timeout_secs=120`, `hung_task_check_interval_secs=10` (detects at 120-130 s; the default scan interval = timeout gives up to 240 s). Needs `CONFIG_DETECT_HUNG_TASK=y` (OpenWrt `KERNEL_DETECT_HUNG_TASK`, `build_openwrt.py` STALL_CFG; the build fails without it).
  - Timeout basis: a task is "hung" only after 120 s in D state without one context switch. Longest legitimate wait on this box = a lock waiter behind one 64 KiB erase (W25Q256 tBE2 max 2 s; `mtd`, JFFS2 GC and sysupgrade erase one block per call). The first-boot overlay erase (up to ~59 blocks) runs in preinit, before the sysctl applies. 120 s (kernel default, owner pick 2026-12-12) is 60x that, for lock chains.
- Reboot deadline, userspace: `/etc/init.d/st1008f-shutdown-wdt` (K00, first K script) calls `ubus call system watchdog '{"timeout": 23, "stop": true}'`: procd pings once, then closes `/dev/watchdog` without the magic close; the WDT keeps running unfed.
  - 23 s: `timeleft` 22 right after the stop; phase 1 (panic) 23.0 s after the hook, reset ~25 s after `- shutdown -` (sw2 test below). Basis: last 100 shutdowns in the console log (`- shutdown -` -> `reboot: Restarting system`, `scripts/console_stats.py shutdown`, 2026-12-12): median 9.9 s, max 16.8 s; 1.25 x 16.8 = 21 s <= phase 1. Older debug kernels with an IRQ-warning flood on the console took up to 31.9 s; such a shutdown now ends by the WDT.
  - Sysupgrade does not run K scripts (procd hands the WDT fd to `upgraded`, which feeds it during the flash write).
- Reboot deadline, kernel: DT bootargs `watchdog.stop_on_reboot=0` (mainline DTS). The driver asks the core to stop the WDT in the reboot notifier, before `device_shutdown`; with 0 the WDT keeps running through `kernel_restart`, so a hang there resets too. `halt`/`poweroff` therefore reset the unit 23 s later.
- Reboot-to-network after any of these: the normal power-up chain (stock U-Boot -> ours -> A/B slot); a panic or WDT reset in a confirmed boot keeps the same slot.
- A test panic or WDT reset makes the next boot's gates report ERROR (`Last: panic`, `lastreset=panic`, black-box line), as intended; one clean `reboot` clears them.

### Tests rc6v sw2 2026-12-12

- 2026-12-12T20:58-21:02+11:00, slot a, `./dev.py stall-reboot-test`.
- sysrq panic (`echo c > /proc/sysrq-trigger`, uptime 67 s): `Kernel panic` -> `Rebooting in 3 seconds` -> stock banner 5.25 s after the panic line; back on ssh, same slot a, `lastreset=panic`, black-box `sysrq triggered crash`.
- Hung shutdown (temp K02/K03 ignoring SIGTERM, procd kills each after 15 + 10 s): hook line 0.07 s after `- shutdown -` (`reset in 22 s`), `phase 1 timeout` -> `Kernel panic - not syncing: watchdog pretimeout event` 23.0 s after the hook, stock banner 25.4 s after `- shutdown -`, no `reboot: Restarting system`. Without the hook this shutdown runs ~60 s. U-Boot `Last: panic ... "watchdog pretimeout event"`. Test K scripts removed after the boot. The script's verdict was FAIL from a parser bug (hook line in the same read as the shutdown line was dropped; fixed), the console log above is the result.
  - The panic from the pretimeout IRQ prints `WARNING: kernel/smp.c:951 smp_call_function_many_cond` (vpanic stops the other CPU from IRQ context); reset not affected.
- Normal `reboot` with the hook: `- shutdown -` -> `reboot: Restarting system` 11.3 s, no WDT.
- After a clean reboot: `check-log` CLEAN, `check-runtime-log` CLEAN, `switch-check` PASS, `stall-check` PASS, STP 2, sw2-lan7 blocking.

## Hazards

- **Cage loop.** Cages 1 and 2 both cabled to the same LAN switch + both lasers on + `rtk network on` → the U-Boot SDK forwards front↔front → broadcast storm (TX mcast 39M in ~1 min). Break with `rtk port disable 8`. Light one cage only. OpenWrt initramfs lights all lasers and bridges all ports with no STP → unplug the second fiber before `bootm`.
  - OpenWrt 25.12.4 default config (bridge `switch`, lan1-8, no STP), cages 1/2/8 to one LAN switch, 2026-10-10: host bcast+mcast 5 → 13,354 pps ~80 s after forwarding (slow ramp); at 253 s `rtl838x-eth eth0: Ring contention` ×3, then the switch hangs (#19).
  - Bridge STP from first boot (set before netifd) blocks it: lan2 → blocking 1.5 s after up (own BPDU looped via lan1); bridge is root, the house switch sends no BPDUs; 10 min at 2-8 pps, 0 `Ring contention` (#19).
  - Flash OpenWrt (STP saved) at power-up, 2026-10-11: lan2 listening 28.7 s → blocking 30.1 s, lan1 forwarding 44.0 s; no port forwarded before STP decided; steady state lan2 blocking (#43).
  - Managed ST5008F firmware turns a port's laser off on admin-down and all lasers off before reboot; OpenWrt and ours do neither ([MANAGED-FEATURES.md](MANAGED-FEATURES.md), #19).
- **Storms 2026-10-12 14:33-15:07+11:00 (#100): a second sw1 ↔ Ubiquiti path, not sw2.** storm-watch (host enp7s0) saw bcast+mcast bursts (6-431 kpps, ~1 s, every ~103 s from 14:39:53) and killed sw2's relay 4 times.
  - sw1 lan3: FS SFP-10GSR-85 sn F2130412904 inserted 14:17:19, 10G link 14:28:53-15:08:36, again from 15:12:05. MAC behind lan3 = `80:2a:a8:9c:da:d8` (Ubiquiti OUI); `80:2a:a8:9c:da:d9` (same device) is learned on lan1. So sw1 reaches that switch twice.
  - sw1 bridge (`./dev.py switch-vlan stp`): sw1 is root (`7fff.16b046e90dc0`), designated + forwarding on lan1 and lan3; forward_delay 2 s, max_age 10 s, hello 1 s (below 802.1D minimums). Blocking is left to the Ubiquiti side.
  - Bursts only while lan3 had its first link; storm-watch also killed sw2 at 15:07:24 while lan3 was still up.
  - sw2 ruled out, one variable at a time, 4 min each, no burst (2026-10-12T15:13-15:45+11:00): sw2 off; sw2 at the stock prompt / our U-Boot / RAM OpenWrt 6.18 with host enp6s0f1 down; RAM OpenWrt with enp6s0f1 up (AQR113C linked 1G); mainline next + nat-bench setup; one nic-bench pass.
  - No burst since 15:08, so no capture yet (`tcpdump -i enp7s0 'broadcast or multicast'` armed during the tests).
- **Copper modules ignore TX-disable** (GLC-T, AQR113C): "one lit cage" does not isolate them. Stock `rtk network on` forwards front↔front, so a copper cage to the LAN + cage 1 = loop until our U-Boot isolates. Guard (#100): `ramload` admin-disables every other cage port right after stock network on; ours (`board_late_init`) isolates cages to the CPU, then re-enables them. Run on sw2 2026-10-12T15:17-15:31+11:00 with no burst.
- **Pre-bring-up link/loop check (#97).** Run before any multi-cage bring-up; `ramload` runs it before every OpenWrt boot and refuses MULTI/LOOP (`--no-linkcheck` skips).
  - U-Boot `rtk linkcheck` (`./dev.py linkcheck [--boot]`): all lasers off → per fitted cage DDM RX (live ≥ 5 µW, -23 dBm), soft RX_LOS (A2 110 bit 1), MAC link (our `rtk network on` media per cage, so 1G fibre without DDM links too), copper PHY BMSR (unreadable copper = live: TX-disable ignored). Then one laser at a time: RX rising on another cage = passive cage cable. Then per live cage one broadcast (ethertype 0x88b5) out that cage, 10 ms: seen on another cage = loop through the far network. Verdict OK (≤ 1 live) / MULTI (> 1: STP needed) / LOOP; exit 0/3/4. No RX_LOS pin is wired on this board.
  - sw2 2026-10-12T14:42+11:00: cage 1 live (RX 581 µW, MAC up), cages 3-8 dark, GLC-T PHY down, no loop → OK, 9.3 s.
  - Linux: `st1008f-linkcheck` (init S19, before netifd S20) in every local image (`openwrt/linkcheck/files`): per lanN `ethtool -m` hex dump (OpenWrt's ethtool has no decoder) → A2 RX power + soft RX_LOS, carrier; copper modules count live (PHY not up yet). > 1 live and a bridge with STP off → STP on in uci (committed, logged). No frame probe in Linux. sw2 RAM boot 2026-10-12T14:48+11:00: lan1 RX 581 µW live, lan6 GLC-T live (copper) → MULTI → STP turned on before netifd.
- **GPIO/I2C before SDK init hangs the console.** `rtk pinGet`, `rtk i2c init sw`, `rtk i2c read` wedge U-Boot (power cycle needed) only if run before `rtk network on`. After it they work. Same for `rtk comboport copper|fiber` (#34).
- **`rtk network on` twice in one boot is unreliable.** One second run returned `0xf030` and then the console went dead (power cycle); another second run returned normally. Run it once per boot.
- `rtk 10g <port> <media>` before `rtk network on` → `0xf002` (unit not initialised).
- Stock `rtk network on` always ends `Err:0xf030:FAIL (0xf030)`: `phy_enable_set` returns `RT_ERR_PORT_NOT_SUPPORTED` for every PHY-less port; the loop ignores it. Benign. Our U-Boot does not print it: it ends `rtk: network on done (N ms)`.
- `rtk boardid <id>`, `rtk boardmodel <str>`, `rtk comboport` are setters, not queries.
- Flash-writing commands: `saveenv`, `savesys`, `setsys`, `upgrade *`, `*force`, `flerase`, `sf write/erase/update`, `erase`. Never used here.
- Old `rtk i2c init sw 0 0 8 0 0 ...` "SFP EEPROM reads = 0x0" bit-banged GPIO8/GPIO0 (MOD-DEF0) — wrong pins. Use devices 0-7.

## Prior art

- OpenWrt's TL-ST1008F v2 install note ("serial transfer only") is wrong: [FIRMWARE-ANALYSIS.md § Official sources](FIRMWARE-ANALYSIS.md#official-sources).
- NicGiga S100-0800S-M (same `RTL9303_8XGE`, DTS derived from the ST1008F v2): OpenWrt install RAM-boots via plain `tftpboot`/`bootm` from vendor U-Boot. This unit needs `rtk network on` first (bare `tftpboot` resets the board: `No ethernet found`) and the laser enable.
- olliver's `realtek_sdk` (GitLab) builds this U-Boot family in Docker and has a `tplink_maple` branch (TP-Link ST-series).

## Cabling 2026-12-11 (sw2 lan2/lan4 assemblies swapped)
- Map and fault: awto-terminal `network/st1008f-cabling.md` (live map 2026-12-11). Island (sw1, sw2, woomera, US-48) has no house path: GLC-T in sw2-lan4 gets no RX (#73).

## Jumbo frames (#229)
- Measured 2026-12-11, sw2 (7.4-rc6 image, bridge `switch`, runtime `ip link set` only, restored after), peer selwyn enp7s0 (10G, max MTU 9600) on sw2 lan8. One peer host; follow-up with more hosts below.
- Linux limits: `ip -d link` maxmtu lan1..lan8 12258, eth0 12262 (CPU port, MTU+4 DSA tag), minmtu 68. Default 1500 (lanes), eth0 1504.
- ASIC registers (`devmem`, phys `0x1b000000` + offset):
  - Front port `MAC_L2_PORT_MAX_LEN_CTRL` = `0x326c + port*0x40`, fields 27:14 (10/100M) and 13:0 (1G+), both set to MTU+26 (1526 at default). Port 27 = lan8; ports 0/8/16/20/24-26 front, 1-7 etc. read 0 (unused).
  - CPU port 28 same register, MTU+30 (set from eth0 MTU+4).
  - `MAC_L2_CPU_MAX_LEN_CTRL` `0xa3a0` 13:0: 1530 at default, tracks the largest MTU + 30 (0x3000 = 12288 at lan8 12258).
- `ip link set lanN mtu M` rewrites that port's max length, raises eth0 MTU and CPU max length together (DSA path, no new patch needed). Log line: "changing the MTU may have unexpected effects under high receive load".
- Results (CPU path, ICMP DF to the `switch` SVI, SVI MTU raised to match):
  - lan8 9000, host 9000: `ping -M do -s 8972` 3/3 ok; lan8 12258, host 9600: `-s 9572` 3/3 ok; `-s 9573` refused locally by host.
  - Control, lan8 left 1500, host 9000: 1472-byte ok, 4000-byte 0/3, `ParserErrors` and `rx_MacDiscards` rise 1:1 per dropped frame (cause of the #229 symptom: oversize frames die at the ingress port parser, no ICMP, no PMTUD).
  - Host MTU change on enp7s0 flaps the 10G link for ~1-2 s each time (selwyn side).
- U-Boot: `rtl930x_eth.c` sets CPU max length 1600 (BUF_SIZE 1664, one frame per descriptor) on purpose; no jumbo in U-Boot, no twin needed.
- Not covered: flow-control thresholds (#82), woomera (powered off / lan6 no carrier 2026-12-11), SG108E (not touched).

### Follow-up 2026-12-11 (`scripts/jumbo_test.py`, sw2 7.4-rc6 slot b, runtime changes only, all restored)
- Host NIC max MTU (`ip -d link` maxmtu), read 2026-12-11:

| Host NIC | Driver | Max MTU | Limit |
|---|---|---|---|
| selwyn enp7s0 (10G, sw2-lan8) | mlx4_en | 9600 | driver |
| selwyn enp5s0 (1G) | r8169 | 16362 | driver |
| selwyn enp6s0 (generator, read only) | r8169 | 16362 | driver |
| lizard eno1 (1G, house LAN) | e1000e | 9000 | driver |
| woomera enp0s1 / enp0s2 | not read | unknown | host down: .40 and .41 no reply, sw2-lan6 no carrier |

- Only the path limits: selwyn enp5s0 <-> lizard `ping -M do -s 8972` 3/3 ok across the house LAN with sw2 not involved, so lizard + house switches pass 9000 end to end between those two.
- (a) L2 forward, lan8 -> lan1 (both ports + SVI + hosts 9000, ARP pinned permanent so replies cannot use enp5s0):
  - selwyn -> sw2 SVI over lan8 only: 8972 ok.
  - selwyn -> lizard (bridge lan8 -> lan1 -> house): 8972 and 4000 fail, 1472 ok. sw2 SVI -> lizard (CPU TX out lan1): 2000 fails, 1472 ok. No iperf3 run (no 9000 path). lizard `tcpdump icmp >1500` saw nothing; lizard rx_long_length_errors 0.
  - Loss is beyond lan8 ingress: either sw2-lan1 egress (1G GLC-T, 1000BASE-X patch) or the unmanaged hop between lan1 and the house LAN (SG108E inferred, not touched). Not isolated; `ethtool -S lan1` tx counters did not move per frame (polled), no evidence.
  - 10G <-> 10G forward between two jumbo ports not tested: woomera down; other 10G cages go to sw1 (not touched).
- (b) L3, selwyn enp7s0 one-armed on lan8 (VLAN 991/992 netns, `nat_bench` machinery with enp7s0, not the generator NIC), 9000 on lan8/switch/switch.99x/subifs, iperf3 -P4 -t10 once each (no busy-host warning):

| Path | `ping -M do -s 8972` | iperf3 |
|---|---|---|
| route, CPU path (l3_onlink=0) | ok | 284 Mbit/s, retrans 97, cpu0 softirq 95 % |
| route, ASIC (l3_onlink=1, `/32` host row installed `fwd`) | fail | 0 Mbit/s (SYN passes, data dies), retrans 8 |

  - ASIC L3 drops frames over its egress interface MTU (all egress ifaces share 1536 B, ROUTING-OFFLOAD.md): routed jumbo needs the CPU path.
  - Routed natlan -> lizard (1G house path): 8972/4000 fail (same lan1 limit as (a)), 1472 ok; no iperf3.
  - No 1500 control run in this session (comparison: docs/NAT.md rows).
  - Host parent MTU change flaps enp7s0 and the VLAN subifs lose their routes: set the parent MTU before `nat_bench setup`.
- (c) uci `option mtu '9000'` in `config device 'lan8_dev'` + `/etc/init.d/network restart`: persists. lan8 runtime MTU 9000, eth0 9004, lan8 port register `0x08D0A342`, CPU max len `0x2346`. Deleting the option + restart returns lan8 to 1500, eth0 1504, registers to stock. `network restart` takes ~19-25 s until ssh answers (port flaps + STP). Bridge `switch` and `switch.1` do not follow (stay 1500): SVI MTU needs its own `option mtu` on those devices.
- (d) Mismatch, host 9000 / lan8 1500: 3 x 4000 B DF ping to SVI: 0/3, lan8 `ParserErrors` +3 and `rx_MacDiscards` +3, no ICMP back, same 1:1 as the first run. 1472 B control ok.
- Restoration confirmed 2026-12-11T22:15: selwyn enp7s0, enp5s0, lizard eno1, sw2 lan1/lan8/switch/switch.1 all 1500, eth0 1504, port registers stock `0x017D85F6`, CPU max len `0x5FA`, uci has no mtu option, permanent neighbour pins removed.
- Policy (owner 2026-12-11): no NAT with jumbo, never tested or used. Jumbo only on host-to-host L2 paths where every hop is verified (`ping -M do -s <MTU-28>` both ways); routed paths at 1500 (ASIC L3 drops, CPU path slower at 9000 here).
