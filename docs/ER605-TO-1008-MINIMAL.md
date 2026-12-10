# ER605 to TL-ST1008F: minimal replacement setup (#215)

- Goal: the house gateway role of the TP-Link ER605 on our OpenWrt image, nothing more.
- Source: live OC200 Omada Open API, site `Sapphire`, GET only, read 2026-12-10. ER605 v1.0, fw 1.3.2 (build 20251030), MAC 60-A4-B7-5F-AE-BB, LAN IP 192.168.25.254.
- Raw dump: `private/er605/*.json` (gitignored, tokens redacted). Not in the repo: public WAN IP, DDNS, SNMP community, VPN users (none configured anyway).
- Rule: one NAT interface only. Multi-WAN, load balance, link backup: not carried over (none configured on the ER605 either).
- Not readable through the Open API: live DHCP lease table (-35912) and the gateway IPv6 detail (-39501). The DHCP DNS value `auto` is resolved by a lease capture ([below](#er605-dhcp-lease-capture-2026-12-10)).

## ER605 feature set in use

| Feature | ER605 uses |
|---|---|
| WAN | yes: 1 WAN (port WAN), IPv4 DHCP (unicast DHCP on), MTU 1500, default MAC (no clone), DNS from the ISP via DHCP |
| WAN IPv6 | yes: DHCPv6 + prefix delegation (requested size /60), got a global /64 on WAN |
| LAN | yes: one network `Default`, VLAN 1, 192.168.25.254/24, no other VLANs, no isolation |
| DHCPv4 server | yes: pool .100-.149 (50), lease 120 min, DNS `auto`, no custom options, local domain set |
| DHCP reservations | yes: 33, all enabled, none with options, IPs .10-.246 (outside pool); all exported to IP-MAC binding list |
| LAN IPv6 | yes: SLAAC + RA (valid 86400 s, preferred 14400 s), RDNSS from the WAN PD |
| DNS | forwarding only: DNS proxy off, DNS cache off, 0 local records, 0 DNS override |
| Port forwarding | 2 rules (http 80, https 443 to one LAN host :81), both DISABLED. Effectively none active |
| One-to-one NAT / DMZ | no / no |
| NAT ALG | yes: FTP, H323, PPTP, SIP, IPsec all on (factory default) |
| Firewall / ACL | no custom gateway ACLs (list empty), no URL filter, no time ranges |
| Firewall tuning | session timeouts set (TCP established 7440 s, UDP stream 180 s, UDP other 60 s, ICMP 30 s, other 600 s, TCP SYN-sent 120 s); SYN cookies on, send redirects on, receive redirects off, broadcast ping off |
| Attack defense | all off |
| VPN | none: 0 IPsec/OpenVPN/L2TP/PPTP/WireGuard/SSL/GRE sites, servers, clients, users |
| QoS / bandwidth control | none: 0 rules, VoIP prioritisation off, default rate-limit profile (no limits), WAN QoS not configured |
| DDNS | none configured |
| UPnP | off |
| Static / policy routes | none |
| IP-MAC binding | feature off (the 33 reservations are marked exportable only) |
| Load balance / link backup | none (single WAN) |
| IGMP | proxy/snooping on, v2, upstream WAN (IPTV off, 0 multicast rules, mDNS 0 rules) |
| NTP | site NTP setting off (device default) |
| SNMP | v2c on (community in secrets), v3 off; used by monitoring |
| Syslog | remote logging on, to 192.168.25.11:514 |

## Image today (present vs missing)

Source: `tmp/openwrt-build/bin/targets/realtek/rtl930x/*.manifest` (local build 2026-12-07), `scripts/build_openwrt.py`, `openwrt/linkcheck/files/etc/uci-defaults/`. The realtek target is `DEVICE_TYPE:=basic`, so the router default set is NOT pulled in; only `firewall4` and `odhcp6c` are added by the target.

| Item | State |
|---|---|
| firewall4, nftables-json, kmod-nft-core/-nat/-offload/-fib, kmod-nf-flow, conntrack | present |
| fw4 `flow_offloading=1`, `flow_offloading_hw=1` | present (`92_st1008f_nat_offload`, only when unset) |
| zc fast path + flowtable feed | present (`55-st1008f-zc` hotplug; NAT.md) |
| odhcp6c (DHCPv6 client, PD) | present |
| netifd, dropbear, uhttpd + luci, snmpd, lldpd, collectd | present |
| dnsmasq 2.93 (DHCPv4 server + DNS forwarder), odhcpd-ipv6only (RA, DHCPv6 on LAN) | installed in rc6n (candidate, not flashed), no rc.d link: not started at boot |
| ppp, ppp-mod-pppoe | missing, not needed (WAN is DHCP) |
| NTP client | `sysntpd` is busybox ntpd (in base); check it is enabled |
| remote syslog | logd (base); config only |
| VPN, DDNS, UPnP, SQM packages | missing, not needed |
| fw4 zones, WAN/LAN network, DHCP config | no router config shipped: `lan` is 192.168.1.1 static or the default-boot fallback; `uci-defaults` carry only steering, offload, SNMP, optics; one `mgmt-fallback` input rule for `lan*` |

Image size (sysupgrade, 14.5 MiB = 15,204,352 B slot; rc6d recipe build 2026-12-10): rc6m 11,535,024 B, rc6n 11,797,168 B (+262,144 B = one 256 KiB step; dnsmasq 231,668 B + odhcpd 108,736 B unpacked), headroom 3,407,184 B.

## Minimal equivalents

Path column: ASIC = routed in the switch, bypasses nftables (ROUTING-OFFLOAD.md). zc = zero-copy in-place fast path fed by the nftables flowtable (NAT.md). CPU = normal stack.

### WAN IPv4 (DHCP)
- Package: none new (netifd `dhcp` proto).
- UCI: `network.wan.proto=dhcp`, `network.wan.device=<wan vlan dev>`, `network.wan.mtu=1500`, `network.wan.peerdns=1`.
- WAN is one port in its own VLAN (not in the LAN bridge); LAN = bridge/VLAN 1 with 192.168.25.254/24 (ER605 address, keep it).
- Path: zc for NAT flows; the first packets, conntrack and ICMP errors stay CPU. Plain ASIC routing must stay OFF on the NAT box (`l3_default_v4=0`): it bypasses NAT.
- Size: 0. Gap: none.

### WAN IPv6 (DHCPv6-PD) and LAN SLAAC/RA
- Packages: odhcp6c (present), odhcpd-ipv6only (add).
- UCI: `network.wan6.proto=dhcpv6`, `reqprefix=60`, `reqaddress=try`; `network.lan.ip6assign=64`; `dhcp.lan.ra=server`, `dhcp.lan.dhcpv6=disabled`, `dhcp.lan.ra_slaac=1`, RDNSS via `dhcp.lan.dns` (default).
- Path: routed IPv6 TCP/UDP can ride zc (`300-63`, no NAT rewrite); RA, ICMPv6, fragments CPU. ASIC v6 default routing (`l3_default_v6`) skips the firewall: leave off unless the PIE drop rules (ROUTING-OFFLOAD.md) are chosen.
- Size: odhcpd binary 108,736 B (rc6n). Gap: the ER605 PD size comes from the ISP; confirm `reqprefix` against the lease (ER605 asked /60).

### NAT (masquerade) + firewall
- Packages: firewall4 (present).
- UCI sketch:
  - `firewall.@defaults[0]`: `input=REJECT output=ACCEPT forward=REJECT flow_offloading=1 flow_offloading_hw=1 synflood_protect=1` (SYN cookies; `net.ipv4.tcp_syncookies=1` is the kernel default).
  - zone `lan` (network lan): ACCEPT/ACCEPT/ACCEPT. zone `wan` (networks wan, wan6): `input=REJECT output=ACCEPT forward=REJECT masq=1 mtu_fix=1`. forwarding `lan` -> `wan`.
  - default fw4 rules for DHCPv6 reply, ICMPv6, IGMP stay (ER605 passes IGMP).
- ER605 has no custom ACLs, so no extra rules. Default WAN-in drop = ER605 behaviour.
- Path: zc via the flowtable (`flags offload`), measured 1.67 Gbit/s IPv4 TCP (NAT.md). CPU for new flows.
- Size: 0. Gap: none.

### DHCPv4 server + reservations
- Package: dnsmasq (add).
- UCI: `dhcp.lan.start=100 limit=50 leasetime=2h`; `dhcp.lan.dhcpv4=server`; one `config host` per reservation (`name`, `mac`, `ip`), 33 entries; `dhcp.@dnsmasq[0].domain=<local domain>`, `local=/<domain>/`, `expandhosts=1`.
- Path: CPU (control plane, low rate). Size: dnsmasq binary 231,668 B (rc6n; dnsmasq vs dnsmasq-full: the ER605 needs no ipset/dnssec/DHCPv6 in dnsmasq, take plain `dnsmasq`; RA/DHCPv6 are odhcpd's job). Reservations: `scripts/dhcp_hosts_from_registry.py` renders `config host` from `ip-registry.toml` (modes reserved|both, status active|planned) to `tmp/dhcp-hosts.uci` and cross-checks `private/er605/dhcp_reservations.json` by MAC+IP.
- Keep the same pool and lease so clients stay put at cut-over; the ER605 must be off when ours serves (one DHCP server).

### DNS
- ER605: forwarder only, no cache, no records. Equivalent: dnsmasq with `option noresolv 0`, upstream from WAN DHCP (`peerdns=1`), `cachesize` default (a cache is free, not an ER605 feature, optional).
- DHCP option 6: `auto` = the router itself (captured, [below](#er605-dhcp-lease-capture-2026-12-10)). Ours: leave default (dnsmasq advertises its own LAN address); no `dhcp_option` override in the profile.
- Path: CPU. Size: part of dnsmasq.

### Port forwards (2, disabled)
- UCI: `firewall.@redirect`: `src=wan dest=lan proto=tcp src_dport=80 dest_ip=<host> dest_port=81 enabled=0` (and 443). Carry over disabled, or drop.
- Path: DNAT flows ride zc like any NAT flow after the first packet. Gap: none.

### NAT ALG (FTP/H323/PPTP/SIP/IPsec on)
- Kernel helper modules (`kmod-nf-nathelper-extra`: ftp, sip, h323, pptp; IPsec passthrough is plain ESP/NAT-T) are not in the image. Needs a check whether the house uses any of these; likely FTP/SIP/PPTP unused. If wanted: add the kmods and `firewall.@defaults[0].auto_helper=1`.
- Path: helper-tracked flows must stay on the stack, not zc. Size: a few kmods, not measured. Gap: decide, default not needed.

### Session timeouts
- sysctl: `net.netfilter.nf_conntrack_tcp_timeout_established=7440`, `..._udp_timeout_stream=180`, `..._udp_timeout=60`, `..._icmp_timeout=30`, `..._tcp_timeout_syn_sent=120`, `..._generic_timeout=600`.
- Optional: Linux defaults work; setting them keeps behaviour identical. zc entries refresh from conntrack stats (NAT.md). Size 0.

### IGMP (proxy/snooping on)
- No IPTV/mDNS/multicast routing configured. Not needed on the first cut. ASIC IGMP snooping on the switch is separate (switch features).

### SNMP, syslog, NTP
- SNMP: snmpd present (`luci-app-snmpd`); config only. Community stays out of the repo; the profile takes it from the device option `st1008f.router.snmp_community` (set from secrets `omada.snmp_community`, e.g. by `openwrt_snmp.py`; never in the repo).
- Syslog: `system.@system[0].log_ip=192.168.25.11 log_port=514 log_proto=udp`. Size 0.
- NTP: ER605 dump has only `ntpEnable=false` (no NTP service for the LAN, no server list). Profile: `system.ntp.enabled=1`, `enable_server=0`; image server list kept, else the OpenWrt pool.

## Ordered minimal first cut (house LAN)

1. Cabling: WAN on one SFP+/RJ45 port in its own VLAN, house LAN on the rest (a single NAT interface; unplug other uplinks, cage-loop hazard in CLAUDE.md).
2. `network`: `lan` 192.168.25.254/24 (bridge/VLAN 1), `wan` dhcp (MTU 1500), `wan6` dhcpv6 `reqprefix=60`.
3. `firewall`: default fw4 plus `lan`/`wan` zones, `masq=1` on wan, `flow_offloading=1`, `flow_offloading_hw=1`; ASIC default routing off.
4. Add `dnsmasq` + `odhcpd-ipv6only`; pool .100-.149, 2 h lease, 33 reservations generated from the registry, local domain, upstream DNS from the WAN.
5. RA/SLAAC on lan (`ra=server`, `ip6assign=64`, RDNSS).
6. Syslog to 192.168.25.11:514, SNMP community from secrets, NTP.
7. Optional (as the ER605 has them): disabled http/https redirects, session timeout sysctls, ALG helpers.
8. Cut-over: ER605 off first (single DHCP server), then ours up on the same IP .254 so static clients keep their gateway.

## Not needed

- Multi-WAN, load balance, link backup, virtual WAN, WAN MAC clone, DHCP options, one-to-one NAT, DMZ.
- Any VPN (IPsec, OpenVPN, L2TP, PPTP, WireGuard, SSL, GRE): none configured on the ER605.
- QoS, bandwidth control, SQM, VoIP prioritisation: none configured.
- DDNS, UPnP, URL filter, time ranges, attack defense, IP-MAC binding enforcement, static and policy routes, IPTV, mDNS repeater.
- PPPoE (`ppp`, `ppp-mod-pppoe`): WAN is DHCP.
- Omada gateway adoption of the image: separate work in #215/#79; this doc covers only function.

## Done (2026-12-10, #215)

- Image: `dnsmasq` + `odhcpd-ipv6only` added to `SEED` in `build_openwrt.py`; image `tmp/openwrt-7.4-bump35f-rc6n-flash-sysupgrade.bin` 11,797,168 B, md5 `2ec9602e6e75ffbc4c18c8704501c8b4` (361 s, rc6d recipe env, ramload key `openwrt-ours-rc6n`). Not flashed.
- Default off: the stock `dhcp` config serves DHCPv4 on `lan`, so `BUILD_OFF` stages the two init scripts with `START`/`STOP` set only when `IPKG_INSTROOT` is empty. Image has no `/etc/rc.d/*dnsmasq` or `*odhcpd` link (unsquashfs of the sysupgrade rootfs); `/etc/init.d/<n> enable` on the box still works. Behaviour matches rc6m (192.168.0.1 fallback, `mgmt-fallback`).
- Reservations (`dhcp_hosts_from_registry.py`, registry vs 33 ER605 entries): 29 match by MAC+IP, 0 conflicts, 0 registry-only, 4 ER605-only: `.64` truenas (registry `legacy`, decommissioned), `.31` `.32` `.33` selwyn NICs (registry mode `static`, ER605 still has a reservation).

## Gaps needing code or a decision

- Reservations: decide the 4 ER605-only entries (drop truenas; selwyn static NICs keep or drop) before cut-over.
- Image: rc6o (rc6n + profile overrides + ALG kmods) flashed on sw2 only; services start only from the router profile.
- Router profile: opt-in (below), tested on sw2 against a fake ISP ([test environment](#router-test-environment-2026-12-10)); WAN port/VLAN still open for the real cut-over.
- ALG (owner 2026-12-10): carry over ftp, h323, pptp, sip(udp); ESP/IKE = generic conntrack (the kernel has no ESP helper). Helper-tracked flows leave the zero-copy path; SIP over TCP not covered (fw4's table has udp only).
- PD size: confirm /60 vs ISP offer when ours first requests it.
- ASIC routing stays off for the NAT box; the ASIC path for non-NAT/IPv6 traffic bypasses fw4 (#59, ROUTING-OFFLOAD.md), so no ASIC offload of WAN-facing flows in the first cut.
- WAN-side port and VLAN placement vs the ER605's current wiring: see [WAN placement](#wan-placement-2026-12-10); owner picks port and unit.

## Router profile (opt-in, off by default)

- Command `st1008f-router-profile apply|revert|status [--now]` (ash wrapper, no python on the image) + plain UCI batch files in `/usr/share/st1008f-router/` (`base.uci`, `sysctl.conf`; `hosts.uci` + `domain.uci` rendered from the registry at image build by `scripts/router_profile_render.py`). Not in uci-defaults, init.d or rc.d: an image without `apply` behaves as before (192.168.0.1 fallback, `mgmt-fallback`).
- Needs `st1008f.router.wan_port` (`lanN`) and `st1008f.router.wan_vlan` (2-4094); either unset = refuses before any change. Create: `touch /etc/config/st1008f; uci set st1008f.router=router`.
- apply:
  - saves `uci export` of network, firewall, dhcp, system to `/etc/st1008f-router/` (kept by sysupgrade);
  - `lan` static 192.168.25.254/24, `ip6assign=64`; WAN = bridge-vlan `wan_vlan` with `wan_port:u*` (port leaves VLAN 1, stays a bridge member), `wan` dhcp on `switch.<vid>` MTU 1500, `wan6` dhcpv6 `reqprefix=60`;
  - fw4: `flow_offloading=1`, `flow_offloading_hw` = current value (default 1, `92_st1008f_nat_offload`), wan zone `masq=1`/`mtu_fix=1` (stock zones and lan->wan forwarding already ship);
  - dhcp: `lan` start 100 limit 50 leasetime 2h, `ignore` removed, `ra=server`, `ra_slaac=1`, `dhcpv6=disabled`; local domain from the registry; 29 reservations from the registry; no local records added;
  - syslog 192.168.25.11:514 udp; `/etc/sysctl.d/12-st1008f-router.conf` (tcp established 7440, udp 60, udp_stream 180, icmp 30, syncookies 1);
  - `dnsmasq` and `odhcpd` enabled; running system unchanged until `--now` (network + firewall reload, services restart; drops a LAN SSH session) or a reboot.
- SNMP (apply, only if `st1008f.router.snmp_community` is set and `/etc/config/snmpd` exists; else skipped with a message):
  - `snmpd.public` com2sec: community from the option, source `st1008f.router.snmp_source` (default 192.168.25.0/24), `public6` deleted (v2c read-only, v3 off), sysLocation/sysContact emptied (ER605 values), snmpd enabled.
  - `st1008f_pass_*` sections (`st1008f-snmp-pass-config`) untouched. Community charset `A-Za-z0-9._~@%+=:,-`; never printed by apply/status.
  - Prior `snmpd` package and enabled state saved and restored by revert; profile off = snmpd config unchanged.
- NTP (apply): `system.ntp` client on, server off (ER605 value), server list kept or OpenWrt pool added; `--now` restarts `sysntpd`.
- revert: `uci import` of the saved packages (network, firewall, dhcp, system, snmpd when applied), services disabled and stopped, sysctl file and `/etc/st1008f-router/` removed. Changes to those four packages made after apply are lost.
- Fallback interaction (not touched by the profile):
  - `network.lan_fb` 192.168.0.1/24 stays an alias on `switch.1` next to 192.168.25.254; DHCP serves only `lan`.
  - `st1008f-mgmt-fallback` puts `st1008f.mgmt.fallback` (192.168.25.57/24) only on `lanN` that are NOT bridge members, `noprefixroute`, own table 57, forwarding 0; input accept via `iifname "lan*"`. It overlaps the new LAN subnet but adds no main-table route.
  - WAN as a VLAN on a bridge member (not a bare detached `lanN`) is deliberate: a detached WAN port would get the fallback address and an input accept from the ISP side.
  - `lan6` (default-boot DHCPv6 client on the LAN device) is disabled by apply, restored by revert.
- Owner decisions 2026-12-10: pool stays .100-.149; reservation names stay in local DNS; ALGs carried over (below); no STP on the WAN port.
- ALG: kmods `nathelper` (ftp), `-h323`, `-pptp`, `-sip` in the image (autoloaded at every boot, also with the profile off: ftp/h323/pptp/sip flows are helper-tracked and off the zero-copy path in any boot); fw4 binds them from its built-in helper table (`auto_helper`, set explicitly on the wan zone). pptp prints a kernel deprecation notice (allowlisted).
- WAN port STP: `wan-bpdu` (fw4 include, written by apply) drops 01:80:c2:00:00:00 both ways with tc flower `skip_hw` on the WAN port; LAN ports keep STP. The kernel bridge has no per-port BPDU filter.
- Overrides (`st1008f.router.*`, defaults = house values; used by the test environment): `lan_ip`, `lan_prefix`, `wan_flags` (`u*` default, `t`), `syslog_ip`, `syslog_port`, `domain`, `hosts_file`, `lan_vlan` + `lan_vlan_ports` (LAN on its own bridge VLAN), `snmp_community`, `snmp_source`. `wan_port` + `wan_vlan` still mandatory.
- Not covered: cut-over; port forwards exist only as the test rule.
- Stock defaults already match most timeouts: `11-nf-conntrack.conf` has established 7440, udp 60, udp_stream 180; only icmp 30 is new. Syncookies is the kernel default.
- Tests: `python -m unittest scripts/test_router_profile.py` (real wrapper against a fake `uci`, no hardware).
- fw4 start order: build log warns `firewall init not in buildroot, START unchanged` in rc6l, rc6m and rc6n alike (glob `build_dir/.../firewall4-*/root/...` never matches; build_dir holds only `version.date`). rc6m rootfs has `S19firewall` before `S20network`. Correctness holds: `hotplug.d/iface/20-firewall` reloads fw4 on `ifup` of a zone interface. Cost: fw4 runs once before the bridge (1.4-2.1 s, #114) plus reloads.

## Router test environment (2026-12-10)

- `./dev.py router-test` ([scripts/router_test.py](../scripts/router_test.py)): fake ISP + LAN clients in selwyn netns on the generator NIC (Realtek, sw2 lan4), VLAN 991 (LAN 10.99.1.0/24) / 992 (WAN 10.99.2.0/24); nothing routed into 192.168.25.0/24; fake registry (33 hosts, 29 reservations, `test.invalid`), syslog sink 10.99.1.3, internet host 45.54.76.5. Log `tmp/logs/router_test.log`, rows `tmp/logs/router_test.jsonl`.
- sw2 reaches the house only through selwyn's enp6s0 (lan4); apply moves lan4 into the test VLANs, so sw2 is managed from netns `lanc3` while applied. After lan4 flaps NetworkManager loses selwyn's DHCP lease (no house uplink on sw2): the script re-adds 192.168.25.34/24 on enp6s0.
- ISP side: dnsmasq (DHCPv4 + DNS), `scripts/router_test_isp6.py` (RA with M flag + RDNSS, DHCPv6-PD /60; no tool on selwyn delegates prefixes).
- Run 2026-12-10 ~12:55, rc6o on sw2 (slot b), selwyn load1 1.1 on 16 CPUs, one run, no loops: 47 PASS, 3 FAIL, 3 SKIP. After the harness fixes below (rerun 2026-12-10 16:53, rc6o): 50 PASS, 0 FAIL, 3 SKIP.
  - PASS: refuses without wan options (no change); apply --now; DHCPv4 lease, reservation (reserved MAC gets its address), pool .100-.149 + 29 dhcp-host, options (router, dns, domain, 2 h); WAN DHCPv4; DHCPv6-PD /60 received; RA with RDNSS, SLAAC in the delegated /60; local reservation names, local domain not forwarded; NAT source = WAN address; conntrack timeouts + syncookies; syslog at the sink; port forward (test rule); helper modules + fw4 `ct helper` objects; SIP Via/Contact rewritten; no BPDUs out of the WAN port (control before apply 6 per 7 s, applied 0, after reboot 0); reboot persistence applied and reverted; revert = prior UCI exactly (also after reboot); check-log clean.
  - Paths (3 s, -P2, short rows, not controlled results): zero-copy 1319 Mbit/s with 463349 flowtable-fed zc forwards; stack path (zc=0) 136 Mbit/s with 0 zc forwards.
  - SKIP: `lan_fb` 192.168.0.1 fallback (sw2's kept config has no `network.lan_fb`); pptp/h323/ESP flows (no peers on selwyn, nothing installed): module + helper objects only.
- Harness bugs fixed (three; all test faults, profile unchanged):
  - DNS forward: the test host was 198.51.100.5 (TEST-NET-2); dnsmasq `stop-dns-rebind` logs "possible DNS-rebind attack" for documentation ranges and drops the answer (client saw NOERROR, empty). Host moved to 45.54.76.5 (netns-local, never routed).
  - FTP active: the fake server dialled the data connection from 10.99.2.1 (interface primary address); the ALG expectation (`conntrack -L expect`) is for src = server address, so it never matched. Server now binds its own address for the data connection.
  - `applied: dnsmasq + odhcpd running` raced the async netifd reload (odhcpd up a few s after `apply --now` returned): now waits up to 15 s.
- Bugs found and fixed: `live()` did not restart `log` (syslog target stayed old until reboot); `revert --now` left a deprecated PD address on switch.1 and the BPDU filter (flush + delete after the reloads). The rc6o image predates the last two fixes (copy of the wrapper on sw2 `/usr/sbin`, overlay).

## WAN placement (2026-12-10)

Sources: `cabling_map.py --no-omada --no-diff` run 2026-12-10T21:15+11:00 (LLDP + FDB, both 1008s, read-only); OC200 dump `private/er605/` (read 2026-12-10, no new Omada contact); `network-map-2026-11-09.md` in awto-terminal.

### ER605 today
- WAN: physical port 1 `WAN`, label `superloop`, IPv4 DHCP, MTU 1500, default MAC (WAN MAC = LAN MAC +1, no clone), DHCPv6-PD /60.
- ISP side VLAN: none. `vlanId=0`, QoS tag off: untagged DHCP on the ISP cable. WAN speed 1G class (link speed code 3).
- LAN: network `Default` VLAN 1, 4 interfaces (LAN + WAN/LAN1-3), no other VLANs.
- ER605 is NOT a direct LLDP/FDB neighbour of either 1008 cage. Its MAC shows in FDBs only as a learned house-LAN source (sw1 lan1/6/7/8, sw2 lan1/3/4/6/7/8 FDB entries on ports with no module or via trunks).
- Which switch and port the ER605 LAN cable lands on: only the Omada topology of 2026-11-09 (SG2008P port 8, 1G, "Omada topology", unverified). Not confirmed from either LLDP end.

### 1008 cabling now (LLDP, both ends where seen)
| Port | Partner |
|---|---|
| sw1 lan1 | GLC-T 1G, us48 ge4 |
| sw1 lan5 | 10G fibre, sw2 lan5 (trunk, 26 MACs) |
| sw1 lan6 / lan7 | 10G fibre, us48 xe50 / xe49 |
| sw1 lan8 | 10G fibre, sw2 lan7 (bench loop, #110) |
| sw1 lan2-4 | down, no module |
| sw2 lan2 | GLC-T 1G, SG2008P port 6 (trunk, 22 MACs, house LAN) |
| sw2 lan4 | 10G-T, selwyn enp6s0 (router-test generator) |
| sw2 lan6 | 10G fibre, woomera enp0s2 |
| sw2 lan1 / lan3 / lan8 | down (GLC-T, 10G-T, SR modules fitted) |

- No 1008 port is cabled to the ISP/ONT. Nothing the 1008 sees carries an untagged ISP VLAN.
- Router-test sw2 lan4 sits in test VLANs 991/992 only while the profile is applied.

### Recommendation (owner decides)
- `wan_vlan`: internal bridge-VLAN id only (ISP is untagged). Any unused id 2-4094 except 991/992, e.g. 100. `wan_flags` default `u*` (untagged on the wire) is correct; do not tag toward the ISP.
- `wan_port`: a free copper port taking the ISP cable. 1G ISP link needs a GLC-T/SFP-10G-T module: sw2 has idle modules in lan1 (GLC-T) and lan3 (SFP-10G-T); sw1 lan2-4 are empty cages.
- Unit: the unit that takes over the ER605 role carries the house trunks. sw1 is the house-attached unit (lan1 + three fibres to us48/sw2); sw2 is the bench/free unit (flash/reboot any time, owner 2026-11-28), good for the dry run, not the permanent gateway.
  - Dry run: sw2, `wan_port=lan1` (GLC-T) or `lan3`, ISP cable never connected: apply/revert already tested (#215).
  - Cut-over: sw1, `wan_port=lan2`, GLC-T module fitted; house LAN stays on lan1/lan5-8 (VLAN 1, 192.168.25.254).
- LAN port set = every other bridge member (VLAN 1). Unplug the other uplinks (ER605 LAN, one of us48 xe49/xe50) before bridging: STP is on, but sw1 lan8 <-> sw2 lan7 and the two us48 fibres are existing loops (#110).
- ER605 must be powered off at cut-over: same .254 and DHCP pool.

### Unknown
- Physical ER605 LAN cable end (SG2008P port 8 is from the 2026-11-09 Omada topology only). Needs SG2008P LLDP/FDB for port 8 (Omada read or switch CLI; not done here).
- ISP medium (ONT/modem model, port), and whether the ISP binds the DHCP lease to the ER605 WAN MAC (default MAC, no clone configured). If it does, a first request from the 1008 may be refused until the lease expires or the MAC is cloned.
- PD size /60 vs ISP offer.
- Which port the ISP cable uses on the ER605 side is known (port 1); the far end is not on any 1008, so how long the cable is and whether it reaches sw1 is a site question.

## ER605 DHCP lease capture (2026-12-10)
- Method: `scripts/dhcp_capture_er605.py`; one DISCOVER/REQUEST from a throwaway netns + macvlan (random locally-administered MAC) on selwyn's house-LAN NIC (enp5s0), released (udhcpc `-R`), netns removed. Selwyn's own config untouched. Log `tmp/logs/dhcp_capture_er605.log`. Owner-approved one request, 2026-12-10T21:25+11:00.
- Server 192.168.25.254; lease offered .139 (pool .100-.149).
- Offer = ACK options:
  - 1 subnet mask 255.255.255.0; 3 router 192.168.25.254; 28 broadcast 192.168.25.255
  - 6 DNS servers 192.168.25.254, 192.168.25.254 (router twice)
  - 15 domain `dnt.com.au`
  - 51 lease 7200 s (T1 3600, T2 6300)
  - 42 NTP: absent; 119 search list: absent; 12 hostname: absent
- Profile: nothing to change.
  - Option 6: leave dnsmasq default (advertises its own LAN address = the router once it owns .254); no `dhcp_option`. Pinned by `test_dhcp_dns_is_router_itself`.
  - Option 15: profile already sets dnsmasq `domain` from the registry (`dnt.com.au`).
  - Lease 2 h and router = LAN IP already match. No NTP option: clients keep their own sources.
