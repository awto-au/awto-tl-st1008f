# r8169 RTL8127 V3 TX descriptor patch (#250)

- `0001-*.patch`: Linux v7.3 `r8169_main.c`, RTL8127 (`MAC_VER_80`) only: MAC OCP 0xEB58 bits 1:0 = 0b10 (TX descriptor V3, as the Realtek r8127 driver), TSO/csum encoded as V3 (`rtl8169_tso_csum_v3()`), GTTCPHO limit 0x70.
- Status: loads, v4 and v6 TCP work. It does NOT fix the v6 cap: result in docs/ROUTING-OFFLOAD.md (#250). Not upstreamed; upstreaming needs owner approval.
- Build (no load): `./scripts/r8169_v3_build.py` -> `tmp/r8169-v3/r8169.ko` (log `tmp/logs/r8169_v3_build.log`, fails on any warning).
- Test (loads, restores stock in `finally`, only 07:00.0): `./scripts/r8169_v3_test.py module` (patched), `module --mod r8127 --ko <r8127.ko>` (vendor), `stock`, `features`, `reset`.
- Manual load: `sudo rmmod r8169; sudo insmod tmp/r8169-v3/r8169.ko`. Restore: `sudo rmmod r8169; sudo modprobe r8169`.
- 0xEB58 is sticky: survives rmmod and PCI FLR; stock r8169 clears only bit 0, so after a V3 driver (patched or vendor) stock runs the chip in V3 mode with legacy descriptors and v4 TCP collapses to a few Mbit/s. Clean restore = reboot, or load the build (it includes `0002-*.patch`, clears bits 1:0 before the V3 write) and rmmod it with the stock module as the next load: the stock driver still leaves bit 1 as the patched one set it, so reboot is the clean way.
