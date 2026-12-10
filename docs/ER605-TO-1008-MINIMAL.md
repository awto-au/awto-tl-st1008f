# ER605 to TL-ST1008F: minimal replacement setup (#215)

- Goal: the house gateway role of the TP-Link ER605 on our OpenWrt image, nothing more.
- Source: live OC200 Omada Open API, site `Sapphire`, GET only, read 2026-12-10. ER605 v1.0, fw 1.3.2 (build 20251030), MAC 60-A4-B7-5F-AE-BB, LAN IP 192.168.25.254.
- Raw dump: `private/er605/*.json` (gitignored, tokens redacted). Not in the repo: public WAN IP, DDNS, SNMP community, VPN users (none configured anyway).
- Rule: one NAT interface only. Multi-WAN, load balance, link backup: not carried over (none configured on the ER605 either).
- Not readable through the Open API: live DHCP lease table (-35912) and the gateway IPv6 detail (-39501). The DHCP DNS value `auto` is not resolved to an address by the API (see Gaps).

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
- DHCP option 6: `auto` = hand out the router (needs lease capture to confirm). Ours: `dhcp.lan.dhcp_option='6,192.168.25.254'` or leave default (dnsmasq advertises itself).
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
- SNMP: snmpd present (`luci-app-snmpd`); config only. Community stays out of the repo.
- Syslog: `system.@system[0].log_ip=192.168.25.11 log_port=514 log_proto=udp`. Size 0.
- NTP: `system.ntp.enabled=1` with the default pool, or the LAN NTP host if one exists.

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
- Image: rc6n not yet booted or flashed; start the services only from the router profile.
- Router profile: shipped opt-in (below), not yet booted; WAN port/VLAN and ALG still open.
- DHCP DNS `auto`: confirm what the ER605 hands out (live lease capture, not possible through the API).
- ALG: decide yes/no; if yes the helper kmods and a stack-path exception for those flows.
- PD size: confirm /60 vs ISP offer when ours first requests it.
- ASIC routing stays off for the NAT box; the ASIC path for non-NAT/IPv6 traffic bypasses fw4 (#59, ROUTING-OFFLOAD.md), so no ASIC offload of WAN-facing flows in the first cut.
- WAN-side port and VLAN placement vs the ER605's current wiring: check with `cabling_map.py` before the swap.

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
- revert: `uci import` of the saved four packages, services disabled and stopped, sysctl file and `/etc/st1008f-router/` removed. Changes to those four packages made after apply are lost.
- Fallback interaction (not touched by the profile):
  - `network.lan_fb` 192.168.0.1/24 stays an alias on `switch.1` next to 192.168.25.254; DHCP serves only `lan`.
  - `st1008f-mgmt-fallback` puts `st1008f.mgmt.fallback` (192.168.25.57/24) only on `lanN` that are NOT bridge members, `noprefixroute`, own table 57, forwarding 0; input accept via `iifname "lan*"`. It overlaps the new LAN subnet but adds no main-table route.
  - WAN as a VLAN on a bridge member (not a bare detached `lanN`) is deliberate: a detached WAN port would get the fallback address and an input accept from the ISP side.
  - `lan6` (default-boot DHCPv6 client on the LAN device) is disabled by apply, restored by revert.
- Not covered: NAT ALG helpers (owner decision pending), SNMP, NTP, port forwards, DHCP DNS `auto` capture, cut-over. Open: bridge STP sends BPDUs out of the WAN port; dnsmasq answers the reservation names over DNS (ER605 has no local records); registry `dhcp_pool` says .100-.179, profile uses the ER605 .100-.149.
- Stock defaults already match most timeouts: `11-nf-conntrack.conf` has established 7440, udp 60, udp_stream 180; only icmp 30 is new. Syncookies is the kernel default.
- Tests: `python -m unittest scripts/test_router_profile.py` (real wrapper against a fake `uci`, no hardware).
- fw4 start order: build log warns `firewall init not in buildroot, START unchanged` in rc6l, rc6m and rc6n alike (glob `build_dir/.../firewall4-*/root/...` never matches; build_dir holds only `version.date`). rc6m rootfs has `S19firewall` before `S20network`. Correctness holds: `hotplug.d/iface/20-firewall` reloads fw4 on `ifup` of a zone interface. Cost: fw4 runs once before the bridge (1.4-2.1 s, #114) plus reloads.
