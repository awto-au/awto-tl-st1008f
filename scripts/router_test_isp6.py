#!/usr/bin/env python3
"""Fake ISP IPv6 side for ./dev.py router-test (#215): RA (M flag + RDNSS) and a DHCPv6 prefix-delegation server.

- Runs inside the `isp` netns on the generator NIC's VLAN 992 sub-interface (started by scripts/router_test.py).
- DHCPv6: SOLICIT/REQUEST/RENEW/REBIND/CONFIRM/RELEASE; one PD prefix of --plen per client DUID from --pool;
  IA_NA answered NoAddrsAvail. No DHCPv6 server exists on the dev box (dnsmasq cannot delegate prefixes).
- Log: path from --log (router_test.py passes ./tmp/logs/router_test_isp6.log).
"""
import argparse
import ipaddress
import select
import socket
import struct
import time

SOLICIT, ADVERTISE, REQUEST, CONFIRM, RENEW, REBIND, REPLY, RELEASE = 1, 2, 3, 4, 5, 6, 7, 8
O_CLIENTID, O_SERVERID, O_IA_NA, O_IA_PD, O_IAPREFIX, O_STATUS, O_DNS = 1, 2, 3, 25, 26, 13, 23
ICMP6_FILTER = 1  # ICMPV6_FILTER sockopt (not in the socket module)
T1, T2, PREF, VALID = 1800, 2880, 3600, 7200  # short lifetimes: test only


def opt(code: int, data: bytes) -> bytes:
    return struct.pack("!HH", code, len(data)) + data


def parse_opts(b: bytes):
    i, out = 0, []
    while i + 4 <= len(b):
        c, n = struct.unpack_from("!HH", b, i)
        out.append((c, b[i + 4:i + 4 + n]))
        i += 4 + n
    return out


class Isp6:
    def __init__(self, a):
        self.a = a
        self.ifindex = socket.if_nametoindex(a.iface)
        self.pool = ipaddress.ip_network(a.pool)
        self.leases: dict[bytes, ipaddress.IPv6Network] = {}
        self.sid = opt(O_SERVERID, b"\x00\x03\x00\x01" + bytes.fromhex(a.mac.replace(":", "")))
        self.dns = ipaddress.IPv6Address(a.dns).packed
        self.logf = open(a.log, "a", buffering=1)

    def log(self, m: str) -> None:
        self.logf.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {m}\n")

    def prefix_for(self, duid: bytes):
        if duid not in self.leases:
            subs = self.pool.subnets(new_prefix=self.a.plen)
            self.leases[duid] = next(s for i, s in enumerate(subs) if s not in self.leases.values())
        return self.leases[duid]

    def reply(self, mtype: int, xid: bytes, opts):
        cid = next((d for c, d in opts if c == O_CLIENTID), b"")
        body = opt(O_CLIENTID, cid) + self.sid + opt(O_DNS, self.dns)
        for c, d in opts:
            if c == O_IA_PD:
                iaid = d[:4]
                net = self.prefix_for(cid)
                ia = opt(O_IAPREFIX, struct.pack("!IIB", PREF, VALID, net.prefixlen) + net.network_address.packed)
                body += opt(O_IA_PD, iaid + struct.pack("!II", T1, T2) + ia)
                self.log(f"type {mtype} to {cid.hex()[:16]}: PD {net}")
            elif c == O_IA_NA:
                body += opt(O_IA_NA, d[:4] + struct.pack("!II", 0, 0) + opt(O_STATUS, struct.pack("!H", 2) + b"no addrs"))
        return bytes([mtype]) + xid + body

    def serve(self):
        s = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, self.a.iface.encode())
        s.bind(("::", 547))
        mreq = socket.inet_pton(socket.AF_INET6, "ff02::1:2") + struct.pack("@I", self.ifindex)
        s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, mreq)
        ra = socket.socket(socket.AF_INET6, socket.SOCK_RAW, socket.IPPROTO_ICMPV6)
        ra.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, self.a.iface.encode())
        ra.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
        ra.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_UNICAST_HOPS, 255)
        ra.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_IF, self.ifindex)
        flt = bytearray(b"\xff" * 32)
        flt[133 // 8] &= ~(1 << (133 % 8))  # ... except RS (133): bit clear = pass
        ra.setsockopt(socket.IPPROTO_ICMPV6, ICMP6_FILTER, bytes(flt))
        self.log(f"serving on {self.a.iface} pool {self.pool} plen {self.a.plen}")
        nxt = 0.0
        while True:
            now = time.time()
            if now >= nxt:
                self.send_ra(ra)
                nxt = now + 3
            r, _, _ = select.select([s, ra], [], [], max(0.0, nxt - time.time()))
            for sock in r:
                if sock is ra:
                    ra.recvfrom(1500)
                    self.send_ra(ra)
                    continue
                data, addr = s.recvfrom(2048)
                if not data:
                    continue
                t, xid, opts = data[0], data[1:4], parse_opts(data[4:])
                if t in (SOLICIT,):
                    out = self.reply(ADVERTISE, xid, opts)
                elif t in (REQUEST, RENEW, REBIND, CONFIRM):
                    out = self.reply(REPLY, xid, opts)
                elif t == RELEASE:
                    self.leases.pop(next((d for c, d in opts if c == O_CLIENTID), b""), None)
                    out = bytes([REPLY]) + xid + opt(O_SERVERID, b"") + opt(O_STATUS, struct.pack("!H", 0))
                else:
                    continue
                s.sendto(out, (addr[0], 546, 0, self.ifindex))

    def send_ra(self, ra):
        mac = bytes.fromhex(self.a.mac.replace(":", ""))
        pfx = ipaddress.ip_network(self.a.link_prefix)
        hdr = struct.pack("!BBHBBHII", 134, 0, 0, 64, 0xC0, 1800, 0, 0)  # type code csum hop flags lifetime reach retrans
        opts = bytes([1, 1]) + mac
        opts += bytes([3, 4, pfx.prefixlen, 0xC0]) + struct.pack("!II", 3600, 1800) + b"\x00" * 4 + pfx.network_address.packed
        opts += bytes([25, 3, 0, 0]) + struct.pack("!I", 1800) + self.dns
        try:
            ra.sendto(hdr + opts, ("ff02::1", 0, 0, self.ifindex))
        except OSError as e:
            self.log(f"RA send failed: {e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--iface", required=True)
    ap.add_argument("--mac", required=True, help="the interface MAC (server DUID-LL + RA source link-layer option)")
    ap.add_argument("--pool", default="2001:db8:99:100::/56", help="space delegated from, in --plen slices")
    ap.add_argument("--plen", type=int, default=60)
    ap.add_argument("--link-prefix", default="2001:db8:99:2::/64", help="on-link prefix in the RA")
    ap.add_argument("--dns", default="2001:db8:99:2::1")
    ap.add_argument("--log", required=True)
    Isp6(ap.parse_args()).serve()
