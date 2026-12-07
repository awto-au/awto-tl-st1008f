# Build settings vs the RTL9303 CPU (#27)

CPU = MIPS 34Kc, 1 core / 2 VPEs, no L2, no FPU, DSP ASE rev 1 ([HARDWARE-INVENTORY.md](HARDWARE-INVENTORY.md), [CLOCKS.md](CLOCKS.md)). Status 2026-12-07. Per-symbol audit of the three NAT stacks: [NAT-STACK-TESTS.md](NAT-STACK-TESTS.md#config-audit). Cache/CP0 review: [MAINLINE-PORT.md](MAINLINE-PORT.md#10-build-settings-vs-the-cpu-27).

## Decided or measured

| Setting | Value | Status | Evidence |
|---|---|---|---|
| HIGHMEM | y, 512 MiB | decided (owner 2026-10-14); HIGHMEM-off build parked as reference | `300-13` + TCP +11 %, UDP gap -7 to -12 % remains; [NAT-HISTORY.md](history/NAT-HISTORY.md) "HIGHMEM and 512 MiB" |
| `300-13` lowmem fast paths | applied by default | measured | same |
| NR_CPUS / SMP / MT | 2 / y / y (both VPEs) | decided ([DECISIONS.md](DECISIONS.md)) | `--up` build exists for A/B (#16); no UP number recorded here |
| L2 (`MIPS_CPU_SCACHE`) | not selected (mainline); OpenWrt selects it and finds none | decided, no cost | Config2 = 0 |
| CPU type | `CPU_MIPS32_R2`, IRQ_VI | same in A/B/C | audit table |
| Preempt model | VOLUNTARY (7.x MIPS has no NONE); A (6.18) uses NONE | fixed by kernel generation | audit table |
| HZ | 100 (A, B, C-clean); 250 (C-profile) | aligned in clean builds | audit table |
| Optimisation | -O2 (PERFORMANCE) everywhere | same flag in A/B/C; no -Os/-O3 comparison | audit table |
| Kernel tune | `-mtune=24kc` (OpenWrt generic Makefile) | not measured against `-mtune=34kc` | no patch exists |
| Userspace tune | `CPU_TYPE:=24kc`, soft-float | not measured against 34kc | no build exists |
| DSP | `-mdsp` possible, `-mdspr2` not | not tried | Config3 DSPP=1, DSP2P=0 |

## Missing measurements

Common protocol: one boot per row, `nic-bench` 3 runs, same clocks (`./dev.py clocks-cycle` picks), same image otherwise; report min-max per row in a table here. Images land in `tmp/tftp/mainline.bin`; copy each to a named file and back before `nic-bench boot`.

1. Clean vs profile config (FTRACE/PERF, HZ 250, hardening and memcg off) - the cost of the profile config on the same tree:
   - `./dev.py build-kernel --bench` then `cp tmp/tftp/mainline.bin tmp/tftp/mainline-profile.bin`
   - `./dev.py build-kernel --bench --clean` then `cp tmp/tftp/mainline.bin tmp/tftp/mainline-clean.bin`
   - per image: `cp tmp/tftp/mainline-<x>.bin tmp/tftp/mainline.bin; ./dev.py nic-bench boot; ./dev.py nic-bench run --tag <x> --runs 3`
   - `./dev.py nic-bench table profile clean`
   - Confounded (FTRACE, PERF, HZ, hardening, memcg together); split further only if the sum is above noise (0.5 %, #147).
2. HZ 100 vs 250 alone: add `mainline/st1008f-v2-hz250.config` (`CONFIG_HZ_250=y`, `# CONFIG_HZ_100 is not set`), build `--bench --clean` with and without it, run as in 1.
3. UP vs SMP: `./dev.py build-kernel --bench --clean --up` vs the SMP clean image from 1; run as in 1 (NAT rows route through VPE1 on SMP, so UP also changes IRQ placement).
4. HIGHMEM UDP gap (work item, owner 2026-10-14): `./dev.py build-kernel --bench --clean`, `./dev.py nic-bench boot`, then `./dev.py rteth-ftrace --count __kmap_local_page_prot,kunmap_local_indexed,page_address_hashed --load "--secs 2 -P 1 --udp 100 --len 64" --buf-kb 32768` (count mode, not yet run); `./dev.py storm-watch` is automatic.
5. 256 MiB reference refresh on the current tree: `./dev.py build-kernel --bench --clean --no-highmem` vs the 512 MiB clean image (rows `nic-bench`).
6. `-mtune=34kc` kernel: patch in the `308-tune-switch-4kec.patch` shape for RTL930x (not written); build `--bench --clean` with and without it, run as in 1. Check `objdump` shows scheduling differences before running.
7. `-O2` vs `-Os`/`-O3`: `CONFIG_CC_OPTIMIZE_FOR_SIZE=y` fragment (`-Os`); text size on a 34Kc I-cache (32 KiB) may favour it; run as in 1.
8. Userspace `CPU_TYPE:=34kc` rebuild of the forwarding path (nft, ip, iperf3 not involved in ASIC/CPU forwarding): low expected effect, since the forwarding path is kernel; run only if 6 shows a gain.
9. DSP ASE (`-mdsp`) in the kernel checksum/copy routines: none exist; no work item unless profiling shows `csum`/`copy` hot (`./dev.py nat-perf --tag T`).

## Needs hardware
- All of 1-9 (benchmark runs on the bench unit; builds are host-only and can run now).
