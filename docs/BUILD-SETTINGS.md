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

Status 2026-12-16 (v7.4-rc6 = PIN, #204 line; baseline current): all images built, **no bench numbers**: sw2 console (CH340, no RX/TX at all) and relay (192.168.25.49, no route) were dead, ramload/relay flows unusable. Netboot fallback (below) brought sw2 down after the first image; needs a power cycle by hand.

Corrections to the protocol below:
- Image names are `tmp/tftp/mainline-7.4-rc6[-clean].bin`, not `mainline.bin`; `scripts/build_settings_ab.py build NAME...` keeps each as `tmp/tftp/ab27-NAME.bin` (+ `-std.bin`).
- Item 4 needs tracefs: the clean config has FTRACE off, so run `rteth-ftrace --count` on the profile image (`--bench`, HIGHMEM y), not `--clean`.
- `build-kernel --variant NAME` (new): own out dir, merges `mainline/st1008f-v2-NAME.config` last if present; `tune34kc` / `tune24kc` set `KCFLAGS=-mtune=...` (no patch needed: mainline has no `-mtune`, OpenWrt adds 24kc).
- `--no-highmem` did not build (rtl9300-gdma missing `linux/interrupt.h`, hidden by HIGHMEM headers); fixed in `300-41`.

Built images (lzma uImage, bench initramfs, 2026-12-16):

| Name | Config | Size (B) |
|---|---|---|
| profile | `--bench` | 5814808 |
| clean | `--bench --clean` | 5455162 |
| hz250 | clean + `st1008f-v2-hz250.config` | 5454826 |
| up | clean `--up` | 5302177 |
| nohighmem | clean `--no-highmem` | 5447811 |
| tune34kc / tune24kc | clean + `KCFLAGS=-mtune=34kc` / `24kc` | 5453768 / 5453956 |
| os | clean + `st1008f-v2-os.config` (`-Os`) | 4860678 |

- `-mtune` check (item 6): `net/core/skbuff.o` disassembly differs between default, 24kc and 34kc, so the flag changes scheduling.
- No-UART bench boot: `./dev.py nic-bench boot --netboot ab27-NAME-std.bin` = ssh reboot, U-Boot UDP window, TFTP, bootm at `cpu=1350,ddr=662,lx=306,sram=500`; the image `/init` does `port-up` (`ST1008F_CHAIN_PORTUP="1 192.168.25.56/24"` at build). Needs `netwin_cage 1` pinned (scan otherwise lands on another cage; pin left set on sw2, revert with `uboot-chain-env netwin-cage off`). Host fixes: the server NIC's link flap drops the `192.168.1.2` alias before ESC (now re-added in the ESC loop) and the `192.168.25.30` alias (re-added after netboot). First clean-image netboot: window + TFTP + bootm ok, kernel never answered on cage 1; cause unknown without console.

Common protocol: one boot per row, `nic-bench` 3 runs, same clocks (picks above), same image otherwise; report min-max per row in a table here.

1. Clean vs profile config (FTRACE/PERF, HZ 250, hardening and memcg off) - the cost of the profile config on the same tree:
   - `./dev.py build-kernel --bench` then `cp tmp/tftp/mainline-7.4-rc6.bin tmp/tftp/ab27-profile.bin`
   - `./dev.py build-kernel --bench --clean` then `cp tmp/tftp/mainline.bin tmp/tftp/mainline-clean.bin`
   - per image: `cp tmp/tftp/mainline-<x>.bin tmp/tftp/mainline.bin; ./dev.py nic-bench boot; ./dev.py nic-bench run --tag <x> --runs 3`
   - `./dev.py nic-bench table profile clean`
   - Confounded (FTRACE, PERF, HZ, hardening, memcg together); split further only if the sum is above noise (0.5 %, #147).
2. HZ 100 vs 250 alone: add `mainline/st1008f-v2-hz250.config` (`CONFIG_HZ_250=y`, `# CONFIG_HZ_100 is not set`), build `--bench --clean` with and without it, run as in 1.
3. UP vs SMP: `./dev.py build-kernel --bench --clean --up` vs the SMP clean image from 1; run as in 1 (NAT rows route through VPE1 on SMP, so UP also changes IRQ placement).
4. HIGHMEM UDP gap (work item, owner 2026-10-14): profile image (FTRACE on), `./dev.py nic-bench boot`, then `./dev.py rteth-ftrace --count __kmap_local_page_prot,kunmap_local_indexed,page_address_hashed --load "--secs 2 -P 1 --udp 100 --len 64" --buf-kb 32768` (count mode, not yet run); `./dev.py storm-watch` is automatic.
5. 256 MiB reference refresh on the current tree: `./dev.py build-kernel --bench --clean --no-highmem` vs the 512 MiB clean image (rows `nic-bench`).
6. `-mtune=34kc` kernel: patch in the `308-tune-switch-4kec.patch` shape for RTL930x (not written); build `--bench --clean` with and without it, run as in 1. Check `objdump` shows scheduling differences before running.
7. `-O2` vs `-Os`/`-O3`: `CONFIG_CC_OPTIMIZE_FOR_SIZE=y` fragment (`-Os`); text size on a 34Kc I-cache (32 KiB) may favour it; run as in 1.
8. Userspace `CPU_TYPE:=34kc` rebuild of the forwarding path (nft, ip, iperf3 not involved in ASIC/CPU forwarding): low expected effect, since the forwarding path is kernel; run only if 6 shows a gain.
9. DSP ASE (`-mdsp`) in the kernel checksum/copy routines: none exist; no work item unless profiling shows `csum`/`copy` hot (`./dev.py nat-perf --tag T`).

## Needs hardware
- All of 1-9 (benchmark runs on the bench unit; builds are host-only and can run now).
