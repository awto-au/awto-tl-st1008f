#!/usr/bin/env python3
"""nat_bench against the lab unit sw1 (owner-authorised runs only; #186).

Generator: selwyn Realtek 10G NIC -> sw2 lan4 -> sw2 lan5 -> sw1 lan5 (VLAN 991/992 tagged).
Usage: scripts/nat_bench_sw1.py <nat_bench args>   (SW port = lan5, SSH target = boards.LAB_IP)
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("NAT_SW_PORT", "lan5")
import nat_bench  # noqa: E402
from boards import LAB_IP  # noqa: E402

nat_bench.SW_IP = LAB_IP
nat_bench.SSH[-1] = f"root@{LAB_IP}"
nat_bench.SSH[nat_bench.SSH.index("ControlPath=" + f"{nat_bench.ROOT}/tmp/nat_bench.ssh")] = \
    f"ControlPath={nat_bench.ROOT}/tmp/nat_bench_sw1.ssh"
sys.exit(nat_bench.main())
