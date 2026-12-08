#!/usr/bin/env python3
"""Peer for c158_zc_func.py, run inside the natlan/natwan netns (#158).

- recv-tcp / recv-udp: listen, verify each payload by SHA-256 trailer, print counts as JSON.
- send-tcp / send-udp: N new connections / datagrams of fixed size with a SHA-256 trailer.
- Socket timeout 3 s: loopback-class path (<1 ms RTT), a stall beyond 3 s is the failure being looked for; expiry is counted and printed.
"""
import hashlib
import json
import os
import socket
import sys

PORT = 5301
TMO = 3.0


def payload(n):
    body = os.urandom(n - 32)
    return body + hashlib.sha256(body).digest()


def ok(b):
    return len(b) >= 32 and hashlib.sha256(b[:-32]).digest() == b[-32:]


def main():
    mode, host, n, size = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    res = {"mode": mode, "n": n, "size": size, "good": 0, "bad": 0, "timeouts": 0}
    if mode == "recv-udp":
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind(("0.0.0.0", PORT))
        s.settimeout(TMO)
        print("READY", flush=True)
        while res["good"] + res["bad"] < n:
            try:
                d = s.recv(65535)
            except socket.timeout:
                res["timeouts"] += 1
                break
            res["good" if ok(d) else "bad"] += 1
    elif mode == "recv-tcp":
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", PORT))
        s.listen(128)
        s.settimeout(TMO)
        print("READY", flush=True)
        while res["good"] + res["bad"] < n:
            try:
                c, _ = s.accept()
                c.settimeout(TMO)
                buf = b""
                while len(buf) < size:
                    r = c.recv(65535)
                    if not r:
                        break
                    buf += r
                c.close()
            except socket.timeout:
                res["timeouts"] += 1
                break
            res["good" if ok(buf) else "bad"] += 1
    elif mode == "send-udp":
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for _ in range(n):
            s.sendto(payload(size), (host, PORT))
            s.settimeout(0.002)  # pace ~ one datagram per 2 ms: reassembly state stays small
            try:
                s.recv(1)
            except (socket.timeout, ConnectionRefusedError):
                pass
        res["good"] = n
    elif mode == "send-tcp":
        for _ in range(n):
            try:
                c = socket.create_connection((host, PORT), timeout=TMO)
                c.sendall(payload(size))
                c.close()
                res["good"] += 1
            except OSError:
                res["bad"] += 1
    print(json.dumps(res), flush=True)


if __name__ == "__main__":
    main()
