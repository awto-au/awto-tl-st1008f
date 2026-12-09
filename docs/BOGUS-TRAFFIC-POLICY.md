# Bogus-traffic policy set in the ASIC (#209)

Review of what is not legitimate to leave the LAN via NAT / routing, and what the chip can drop today.
Source: repo review + live register read 2026-12-09 (sw2, flash rc6i, 7.4-rc6, `scripts/policy_regs.py`, log `tmp/logs/policy_regs.log`); action codes from the GPL SDK dal sources (DMS-1250 3.6.9, `dal_longan_l3.c`, `dal_longan_ipmcast.c`, `dal_longan_trap.c`, `dal_longan_sec.c`). "inferred" = reading only.

## Chip facts that bound the design
- L3 exception controls: `L3_IPUC_ROUTE_CTRL` 0xAB4C, `L3_IP6UC_ROUTE_CTRL` 0xAB50, `L3_IPMC_ROUTE_CTRL` 0xAB54, `L3_IP6MC_ROUTE_CTRL` 0xAB58, `L3_IP_ROUTE_CTRL` 0xAB44 (DATASHEET-AUDIT.md:73, #39).
  - Fields in repo (`scripts/sw_defaults_gen.py:203-231`): `DMAC_MISMATCH_ACT`, `ZERO_SIP_ACT`, `BAD_SIP_ACT`, `HDR_OPT_ACT`, `HBH_ERR_ACT`, `HBH_ACT`, `HDR_ROUTE_ACT`, `IP_HDR_ERR_ACT`, `IP6_HDR_ERR_ACT`.
  - Our driver patches never write these registers; the live values below are chip/OpenWrt defaults, so 127/8 and ::1 drop is `BAD_DIP_ACT` = 0 (check h).
  - Full field lists: `scripts/sdk_regdump.py '^L3_IP'`. Raw action code = index into the SDK array of that field.
  - Unicast fields: `BAD_SIP/BAD_DIP/ZERO_SIP/MTU_FAIL/TTL_FAIL/HL_FAIL` (UC v4 and v6), `DMAC_BC/DMAC_MC/HDR_OPT` (UC v4 only), `DMAC_MISMATCH/HBH/HBH_ERR/HDR_ROUTE` (UC v6 only), `PKT_TO_CPU_TARGET`, `GLB_EN`.
  - `0xAB44` also has `NONIP_ACT`, `NH_AGE_OUT_ACT`, `URPF_BASE_SEL`.

### Action codes (SDK arrays; code = list index)
- Plain UC (`BAD_SIP`, `BAD_DIP`, `ZERO_SIP`, `MTU_FAIL`, `TTL_FAIL`, `HL_FAIL`, `NONIP`): 0 drop, 1 trap, 2 trap-master.
- `DMAC_BC`: 0 drop, 1 trap, 2 trap-master, 3 forward (bridge). `DMAC_MC`, UC6 `DMAC_MISMATCH`: 0 drop, 1 trap, 2 trap-master, 3 forward (bridge), 4 copy, 5 copy-master.
- `HDR_OPT`, `HBH`, `HBH_ERR`, `HDR_ROUTE`, `URPF_FAIL`: 0 drop, 1 trap, 2 forward (route), 3 copy+route, 4 trap-master, 5 copy-master+route.
- `IP_HDR_ERR`, `IP6_HDR_ERR`: 0 drop (multicast stays MAC-bridged), 1 trap, 2 trap-master, 3 forward (multicast bridged, unicast dropped).
- `NH_AGE_OUT`: 0 drop, 1 trap, 2 trap-master, 3 flood, 4 flood+copy, 5 flood+copy-master.
- MC regs (`BAD_SIP`, `ZERO_SIP`, `DMAC_MISMATCH`): 0 hard-drop, 1 trap+bridge, 2 trap-master+bridge, 3 drop (bridge only). MC `HDR_OPT/HBH/HBH_ERR/HDR_ROUTE`: 0 hard-drop, 1 trap+bridge, 2 forward (route+bridge), 3 copy+route+bridge, 4 trap-master+bridge, 5 copy-master+route+bridge, 6 drop (bridge only). MC `MTU/TTL/HL_FAIL`, `LU_MIS`: 0 drop, 1 trap, 2 trap-master.
- RMA (2 bits per address): 0 forward, 1 drop, 2 trap, 3 trap-master.
- ATK: `ATK_PRVNT_CTRL` bit = check on; `ATK_PRVNT_ACT` bit: 0 drop, 1 trap; `ATK_PRVNT_PORT_EN` bit N = switch port N (`lanN` -> p0, p8, p16, p20, p24, p25, p26, p27 on sw2, `phys_port_name`).

### Live values (sw2, 2026-12-09, flash rc6i, defaults)
- `L3_IPUC_ROUTE_CTRL` 0xAB4C = `0x00022001`: GLB_EN 1; BAD_SIP, BAD_DIP, ZERO_SIP, DMAC_BC, DMAC_MC, MTU_FAIL = drop; TTL_FAIL = trap; HDR_OPT = forward (route); target local.
- `L3_IP6UC_ROUTE_CTRL` 0xAB50 = `0x00214581`: GLB_EN 1; BAD_SIP, BAD_DIP, ZERO_SIP, MTU_FAIL = drop; HL_FAIL, HBH, HDR_ROUTE = trap; HBH_ERR = forward (route); DMAC_MISMATCH = 3 forward (bridge).
- `L3_IP_ROUTE_CTRL` 0xAB44 = `0x00000130`: IP_HDR_ERR 0 and IP6_HDR_ERR 0 = drop (multicast bridged); NONIP = trap; NH_AGE_OUT = flood; URPF_BASE_SEL 0.
- `L3_IPMC_ROUTE_CTRL` 0xAB54 = `0x00000501`: GLB_EN 1, SRC_VLAN_FLTR_EN 1; BAD_SIP, ZERO_SIP, DMAC_MISMATCH = hard-drop; LU_MIS, TTL_FAIL, MTU_FAIL = drop; HDR_OPT = forward (route+bridge).
- `L3_IP6MC_ROUTE_CTRL` 0xAB58 = `0x00012881`: GLB_EN 1, SRC_VLAN_FLTR_EN 1; BAD_SIP, ZERO_SIP, DMAC_MISMATCH = hard-drop; HDR_ROUTE, HBH = trap+bridge; HBH_ERR = forward (route+bridge); LU_MIS, HL_FAIL, MTU_FAIL = drop.
- `L3_PORT_IP_ROUTE_CTRL` 0xAB7C and `L3_PORT_IP6_ROUTE_CTRL` 0xABF0 = 0 (uRPF off; fail action field 0 = drop).
- `ATK_PRVNT_PORT_EN` 0xA1A8, `_CTRL` 0xA1AC, `_ACT` 0xA1B0, `_STS` 0xA1C4, `_ARP_INVLD_PORT_ACT` 0xA1C8 = 0 (all checks off, no port enabled). Thresholds nonzero: `_IPV6_CTRL` FRAG_LEN_MIN 1240, `_ICMP_CTRL` PKT_LEN_MAX 512, `_TCP_CTRL` HDR_LEN_MIN 20, `_SMURF_CTRL` NETMASK 0 (SMURF needs the netmask set).
- `RMA_CTRL_0..2` 0x9E60/64/68 = `0xFFFFFFEC`, `0xFFFFFFFF`, `0xFFFFFFFF`: 01-80-C2-00-00-01..2F all 3 trap-master, except ...02 (LACP) = 2 trap. Nothing forwarded or dropped by default; 00 (BPDU) is separate (`RMA_PORT_BPDU_CTRL`).
- Per-reason drop counters: `scripts/drop_counters.py` (85 global read-clear counters at 0x1B00B5B8). Not per class.
  - Relevant: 1 UC_RPF, 12 BPDU, 13 LACP, 14 LLDP, 15 EAPOL, 16 XX_RMA, 18 IP header error, 19 L3_BAD_IP, 20 DIP/DMAC mismatch, 21 IP option, 31/32 TTL fail, 37 ND, 38 IP_MC_RESERVED, 39 IP6_HBH, 48 ATTACK_PREVENT, 53 ACL_DROP, 60 STORM, 84 IP6 routing ext header.
- Trap-to-CPU reasons (`QM_RSN2CPUQID_CTRL_0..8`, REGISTERS.md:475-520) are a queue map, not a drop control.
- RMA (`RMA_CTRL_0..` 0x9E60): per-address forward/drop/trap for 01-80-C2-00-00-01..2F plus 4 user entries; ours sets none, chip default traps all.
- Storm control (STORM-PROTECTION.md, 300-26): rate limiter, not a class filter; BPDU/RMA/RTKPKT bypass on.
- Attack prevention: `ATK_PRVNT_PORT_EN` 0xA1A8, `ATK_PRVNT_CTRL` 0xA1AC, `ATK_PRVNT_STS` 0xA1C4; 19 checks (DA=SA, LAND, blat, POD, smurf, SYN+FIN, NULL, XMAS, IPV4_INVLD, ARP_INVLD, ...), per port, drop or trap; stock off, ours unused.
  - `PORT_EN` is a per-port bit; the check bits and drop/trap bit in `_CTRL`/`_ACT` are global. `IPV4_INVLD` and `ARP_INVLD` exist only in `_STS` (ARP action in `_ARP_INVLD_PORT_ACT`), no `_CTRL` bit.
  - Register write + readback + restore verified on sw2 lan1 (p0, no link): `PORT_EN` bit 0, `_CTRL` = 0xF01F (DA=SA, LAND, UDP/TCP blat, POD, NULL, XMAS, SYN+FIN, SYN+RST), `_ACT` 0 = drop; read back as written, originals restored identical (`policy_regs.py --atk-test 1`).
  - Hit test on a cabled port: see Hit tests below.
- uRPF: `L3_PORT_IP_ROUTE_CTRL` 0xAB7C, `L3_PORT_IP6_ROUTE_CTRL` 0xABF0, `URPF_BASE_SEL`; per port, fields `URPF_CHK_EN`, `URPF_CHK_MODE`, `URPF_DFLT_ROUTE_EN`, `URPF_FAIL_ACT`; all 0 live.
- Per-route HW counters `L3_ENTRY_COUNTER_CTRL` 0xAC64 / `_DATA` 0xAC74: 4 sets, 64-bit; unused.
- PIE / tc flower (ROUTING-OFFLOAD.md:127-198, 300-37):
  - Keys: control, basic, eth addrs, vlan, ipv4/ipv6 addrs, ports, tcp flags. No ICMP type/code, TTL/hop-limit, IP options, fragment flags, ranges.
  - Actions: drop, trap, redirect, mirred, vlan; `pass` and `goto` refused.
  - Capacity 1024 v4 / 512 v6 distinct /32 or /128 rules; rules per ingress port; lowest prio wins; trap works as a permit (100/100 with `nat_bench.py mode route`).
  - Hit counters via tc stats (hardware).
- NAT mode: `l3_default_v4` stays 0, the chip L3 forwards nothing, every packet reaches the CPU. The L3 exception controls still act on frames to the router MAC: measured, see Hit tests below.

## Hit tests (sw2, 2026-12-09, flash rc6i, kernel 7.4-rc6, default clocks, `scripts/policy_hit_test.py`, log `tmp/logs/policy_hit_test.log`)
- Bench: selwyn 10G NIC direct on sw2 lan8 (p27, 10000 Mb/s), `NAT_SW_PORT=lan8 nat_bench.py setup` + `mode route`; `l3_default_v4=0`, `l3_onlink=0` (CPU routes); fw4 forward rule accepts the test SVIs. Frames are raw AF_PACKET from netns natlan (VLAN 991) to the router MAC, routed to 10.99.2.2 in netns natwan (VLAN 992), where a second raw socket counts arrivals. nat_bench state torn down afterwards.
- Counters: `drop_counters.py` read-clear before each phase, one phase per case, 10 frames per class plus 10 control SYNs. 1 phase = 1 run, no repeats.

### ATK (open item 2, done)
- Set written on p27 only: `_CTRL` 0x7003 (DA=SA, LAND, NULL, XMAS, SYN+FIN), `_ACT` 0 (drop), `PORT_EN` 0x08000000. Read back as written; originals (all 0x0) restored and read back identical; `_STS` back to 0 after the run.
- ATK off (baseline and after restore): 10/10 of every class reach natwan, drop counters empty.
- ATK on, NULL and XMAS with TCP seq 0: LAND 0/10, SYN+FIN 0/10, NULL 0/10, XMAS 0/10 at natwan, control SYN 10/10. Drop counter 48 ATTACK_PREVENT = 40. `_STS` = 0x7002 (SYN_FIN, XMAS, NULL, LAND). `switch.991` rx +11 (10 control + sentinel).
- NULL and XMAS frames with TCP seq 1 are not matched (first run: 20/20 passed, counter 48 = 20, `_STS` 0x4002 = SYN_FIN + LAND). The chip's NULL/XMAS checks need seq 0 (classic scan signature), not the flags alone.
- DA=SA not hit-tested: a frame with SA = router MAC would move the router MAC in the FDB.
- Control SYN is never dropped; the checks cannot hit normal test traffic (iperf3 sets seq and ACK).

### L3 exception controls in NAT mode (open item 3, done)
- Yes, they act: with `l3_default_v4=0` the frames to the router MAC are dropped in hardware before the CPU (`switch.991` rx +11 per phase = 10 control + sentinel only).
- 10 frames each, TTL 64, TCP SYN, to the router MAC:
  - A DIP 127.0.0.2, SIP 10.99.1.2: 0 at natwan, reason 19 L3_BAD_IP = 10.
  - B SIP 127.0.0.1, DIP 10.99.2.2: 0 at natwan, reason 19 = 10.
  - C SIP 127.0.0.1, DIP 127.0.0.2: 0 at natwan, reason 19 = 10.
  - D bad IPv4 header checksum, valid addresses: 0 at natwan, reason 18 IP4_IP6_HEADER_ERROR = 10.
  - Control SYN: 10/10 at natwan in every phase, no drop reason.
- Result: `BAD_DIP`/`BAD_SIP` (0xAB4C, both 0 = drop live) and `IP_HDR_ERR` (0xAB44, 0 = drop) work on a NAT box with chip defaults; PIE is not needed for 127/8 as a source or destination.

## Installed first set (rc6j, #209)
- On-box tool `st1008f-policy` (`openwrt/linkcheck/files/usr/sbin/`, sh) + procd-less one-shot init `st1008f-policy` (START=30, after network): `apply` at every boot. No kernel change: registers via `devmem` (phys `0x1B000000` + reg, as `policy_regs.py`), PIE via `tc flower skip_sw`.
- State file `/etc/st1008f-policy.conf` (`<class>=on|off`, absent = on; in `sysupgrade` keep list). Log: `logread -e st1008f-policy`.
- Commands: `st1008f-policy list | apply | on <class>|all | off <class>|all`. Idempotent. `off` restores the saved original register value / deletes the tc rules; `all` skips chip-default classes.
- `list` columns: class, family, mechanism, state, in_hw, hits.

| Class | Mechanism | Written |
|---|---|---|
| `atk-land` | ATK reg | `ATK_PRVNT_CTRL` bit 1 |
| `atk-synfin` | ATK reg | bit 14 |
| `atk-null` | ATK reg | bit 12 (needs TCP seq 0) |
| `atk-xmas` | ATK reg | bit 13 (needs TCP seq 0) |
| `dst-0/8` | PIE | `tc flower skip_sw dst_ip 0.0.0.0/8 action drop`, pref 209, clsact ingress on lan1-lan8 |
| `dst-127/8`, `src-127/8`, `bad-ip-header` | chip default | nothing; `BAD_DIP_ACT`, `BAD_SIP_ACT` (0xAB4C), `IP_HDR_ERR_ACT` (0xAB44) pin-checked = 0 (drop) at boot and in `list`; a differing value logs a warning and shows `chip-default(DIFFERS)` |

- ATK set: `ATK_PRVNT_ACT` bits 0 (drop), `ATK_PRVNT_PORT_EN` = every front port (p0 p8 p16 p20 p24 p25 p26 p27, mask 0x0F110101). Other bits of the three registers are kept; originals saved on first touch in `/tmp/st1008f-policy/orig.*`.
- Not installed: DA=SA (moves the router MAC in the FDB when tested), smurf, blat, POD (untested), `HDR_OPT`, v6 classes.
- `hits`: ATK = `ATK_PRVNT_STS` bit of the class + drop reason 48 (shared by the four, global); PIE = tc hardware packet count summed over ports + rule count; chip-default = reason 19 (dst/src 127) or 18 (header), global. Reasons 18/19/48 are read-clear: the tool keeps a cumulative count since the boot-time `apply` (`/tmp/st1008f-policy/cnt.*`); `drop_counters.py` reads clear them too, so its reads and `list` split the counts.
- PIE budget used (decision P still open): 8 rules (one per ingress port), 8 of the 1024 v4 rule slots (0.8 %), 16 of 2048 entries if a v4 rule costs 2 (not verified; per-port vs global pool not tested).
- Tests that need a class open call `st1008f-policy off <class>` and restore it (`scripts/policy_ctl.py` `classes_off`): `l3_offload_h.py` (own 0/8 rule on lan8), `pie_capacity_probe.py`, `pie_order_probe.py`, `pie_trap_diag.py` (empty PIE). `nat_bench.py` modes and `l3_offload_ab.py` checks need no class open.
- Checked on sw2 (2026-12-09, rc6i + hand-copied files, then rc6j flash): `policy_hit_test.py atk-service` PASS (LAND, SYN+FIN, NULL, XMAS 0/10 at natwan, control SYN 10/10, reason 48 = 40, `_STS` 0x7002; `off atk-*` = 10/10 pass, registers 0); `dst0` PASS (0.0.0.1 0/10, control 10/10, rule hw_pkts 0 -> 10, reason 53 ACL_DROP = 10); `l3_offload_ab.py` checks a-f, i, j, k PASS; `l3_offload_h.py` check h PASS; `nat_bench` modes nat and route 113/120 Mbit/s with the set on vs 111/112 with `off all` (CPU stack, same run); software reboot: config `atk-null=off` persisted, others re-applied by the init; selftest PASS, `switch-check` rc 0.
- Unit test (no hardware): `scripts/test_policy.py`. Hit tests with the service on: `policy_hit_test.py atk-service`, `dst0` (below).

## IPv4 classes
Legend: HW = already in hardware.
- src 0.0.0.0/8: invalid. `ZERO_SIP_ACT` = 0 drop live on UC v4/v6 and MC. Not tested per frame.
- src 127/8, 224/4, 240/4, 255.255.255.255: martian source. `BAD_SIP_ACT` = 0 drop live (0xAB4C), so HW drops what the chip classes as a bad SIP; src 127.0.0.1 verified dropped (counter 19, NAT mode); 224/4, 240/4, 255.255.255.255 not tested per prefix. Test with `l3_offload_h.py`-style frames, else PIE.
- src RFC1918 / 100.64/10 from WAN: spoof. uRPF strict on the WAN port, or PIE on the WAN ingress port only (test LAN is 10.99.x).
- src 169.254/16: PIE rule. HW no.
- dst 127/8: `BAD_DIP_ACT` drop, chip default, HW yes (check h; also NAT mode, counter 19, Hit tests). Pin the register in the driver, add a counter.
- dst 0.0.0.0/8: not covered by `BAD_DIP_ACT` (0.0.0.1 forwarded 2/2). Trap row exists only while `l3_default_v4=1` (`otto_l3_martian_sync()`). Hardware drop works as a PIE rule `tc flower skip_sw dst_ip 0.0.0.0/8 action drop` per ingress port (#195, check h; [ROUTING-OFFLOAD.md](ROUTING-OFFLOAD.md)); not yet installed by default.
- dst 240/4, 255.255.255.255 in a unicast frame: not tested. Extend `l3_offload_h.py`.
- dst 169.254/16, RFC1918 toward WAN: ASIC cannot tell WAN from LAN except by ingress port; PIE per LAN port.
- dst 224/4 routed: MC routing not offloaded; rate cap only (storm MC 20000 pps). 224.0.0.0/24 must stay open for the CPU (IGMP, mDNS).
- dst 255.255.255.255 / directed broadcast: BC storm meter 10000 pps. DHCP discover must reach the CPU, so scope the rule by dst_mac = router MAC.
- TTL <= 1: do NOT drop; traceroute and ICMP time-exceeded need the CPU (trap).
- IP options: `HDR_OPT_ACT` = 2 live (forward, route), reason 21; set 0 (drop) for UC and MC (register write; tc cannot match options). Not applied.
- Malformed header: `IP_HDR_ERR_ACT` live = 0 (drop, multicast stays bridged); the SDK construct writes 3 (forward MC bridged, UC dropped), not what is live. Bad IPv4 header checksum to the router MAC: dropped, counter 18 (Hit tests).
- Fragments: legitimate, NAT handles them; do not drop generally.
- DMAC != router MAC: `DMAC_MISMATCH_ACT`, reason 20, HW yes.
- LAND, smurf, blat, POD, SYN+FIN, XMAS, NULL: set ATK checks to drop on WAN ports. LAND, SYN+FIN, NULL, XMAS verified in hardware (Hit tests); smurf, blat, POD not hit-tested. Highest value, lowest effort.

## IPv6 classes
v6 is routed, not NATed: the ASIC forwards it and nftables does not see it (ROUTING-OFFLOAD.md:129), so any bogus v6 not dropped is delivered. Live `L3_IP6UC_ROUTE_CTRL`: `DMAC_MISMATCH_ACT` = 3 (forward, bridge), `IP6_HDR_ERR_ACT` = 0 (drop).
- src ::: legal only in DAD (on-link, bridged). Drop when routed (dst_mac = router MAC).
- dst :: and ::1 src/dst: `BAD_DIP_ACT` drop for ::1 dst verified (check h); add :: and src tests.
- ::ffff:0:0/96, 2002::/16, fec0::/10: PIE drop, never on the wire / deprecated.
- 64:ff9b::/96: drop unless NAT64 is run; opt-out class.
- 100::/64: discard prefix; PIE dst drop.
- 2001:db8::/32 documentation: **conflict** — `nat_bench.py:70` `FAR6 = 2001:db8:22::5` is the v6 default-route test destination (`FAR4 198.51.100.5` for v4). Opt-out class.
- fe80::/10 routed off-link: kernel needs link-local for ND/RA, so only drop when dst_mac = router MAC; verify the kernel drops it anyway.
- fc00::/7 ULA leaving the WAN: scope by ingress port or WAN prefix; test LAN uses fd99:1::/fd99:2:: and must pass LAN to LAN.
- ff01::/16, ff02::/16 routed: PIE drop with dst_mac = router MAC; ND (ff02::1:ffxx) and MLD (ff02::16) stay on-link and open.
- hop limit <= 1: keep trap (ICMPv6 time exceeded).
- Hop-by-hop header: `HBH_ACT` = 1 trap live, `HBH_ERR_ACT` = 2 forward (UC6), same on MC6; set UC to 0 drop; keep MLD alive (MC6 stays trap+bridge).
- Routing header: field `HDR_ROUTE_ACT` exists on 0xAB50 (v6 UC) and 0xAB58 (v6 MC); live 1 trap (UC) and trap+bridge (MC); set UC to 0 drop, reason 84. Not applied.
- Rogue RA (LAN or WAN side): no chip mechanism (no ICMP type key); needs `FLOW_DISSECTOR_KEY_ICMP` in `otto_tc.c` or nftables on the CPU.
- ICMPv6 PMTUD (type 2), time exceeded (3), param problem (4), ND: must stay open (RFC 4890). No blanket `ip_proto icmpv6` drop; a per-type allow cannot be written without a `pass` action and the ICMP key.
- v6 PIE budget is 512; per-port installs multiply the set (rules attach per ingress port).

## L2 and other
- STP BPDU 01-80-C2-00-00-00: keep (kernel bridge STP; test image uses it).
- LACP ...02: drop if no LAG (we have none). LLDP ...0E: trap or drop (no lldpd on our images, inferred). EAPOL ...03: drop if unused. Other ...01..2F: per-address RMA table.
- RLDP/RLPP 0x8899: keep trapped (`RLDP_RLPP_CTRL` 0xA250, 300-26); loop detection depends on it.
- Non-IP frames to router MAC: chip drops (reason 17). Unknown-unicast flood: storm UC meter.

## Unused chip controls
- ATK checks, RMA table, uRPF, L3 exception action fields (UC/MC/v6), `L3_ENTRY_COUNTER_*`, PIE log counters (2048), per-protocol storm meters (DHCP 0x98A4, BPDU 0x9920, IGMP 0x999C, ARP 0x9A18), `QM_RSN2CPUQID` CPU queue limits, ACL policers.
- Missing in `otto_tc.c`: `pass`/`goto` actions (proposal ROUTING-OFFLOAD.md:197, untested); ICMP type/code, TTL, options, fragment keys, ranges.

## Per-class list, counters, opt-out (proposal)
- Follow the existing pattern: module parameters (300-17) + debugfs (`realtek_otto_l3/`, `rtl838x/storm`).
- One table in the driver (new `otto_policy.c`): name, family, mechanism, enable, installed, in_hw, counter source.
  - Register classes (exception controls, ATK, RMA, uRPF): enable flag plus saved original value, restored on disable.
  - PIE classes: driver-owned rules via the internal `otto_tc.c` path, not userspace `tc` (no prio collisions).
- Query: debugfs `policy`, one line per class: name, family, rule/register, in_hw, hits.
  - PIE hits: hardware rule counter. ATK: reason 48 plus `ATK_PRVNT_STS` (global / status only). L3 and RMA classes: global drop reasons, attributable only when one class is active (limitation).
- Switch: write `<class> 0|1` or `all 0|1` to the same file; boot state via module parameter. Disable deletes PIE rules or restores the register.
- Harness: helper in `scripts/nat_bench.py` reads the list, takes a "needs open" set, disables, logs it. `drop_counters.py` (`snap()`/`delta()`) tells policy drops from loss. Add "class counter moved" to `l3_offload_h.py`.
- Constraints: PIE drops come before the L3 lookup, so they win over 300-17 host rows (expected, not tested); v4 1024 / v6 512 budget needs owner decision P (ROUTING-OFFLOAD.md:171).

## Classes that must stay open for existing tests
- `nat_bench.py:64-70`: LAN 10.99.1.0/24, WAN 10.99.2.0/24 (RFC1918), v6 fd99:1::/fd99:2:: (ULA), `FAR4 198.51.100.5` (documentation), `FAR6 2001:db8:22::5` (documentation).
  - Four direct conflicts: RFC1918 rule, v4 documentation ranges, v6 2001:db8::/32, v6 ULA fc00::/7.
  - Also open: ICMP echo v4/v6, ND, ARP, TTL <= 1 handling.
- Tests use TCP/UDP iperf3 (`-P 4`); no fragment or option class needed open. The pktgen path (`nat_bench.py:651`) builds its own frames: check before enabling broadcast/multicast classes (inferred risk).
- Check h (127.0.0.2, 0.0.0.1, ::1) and check k (0/8 trap row while `l3_default_v4=1`) test the set; check k must be rewritten if the row becomes a drop.
- `selftest.py`: management SSH, ARP/ND and bridge STP must stay open (partly inferred; only function names read).
- PIE capacity probes (`pie_capacity_probe.py`, `pie_order_probe.py`, `pie_trap_diag.py`) assume an empty PIE; run them with the set disabled.

## Open items
1. Done 2026-12-09: action-code encodings and field lists (Action codes above); live values of all policy registers (Live values above).
2. Done 2026-12-09: ATK hit test (Hit tests above); first set installed in rc6j (Installed first set). Open: smurf, blat, POD, DA=SA frames; ATK on a port that also carries real traffic.
3. Done 2026-12-09: L3 exception controls act in NAT mode (Hit tests above). Open: dst 0/8, 240/4, 255.255.255.255 and v6 equivalents per frame.
4. RA guard and the ICMPv6 allow list need the ICMP flower key or `pass`; until then only ICMP-type-independent classes go in.
5. Owner decisions U/I/H/P/R/S (ROUTING-OFFLOAD.md:167-173) gate the v6 rules.
