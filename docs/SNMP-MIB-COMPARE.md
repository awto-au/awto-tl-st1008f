# SNMP MIB comparison: TP-Link ST5008F v2 firmware vs our OpenWrt `snmpd` (#79)

Static desk comparison. Nothing here was walked on hardware.

## Inputs and what is missing

- Vendor side: handler-name list from the static RE in [MANAGED-FEATURES.md § SNMP](MANAGED-FEATURES.md#snmp) only. The firmware ships no MIB text files.
- Not in the repo and not under `/vendors` (no `tp-link` or `omada` vendor dir): a vendor OID list, a live vendor `snmpwalk`, TP-Link's published private MIB files.
- Our side: `snmpd` + `luci-app-snmpd` via `./dev.py openwrt-snmp` (`scripts/openwrt_snmp.py`), `lldpd` + `luci-app-lldpd` in the image (`scripts/build_openwrt.py`). Stock OpenWrt net-snmp build. Module list on the image not walked: rows marked "unverified" are from net-snmp defaults.
- To obtain (public only, no firmware): TP-Link support-site MIB bundle for the TL-ST5008F / JetStream line (`TPLINK-*-MIB`); optional one-off `snmpwalk -v2c -On` of a vendor unit by the owner.

## Table

| MIB / subtree | Vendor firmware | Our `snmpd` | Source of our data | Gap / action |
|---|---|---|---|---|
| SNMPv2-MIB `system` | yes | yes | net-snmp, uci `sysName` = hostname | none |
| IF-MIB `ifTable`/`ifXTable` | yes, per port | yes, 1 row per netdev (ports + bridge + CPU) | kernel netdev stats; DSA counters are CPU-path only (#94) | ethtool-MIB (hardware) counters not exposed: port octets undercount hardware-forwarded traffic. Fix: pass_persist feeding `ethtool -S` MIB counters into `ifXTable` HC. M |
| IP-MIB, ICMP, TCP, UDP | yes | yes | net-snmp | none |
| HOST-RESOURCES, UCD | no | yes | net-snmp | none (extra) |
| ENTITY-MIB | not listed in handler names | no | n/a | physical inventory (chassis, ports, SFP modules) for NMS. Static table from board id + `ethtool -m`. M |
| ENTITY-SENSOR-MIB (DDM, temp) | no: DDM in private `tplinkDdmInfoEntry` | no | hwmon: SoC `cpu_thermal`, SFP DDM (`temp/vcc/bias/tx/rx`), copper PHY temp (as `st1008f-metricsd`) | pass_persist or `extend` script reading hwmon, SFF-8472 values as entPhySensor rows. Replaces vendor private DDM table. M |
| LLDP-MIB (`lldpRem*`, `lldpLocPort*`) | yes (traps too) | no by default | `lldpd` AgentX (`lldpd -x`, `agentx` on in snmpd) | enable AgentX master in snmpd + lldpd `-x`; S |
| BRIDGE-MIB `dot1dBase/Stp/Tp/Static` | yes | no (net-snmp has no bridge module) | kernel bridge: sysfs `bridge/`, `bridge fdb`, STP state | pass_persist: dot1dBasePortTable, dot1dStpPortTable, dot1dTpFdbTable. M |
| P-BRIDGE `dot1dExtBase`, traffic class | yes | no | n/a | skip (low use) |
| Q-BRIDGE `dot1qBase`, `dot1qTpFdb`, VLAN tables | `dot1qFdbEntry`, `dot1qTpFdbEntry` | no | `bridge vlan`, `bridge fdb` | dot1qTpFdbTable (MAC to port; what Omada shows as client location) and dot1qVlanStatic. M, same helper as BRIDGE-MIB |
| RMON-MIB (4 groups) | yes | no | ethtool `-S` rmon histogram counters (RTL93xx) | etherStats from MIB counters; same helper as the IF-MIB fix. M |
| SNMP-TARGET / NOTIFICATION / VACM / USM | yes | yes (net-snmp, v3 via `net-snmp-create-v3-user`) | net-snmp | none; ours is v2c RO, LAN-only |
| DISMAN-PING / TRACEROUTE | yes | partial (unverified) | net-snmp | skip |
| RADIUS-AUTH/ACC-CLIENT-MIB | yes | no | n/a | skip until 802.1X/AAA (#79 gap 13) |
| POWER-ETHERNET-MIB | `tpPoe*`, no backend on 5008F | n/a | no PoE on this board | none |
| TP-Link private (142 tables: `tplink*`, `tp*`) | yes | no | n/a | not needed: Omada does not poll them (MANAGED-FEATURES § SNMP). Only `tplinkDdm*` and `tpSysMonitor*` have a standard replacement (ENTITY-SENSOR, HOST-RESOURCES/UCD) |
| Traps | ~30 families | none configured | n/a | linkup/linkdown and coldstart are net-snmp built-in once `trapsink` set. DDM/temp/loop/storm traps: hotplug or `st1008f-sfpwatch` events to `snmptrap`. M |

## Ranked gaps (Omada / monitoring value first)

| # | Gap | Why | Size |
|---|---|---|---|
| 1 | LLDP-MIB via lldpd AgentX | topology, neighbour names in Omada/NMS | S |
| 2 | ENTITY-SENSOR from hwmon (SFP DDM, SoC temp) | optics health without private OIDs | M |
| 3 | IF-MIB counters from hardware MIB (ethtool -S) | rates are wrong for ASIC-forwarded traffic | M |
| 4 | Q-BRIDGE `dot1qTpFdb` + BRIDGE-MIB ports/STP | MAC location, STP/loop state | M |
| 5 | ENTITY-MIB inventory | model/serial/module list | M |
| 6 | Traps: link, DDM, loop, storm, temp | alarm parity | M |
| 7 | RMON etherStats | vendor UI parity only | M |
| 8 | TP-Link private subtrees, P-BRIDGE, RADIUS MIBs | no consumer | skip |

Gaps 2-5 can share one `snmpd` `pass_persist` helper (Python on the image) reading hwmon, ethtool and `bridge`; one helper, one script, one OID root per MIB.
