# HW L3 routing offload (RTL9303, OpenWrt snapshot)

OpenWrt SNAPSHOT (kernel 6.18), `rtl83xx-switch` DSA driver, `l3.c` offload.

## Offload model (from `l3.c` design comment)

- RTL930x HW-forwards **only routes reached through a gateway** whose MAC is learnt on a switch port. Route gets a nexthop entry → ASIC action `fwd`.
- **On-link / directly-connected destinations TRAP to CPU** (upstream design). Plain inter-VLAN routing between two directly-attached subnets is **software** on the MIPS core. `300-17` `l3_onlink` changes this (below).
- Default routes have no ASIC entry (reach CPU via catch-all); `300-17` `l3_default_v4` / `l3_default_v6` change this. Multicast not offloaded. All egress ifaces share one 1536 B MTU.
- Capacity: 512 prefix rows (shared v4/v6; v6 = 3 rows), up to 1536 host routes.
- RTL838x/839x limited; RTL931x unsupported (FIB/neigh events ignored).

## Hardware NAT / IP rewrite: none (#58)

- Not hidden or fused off either: [HIDDEN-FEATURES.md](HIDDEN-FEATURES.md) (#68).
- Routing rewrites SMAC, DMAC, VID, TTL, IPv4 header checksum only (datasheet §7.14). No IP address or L4 port rewrite.
- `L3_NEXTHOP` = DMAC idx + egress intf idx; `L3_EGR_INTF` = VID, SMAC idx, MTU idx, TTL/ICMP-redirect controls (GPL SDK `rtk_longan_table_struct.h`). ACL/PIE edits: VLAN, 1p, DSCP/TOS, IP reserved flag (datasheet §7.13.1, SDK `include/rtk/acl.h`). No NAT symbol in the SDK.
- SDK `include/rtk/acl.h` forward actions: permit, drop, copy/redirect to port(mask), unicast routing, default unicast routing, filtering, loopback, VLAN leaky. Remark actions: 1p, DSCP, TOS, IP precedence. No address/port rewrite.
- Tunnels, VXLAN, MPLS, OpenFlow set-field: RTL9310 (Mango) only; Longan has no tunnel DAL. Realtek hardware NAT exists in PON/router SoCs (RTL9607C, RTL8198 "fc"/hwnat), not the Otto switch family.
- OpenWrt `tc.c` rejects `FLOW_ACTION_MANGLE`; no `ndo_setup_tc` flow block, so nftables `flags offload` (HW flowtable) cannot bind.
- Not possible in hardware: SNAT, DNAT, masquerade, 1:1 NAT, port forwarding, NAT hairpin.
- Partial: ACL `UNICAST_ROUTING` (policy routing) steers selected flows to a next hop in hardware; still no rewrite.
- NAT stays on the CPU path (`rtl838x_eth`, 1G CPU port, #60; [NAT.md](NAT.md)). Fast path = route without NAT: the switch routes internal VLANs in hardware, the upstream router gets a static route to the switch's subnets; IPv6 needs no NAT.

## Offload gaps (#59) and `300-17`

Stock driver (OpenWrt `main` up to `e5ec5e199f`, 2026-10-11): both gaps are deliberate upstream design, nobody is working on them (upstream state below).

- On-link destinations: neighbours are not host routes, so directly-connected inter-VLAN routing traps (host table unused for this). Measured ~70 Mbit/s (v4) / 58.5 Mbit/s (v6) vs 9.69 Gbit/s gateway-routed.
- Default route: rejected by `otto_l3_fib_check_v4()` (`!info->dst`, also rejects `0.0.0.0/1`, so the `0/1 + 128/1` split fails) and `otto_l3_fib_check_v6()` (`ipv6_addr_any`). Effect: "route internally, uplink to the house router" sends every uplink packet to the CPU.
- Workarounds (no code): v4 8 routes `1/8 2/7 4/6 8/5 16/4 32/3 64/2 128/1` via the gateway (all but `0/8`; 8 of 512 prefix rows; on-link prefixes keep their longer trap rows; not measured). v6 `2000::/3` via the gateway: offloaded (`fwd`), 9.08 Gbit/s at 0 % CPU (NAT.md).

### Upstream state (surveyed 2026-10-12, #59)

- Design statements by the l3 author: on-link "forwarded by the CPU, which is what the box does with the offload off"; default route "gets no row, because such a row would match every destination" (openwrt/openwrt#25313). `otto_l3_fib_check_v6()`: left-out destinations go to the CPU because "sending those to the gateway is worse than trapping them".
- Consequence for `300-17`: default row above the catch-all; every left-out destination keeps a trap row above it (true since #25572/#25313); default row falls back to trap when any route of its family has no entry.
- Relevant merged PRs: #25313 (IPv6 offload + catch-all trap rows, 2026-10-03), #25583 (default with a source: no row), #25572 (v4 left-out routes and on-link prefixes get trap rows), #25602 (`RTF_ADDRCONF` RA routes left to the kernel), #25187 (connected subnets no longer written as /32), #25170 (host-route placement), #25636 (offload built unconditionally), #25740/#25753 (trap main routes inside a local prefix). Open #25822 is RTL839x only.
- Issues: #25129 (old rhltable keyed on `gw_ip`; CPU routing estimated "~20-50 MBit"), #25555 (RA default routes never offloaded), #25731 (closed: HW routing bypasses firewall and NAT "as already happens between VLAN interfaces"; any upstream PR must state that neighbour host routes extend this), #20139 (open, stale: inter-VLAN routing on physical ports broken on 24.10).
- Maintainer merges small bench-tested series quickly ("fully featured unicast routing for RTL930x within one month", #25731).
- Forum (OpenWrt realtek thread, 2026-09-22, SKS8300-8X / RTL9303, 6.18.52): inter-VLAN 7.71 Gbit/s with 4 streams and forwarding /32 host entries for on-link hosts. That is pre-rework code; current `main` traps on-link.
- Mainline (netdev) path, shared helper proposal and kernel-side survey: [UPSTREAM-L3.md](UPSTREAM-L3.md) (#85). No Otto switch/L3 code has been posted to netdev; no generic router helper exists.
- `300-17` upstream PR: drafted, compiles `W=1` against `main` with the whole rtl83xx dir on 7.3, checkpatch --strict clean; not posted (owner approval required).

`openwrt/patches/300-17` (mainline 7.3 port; same change against `main` drafted for upstream) closes both. **Off by default**: what the ASIC routes bypasses nftables (firewall, NAT, conntrack).

| Module parameter (`/sys/module/rtl_otto_dsa/parameters/`, 0644) | Effect |
|---|---|
| `l3_onlink` | Resolved neighbour, reached on-link through a switch port, gets a host-table entry forwarding to its MAC. IPv4 and IPv6 |
| `l3_default_v4` | `0.0.0.0/0` via a gateway forwards from a row just above the catch-all |
| `l3_default_v6` | `::/0` via a gateway, same |

- Status (2026-10-12): built (`build-kernel --up` clean, `W=1` on `l3.o` clean), not run on hardware. Test plan: [ROUTING-OFFLOAD-OPS.md](ROUTING-OFFLOAD-OPS.md).
- A runtime change is applied at the next poll (`DELAY_PROBE_TIME`, 5 s default). Kernel cmdline: `rtl_otto_dsa.l3_onlink=1 rtl_otto_dsa.l3_default_v6=1`. The poll takes RTNL every 5 s and reads one entry per forwarding gateway route.
- NAT box (CPU masquerades to the internet, #58): `l3_default_v4` stays 0. A forwarding v4 default row sends internet traffic out un-NATed with the private source; the ASIC cannot rewrite IPs. `l3_default_v6=1` is fine where v6 is routed without NAT.
- The driver does not check for masquerade/SNAT: nftables rules are not visible to it without hooking the nf_tables core. Setting `l3_default_v4=1` on a NAT box is the operator's error.

### On-link neighbours (`l3_onlink`)

- Eligible = kernel FIB lookup of the address gives a unicast **main** route **without gateway** out of the neighbour's device, shorter than /32 (/128), no nexthop object, single path, no lwtunnel. v6 link-local / multicast / loopback never.
- Entry = an `otto_l3_route` host route with the neighbour as its own gateway (`neigh` flag): next hop, DMAC entry (shared per MAC), L2 next-hop bit, egress interface (VLAN of the device) are the gateway-route machinery.
- Lookup order (datasheet): host table first, LPM only on a host miss. So the neighbour entry wins over the connected prefix's trap row.
- Removed when: neighbour invalid/dead (`NUD_FAILED`, gc); moved to another device; a FIB route takes the address (replace of a /32 or /128); a FIB add/delete covering it makes it ineligible (re-checked per event); `l3_onlink` cleared.
- Added on: neighbour event, on-link main route add, any route delete, FIB replay, `l3_onlink` set (replay of `arp_tbl` / `nd_tbl`).
- Table full (1536 host route ids, or no slot in the 2x6 bucket): no entry; the on-link prefix trap row takes the traffic (CPU), as without `300-17`.
- IPv6 host entries: 3 slots at slot 0 or 3 of a 6-slot row; hash = SDK `_dal_longan_l3_hostHash0/1_ret()` = IPv4 hash of the low 32 bits XOR bit *i* at *i* % 9 for *i* >= 32 (`scripts/l3_hash6_check.py`: 200 133 addresses x 2 algorithms, 0 mismatches). Slot occupancy kept in a bitmap: the 2nd/3rd slot of a v6 entry does not read back as an entry.
- Capacity: 1536 host route ids shared with /32 FIB routes and the box's own v4 addresses; v6 entries use 3 of 6144 slots each.

### Default route (`l3_default_v4`, `l3_default_v6`)

- One parameter per family; each family's default row follows only its own parameter. Rules below apply per family.

- Row placed above the catch-all (`otto_l3_route_place()` keeps the catch-all last); `DFLT_ROUTE` bit = `prefix_len == 0`, as the SDK sets it.
- Upstream objection: a forwarding default row sends every destination the driver left without an entry to the gateway. Handling:
  - Every left-out destination already has a trap row above it (on-link prefixes, own addresses, routes through outside devices, blackhole/unreachable, multipath, nexthop objects, DSCP routes; v6 source-specific).
  - A route that got no entry: on the list with `hw_missing`, or `lost[family]` when it could not even be listed. Either holds the family's default row at **trap**. `lost` clears on a FIB replay, which the next route delete of that family requests while its `l3_default_v4`/`_v6` is set.
  - Policy rules other than local/main (`v4_fwd_off`/`v6_fwd_off`): traps, as every forwarding row.
  - v6 source-specific default (`::/0 from X`): the default row traps.
- Not offloaded (trap via the catch-all as before): RA-learnt `::/0` (`RTF_ADDRCONF`), multipath / nexthop-object defaults, default through a device outside the switch.
- Martian destinations:
  - 127/8, ::1: no rows; dropped by `BAD_DIP_ACT` = drop in `L3_IPUC_ROUTE_CTRL` / `L3_IP6UC_ROUTE_CTRL` (check h: not forwarded).
  - 0.0.0.0/8: not covered by `BAD_DIP_ACT` (check h, 2026-11-08: DIP 0.0.0.1 reached natwan, 2 of 2 runs). `l3_default_v4=1` keeps a trap row for `0.0.0.0/8` (`otto_l3_martian_sync()`, `martian` flag, no FIB entry) above the default row; removed with the parameter; the default row traps until it is in.
  - Hardware drop (2026-12-09, sw2, flash rc6h 7.4-rc6, `lan8` ingress, `nat-bench mode route` + `dflt-setup`, `scripts/l3_offload_h.py`, log `tmp/logs/l3_offload_h.log`): `tc filter add dev lan8 ingress protocol ip flower skip_sw dst_ip 0.0.0.0/8 action drop` offloads (`in_hw`), prefix mask accepted. 0.0.0.1: forwarded on the CPU path, absent at natwan with offload on + rule; rule counter hardware +1, software 0; control 10.99.2.2 forwarded; 127.0.0.2 and ::1 not seen on either path (unchanged). PIE sits before the L3 lookup, so the trap row no longer sees 0/8 traffic from that port; it stays as the fallback for ports without the rule.
  - Why 0/8 only: the kernel drops a 0/8 destination (`ip_route_input_slow()` martian destination) while the default row would forward it; 240.0.0.0/4 is routable in the kernel (no drop to preserve). 255.255.255.255 and 224/4 in a unicast frame: not tested.
  - Verified on hardware: checks h and k PASS (sw2 7.4-rc6, 2026-12-13, [Re-run 2026-12-13](#re-run-2026-12-13-195)).
- Two `/0` rows per family: the default row (above) and the catch-all (last, NH 0, `trap`), both `DFLT_ROUTE`. A backup default of a worse metric does not change the row; deleting the primary moves the row to the backup's next hop (`l3_offload_ab.py` check j PASS on hardware, 2026-12-13).
  - Default rows after a boot, params all 1 (sw2, 2026-12-13): `0.0.0.0/8` trap idx 4, `0.0.0.0/0` default `fwd` NH 7 `chk,dec` idx 5, catch-all `0.0.0.0/0` `trap` NH 0 idx 6; `::/0` default `fwd` idx 504, catch-all `trap` NH 0 idx 507; `ip route` shows `rt_offload`. With the params 0 both default rows read `trap` with the gateway NH id above the catch-all. A 1 -> 0 -> 1 cycle leaves the row `trap`: [#249](https://github.com/awto-au/awto-tl-st1008f/issues/249).

### Neighbour refresh poll

- The ASIC forwards without the kernel seeing traffic, so neighbours go `STALE` and stay unconfirmed (a MAC change would go unseen; above `gc_thresh1` = 128 entries, unreferenced `STALE` entries are collected after `gc_stale_time` = 60 s).
- Every `DELAY_PROBE_TIME`: per forwarding route with a gateway (incl. neighbour entries), entry HIT set and neighbour `STALE` -> `neigh_event_send()` (kernel unicast-probes), HIT cleared. HIT is left alone otherwise, so the dump keeps showing it.
- Same poll retries next hops still waiting for an L2 entry (`no port ... routing in software`), and applies parameter changes.

## Notifier-driven updates (design)

Code read 2026-12-13 (`300-17` on 7.4-rc6, `otto_l3.c`); no driver change. Most of it is already event-driven: the poll is left with the HIT keep-alive and the module parameters.

Registered today (`otto_l3_probe`):
- `register_fib_notifier`: route add/replace/append/del and rule add/del; GFP_ATOMIC work item on `priv->wq`, allocation failure -> `otto_l3_resync_request()` + `NOTIFY_BAD`. Local-table routes cover box address add/del (check d), so no `inetaddr`/`inet6addr` notifier is needed.
- `register_netevent_notifier`, `NETEVENT_NEIGH_UPDATE` (arp + nd tables, init_net, device under a switch port): work item -> `otto_l3_nexthop_update()` + `otto_l3_neigh_update()` (gateway MAC, host rows). Valid state and MAC read under `n->lock`.
- `register_netdevice_notifier` only where `cfg->set_router_mac || cfg->smac_per_route`: `NETDEV_CHANGEUPPER/CHANGEADDR/REGISTER/UNREGISTER` -> router MAC table sync, egress source MAC sync.

Still poll-driven (`otto_l3_poll()`, `DELAY_PROBE_TIME` = 5 s, RTNL + `resource_lock`, `otto_l3_poll_delay()`):
- HIT keep-alive: per forwarding gateway or host route, HIT set + neighbour `STALE` -> `neigh_event_send()`, HIT cleared (`otto_l3_route_refresh()`). No event exists for hardware forwarding; stays a timer (mlxsw does the same).
- Parameter apply: `l3_onlink` (neighbour replay or teardown of `neigh` routes), `l3_default_v4/_v6` (`otto_l3_default_check()`, `otto_l3_martian_sync()`). `module_param(bool, 0644)` has no callback, so a change is seen at the next poll (check settle limit 12.5 s = 2 polls x 1.25).
- Retry of next hops that found no L2 entry (`no port ... routing in software`).
- Gaps the notifiers do not cover: no `NETDEV_UP/DOWN/CHANGE` handler for carrier loss on a gateway port (rows keep forwarding until the neighbour goes `FAILED`); no `NETEVENT_DELAY_PROBE_TIME_UPDATE` (poll delay is re-read each cycle, so a sysctl change applies at the next poll).

What a notifier path would replace:
- Parameter apply: `module_param_cb` with a `set` callback that queues one work item running the poll's apply half (`otto_l3_default_check`, neighbour replay/teardown). Result: apply in the time of one work item instead of 0-5 s; settle limits of checks a-f drop from 12.5 s.
- Retry of L2-less next hops: the netevent already updates next hops by MAC; the retry is for a port not yet known, which a `NETDEV_CHANGEUPPER`/FDB event would trigger (`SWITCHDEV_FDB_*` not handled today).
- Nothing replaces the HIT keep-alive. Poll then = keep-alive only, interval set by `gc_stale_time` (60 s) and `DELAY_PROBE_TIME`, not 5 s; RTNL taken less often.
- Carrier loss: add `NETDEV_DOWN`/`CHANGE` handling (rows of that device to `trap`).

Rules for any added handler:
- Notifier callbacks only enqueue (GFP_ATOMIC); the single-threaded `wq` serialises with the FIB work; work takes RTNL, then `resource_lock`.
- Coalesce per neighbour/route key; filter on MAC or validity change (`STALE -> REACHABLE` fires without a MAC change).
- Lost event (allocation failure) leaves a stale row: keep a slow full resync (`otto_l3_resync_request()` already replays the FIB).

## Firewall on the ASIC path (#66)

- Routes with action `fwd` are switched in the ASIC (DS §7.14.1 p.31); only `trap` routes reach the netfilter forward hook. nftables (forward chain, `ct state established`, WAN→LAN drop) does not see ASIC-routed traffic, including the IPv6 fast path (9.08 Gbit/s, eth0 7 pps).
- The ASIC has no connection tracking (none in the DS; no conntrack module in SDK `dal_longan_*`).
- PIE (DS §7.13 p.30-31) is the only enforcement point on this path:
  - 2K entries; actions drop / permit / redirect / trap / police / log.
  - The VLAN ACL phase runs before L2/L3 lookup, so it filters routed packets before routing.
  - The RTL930x template has `TCP_INFO` (TCP flags) at field 19 (`pie.c:1856`).
- Upstream `tc.c` does not accept `FLOW_DISSECTOR_KEY_TCP`; `300-37` adds it (flags unshifted into `tcp_info`). Other accepted keys: control, basic, eth addrs, vlan, ipv4/ipv6 addrs, ports.
- Consequence: IPv6 via the ASIC reaches every LAN host with a global address unless PIE rules drop it.
- Options (policy not decided):
  - Stateless PIE: drop WAN-ingress TCP SYN=1 ACK=0 towards LAN prefixes; allow ICMPv6 per RFC 4890; per-host permits; UDP has no SYN equivalent (trap inbound UDP to nftables, or permit selected ports).
  - Keep WAN→LAN v6 as `trap` (firewall applies) and offload LAN→WAN only: costs the downstream direction, the bulk of the traffic.
- Tested 2026-11-06 (sw2, OpenWrt 7.3 b455c5b, `300-37`): `tc qdisc add dev lan1 clsact`; `tc filter add dev lan1 ingress protocol ipv6 flower skip_sw ip_proto tcp dst_ip fd99:11::/64 tcp_flags 0x2/0x12 action drop` (`ip` / `10.99.1.0/24` for v4).
  - Rule offloads (`in_hw`); `tcp_flags` bits are the TCP header flag bits unshifted (SYN 0x02, ACK 0x10).
  - A connection started from the WAN side (SYN only) times out; hardware counter: 11 packets dropped, 0 in software.
  - LAN-started TCP is unaffected: v6 9221 Mbit/s (SYN-ACK and ACKs do not match SYN-only); v4 82 Mbit/s (v4 on-link stays on the CPU path, `l3_onlink` 0).
  - Not tested: UDP, ICMPv6 allow rules, PIE capacity with many per-host permits, rule interaction with `300-17` host rows.
- `300-17` parameters are off by default for this reason.

## Firewall policy for ASIC-routed traffic (proposal)

Proposal for #66; nothing here is implemented beyond the TCP SYN drop above. Decisions are the owner's.

Inputs:
- PIE: 2048 entries (16 blocks x 128), 2048 log counters (DS §7.13; [SDK-FEATURE-MAP.md](SDK-FEATURE-MAP.md)). Rules until full on an otherwise idle port: v4 1024, v6 512 (see Measured 2026-12-09 below); per-rule hit cost not measured.
- Match keys available through `tc flower` + `300-37`: eth, vlan, ipv4/ipv6 addrs, ports, `tcp_flags`. No ranges, no conntrack, no ICMP type/code key (refused, measured 2026-12-09), no `pass` action.
- Rules attach per ingress port (clsact on `lanN`); a WAN side spread over several cages needs one rule set per port.
- A matching `drop` is counted in hardware only; nftables never sees it.

| Traffic (WAN -> LAN, ASIC-routed) | Proposed PIE action | Cost / limit |
|---|---|---|
| TCP, SYN=1 ACK=0 (`tcp_flags 0x2/0x12`) to LAN prefixes | drop (done, `300-37`) | 1 rule per prefix per family per WAN port |
| TCP, other flags | permit (cannot start a connection; non-SYN to a closed port gets RST from the host) | stateless: a crafted ACK/RST reaches the host stack |
| UDP | open: see decision U | no connection state in the ASIC |
| ICMPv6 | permit (RFC 4890 minimum: PMTUD type 2, time exceeded 3, parameter problem 4, ND 135/136 on-link, echo 128/129 optional) | not expressible: no type match, no `pass` action (measured); whole-ICMPv6 drop or trap only |
| ICMPv4 | permit (PMTUD, echo) | same |
| Per-host inbound permit (e.g. TCP 22 to one v6 host) | permit rule placed above the SYN drop (rule order = priority) | 1 rule per host x port; capacity not measured |
| LAN -> WAN, any | permit (no rule) | return TCP is non-SYN, unaffected (measured) |

Open decisions:
- **U (UDP)**: (a) drop all inbound UDP on the ASIC path except permitted ports/hosts; (b) leave `trap` for inbound UDP so nftables applies (costs offload for UDP downstream, e.g. QUIC); (c) permit all (no UDP protection on v6).
- **I (ICMPv6)**: which types to permit, and whether echo is allowed from WAN.
- **H (per-host permits)**: source of the list: uci file, or derived from the nftables `forward` allow rules (a translator), or none (operator edits `tc`).
- **P (PIE budget)**: how many entries the firewall may use (e.g. a block of 128 = 6 % of PIE) so ACL/other features keep room; needs the measured entries-per-rule first.
- **R (host rows)**: rule order against `300-17` on-link host rows; a host row matches after PIE, so drops take priority (expected, not tested).
- **S (scope)**: stateless drop as the only protection, or keep WAN->LAN v6 as `trap` (firewall applies, downstream cost).

Measured 2026-12-09 (sw2, flash image rc6h, 7.4-rc6, `tc ... flower skip_sw` on lan1 ingress, no traffic; `scripts/pie_capacity_probe.py`, log `tmp/logs/pie_capacity_probe.log`):
- UDP drop (v4 /24, v6 /64 + `dst_port`) and UDP `action trap`: offload, `in_hw`.
- ICMP: `ip_proto icmp|icmpv6` + addrs + `action drop` offloads; a `type`/`code` match is refused (`FLOW_DISSECTOR_KEY_ICMP` not in `otto_tc_parse_flow_rule()` supported keys, "unsupported TC keys: used_keys = 0x40"). Whole-protocol ICMPv6 only: no per-type allow.
- `action pass` (`FLOW_ACTION_ACCEPT`) is refused (EOPNOTSUPP, shown as -122 on MIPS) for every match, as is `goto chain`; supported actions: drop, trap, redirect, mirred, vlan push/pop. An offloaded permit-above-drop rule (per-host permit, ICMPv6 allow) cannot be written today.
- Capacity, distinct /32 or /128 destinations, same prio, add until tc fails (`-ENOSPC` path, tc prints "Not supported"; teardown restores the full count on the next class):

| Rule class | Rules until failure |
|---|---|
| v4 UDP dst /32 | 1024 |
| v4 TCP SYN (`tcp_flags 0x2/0x12`) dst /32 | 1024 |
| v6 UDP dst /128 | 512 |
| v6 TCP SYN dst /128 | 512 |
| v6 TCP SYN dst /128 + `dst_port 22` | 512 |

  - `tcp_flags` and `dst_port` add no entries; v6 costs 2x v4 (2048 entries: v4 2 each, v6 4 each, if the whole PIE were free: not verified, 300-17 rows and other users share it).
  - Per-port or global pool: not tested (one port only).
- Rule order (2026-12-09, same image family: RAM-booted `openwrt-ours-zcdef` 7.4-rc4, lan8 ingress, 100 UDP datagrams natlan -> natwan, `scripts/pie_order_probe.py`, log `tmp/logs/pie_order_probe.log`): lowest `prio` wins, first match only.
  - prio 1 `trap` + prio 2 `drop` (same dst): hardware counter 100 / 0. prio 1 `drop` + prio 2 `trap`: 100 dropped / 0.
  - Earlier "trapped frame not forwarded" result (0 of 100) was a probe error, withdrawn: the probe never ran `nat_bench mode route`, so fw4 `forward` (policy drop, no zone for `switch.991/992`) rejected every routed datagram (`Ip:ForwDatagrams` +20, `Icmp:OutDestUnreachs` up, `switch.992` tx 0). The no-rule baseline gave 0 too.
  - With `mode route` (2026-12-09, same image, lan8, `scripts/pie_trap_diag.py`, `scripts/pie_order_probe.py`): no rule 100/100; prio 1 `trap` (+ prio 2 `drop`) 100/100, hardware counter 100 / 0; prio 1 `drop` 0/100.
  - So `action trap` is a working permit above a drop: PIE redirect-to-CPU (`tc.c` `PIE_ACT_REDIRECT_TO_PORT`, bypass-all) delivers the frame to the CPU port; the kernel routes it (`Ip:ForwDatagrams` +N, `switch.991` rx +N, `switch.992` tx +N).
  - Cost: trapped frames take the CPU path (netfilter forward hook sees them), so a trap-permit means no ASIC forwarding for that flow; it permits through nftables, not around it.
  - Not a permit that keeps ASIC forwarding: `action pass` stays unsupported (above). Smallest fix for that: accept `FLOW_ACTION_ACCEPT` in `otto_tc_validate_flow_actions()`/`otto_tc_add_flow()` as a PIE rule with no drop/redirect action (frame continues to the L3 lookup); untested, not written.
- Still open: behaviour with `300-17` host rows active.

### ASIC policy decisions (from #66)

- #218 decided (owner 2026-12-11): inbound UDP traps to nftables. No ASIC offload for UDP (QUIC included); it takes the CPU / zero-copy path.
- #219 (ICMPv6 allow-list) and #220 (per-host permits, PIE capacity): pending owner questions.

## Kernel visibility of offloaded traffic (switchdev model)

Upstream model (mlxsw, prestera, OpenWrt `l3.c`): the kernel's FIB, neighbour table and netfilter stay the source of truth; the driver mirrors them into the ASIC through FIB/netevent notifiers and must fall back to `trap` whenever the ASIC cannot honour kernel state.

Blind to ASIC-routed packets:
- `tcpdump` on lanN / eth0, nftables / iptables counters and logs, conntrack, `tc` software filters, flowtable stats, socket-level tools.

What still sees them, or how upstream restores visibility:
- Port counters: `ip -s link`, `ethtool -S lanN` (hardware MIB through DSA).
- Route state: `ip route` / `ip -6 route` flags `offload` / `trap` / `offload_failed` (`fib_alias_hw_flags_set`, `fib6_info_hw_flags_set`).
- Per-route hits: debugfs HIT bit (above).
- Packet copies: port mirroring (`tc ... matchall mirred`, `mirror.c`) to a capture port; sFlow sampling (ASIC sampler, `hsflowd`) for statistical visibility.
- Filtering: rules must be offloaded too (`tc flower` → PIE); otherwise the route stays `trap` (#66).

Gaps in ours (OpenWrt `l3.c` + `300-17`; how a shared helper would close them: [UPSTREAM-L3.md](UPSTREAM-L3.md#proposal-fib_offload-helper)):
- IPv4 and IPv6 routes both report offload / trap / offload_failed (`otto_l3_fib4_flags_set` -> `fib_alias_hw_flags_set`, `fib6_info_hw_flags_set`; OpenWrt pin `7e8bfcfe76`). On-link neighbour host rows have no flag path.
- `300-17` takes RTNL in a 5 s poll (HIT keep-alive, parameter apply, L2-less retry; neighbour/FIB/netdev updates are already notifier-driven); remaining design in [Notifier-driven updates (design)](#notifier-driven-updates-design).
- No check that nftables forward rules exist before offloading: `l3_default_v4`/`l3_onlink` on a box with a forward firewall or NAT silently bypasses it (params default off for this reason). Not planned: no in-tree driver checks this either (owner 2026-10-12); the parameters stay operator opt-in.
- No sampling to the CPU (`psample`) and no mirror-to-CPU wiring for `tcpdump` of offloaded flows (#195): [feasibility](#sampling-and-mirror-to-cpu-feasibility-195).

## Verification surfaces

- ASIC route table: `cat /sys/kernel/debug/realtek_otto_l3/routes` — ACTION `trap` vs `fwd`, `chk,dec` = HW checksum + TTL-decrement, HIT bit. Reset: `echo 1 > …/clear_route_hits`.
  - Neighbour entries (`300-17`): `host` rows `<addr>/32` or `/128`, WIDTH 1 / 3, NH_ID >= 512. Default rows: `prefix ... 0.0.0.0/0` / `::/0`, the one with NH_ID 0 and `trap` last is the catch-all.
- Next hops: `…/nexthops` (DMAC idx, egress intf, VID, SMAC, L2 port and MAC).
- Test procedure: [ROUTING-OFFLOAD-OPS.md](ROUTING-OFFLOAD-OPS.md).
- HW-offload proof = CPU port `eth0` stays flat (software routing would punt the whole flow) **and** route HIT climbs.
- Port errors: `ethtool -S lanN` (ifOutDiscards, dot1dTpPortInDiscards, DropEvents) + `/sys/class/net/lanN/statistics/*`.

## Measured — gateway-routed hairpin (single 10G host NIC)

Tool: `scripts/routing_wirespeed.py` (setup/run/probe/teardown). Topology: one host 10G port as a VLAN trunk, two netns in far subnets behind per-VLAN gateways so both directions are gateway-routed; switch routes VLAN10↔VLAN20, egress = ingress port (hairpin). Full-duplex 10G → TX and RX are independent channels, so goodput ≈ line rate (not halved).

- Goodput **9.19 Gbit/s** TCP (8 streams); wire **9.69 Gbit/s TX + 9.69 RX** = 10G line rate each way.
- UDP @9 Gbps: **9.53 Gbit/s, 0.029 % loss, 0.005 ms jitter** (loss is host UDP socket buffer; switch discards 0).
- CPU carried **0.000 %** of the routed volume (≈0.07 MB control vs 34 GB routed over 30 s).
- Errors **clean**: 0 host NIC errors (all counters), 0 switch tx/rx/crc errors, 0 discards; 2 rx_dropped / 29.76 M pkts (~7e-8).
- ASIC: `172.16.1.0/24 fwd NH13 chk,dec`, `172.16.2.0/24 fwd NH14 chk,dec`.

Contrast — on-link inter-VLAN (no gateway): **trap → CPU**, ~70 Mbit/s, 216 % of volume through CPU. Matches the design model.

## Measured — `300-17` on-link and default-route offload on 7.3 (2026-10-12)

Mainline 7.3-rc6 SMP (both VPEs, 300-18, eth0 IRQ on CPU0), CPU 1 GHz, `ramload uboot-mainline --then mainline-kernel`, one 10G SR in cage 1, nat-bench one-armed over lan1 VLANs 991/992, host netns, `mode route` (no NAT), TCP `-P 4`, 15 s, one run each.

- **On-link v4**: Offload off Mbit/s 355 / 354 (fwd / rev); eth0 pps off 44.4k; Offload on Mbit/s 9247 / 9226; eth0 pps on 8-10; CPU0 busy off / on 97 % / 0.5 %
- **On-link v6**: Offload off Mbit/s 332; eth0 pps off 43.2k; Offload on Mbit/s 9101; eth0 pps on 6; CPU0 busy off / on 99.6 % / 0.2 %
- **Default v4 (`--dst 198.51.100.5`)**: Offload off Mbit/s 563; eth0 pps off 46.9k; Offload on Mbit/s 9255; eth0 pps on 7; CPU0 busy off / on 97 % / 0.3 %
- **Default v6 (`--dst 2001:db8:22::5`)**: Offload off Mbit/s 534; eth0 pps off 46.6k; Offload on Mbit/s 9112-9125; eth0 pps on 5-7; CPU0 busy off / on 99.7 % / 0.1-0.2 %

- `l3_onlink=1`: host rows `10.99.1.2/32`, `10.99.2.2/32` `fwd chk,dec` NH 515/516; v6 `fd99:1::2/128`, `fd99:2::2/128` WIDTH 3 NH 518/517; HIT 1 after traffic. No `fe80::` rows.
- `l3_default_v6=1`, `l3_default_v4=0`: upper `::/0` `fwd` NH 21, upper `0.0.0.0/0` `trap` (v4 stays on the CPU path at 557 Mbit/s); catch-alls `trap` NH 0 last in both families.
- With the default offload off, the upper `/0` rows show `trap` with the gateway NH id (20 / 21), not NH 0.

### Correctness checks (same boot)

| # | Check | Result |
|---|---|---|
| a | `ip neigh del 10.99.2.2` | `/32` row gone at once; `0.0.0.0/0` (via 10.99.2.2) drops to `trap`; one ping -> both back `fwd` |
| c | `ip route add 10.99.2.0/25 via 10.99.1.2` | `10.99.2.2/32` row torn down; after `del` + ping it is back `fwd` NH 516 |
| e | `ip rule add from 10.99.1.2 table 100` | not testable on the mainline initramfs: `RTNETLINK answers: Not supported` (no `IP_MULTIPLE_TABLES`); needs OpenWrt-on-7.3 |
| i | all three parameters 0 | neighbour rows gone, upper `/0` rows `trap` within one poll |
| b, d, f, g, h | not run this pass | |

- `check-log` on the boot: CLEAN.

## Measured — `300-17` rebased, OpenWrt main b455c5b on 7.3 (2026-11-06)

OpenWrt-on-7.3 (linux-next 20261009, SMP, `ramload openwrt-ours`), one 10G SR in cage 1, nat-bench `mode route`, TCP `-P 4`, 15 s, one run each, steady state (the second host row needs one more 5 s poll after `l3_onlink=1`).

| Path | Offload off Mbit/s | Offload on Mbit/s | CPU0 off / on |
|---|---|---|---|
| On-link v4 | 118 | 9198 fwd / 9223 rev | 97 % / 1.2 % |
| On-link v6 | 115 | 9032-9138 | 99.8 % / 1 % |
| Default v4 | 118 | 9196 fwd / 9201 rev | 97 % / 0.7 % |
| Default v6 | 197 | 9055-9085 | 99.8 % / 0.9 % |

- Default v4 alone reaches 2.5-2.7 Gbit/s: the return path to the on-link LAN stays on the CPU unless `l3_onlink=1` too. Use both.
- Checks a, c, d, i pass (as in the table above; d: the box's own `/32` stays `trap`, neighbour row returns after `ip addr del`). e passes too (`ip rule add from 10.99.1.2 table 100`: log `IPv4 forwarding offload suspended by the policy rules`, every v4 row incl. neighbour and default `trap`; `ip rule del`: `resumed`, rows back `fwd`). b, f, g, h not run.
- Found on this pass: `nd_tbl` is only a template on next-20261009 (per-netns ND tables); the first v6 route add oopsed in `neigh_lookup`. Fixed in `300-10` (macro to `nd_table(&init_net)`).
- `check-log`: CLEAN.

## Routed 1G peer, CPU path (2026-12-09, #190)

- Conditions: sw2 flash rc6k (md5 `b72606b99f0de67091323449b5f612c3`, 7.4-rc6, slot a), `l3_onlink` / `l3_default_v4` / `l3_default_v6` all 0 (CPU routing), `mode route` (no NAT, no flowtable), selwyn load1 6.1 / 7.4 on 16 CPUs (flagged uncontrolled), one run per direction, `scripts/nat_bench_peer.py`, logs `tmp/logs/nat_bench_peer.log`, `tmp/logs/nat_bench.jsonl`.
- Path: selwyn enp6s0 (10G, sw2 lan4) VLAN 991 netns natlan 10.99.1.2 -> sw2 switch.991 10.99.1.1 -> routed -> switch.1 192.168.25.56 -> house LAN -> lizard eno1 (1000 Mb/s) 192.168.25.11. Peer route `10.99.1.0/24 via 192.168.25.56` added for the run and deleted after.
- Routed, not bridged: ping natlan -> lizard TTL 63 (3/3); no NAT (peer sees 10.99.1.2).
- iperf3 -P4 -t10 -O2: forward (selwyn -> lizard) 941.4 Mbit/s, 115 retransmits; reverse (-R) 927.2 Mbit/s, 0 retransmits. iperf bytes tx / rx fwd 1178730496 / 1178206208, rev 1166802944 / 1158938624.
- sw2 CPU during the runs: cpu0 62 % / 90 % busy (softirq 60 % / 89 %), cpu1 9 % / 13 %; irq/s 26 k / 58 k. The `eth0` pps counters in the row read ~20-55 pps (not the CPU-port rate; not used).
- 1G line rate (~941 Mbit/s TCP goodput) reached through the CPU routing path; the 10G side is not the limit. The reverse run is near CPU saturation (cpu0 softirq 89 %).

## Routed 10G peer, CPU vs ASIC (2026-12-10, #190)

- Conditions: sw2 7.4-rc6 slot b (flash image), `mode route` (no NAT, no flowtable), selwyn load1 2.2 on 16 CPUs, iperf3 `-P4 -t10 -O2`, one run per direction per path, `scripts/nat_bench_peer.py --peer woomera --offload`, logs `tmp/logs/nat_bench_peer.log`, `tmp/logs/nat_bench.jsonl`.
- Path: selwyn enp6s0 (Realtek 10G, sw2 lan4) VLAN 991 netns natlan 10.99.1.2 -> sw2 switch.991 10.99.1.1 -> routed (ping TTL 63) -> switch.1 192.168.25.56 -> sw2 lan6 (10G SR) -> UNVR woomera enp0s2 192.168.25.41 (10G). Port found with `cabling_map.py` 2026-12-10 (FDB `74:ac:b9:41:a8:12` on sw2 lan6).
- Peer changes, restored at exit: route `10.99.1.0/24 via 192.168.25.56` in main and in table 102 (woomera has `ip rule from 192.168.25.41 lookup 102`; without the table-102 route replies go to the router and the ping fails), one `iperf3 -s -1 -B 192.168.25.41`.

| Path | Forward Mbit/s | Reverse Mbit/s | sw2 cpu0 busy | irq/s |
|---|---|---|---|---|
| CPU (`l3_onlink=0`) | 1740 (590 retrans) | 1736 (453 retrans) | 90 % / 89 % | 35.8 k / 34.2 k |
| ASIC (`l3_onlink=1`) | 9390 (177 retrans) | 9391 (4617 retrans) | 2.1 % / 2.0 % | 13 / 13 |

- CPU path: cpu0 softirq 89 % (cpu1 7-9 %), so the single-core softirq path is the limit at ~1.74 Gbit/s.
- ASIC path: host row `10.99.1.2/32` `fwd` NH 516 `chk,dec` (HIT 1); woomera MAC in NH 515. Line rate (~9.39 Gbit/s TCP goodput); CPU idle.
- Reverse ASIC run has 4617 retransmits at line rate (peer/host side not analysed); goodput unaffected.
- `l3_onlink` returned to 0 after the run; woomera routes removed.

## Re-run 2026-12-13 (#195)

- Conditions: sw2 flash 7.4-rc6 (OpenWrt r39096-a16b5d82d7, slot a, `ip rule` = local/main/57 `iif lo`), generator selwyn enp6s0 Realtek 10G (PCIe 16 GT/s x1) on sw2-lan1 (`NAT_SW_PORT=lan1`), `mode route`, iperf3 `-P 4 -t 10`, n=3 per cell, `scripts/l3_offload_ab.py -n 3 --secs 10 --with-g` (log `tmp/logs/l3_offload_ab-20261213-203731.txt`), repo head f96d8f2.
- Median Mbit/s, params 0 vs on (fwd / rev), eth0 pps on-state 34-106:

| Path | Base fwd / rev | Offload fwd / rev |
|---|---|---|
| v4 on-link | 173 / 176 | 9377 / 9377 |
| v4 default | 173 / 193 | 9377 / 9377 |
| v6 on-link | 169 / 155 | 3329 / 3335 |
| v6 default | 334 / 3252 | 3334 / 3335 |

- v6 offload 3.33 Gbit/s with CPU0 4 %, eth0 pps ~40: ASIC forwards; the v6 CPU-path reverse run also reaches 3.25 Gbit/s, so the cap is on the generator side (Realtek NIC v6 path), not the switch. Not investigated further.
- Checks: a FAIL, b c d e f g i j k PASS; h PASS (`scripts/l3_offload_h.py` run separately, rule hw pkts 1, 0.0.0.1 absent at natwan with offload on, present on the CPU path).
  - a: after the `ip neigh del` the /32 row returns, but `dflt4` stays `trap` (waited 25 s). Cause: the v4 default row stayed demoted after the matrix toggled `l3_default_v4` 1 -> 0 -> 1; reproduced by hand after a reboot (#249). Check a was not re-run on a fresh boot.
  - #249 fix (300-17: `hw_forward = false` when a default row is demoted) on rc7f, sw2, 2026-12-13T23:19+11:00, `l3_offload_ab.py --only v4-default`, 1 run: checks a b c d e f i j k PASS (g, h not run). The 1 -> 0 -> 1 toggle now re-promotes the default row.
- Two `DFLT_ROUTE` rows: see [Default route](#default-route-l3_default_v4-l3_default_v6) for the row dump; check j PASS (backup default keeps the row; primary delete moves it to the backup next hop; restore returns it).
- Parameters returned to 0, `nat_bench teardown` run.

## Sampling and mirror-to-CPU feasibility (#195)

Read-only, from docs and the driver source (no hardware, 2026-12-13).
- sFlow sampler: registers `SFLOW_CTRL` 0xBEA0 and `SFLOW_PORT_RATE_CTRL` 0xBEA4 with per-port ingress/egress rate and a trap reason to the CPU ([DATASHEET-AUDIT.md](DATASHEET-AUDIT.md) row 30, DS section 7.11); no OpenWrt/DSA driver support (no `psample` path). Needs: register programming, an RX trap-reason decode in `otto_dsa` rx, and a `psample`/`hsflowd` consumer. The copy goes to the CPU port, so the cost is 1/N of the sampled packets on the CPU ring.
- Mirror-to-CPU: `otto_mirror.c` programs 4 mirror sets (`MIR_CTRL` 0xA2A0) whose destination is a DSA user port (tc `matchall mirred`); the SPM/DPM masks are sized to `cpu_port + 1`, but the DSA/tc interface offers no CPU-port destination. A PIE rule with the copy-to-CPU action (DS 7.13.1, [DATASHEET-AUDIT.md](DATASHEET-AUDIT.md) row 44) is the direct route: whether the driver's flower offload accepts a copy-to-CPU action was not checked. `RX_TRUNCATE_EN` (row in DATASHEET-AUDIT) would let sampled copies be header-only.
- [HIDDEN-FEATURES.md](HIDDEN-FEATURES.md) lists sFlow under "trap/drop only" for the NAT question (no packet rewrite); that is about payload rewrite, not sampling.
- Verdict: feasible, effort M; the lowest-risk first step is a PIE copy-to-CPU rule on the ingress port for `tcpdump` of one flow, sFlow later. Not scheduled.

## SPG routed bounce, ASIC routing at 10G line rate (2026-12-15, #250, #251)
- Tool: `scripts/spg_bounce.py` (log `tmp/logs/spg_bounce.log`, rows `tmp/logs/spg_bounce.jsonl`). SPG on sw1 only; sw2 stays in normal forwarding; every sw2 change reverted (EXIT path + 150 s on-box watchdog), sw2 reachability verified.
- Path: sw1 lan8 (fibre) -> sw2 lan7, DA = sw2 router MAC, UDP to a test prefix (`10.98.1.0/24`, `fd98:1::/64`) via a permanent neighbour whose MAC (sw1 lan2) is a static FDB entry on sw2 lan3 (DAC) -> sw1 lan2. Prefix rows `fwd` `chk,dec`, `ip route` flag `rt_offload`; `l3_onlink` unchanged (0).
- Sink: sw1 lan2 is a standalone port with `conf.lan2.forwarding=0`: the kernel discards what reaches the CPU, nothing re-sent. Counts are port MIBs only: sw1 lan8 egress (sent), sw2 lan7 ingress and lan3 egress (sampled above idle), sw2 CPU-port 28 egress (0 in every case), sw1 lan2 ingress.
- Rate offered: line rate (IPG 12), 2M frames per case (1500 B: 1.31M, 2 s bound). Nothing is rate-limited by the sender.
- Untagged (same VLAN 1, in and out `switch.1`): all frames routed in the ASIC, no loss at any point (sent = sw2 in = sw2 out = sw1 lan2 in, +0..13 background):

| Family | Frame B | Sent | sw2 out lan3 | sw2 CPU port out |
|---|---|---|---|---|
| v4 | 64 | 2000000 | 2000000 | 0 |
| v4 | 128 | 2000000 | 2000000 | 0 |
| v4 | 512 | 2000000 | 2000000 | 0 |
| v4 | 1500 | 1314789 | 1314789 | 0 |
| v6 | 66 | 2000000 | 2000000 | 0 |
| v6 | 128 | 2000000 | 2000000 | 0 |
| v6 | 512 | 2000000 | 2000000 | 0 |
| v6 | 1500 | 1314789 | 1314789 | 0 |

- Conclusion: the ASIC routes v4 and v6, 64-1500 B, at 10G line rate (8.4 Mfps at 128 B) with no CPU involvement and no #250 v6 cap on this ingress path, untagged or VLAN-tagged (below).
- VLAN-tagged template (VID 991 on lan7 into `switch.991`, routed out `switch.1` = inter-VLAN), same rerun 2026-12-15T01:36-01:44 with sizes 70/128/512/1500: all 8 cases (v4 and v6) routed with no loss: sent = sw2 in = sw2 out = sw1 lan2 in, sw2 CPU port 0. Same counts as untagged.
  - Earlier "tagged frames dropped" was our test setup: `bridge vlan add dev lan7 vid 991` is removed from the bridge when lan7's link flaps (sw1's SPG_MODE flaps the fibre; likely netifd reconciling unmanaged VIDs), and the ASIC then drops the frames with `VLAN_IGR_FILTER` (drop counter 0xB5B8 saturated at 3392 per 200k frames; sw2 lan7 still counts them). The first tagged case after setup always passed (the link had not flapped yet). Fix: the sw2 sampler re-adds the vid every ~20 ms during a case.
- #250 comparison: no ~3.4 Gbit/s v6 cap with tag alone. v6 tagged routes at line rate at every size (8.4 Mfps-class at 128 B, 64-1500 B), same as v4 and untagged. The cap is not "VLAN tag on ingress"; remaining differences on the #250 path: ingress lan1 (10G copper SFP-T, host NIC), real TCP/UDP flows through a netns, egress to woomera over lan6, and the kernel v6 neighbour/route state. Not reproduced here.
- Not tested: 9000 B (SPG length max 1518, shared 1536 B egress MTU); sw1 lan2 ingress read after the restart matches sw2 lan3 egress, so the MIB survives a network restart.

## #250 isolated: selwyn NIC IPv6 TCP with scatter-gather, not the ASIC (2026-12-15, #250)
- Tools: `scripts/lan1_bounce.py` (UDP, hardware counters; log `tmp/logs/lan1_bounce.log`, rows `lan1_bounce.jsonl`), `scripts/v6_tcp_isolate.py` (TCP one-factor sweep; log `tmp/logs/v6_tcp_isolate.log`), `nat_bench.py v4-setup/v4-run` (v4 twin of `v6-setup`/`v6-run`), `scripts/tools/udpblast.c` now takes v6 (+ sport base, hop limit). No woomera.
- UDP path (`lan1_bounce.py`): selwyn RTL8127 (`enp7s0`, netns `bncl`, VLAN 991 sub-if or macvlan untagged, `udpblast`, N processes = N flows) -> sw2 lan1 -> ASIC route (`10.98.1.0/24`, `fd98:1::/64` via a permanent neighbour, static FDB on lan7) -> sw2 lan7 -> sw1 lan8. Sink = static FDB entry for the next-hop MAC on sw1 lan8 (egress = ingress port: ASIC drops). Counts = port MIBs (sw2 lan1 in, lan7 out, CPU port 28; sw1 lan8 in, sw1 eth0 rx) sampled above idle. pktgen is not in the Fedora kernel (no `pktgen.ko`).
- Result (2026-12-15T06:46-06:51, 3.5 s per case, sw2 lan1 10G, no pause frames): out = in = sw1 lan8 in within ~0.01 %, CPU port 0, sw1 CPU flat, drop counters 0. All of v4/v6 x untagged/VID 991 x 128/512/1500 B IP x 1/4 flows route in the ASIC with no loss. The sender is NIC-limited at 0.64-0.82 Mpps (same with 4 processes), so 1500 B reached 8.0-8.8 Gbit L2, 128 B 0.9 Gbit; the ASIC never limited.

| Family | IP B | Flows | out lan7 kpps | L2 Gbit |
|---|---|---|---|---|
| v6 tag 991 | 1500 | 4 | 723 | 8.78 |
| v6 tag 991 | 1500 | 1 | 684 | 8.31 |
| v6 untag | 1500 | 4 | 709 | 8.59 |
| v6 untag | 1500 | 1 | 700 | 8.47 |
| v4 tag 991 | 1500 | 4 | 685 | 8.32 |
| v4 tag 991 | 1500 | 1 | 684 | 8.30 |
| v4 untag | 1500 | 1 | 663 | 8.03 |
| v6 tag 991 / untag | 512 | 1 / 4 | 734-775 | 3.11-3.28 |
| v6 tag 991 / untag | 128 | 1 / 4 | 769-816 | 0.87-0.95 |

- Not in the table: 4 v4 cases (untag 1500 x4, tag 128 x1/x4, tag 512 x1) ran while another session sent through the same NIC (host rx 0.1-5.9 M frames, lan1 in > lan7 out by 8.6k-430k); their lan7 rate is still 0.64-0.79 Mpps.
- TCP reproduction without woomera: `NAT_SW_PORT=lan1 nat_bench.py setup; mode route; v6-setup; v4-setup` (ingress lan1 VID 991, egress lan1 VID 992, far prefixes `fd99:11::/64` -> `fd99:22::/64`, `10.99.11.0/24` -> `10.99.22.0/24`, both `fwd` rows, eth0 ~12 pps = no CPU), selwyn is sender and sink, iperf3 6 s:

| Case | Mbit/s |
|---|---|
| v4 TCP P1 / P4 | 9377 |
| v6 TCP P1 / P4 / reverse | 3324 / 3329 / 3323 |
| v6 TCP, `sg off` | 5762 |
| v4 TCP, `sg off` | 5875 |
| v6 TCP with `tso`, `gso`, `gro`, `rx`, `tx`, rx/tx vlan offload off, flow label off, TSQ 16 MB, BBR, Reno | 3172-3326 |
| v6 UDP (iperf3 -u, single process) | 5812 (v4: 5943), loss 0.07 % |

- Reproduced: v6 TCP caps at 3.32-3.33 Gbit/s (same as #250 3.38), v4 9.38; unchanged by streams (1/4), direction, MTU, congestion control, flow label, TSQ. No retransmits, no reordering, no ASIC drops: sw2 lan1 in = lan1 out = 298 kpps; the sender is paced by something at 1.8 ms RTT with a standing queue.
- Isolating factor: scatter-gather on the selwyn NIC (r8169, RTL8127 firmware `rtl8127a-1_0.0.5`). `ethtool -K enp7s0 sg off` lifts v6 TCP from 3.3 to 5.8 Gbit through the same ASIC path (the ASIC routes it at >= 5.8, so it is not the cap); with `sg off` v4 drops to 5.9 (CPU copy cost), so sg is the v6-only limiter on the TX path. `tso off`/`gso off` alone do not help (still sg frags). v6 UDP through the same NIC is not capped. This fits the #250 data: only the selwyn TX direction (forward v6 TCP) is slow; selwyn as receiver (reverse v6 9.27) and v4 (9.40) are fine.
- Conclusion: the ~3.4 Gbit v6 cap is selwyn's NIC/driver TX path for IPv6 TCP with scatter-gather, not sw2's ASIC routing, tag, size, egress port or neighbour state. Open: which r8169 TX path (v6 TCP + frags) paces it; whether the real woomera run changes with `sg off` (not run, woomera belongs to another session).
- Flow control: sw2 lan1 and selwyn negotiate pause (rx/tx on). Pause counters stayed 0 in every v6 run (v4: 1 pause frame once). Switching selwyn's pause off (`ethtool -A`) renegotiates the 10G link for several seconds and netifd then drops the VIDs on lan1 (re-add with `bridge vlan add`); not used further.

### #250 driver comparison and bisect (2026-12-15, selwyn kernel 7.3.8-300.fc45, `scripts/r8169_v3_*.py`)

- Setup: selwyn NIC -> sw2 lan1 VLAN 991 -> ASIC route -> lan1 VLAN 992 -> selwyn (nat_bench route), iperf3 6 s P1, retransmits in the log. Driver swaps on 07:00.0 only (driver_override + per-device bind; r8169 also drives enp5s0, never unloaded).
- Original cap (fresh boot, stock r8169): v6 P1 3330 Mbit/s with 0 retransmits; `tx-tcp6-segmentation off` 3323, `tso off` 3330, `sg off` 5737; v4 9.4 Gbit.
- Realtek `r8127` 11.017.02 on the same path (first load, sg on): v6 P1/P4 9245/9245, v4 9363/9376, v6 `sg off` 9224.
- Patched r8169 (`tools/r8169-rtl8127/`, V3 TX descriptor): v6 P1 3303, v4 P1 8975 (first load). The V3 descriptor is not the fix.
- After the first driver reloads the 3.3 cap is gone on every driver, stock included. Stock r8169 now: v6 P1 7.7-9.0 Gbit with 50-110 retransmits, v4 8.6-9.4; `sg off` is slower (6.2 v6). Spread between repeated identical points: 6.3-9.2 Gbit.
- Measured points since (exp build, v6 P1 x3 Mbit/s; v4 P1 in brackets), baseline = stock behaviour (`v3=0`):

| Point | v6 P1 x3 | v4 |
|---|---|---|
| baseline | 6827 7315 7905 | 8865 |
| baseline repeat | 6489 6322 6537 | 8635 |
| V3 descriptors | 6363 6403 6520 | 8637 |
| TDFNR 0x57=0x10 | 6918 7409 8114 | 8814 |
| MAC OCP 0xE0C0=0x4400 | 6985 6574 6461 | 9007 |
| MAC OCP 0xE0C0=0x4000 | 7000 6299 6353 | 9045 |
| V3 + TDFNR + E052 bit3 + E0C0 | 9164 7135 6497 | 8664 |
| TSO max 256000/256 segs | 8617 8549 6671 | 7075 |
| V3 + TSO max 256000/256 | 6601 6837 6591 | 8799 |
| EEE off | 7930 7723 8256 | 8149 |
| EEE tx-lpi 19 | 7404 7835 7134 | 8153 |
| coalesce rx/tx usecs 0, frames 1 | 8406 8517 8838 | 9129 |
| baseline, later (separate load) | 9056 8959 8767 | 9363 |

- No single setting removed a cap that is no longer present; only interrupt coalescing 0 / frames 1 sits above the baseline spread (8.4-8.8 vs 6.3-7.9), the later baseline (8.8-9.1) overlaps it.
- MAC OCP 0xE052 bit 3 clear alone stops traffic (iperf fails); 0xD430 = 0x45F drops the link. Not usable.
- Config diff stock vs vendor (lspci -vvv, ethtool -c/-g/-k/-a/--show-eee, register dump, `tmp/dump/diff.txt`): PCIe config identical; vendor uses MSI-X with about 34 vectors (multi-queue RSS), TX/RX ring 1024 (stock 256), Tx LPI 19 us (stock 1), TxConfig bit 6 set (TX no-close, vendor module param `tx_no_close_enable`, default on).
- Untested: vendor `tx_no_close_enable=0` (the vendor run failed on a sw2 ssh timeout), TX ring 1024 build (`r8169_v3_build.py --exp --txdesc=1024`), multi-queue/MSI-X, NAPI weight, TX no-close in r8169.
- 0xEB58 (TX descriptor format) survives driver unbind and FLR; stock r8169 clears only bit 0. After V3 or vendor, stock runs V3 mode with legacy descriptors (v4 5-50 Mbit/s). `scripts/r8169_v3_test.py` restore clears it through the exp build; `0002-*.patch` fixes it in the driver.

## Pending

- True all-port routed test (ingress ≠ egress port, #22) needs a clean **second 10G endpoint** — host has one 10G SFP+ (single-port ConnectX), twin is SFP+-only.
- Two-port L2 forwarding (2026-10-10, host on lan1, UNVR 10G SFP+ on lan8): lan1 rx +4.00 GB = lan8 tx +4.00 GB; lan1/lan8 rx_err 0, tx_err 0, 2 rx drops over 4 GB. Switch clean at line rate. Rates were endpoint-limited: UNVR→host 93 Mbit/s (UNVR `al_eth` TX bug), UNVR RX FCS errors (348 err / 13694 drop), bidir 2.5-3.6 Gbit/s. The UNVR is not a clean L3 endpoint.
- Candidate in-switch traffic sources for #22: Smart Packet Generator (#70), OAM loopback (DS §7.27).
