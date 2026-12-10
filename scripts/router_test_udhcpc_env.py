#!/usr/bin/env python3
"""udhcpc -s helper for scripts/router_test.py: print the lease environment (ip, subnet, router, dns, lease, domain)."""
import os

for k in ("interface", "ip", "subnet", "router", "dns", "lease", "domain", "serverid"):
    if k in os.environ:
        print(f"{k}={os.environ[k]}")
