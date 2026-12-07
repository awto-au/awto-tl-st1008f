# SNMP MIB comparison: TP-Link JetStream MIB bundle vs our OpenWrt `snmpd` (#79)

Static comparison. Nothing here was walked on hardware.

## Inputs

- Vendor MIB text: TP-Link's public JetStream bundle (`TP-Link_JetStream Switch_MIB`, 2022-08-31) and L2 bundle (2024-02-29), stored in `/vendors/tp-link/sources/{jetstream-mib,l2-switch-mib}/` (manifest, SHA-256, licence: `/vendors/tp-link/README.md`).
- Not offered per model: TL-ST5008F / TL-ST1008F are absent from the support site's MIB model list (TL-SX3008F, SX3016F, SG34xx are listed, all pointing at these two generic bundles).
- Bundle content: 104 modules, 2058 private `OBJECT-TYPE` (root `1.3.6.1.4.1.11863`) plus a bundled RFC1213-MIB (190). Only standard import: `ifIndex` from RFC1213-MIB (18 modules). It contains no IF-MIB / BRIDGE / ENTITY / LLDP text, so "what the unit serves under standard OIDs" is still unknown (needs the walks below).
- Parser: `python3 -I scripts/mib_objects.py DIR [--modules|--objects|--map]`.
- Handler names of the running vendor firmware: [MANAGED-FEATURES.md § SNMP](MANAGED-FEATURES.md#snmp) (BRIDGE, P/Q-BRIDGE subset, RMON, DISMAN, RADIUS client + 142 private tables).
- Omada polling: `awto-omada/docs` lists no polled OIDs (it documents the TDCP/inform path). Ranking below = monitoring value, not a measured poll list.
- Ours: `snmpd` + `luci-app-snmpd` via `./dev.py openwrt-snmp`, `lldpd` in the image (`scripts/build_openwrt.py`), plus the pass_persist helper below. Stock net-snmp build; module list on the image not walked ("unverified" = net-snmp default).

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
| IF-MIB ifTable/ifXTable `.2.2`, `.31.1.1` | `TPLINK-PORTCONFIG` + standard | net-snmp, 1 row per netdev; HC octets, ifInErrors, ifOutDiscards overridden by helper (ethtool -S) | helper `.31.1.1.1.6/.10`, `.2.2.1.14/.19` | S, written |
| IP-MIB, ICMP, TCP, UDP | yes | yes | none | - |
| HOST-RESOURCES, UCD | no (private `SYSMONITOR`) | yes | none (extra) | - |
| ENTITY-MIB `.47.1.1.1` | `SYSINFO` (private) | helper: chassis + SFPs, cols 2,4,5,6,7,11,12,13 | HardwareRev/Firmware/SoftwareRev, entPhysicalIsFRU, entAliasMapping | S |
| ENTITY-SENSOR-MIB `.99.1.1.1` | private `DDM*` (57 objects) | helper: SFP temp/Vcc/bias/TX/RX, SoC temp | thresholds (entPhySensorValueUpdateRate fixed 1000) | S, written |
| LLDP-MIB `1.0.8802.1.1.2` | `LLDP*` private + standard | lldpd AgentX (not enabled) | enable agentx in snmpd + `lldpd -x` | S, config |
| BRIDGE-MIB `.17.1`, `.17.4.3` | yes | helper: dot1dBase, BasePort, dot1dStp scalars + port table, dot1dTpFdb | dot1dStpPortForwardTransitions, dot1dTpPortTable, dot1dStatic | S, written |
| Q-BRIDGE `.17.7.1.2.2` | `L2BRIDGE`, `DOT1Q-VLAN` | helper: dot1qBase, dot1qTpFdb, dot1qVlanStatic, dot1qPvid | dot1qVlanCurrent, dot1qVlanForwardAll, ForbiddenEgress always 0 | S, written |
| IEEE8023-LAG-MIB `1.2.840.10006.300.43` | `TPLINK-LAG` (17) | helper: dot3adAggTable, AggPortListTable, AggPortTable (partial) | dot3adAggPortStats/Debug/X, teamd and static LAGs | S, written |
| P-BRIDGE | yes | none | skip | - |
| RMON-MIB `.16` | `SNMPRMON` (60) | helper: etherStatsTable (cols 1-21 where `ethtool -S` has the key) | history, alarm, event groups | S, written |
| SNMP-TARGET / NOTIFICATION / VACM / USM | yes | net-snmp (v2c RO, LAN) | none | - |
| DISMAN-PING / TRACEROUTE | yes | partial (unverified) | skip | - |
| RADIUS-AUTH/ACC-CLIENT-MIB | yes | none | skip until 802.1X/AAA | - |
| Traps (~30 families) | yes | none configured | linkup/down, coldstart: `trapsink`; DDM/temp/loop/storm: events to `snmptrap` | M |
| TP-Link private `11863` (2058 objects) | yes | none | not needed (Omada does not poll them); only DDM and SYSMONITOR have a replacement (above) | skip |

## Helper `st1008f-snmp-pass`

- File: `openwrt/linkcheck/files/usr/libexec/st1008f-snmp-pass BASE-OID` (POSIX sh + awk). Python is not on the image (no `python3` in `CONFIG_PACKAGE_*` of `build_openwrt.py`), and the slot is 14.5 MiB: shell keeps it at 15 KB. Same style as `st1008f-sfpwatch` / `st1008f-metricsd`.
- One process per registered OID; each builds only the rows under its BASE, snapshot cached 5 s of uptime (a walk reads one consistent table).
- Served OIDs (standard, no private root):

| OID | Object | Source |
|---|---|---|
| `.1.3.6.1.2.1.31.1.1.1.6.<ifIndex>` | ifHCInOctets (counter64) | `ethtool -S lanN` `ifInOctets` |
| `.1.3.6.1.2.1.31.1.1.1.10.<ifIndex>` | ifHCOutOctets (counter64) | `ifOutOctets` |
| `.1.3.6.1.2.1.2.2.1.14.<ifIndex>` | ifInErrors | `ifInErrors`, else sum of `*CRCAlignErrors` |
| `.1.3.6.1.2.1.2.2.1.19.<ifIndex>` | ifOutDiscards | `ifOutDiscards` |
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
| `.1.3.6.1.2.1.16.1.1.1.{1..21}.<ifIndex>` | etherStats Index, DataSource, DropEvents, Octets, Pkts, Broadcast, Multicast, CRCAlign, Undersize, Oversize, Fragments, Jabbers, Collisions, 64..1518 buckets, Owner, Status | `ethtool -S lanN` (counter32 = value mod 2^32) |

- Counter source: `ethtool -S` (ASIC MIB) as asked; kernel `statistics/*` is the per-counter fallback. #94 (hardware.md) says DSA `get_stats64` already reads the ASIC MIB, so the stock IF-MIB columns may already be right: the override only matters if `ethtool -S` names differ from `/proc/net/dev`. Check with walk 1 below.
- `ethtool -S` key names (`ifInOctets`, `ifOutOctets`, `ifInErrors`, `ifOutDiscards`) are from the driver naming in ROUTING-OFFLOAD.md (`ifOutDiscards`), not seen on this image: if a key is absent the fallback applies silently.
- SNMP types used: `counter64`, `octet` (hex, for MAC rows), `objectid`, `timeticks`, `gauge`, `counter`, `integer`, `string`. Whether this net-snmp build's `pass_persist` accepts `counter64` and `octet` is unverified (documented types: integer, gauge, counter, timeticks, ipaddress, objectid, string).
- RMON `ethtool -S` key names (`etherStatsPkts64Octets`, `rx_etherStatsBroadcastPkts`, ...) are guesses (`RMON_SPEC` in the helper); a column whose key is absent is omitted, never faked. Fix `RMON_SPEC` from `ethtool -S lan1` on the walk.
- LAG: kernel bonding only (`/sys/class/net/bondN/bonding`); MIB indices follow ifIndex. sysfs names (`ad_partner_key`, `ad_partner_mac`, `bonding_slave/ad_*`) are from the kernel bonding ABI, not seen on this image; a missing file omits the row. Column numbers are from memory of IEEE8023-LAG-MIB (stats table cross-checked with the netdata `_std-lag-mib` profile); no MIB text on the host.
- Kernel STP only: no MSTP, root/BPDU guard (`TPLINK-SPANNING-TREE` private objects stay unserved). `port_no` hex/decimal format is read with shell arithmetic; unverified.
- Skipped by design: multicast FDB entries, devices that are not bridge members (lan5 in the test), bridge-self rows.
- `set` returns `not-writable`.

## snmpd config (ship step)

- File delivery: `build_openwrt.py` copies `openwrt/linkcheck/files` whole into the image (`LINKCHECK`, `copytree`, modes kept): helper at `/usr/libexec/st1008f-snmp-pass`, registrar at `/usr/sbin/st1008f-snmp-pass-config`, `etc/uci-defaults/93_st1008f_snmp_pass`.
- Registration is prepared and OFF until the sw2 walk passes (owner 2026-12-07); the enable file stays manual, never in the image:
  - `st1008f-snmp-pass-config on|off|dry-run|status`: one uci `config pass` per root (`miboid`, `prog = helper + root`, `persist 1`) in `/etc/config/snmpd`, then `snmpd restart`. `dry-run` only prints the uci commands.
  - `./dev.py`-style entry: `python3 scripts/openwrt_snmp.py --pass-helper dry-run|on` (default `off`); runs the registrar after the normal snmpd setup.
  - uci-defaults 93 registers at first boot only if `/etc/st1008f-snmp-pass.enable` exists (not shipped).
- Roots registered (9): `.1.3.6.1.2.1.99`, `.47.1.1.1`, `.31.1.1.1.6`, `.31.1.1.1.10`, `.2.2.1.14`, `.2.2.1.19`, `.17`, `.16.1.1` (all under `1.3.6.1.2.1`), and `.1.2.840.10006.300.43.1` (LAG-MIB). Equivalent snmpd.conf: `pass_persist <root> /usr/libexec/st1008f-snmp-pass <root>`.
- Unverified until the walk: the OpenWrt snmpd uci keys (`pass` section, `miboid`/`prog`/`persist`, args inside `prog`); that the deeper IF-MIB column registrations win over net-snmp's built-in ifTable.
- LLDP-MIB: `master agentx` in snmpd + `lldpd -x`; no verified uci key, not part of the registrar. Add after the walk.

## Ranked gaps (monitoring value first)

| # | Gap | Why | State |
|---|---|---|---|
| 1 | LLDP-MIB via lldpd AgentX | topology, neighbour names | config only |
| 2 | ENTITY-SENSOR from hwmon | optics health, standard OIDs | helper written, host-tested |
| 3 | IF-MIB hardware counters | rates for ASIC-forwarded traffic | helper written; may already be right (#94) |
| 4 | `dot1qTpFdb` + BRIDGE-MIB ports | client MAC to port, what a controller shows as location | helper written (dynamic only) |
| 5 | ENTITY-MIB inventory | model/serial/module list | helper written |
| 6 | dot1dStp*, dot1qVlan* | STP/VLAN state | helper written, host-tested |
| 6b | LAG-MIB | LAG state | helper written (bonding 802.3ad only) |
| 7 | Traps: link, DDM, loop, storm, temp | alarm parity | open, M |
| 8 | RMON etherStats | vendor UI parity | helper written (key names unverified) |
| 9 | Private subtrees, P-BRIDGE, RADIUS | no consumer | skip |

## Hardware checks (not run)

Run from the host against our unit (`SW` = bench unit IP, community from `~/.snmp/snmp.conf`):

1. `snmpwalk -v2c -On $SW 1.3.6.1.2.1.31.1.1.1.6` and `... 1.3.6.1.2.1.2.2.1.14`: rows per lanN, counter64 accepted, helper wins over built-in.
2. `snmpwalk -v2c -On $SW 1.3.6.1.2.1.99.1.1.1` and `... 1.3.6.1.2.1.47.1.1.1`: sensor values vs `cat /sys/class/hwmon/hwmon*/temp1_input`.
3. `snmpwalk -v2c -On $SW 1.3.6.1.2.1.17.4.3` and `... 1.3.6.1.2.1.17.7.1.2.2`: rows vs `bridge fdb show br br-lan`.
4. `snmpwalk -v2c -On $SW 1.3.6.1.2.1.17.2` and `... 1.3.6.1.2.1.17.7.1.4`: vs `cat /sys/class/net/br-lan/bridge/*`, `bridge vlan show`.
5. `snmpwalk -v2c -On $SW 1.2.840.10006.300.43.1` (needs a configured 802.3ad bond) vs `cat /sys/class/net/bond*/bonding/ad_*`.
6. `snmpwalk -v2c -On $SW 1.3.6.1.2.1.16.1.1`: vs `ethtool -S lan1`; fix `RMON_SPEC` key names.
7. `ethtool -S lan1`: confirm the key names above. Full step list: sw2 run sheet (not in repo: `tmp/c79-sw2-run.md`).

Against a vendor unit (owner, one-off, TL-ST5008F or any JetStream; `VU` = its IP): `snmpwalk -v2c -On $VU 1.3.6.1.2.1 > vendor-std.txt` (standard subtrees actually served), `snmpwalk -v2c -On $VU 1.3.6.1.2.1.99`, `... 1.3.6.1.2.1.47`, `... 1.3.6.1.2.1.17`, `... 1.0.8802.1.1.2` (LLDP), `... 1.3.6.1.4.1.11863.6.96` (DDM). Diff the OID sets against ours.
