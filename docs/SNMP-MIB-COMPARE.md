# SNMP MIB comparison: TP-Link JetStream MIB bundle vs our OpenWrt `snmpd` (#79)

Static comparison. Nothing here was walked on hardware.

## Inputs

- Vendor MIB text: TP-Link's public JetStream bundle (`TP-Link_JetStream Switch_MIB`, 2022-08-31) and L2 bundle (2024-02-29), stored in `/vendors/tp-link/sources/{jetstream-mib,l2-switch-mib}/` (manifest, SHA-256, licence: `/vendors/tp-link/README.md`).
- Not offered per model: TL-ST5008F / TL-ST1008F are absent from the support site's MIB model list (TL-SX3008F, SX3016F, SG34xx are listed, all pointing at these two generic bundles).
- Bundle content: 104 modules, 2058 private `OBJECT-TYPE` (root `1.3.6.1.4.1.11863`) plus a bundled RFC1213-MIB (190). Only standard import: `ifIndex` from RFC1213-MIB (18 modules). It contains no IF-MIB / BRIDGE / ENTITY / LLDP text, so "what the unit serves under standard OIDs" is still unknown (needs the walks below).
- Parser: `python3 -I scripts/mib_objects.py DIR [--modules|--objects|--map]`.
- Handler names of the running vendor firmware: [MANAGED-FEATURES.md § SNMP](MANAGED-FEATURES.md#snmp) (BRIDGE, P/Q-BRIDGE subset, RMON, DISMAN, RADIUS client + 142 private tables).
- Omada polling: `awto-omada/docs` lists no polled OIDs (it documents the TDCP/inform path). Ranking below = monitoring value, not a measured poll list.
- Ours: `snmpd` + `luci-app-snmpd` via `./dev.py openwrt-snmp`, `lldpd` in the image (`scripts/build_openwrt.py`), plus the pass_persist helper below. Stock net-snmp build.

## Vendor private subtree vs standard replacement

| Vendor module group | OBJECT-TYPEs | Standard counterpart | Ours | Gap |
|---|---|---|---|---|
| `TPLINK-DDM*` (8 modules) | 57 | ENTITY-SENSOR-MIB | helper `.99` | thresholds/config not served (read-only values) |
| `TPLINK-LLDP*` (5) | 195 | LLDP-MIB + EXT-DOT1/3/MED | lldpd AgentX | config only |
| `TPLINK-L2BRIDGE` | 34 | dot1dTpFdb, dot1qTpFdb | helper `.17` | dynamic table only; static/filter open |
| `TPLINK-DOT1Q-VLAN` | 15 | Q-BRIDGE dot1qVlan* | helper `.17.7.1` | static table + pvid; dot1qVlanCurrent open |
| `TPLINK-PORTCONFIG` | 61 | IF-MIB | net-snmp + helper | none for counters; speed/duplex cfg = ethtool |
| `TPLINK-SNMPRMON` | 60 | RMON-MIB | helper `.16.1.1` | etherStats only; history/alarm/event open |
| `TPLINK-SPANNING-TREE` | 62 | BRIDGE-MIB dot1dStp* | helper `.17.2` | MSTP, guards: kernel STP has none |
| `TPLINK-SYSINFO`, `SYSMONITOR` | 25 | system, ENTITY, HOST-RESOURCES/UCD | net-snmp + helper `.47` | none |
| `TPLINK-SNMPNOTIFICATIONHOST` | 14 | SNMP-TARGET/NOTIFICATION | net-snmp | none |
| `TPLINK-LAG` | 17 | IEEE8023-LAG-MIB | helper `1.2.840.10006.300.43.1` | kernel bonding 802.3ad only; stats, Debug, AggPortX open |
| `TPLINK-SYSLOG` | 15 | SYSLOG-MIB | none | skip |
| `TPLINK-POWER-OVER-ETHERNET` | 42 | POWER-ETHERNET-MIB | n/a | no PoE on this board |
| Other ~75 modules (ACL, DHCP*, QoS, VRRP, PIM, RIP, 802.1X, AAA, ...) | ~1461 | none (private only) | none | no consumer |

- Mapped: 597 of 2058 private objects have a standard counterpart (25 modules); 1461 are private-only features.
- Counts from `mib_objects.py --map` (MAP table in the script).

## Table

| MIB / OID subtree | Vendor MIB | Our `snmpd` | Gap | Size |
|---|---|---|---|---|
| SNMPv2-MIB `system` `1.3.6.1.2.1.1` | yes (firmware) | yes, sysName = hostname | none | - |
| IF-MIB ifTable/ifXTable `.2.2`, `.31.1.1` | `TPLINK-PORTCONFIG` + standard | net-snmp, 1 row per netdev; HC octets, ifInErrors, ifOutDiscards = kernel statistics (DSA, ASIC MIB), equal to `ethtool -S` where a key exists (sw2 2026-12-09) | none | - |
| IP-MIB, ICMP, TCP, UDP | yes | yes | none | - |
| HOST-RESOURCES, UCD | no (private `SYSMONITOR`) | yes | none (extra) | - |
| ENTITY-MIB `.47.1.1.1` | `SYSINFO` (private) | helper: chassis + SFPs, cols 2,4,5,6,7,11,12,13 | HardwareRev/Firmware/SoftwareRev, entPhysicalIsFRU, entAliasMapping | S |
| ENTITY-SENSOR-MIB `.99.1.1.1` | private `DDM*` (57 objects) | helper: SFP temp/Vcc/bias/TX/RX, SoC temp | thresholds (entPhySensorValueUpdateRate fixed 1000) | S, written |
| LLDP-MIB `1.0.8802.1.1.2` | `LLDP*` private + standard | lldpd 1.0.22 built without SNMP (no `-x`, no libnetsnmp link); snmpd already has `master agentx` | image build option `CONFIG_LLDPD_WITH_SNMP=y` + lldpd uci `agentxsocket` | S, build |
| BRIDGE-MIB `.17.1`, `.17.4.3` | yes | helper: dot1dBase, BasePort, dot1dStp scalars + port table, dot1dTpFdb | dot1dStpPortForwardTransitions, dot1dTpPortTable, dot1dStatic | S, written |
| Q-BRIDGE `.17.7.1.2.2` | `L2BRIDGE`, `DOT1Q-VLAN` | helper: dot1qBase, dot1qTpFdb, dot1qVlanStatic, dot1qPvid | dot1qVlanCurrent, dot1qVlanForwardAll, ForbiddenEgress always 0 | S, written |
| IEEE8023-LAG-MIB `1.2.840.10006.300.43` | `TPLINK-LAG` (17) | helper: dot3adAggTable, AggPortListTable, AggPortTable (partial) | dot3adAggPortStats/Debug/X, teamd and static LAGs | S, written |
| P-BRIDGE | yes | none | skip | - |
| RMON-MIB `.16` | `SNMPRMON` (60) | helper: etherStatsTable, 7 real columns (below) | history, alarm, event groups | S, written |
| SNMP-TARGET / NOTIFICATION / VACM / USM | yes | net-snmp (v2c RO, LAN) | none | - |
| DISMAN-PING / TRACEROUTE | yes | partial (unverified) | skip | - |
| RADIUS-AUTH/ACC-CLIENT-MIB | yes | none | skip until 802.1X/AAA | - |
| Traps (~30 families) | yes | none configured | linkup/down, coldstart: `trapsink`; DDM/temp/loop/storm: events to `snmptrap` | M |
| TP-Link private `11863` (2058 objects) | yes | none | not needed (Omada does not poll them); only DDM and SYSMONITOR have a replacement (above) | skip |

## Helper `st1008f-snmp-pass`

- Input: hwmon values and SFP identity come from the `st1008f-optics` snapshot (docs/MONITORING.md#optics-snapshot-79); no hwmon read or `ethtool -m` in the helper. Snapshot older than 6 s => no sensor/SFP rows.
- Crate: `openwrt/snmp-pass` (Rust, std only, zero dependencies) -> `/usr/libexec/st1008f-snmp-pass BASE-OID`. Cross-build `scripts/build_snmp_pass.py` (mips_24kc musl, same recipe as the Omada agent); binary 659 KB stripped, 216 KB `xz -9e`, slot 14.5 MiB. No python or shell on the request path.
- One process per registered OID; each builds only the rows under its BASE into one sorted in-memory table, rebuilt at most every TTL (5 s of uptime, `ST1008F_TTL`); get/getnext are a binary search, no fork.
- Per rebuild, forks only for what has no file source: `bridge fdb show` + `bridge vlan show` (`.17`), `ethtool -S lanN` per port (`.16.1.1`); each bounded by a 3 s limit (fdb dump ~0.4 s on the SoC).
- Syslog line (once per episode) goes straight to `/dev/log`; test overrides: `ST1008F_SYSFS_ROOT`, `ST1008F_STATE`, `ST1008F_OPTICS_DIR`, `ST1008F_BRIDGE`, `ST1008F_TTL`.
- Served OIDs (standard, no private root):

| OID | Object | Source |
|---|---|---|
| `.1.3.6.1.2.1.47.1.1.1.1.{2,4,5,6,7,11,12,13}.<idx>` | entPhysical Descr, ContainedIn, Class, ParentRelPos, Name, SerialNum, MfgName, ModelName | chassis 1 (DT model); SFP `100+N` named `lanN SFP` from `ethtool -m` (vendor name/PN/SN, cached 600 s); sensors `1000+10N+k` |
| `.1.3.6.1.2.1.99.1.1.1.{1..8}.<idx>` | entPhySensor Type, Scale, Precision, Value, OperStatus, Units, ValueTimeStamp, ValueUpdateRate | hwmon: SoC `cpu_thermal` (idx 2), `sfp_pN` temp/Vcc/bias (celsius/voltsDC/amperes, scale milli) and TX/RX (dBm x100 from uW) |
| `.1.3.6.1.2.1.17.1.{1,2,3}.0`, `.17.1.4.1.{1..5}.<port>` | dot1dBase address/numPorts/type; dot1dBasePort, IfIndex, Circuit, discards | bridge sysfs; dot1dBasePort = N of `lanN` |
| `.1.3.6.1.2.1.17.4.3.1.{1,2,3}.<mac>` | dot1dTpFdb Address, Port, Status (learned 3, self 4) | `bridge fdb show br br-lan` |
| `.1.3.6.1.2.1.17.7.1.2.2.1.{2,3}.<vlan>.<mac>` | dot1qTpFdb Port, Status | same, VLAN from `vlan N` (else 1) |
| `.1.3.6.1.2.1.17.2.{1,2,5,6,7,8,9,11,12,13,14}.0` | dot1dStp spec, priority, DesignatedRoot, RootCost, RootPort, MaxAge, HelloTime, ForwardDelay (+ Bridge* copies) | sysfs `bridge/` (1/100 s); RootPort = dot1dBasePort of the kernel `port_no` |
| `.1.3.6.1.2.1.17.2.15.1.{1..9}.<port>` | dot1dStpPort Port, Priority, State, Enable, PathCost, DesignatedRoot/Cost/Bridge/Port | sysfs `brif/lanN/`; kernel state 3 forwarding -> 5, 4 blocking -> 2, 0 -> disabled 1 |
| `.1.3.6.1.2.1.17.7.1.1.{1..5}.0` | dot1qBase version, max VLAN id, max VLANs, NumVlans, Gvrp (off) | `bridge vlan show` |
| `.1.3.6.1.2.1.17.7.1.4.3.1.{1..5}.<vid>` | dot1qVlanStatic Name (`VLAN<vid>`), EgressPorts, ForbiddenEgress (0), UntaggedPorts, RowStatus | `bridge vlan show`; portlist bit = dot1dBasePort N (port 1 = 0x80) |
| `.1.3.6.1.2.1.17.7.1.4.5.1.1.<port>` | dot1qPvid | `bridge vlan show` PVID flag |
| `1.2.840.10006.300.43.1.1.1.1.{1..8,10}.<bond ifIndex>` | dot3adAgg Index, MAC, ActorSystemPriority/ID, AggregateOrIndividual (1), ActorAdmin/OperKey, PartnerSystemID, PartnerOperKey | `bondN/bonding/ad_*` (only bonds in mode 802.3ad) |
| `1.2.840.10006.300.43.1.1.2.1.1.<agg>` | dot3adAggPortListPorts | slaves whose `ad_aggregator_id` = the bond's active aggregator; bit per ifIndex (1 = 0x80) |
| `1.2.840.10006.300.43.1.2.1.1.{1,4,5,13,21,23}.<port ifIndex>` | dot3adAggPort Index, ActorAdmin/OperKey, AttachedAggID (bond ifIndex, 0 = other aggregator), ActorOperState, PartnerOperState | `lanN/bonding_slave/ad_*` |
| `.1.3.6.1.2.1.16.1.1.1.{1,2,3,4,5,7,8,20,21}.<ifIndex>` | etherStats Index, DataSource, DropEvents, Octets, Pkts, Multicast, CRCAlign, Owner, Status | DropEvents = `ethtool -S` `DropEvents`; Octets/Pkts/Multicast/CRC = kernel `statistics/` (counter32 = value mod 2^32) |

- IF-MIB columns are not served by the helper: net-snmp already reads kernel `statistics/*` (DSA `get_stats64` = ASIC MIB, #94); `ethtool -S` has no `ifInOctets`/`ifOutOctets`/`ifInErrors` key, only `ifOutDiscards` (16 vs `tx_dropped` 17 on lan6, same counter sampled apart). Override removed.
- `ethtool -S lanN` keys on this image: `tx_packets`, `tx_bytes`, `rx_packets`, `rx_bytes` (do not match the kernel counters: lan4 rx_bytes 0.75 GB vs 30 GB), `ifOutDiscards`, `dot1dTpPortInDiscards`, `DropEvents`, `tx_{Broadcast,Multicast}Pkts`, `tx_{CRCAlignErrors,Undersize,Oversize}Pkts`, `tx_{Fragments,Jabbers,Collisions}`, `{rx,tx}_PktsFlexibleOctets*`, `rx_MacDiscards`, ... No rx size buckets, no rx broadcast/undersize/oversize/fragment/jabber.
- RMON etherStats real columns: 3, 4, 5, 7, 8 plus index/source/owner/status. Omitted (no rx source): 6 Broadcast, 9-12, 13 Collisions, 14-19 size buckets. Octets/Pkts/Multicast/CRC verified against `statistics/` (lan4 `rx_bytes` mod 2^32, `rx_packets`, `multicast` equal).
- Types accepted by this net-snmp `pass_persist` (sw2 2026-12-09): `integer`, `gauge`, `counter`, `timeticks`, `objectid`, `string`, `octet` (shown as Hex-STRING), `counter64` (probe OID, value 30276175085 > 2^32, returned as Counter64).
- FDB: `bridge fdb show` lists each learned MAC twice (`master` row and the ASIC `self` copy); `self` rows are skipped, dot1dTpFdb keeps the first VLAN per MAC. Bridge is `switch` (vlan_filtering) on rc6k, `br-lan` on older images (autodetected).
- LAG: kernel bonding only (`/sys/class/net/bondN/bonding`); MIB indices follow ifIndex. No bond on the image: walk returns nothing (expected); sysfs names and column numbers are unverified (host test only).
- Kernel STP only: no MSTP, root/BPDU guard (`TPLINK-SPANNING-TREE` private objects stay unserved). RootPort via `port_no` matched on sw2 (root via lan5, port_no 2).
- Skipped by design: multicast FDB entries, devices that are not bridge members (lan5 in the test), bridge-self rows.
- `set` returns `not-writable`.

## snmpd config (ship step)

- File delivery: `build_openwrt.py` copies `openwrt/linkcheck/files` whole into the image (`LINKCHECK`, `copytree`, modes kept): registrar `/usr/sbin/st1008f-snmp-pass-config`, `etc/uci-defaults/93_st1008f_snmp_pass`.
- `build_openwrt.py` still copies only `openwrt/linkcheck/files`: the binary is not in an image build until the overlay (`tmp/snmp-pass/overlay`) is wired in.
- Registration is ON: uci-defaults 93 runs `st1008f-snmp-pass-config stage` at first boot (uci commit, no restart). The `/etc/config/snmpd` entries survive sysupgrade.
  - `st1008f-snmp-pass-config on|stage|off|dry-run|status`: one uci `config pass` per root (`miboid`, `prog = helper + root`, `persist 1`) named `st1008f_pass_N`; `on` also restarts snmpd.
  - Live on a unit: `python3 scripts/openwrt_snmp.py --pass-helper on` or run the registrar on the box.
- Roots (5): `.1.3.6.1.2.1.99`, `.1.3.6.1.2.1.47.1.1.1`, `.1.3.6.1.2.1.17`, `.1.3.6.1.2.1.16.1.1`, `.1.2.840.10006.300.43.1`. Verified on sw2: uci keys `pass`/`miboid`/`prog`/`persist` produce `pass_persist <root> <helper> <root>` in `/var/run/snmpd.conf`; one helper process per root, started on the first request, idle = 0 CPU.
- LLDP-MIB: snmpd.conf already has `master agentx` + `agentXSocket /var/run/agentx.sock`. lldpd in the image is built without SNMP, so it needs `CONFIG_LLDPD_WITH_SNMP=y` in the image config (init script gates `-x -X <agentxsocket>` on it) and `agentxsocket` in `/etc/config/lldpd`. Not a runtime config change; lldpRemTable unverified.

## Measured on sw2 (rc6k, 2026-12-09, bench idle apart from lan4 traffic)

- Walk script: `scripts/snmp_pass_walk.py` (community from secrets, output `tmp/logs/snmpwalk/<ip>/`). Host test: `scripts/test_snmp_pass.py` (+ `cargo test` in `openwrt/snmp-pass`).
- Per-walk wall time of one root: `.99` 0.44 s, `.47.1.1.1` 0.53 s, `.17` 1.16 s (334 rows), `.16.1.1` 0.30 s, LAG/LLDP < 0.05 s.
- All roots in sequence (`scripts/optics_cpu_bench.py`, snmpd + helpers + their forks): 2.1 s CPU (2 runs 2.10, 2.12). Split of the Rust run: snmpd 1.24 s, helpers 0.87 s (`.17` 0.55 s incl. the fdb dump, `.47` 0.12, `.99` 0.10, `.16` 0.09). net-snmp ifXTable poll for comparison: 43 ms ([MONITORING.md](MONITORING.md#cost-on-the-switch-sw2-2026-10-14-openwrt-main-0ad1348-cpu-1000-mhz-same-daemons)). Poll these roots at 60 s or slower (~3.5 % of one CPU per full cycle at 60 s; idle cost 0).
- Open: the fdb dump cost is the kernel reading the ASIC table for `self` rows (`brforward`/`master`-only dumps cost ~0 but sysfs `brforward` has no VLAN); a netlink request with NTF_MASTER would drop it (needs the `libc` crate).
- Walk limit: worst walk 1.16 s x 1.25 = 1.5 s -> 2 s (`WALK_S`); a walk that ends later is a FAIL naming root and limit. Three parallel walks of `.17` returned identical 342-line output; no helper crash or hang, snmpd log clean.
- First request after `snmpd restart` times out (5 s) while snmpd starts.
- Value checks: ENTITY-SENSOR vs hwmon (lan3 SFP temp 37750 = 37.75 C, Vcc 3321 mV, TX 500 uW = -301 dBm x100, RX 13 uW = -1886) and ENTITY vendor/PN/SN vs `ethtool -m` equal. dot1dTpFdb/dot1qTpFdb: 38 rows = 38 unique unicast MACs in `bridge fdb show` (ASIC `realtek_otto_fdb`: 29 entries, aging between reads). dot1dStp root id/cost/port, per-port state (lan7 blocking, lan1/lan3 disabled) equal `bridge link` / sysfs. Q-BRIDGE: VLAN 1, egress/untagged `FF`, PVID 1 on all 8 ports equal `bridge vlan show`.
- Finding: hwmon `curr1_input` (SFP bias) reads 6 on lan3/lan4 while `ethtool -m` shows 71.5 mA: the helper serves the hwmon value (driver scaling issue, not the helper).

## Ranked gaps (monitoring value first)

| # | Gap | Why | State |
|---|---|---|---|
| 1 | LLDP-MIB via lldpd AgentX | topology, neighbour names | needs `CONFIG_LLDPD_WITH_SNMP=y` (image build) |
| 2 | ENTITY-SENSOR from hwmon | optics health, standard OIDs | served, walk-verified (sw2) |
| 3 | IF-MIB hardware counters | rates for ASIC-forwarded traffic | already right via net-snmp (kernel = ASIC MIB) |
| 4 | `dot1qTpFdb` + BRIDGE-MIB ports | client MAC to port, what a controller shows as location | served, walk-verified (dynamic only) |
| 5 | ENTITY-MIB inventory | model/serial/module list | served, walk-verified |
| 6 | dot1dStp*, dot1qVlan* | STP/VLAN state | served, walk-verified |
| 6b | LAG-MIB | LAG state | served when a bond exists (none on sw2: untested on hardware) |
| 7 | Traps: link, DDM, loop, storm, temp | alarm parity | open, M |
| 8 | RMON etherStats | vendor UI parity | 5 real columns, rest omitted (no rx keys in `ethtool -S`) |
| 9 | Private subtrees, P-BRIDGE, RADIUS | no consumer | skip |

## Hardware checks

- Done on sw2 (above). Re-run: `python3 scripts/snmp_pass_walk.py [--ip IP] [root...]`.
- Open: bond walk (needs an 802.3ad bond), lldpRemTable (needs the lldpd SNMP build).

Against a vendor unit (owner, one-off, TL-ST5008F or any JetStream; `VU` = its IP): `snmpwalk -v2c -On $VU 1.3.6.1.2.1 > vendor-std.txt` (standard subtrees actually served), `snmpwalk -v2c -On $VU 1.3.6.1.2.1.99`, `... 1.3.6.1.2.1.47`, `... 1.3.6.1.2.1.17`, `... 1.0.8802.1.1.2` (LLDP), `... 1.3.6.1.4.1.11863.6.96` (DDM). Diff the OID sets against ours.
