"""Which ST1008F unit is which. Addresses: awto-terminal ip-registry (st1008f-1/-2 blocks).

- Identity (name, mgmt IP, MAC) stays with the hardware (owner 2026-11-27).
- Role follows the position: BENCH = relay (.49) + serial console, every hardware flow targets it;
  LAB = no relay, no serial, network checks only, reboot only on owner request (guards refuse it).
- Units swapped position 2026-11-27 (#186: faulty sw1 onto the bench): flip BENCH_UNIT only.
"""

SW1_IP = "192.168.25.48"     # st1008f-1-mgmt
SW2_IP = "192.168.25.56"     # st1008f-2-mgmt
SW1_MAC = "16:b0:46:e9:0d:c0"  # sw1 base MAC (u-boot-env ethaddr; docs/hardware.md)
SW2_MAC = "3a:de:0a:91:10:d0"  # sw2 base MAC (set-mac 2026-10-12)

BENCH_UNIT = "sw2"  # unit on the relay + serial console; check with scripts/bench_identity.py (2026-12-07: sw2; sw1 on as lab unit)
_UNITS = {"sw1": (SW1_IP, SW1_MAC), "sw2": (SW2_IP, SW2_MAC)}
LAB_UNIT = "sw1" if BENCH_UNIT == "sw2" else "sw2"
BENCH_IP, BENCH_MAC = _UNITS[BENCH_UNIT]  # ramload, nat-bench, U-Boot ipaddr
LAB_IP, LAB_MAC = _UNITS[LAB_UNIT]
FREE_UNITS = {"sw2"}  # owner 2026-11-28: flash + reboot any time, whatever its role
LAB_GUARDED = LAB_UNIT not in FREE_UNITS  # lab-unit refusals apply only to a unit not in FREE_UNITS
# by-path, not by-id: CH340s have no serial, so every one is `usb-1a86_USB2.0-Serial-if00-port0` and the name follows
# the last one plugged (awto-unvr's console took ours, 2026-12-05). Host USB port 8.4 = the CH340 on sw2 (2026-12-05).
BENCH_CONSOLE = "/dev/serial/by-path/pci-0000:00:14.0-usb-0:8.4:1.0-port0"

BENCH_NIC_MAC = "1c:86:0b:3a:96:ba"  # selwyn Realtek RTL8127 10G copper (r8169); the Mellanox optic (00:02:c9:56:ff:e2) is slow, owner 2026-12-09; enpNs0 name moves between boots


def bench_nic(default: str = "enp7s0") -> str:
    """Host interface carrying BENCH_NIC_MAC (kernel names change with PCI enumeration)."""
    from pathlib import Path
    for p in Path("/sys/class/net").iterdir():
        try:
            if (p / "address").read_text().strip().lower() == BENCH_NIC_MAC:
                return p.name
        except OSError:
            continue
    return default


# Hostname = registry box name (awto-terminal ip-registry `[[block]] name`); sw1/sw2 are short aliases only.
HOSTNAMES = {SW1_IP: "st1008f-1", SW2_IP: "st1008f-2"}
