# OpenWrt bump: b455c5b851 -> main (phase 1 research)

- Date 2026-11-07. Research only: store fetched, nothing built, no hardware, `tmp/openwrt-build` untouched.
- Store: `/mnt/2tb/git_mirror/openwrt/openwrt` (plain `git fetch origin`, no gc/depth).
- Claims: "git" = verified in the store with `git log/diff/show/grep`; "unverified" = inferred, test in phase 2.
- Dry-run apply of our `openwrt/patches/300-*` was attempted and is NOT a result: the working-tree patches
  (7.4-rc1 rebase in progress) already fail on the OLD files-6.18 (300-10/-11/-12/-17/-20/-25/-26/-27/-28) -> unverified.

## 1. Range summary

| Item | Old | New | Evidence |
|---|---|---|---|
| Commit | `b455c5b851` (2026-11-04) | `7e8bfcfe76` (2026-11-07, 'qualcommax: nbg7815: set kernel image size limit') | git |
| Commits | | 45 (`git rev-list --count`) | git |
| Of which realtek | | 10 realtek + 0 generic pending/hack changes that we copy | git |
| Default kernel | 6.18.x | 6.18.60 (`generic/kernel-6.18`); realtek `KERNEL_PATCHVER:=6.18` | git |
| Testing kernel | none | none: no `KERNEL_TESTING_PATCHVER` in realtek/Makefile, no `kernel-7.x` in generic | git |
| Toolchain gcc / musl | | unchanged (nothing under `toolchain/` changed) | git |
| apk / iproute2 / dropbear | | unchanged: iproute2 7.3.0, dropbear 2026.94 (Makefile PKG_VERSION identical) | git |
| busybox | 1.38.0-r4 | 1.38.0-r5: `FEATURE_EDITING_HISTORY` 256 -> 2000, `FEATURE_SH_HISTFILESIZE` n -> y | git |
| nftables / libnftnl / firewall4 | | unchanged (libnftnl 1.3.2, nftables 1.1.7, firewall4 files not in diff) | git |
| Other | | procd r2 (uvol volumes in mount helpers), `base-files` `path_normalize()`, uhttpd HEAD, mac80211 backports, video/DMA-BUF kmods, mpc85xx/rockchip/airoha/qualcommax targets | git |

- Net: small range. OpenWrt main has NO v7.x kernel; our 7.4-rc1 stays an overlay via `KERNEL_TESTING_PATCHVER` (set by `overlay_73`).
- `include/kernel.mk`, `package/kernel/linux/Makefile`, `package/Makefile` still use `$(subst -rc,_rc,...)` (git): `7.4-rc1` becomes apk-valid `7.4_rc1` with no extra patch.

## 2. target/linux/realtek changes

Files-6.18 diff (git, `git diff b455c5b851 origin/main -- target/linux/realtek`): 19 files, +1276/-111. patches-6.18, config-*, Makefile, modules.mk: unchanged.

| Commit | Change | Touches our overlay? |
|---|---|---|
| `5c5a157852` | rtl930x: `rteth_930x_hw_en_rxtx()` sets `CRC_CPU_RC_EN` (MAC_L2_GLOBAL_CTRL0 bits 24:23) = 1; new defines in rtl838x_eth.h | YES: rtl838x_eth.c/.h, ADOPT (below) |
| `c243368acc` | l3: all `sw_r32/sw_w32` -> `regmap_*`, error propagation | l3.c rewritten: our 300-10, 300-17 conflict (certain) |
| `216e4da863` | l3: `otto_l3_alloc_egress_intf()` takes MTU profile (ROUTE_MTU_ID 1, FLOW_MTU_ID 2) | l3.c, 300-17 conflict |
| `9d83aff346` | l3: `resource_lock` mutex; lock order RTNL -> resources -> registers | l3.c/l3.h, 300-17 conflict |
| `76ba875e0e` | l3: `otto_l3_flow_nexthop_get/put()`, `otto_l3_fasttrack()`; nothing enables fasttrack yet | l3.c/l3.h; groundwork for flowtable HW offload |
| `92ca2fdfa1`, `c75816c63e` | dsa: `l2_ctrl_0`, `l2_tbl_flush_ctrl` removed from `struct rtldsa_config` | rtl-otto.h, l2.c, rtl83xx/rtl93xx .c; 300-26 edits rtl-otto.h (context check) |
| `031659df7f` | dsa: RTL930x SABLK/DABLK setup moved from `rtldsa_port_enable()` to `otto_l2_930x_learning_setup()` | dsa.c, l2.c; no patch of ours touches either (grep of `+++ b/` lines) |
| `058f001086`, `4ec4ca8f06` | new boards Lianguo LG510S-4T2XS, Horaco ZX-SW82TS-L2P (+ `hasivo-web-factory.py`, `02_network` MAC helper `mtd_jffs2_get_mac_txt`) | none (other boards) |

Per OWRT_FILES entry (git: changed in range?):

| OWRT_FILES path | Changed upstream |
|---|---|
| `drivers/net/dsa/rtl83xx` | yes: l2.c, l3.c, l3.h, dsa.c, rtl-otto.h, rtl838x.c, rtl839x.c, rtl930x.c, rtl931x.c |
| `drivers/net/ethernet/realtek/rtl838x_eth.c/.h` | yes: +7 / +2 lines (FCS) |
| `mdio-realtek-otto*.c`, `pcs-rtl-otto.c`, `tag_rtl_otto.c`, `drivers/soc/realtek`, `realtek-thermal.c`, `otto_common.h`, `otto_table.h`, `mach-rtl-otto` | no |

Our patches vs changed upstream files (git, `+++ b/` of `openwrt/patches/300-*`):

| Our patch | File | Status |
|---|---|---|
| 300-10 (7.3 API drift), 300-17 (onlink/default route offload) | l3.c, l3.h | rewrite needed; rebase onto new l3.c |
| 300-26 (storm control) | rtl-otto.h, common.c, Makefile | rtl-otto.h hunk context near removed `l2_ctrl_0` members: unverified |
| 300-11/12/20/25/27/28/38/39/40 | rtl838x_eth.c/.h | upstream hunks are additive (hw_en_rxtx tail, one define each): small context shifts expected |
| 300-35/36, 300-37 | pcs-rtl-otto.c, tc.c | upstream unchanged: no conflict |

### Adopt instead of workaround

| Upstream | Action | Evidence |
|---|---|---|
| `5c5a157852` CRC_CPU_RC_EN=1 for RTL930x | Adopt as is (comes with the files copy). Check our NIC path (300-12/-20 and `shared/rtl930x-nic/rtl930x_nic.h`) and U-Boot for a competing write of MAC_L2_GLOBAL_CTRL0; delete any of ours. Our TX hands over an uncomputed FCS the same way | git; our-side write: unverified |
| l3.c regmap + error propagation (`c243368acc`) | Adopt; drop our `sw_r32` use in 300-17 additions, rewrite them with `regmap_*` | git |
| `resource_lock`, MTU profiles, flow next hop helpers | Adopt; 300-17 must take `resource_lock` where it touches shared tables | git |
| Flow offload groundwork (`fasttrack`, flow nexthop) | Watch: no consumer in tree (grep `otto_l3_flow_nexthop` only in l3.c/l3.h), no `ndo_setup_tc` flow block yet; nftables `flags offload` still cannot bind (docs/ROUTING-OFFLOAD.md) | git |
| 300-17 content | Not upstream: no `l3_onlink` / `l3_default_v4/v6` module params in new l3.c (grep: none); `!info->dst` still skips default routes (l3.c:3082). Keep, rebase | git |

- Not in this range (so no change to report): NIC page_pool/NAPI, PCS, MDIO, SFP, DSA core: `patches-6.18` unchanged (git). Latest realtek patches-6.18 and generic pending changes before the pin are already in our base.
- openwrt#25129 / #25555 (plappermaul L3): not named in these commits; the L3 series here cites PRs 26346, 26483, 26490, 26515, 26525 (git log bodies). Unverified relation.

## 3. Generic changes that matter

| Item | State in `7e8bfcfe76` | Evidence |
|---|---|---|
| pending `344` (csum_partial maddu), `644` (DSA vlan protocol), `645` (DSA mcast snooping), `700`/`701` (nft flowtable netdev events / EOPNOTSUPP) | all present, names unchanged, content unchanged in range | git |
| hack `910`, `911`, `940` | present, unchanged. Note `700-swconfig_switch_drivers.patch` (hack) is a different 700 | git |
| Upstream in v7.4-rc1? | `port_vlan_protocol` / mcast-snooping hook absent from `include/net/dsa.h`, `nft_flow_offload` handling absent, `maddu` absent in `arch/mips/lib/csum_partial.S` (store `tmp/linux-store`, tag v7.4-rc1): all five still needed | git |
| Only generic change in range | `hack-6.18/904-debloat_dma_buf.patch` (not copied by us) | git |
| nftables / firewall4 / kmod-nft-offload / flowtable | no package change | git |
| iproute2 7.3.0, dropbear 2026.94 | no change | git |
| procd | r2: `procd.sh` mount helpers find uvol volumes; init START numbering untouched | git |
| netifd | not in diff | git |
| Our init scripts (`st1008f-linkcheck`, `-sfpwatch`, `-mode` START=19; `-slot`, `-metricsd`, `-selftest`, `-bootok` START=99) | no upstream change affecting START order; 19 < network 20 still holds | git (files) / unverified (runtime) |
| `perf` apk version string | `perf` PKG_VERSION=`$(LINUX_VERSION)`; OpenWrt maps `-rc` -> `_rc` only. For the v7.4-rc1 tag the version is `7.4-rc1` -> `7.4_rc1`, valid. Our `-next-` -> `_p` sed in `overlay_73` (build_openwrt.py:383) is dead once the base is a tag: delete it (no workaround kept) | git |
| Test/RC kernel naming | No new mechanism: `KERNEL_TESTING_PATCHVER` + `generic/kernel-<PV>` file with `LINUX_VERSION-<PV> = -rc1`, hash `skip` (what `overlay_73` writes) | git |
| Kernel perf package | Still `@KERNEL_PERF_EVENTS` dep; with a tag version `CONFIG_PACKAGE_perf=y` may now be installable (RAM boot has all built in anyway): try once in phase 2 | unverified |

## 4. New features to use

| Area | State | Use |
|---|---|---|
| Boards | LG510S-4T2XS, ZX-SW82TS-L2P (RTL9303/9302) | none for ST1008F |
| L3 offload | regmap + locking + MTU profiles + flow next hop helpers (prep only) | rebase 300-17; re-measure routing after bump (docs/ROUTING-OFFLOAD.md) |
| Hardware flow offload | prepared, not enabled (`fasttrack` never set) | monitor `realtek: l3:` commits; no action |
| Thermal / LED | no change in range | none |
| Bench packages | SEED already has iperf3, tcpdump-mini, ethtool-full, tc-full, ip-full, kmod-pktgen; devmem via busybox (`BUSYBOX_CONFIG_DEVMEM`); busybox now has shell history 2000 + `HISTFILESIZE` | no change; history is a free console quality gain |
| Build system | no ccache/apk index change in range; FEEDS pinned `packages` `5a350e9`, `luci` `59b4e33` (build_openwrt.py:234) must move with the pin | move feeds in phase 2 (feeds are separate repos: not examined, unverified) |
| Kernel config symbols | `rtl930x/config-6.18` unchanged in range: SEED/PORT73 symbols that moved: none from OpenWrt side; the 7.4-rc1 Kconfig churn is the risk (`--regen-config` fails if a PORT73 symbol does not survive) | git / unverified |

## 5. Bump plan (phase 2)

Prerequisite: the other agent's GDMA build in `tmp/openwrt-build` must finish first. `./dev.py build-openwrt --update` runs `reset_overlay()` + `git reset --hard FETCH_HEAD` in that tree, which destroys an in-flight build. Do not start before it ends and its image is booted/archived.

Steps:
1. Edit `OWRT_COMMIT` in `scripts/mainline_build_check.py` to `7e8bfcfe76204efc9433be341642901876eb555b` (or newer `origin/main` at that time); update comment.
2. Move `tmp/openwrt` (`OWRT_PIN`, source of `OWRT_VERBATIM`/`OWRT_FILES`) to the same commit: `overlay_73` exits if `tmp/openwrt` HEAD != `OWRT_COMMIT`. `--update` moves only `tmp/openwrt-build`, not `tmp/openwrt`.
3. `./dev.py build-openwrt --kernel mainline --prepare-only --update`: kernel tree patched, stops before the world build; read rejects.
4. Rebase patches with `scripts/patch_rebase.py` against the new files-6.18; expected rejects: 300-10, 300-17 (l3.c), possibly 300-26 (rtl-otto.h). Keep `OWRT_FILES` list unchanged (no entry added or removed upstream).
5. Delete our own workarounds the new tree covers: any CRC_CPU_RC_EN write of ours; `-next-` -> `_p` sed in `overlay_73`; revisit the `include/image.mk` `-Wno-graph_child_address` edit (check it still applies; unverified).
6. `PENDING73`/`HACK73` unchanged. `OWRT_GENERIC_PENDING` (`344`, `644`) unchanged. Verify the pending patches still apply on the 7.4-rc1 tree (dry-run in `--prepare-only`).
7. Move `FEEDS` commits (packages, luci) to the feed heads matching the pin.
8. `./dev.py build-openwrt --kernel mainline --regen-config` -> new `openwrt/kernel-7.4/config-7.4` (old dir `kernel-7.3` is selected by `PV`; rename via git mv, `config73()` is PV-keyed). Review the diff; fix `PORT73` failures.
9. Full `./dev.py build-openwrt --kernel mainline` (not `--kernel-only`: config changed). Also `./dev.py build-openwrt` (6.18 step 1) to confirm the 6.18 path with the new tree.
10. How kernel_base interacts: `PIN` (Linus tag, now v7.4-rc1) gives `PV=7.4`, `VER=7.4-rc1`; `overlay_73` writes `KERNEL_TESTING_PATCHVER:=7.4` into realtek/Makefile and `generic/kernel-7.4`. OpenWrt main itself has no testing kernel, so no conflict. A new Linus tag = `kernel-base update` + `patch_rebase.py` only, independent of this bump.

Expected breakages (all unverified until phase 2):
- 300-10, 300-17 against regmap l3.c; 300-17 locking.
- 7.4 API drift in the Kconfig/driver glue (300-08/-09 PCS provider and Kconfig hooks).
- `config-7.4` dropped symbols.
- `Makefile` string replace in `overlay_73` (`KERNEL_PATCHVER:=6.18\n`) still matches (git: same line).
- Stale `kernel-7.3` dir/name references in scripts (`config73()`, PORT73 warnings).

Bench test list (RAM boot only, sw2 only, never sw1; `./dev.py ramload openwrt-ours` flows; reboot in software):
1. `ramload` boots; `./dev.py check-log` clean against `scripts/boot_log_allowlist.txt` (new warnings reviewed + issue).
2. Both VPEs tick; BogoMIPS; kernel version string `7.4-rc1`; `uname -r` and `apk` accept it.
3. Links: lan1 10G, SFP cages per hardware table; STP/linkcheck ordering at boot (START=19 before network).
4. FCS check: CPU-originated frames reach link partner (ping/ARP both directions) with upstream CRC_CPU_RC_EN, with our write removed.
5. L3: 300-17 params (`l3_onlink`, `l3_default_v4/v6`) off by default: routing sanity; then on: gateway-routed and on-link throughput (docs/ROUTING-OFFLOAD-OPS.md).
6. NIC path regression: `nat_matrix.py` / `cpuport_speed_ab.py` short run vs last result; no `--rounds` loops.
7. Storm control (300-26) loop-detect sanity; tc flower tcp flags (300-37).
8. `perf` (kernel PC sampling), `devmem`, iperf3, tcpdump, ethtool present.
9. `st1008f-slot`, `-bootok`, `-mode` init scripts run (logread).
10. 6.18 step-1 image (`build-openwrt` without `--kernel`) boots on sw2 for comparison.

Phase 2 can start immediately for steps 1-4 (edit pin, `--prepare-only` in a way that does not reset the live tree is NOT possible: `--update` resets `tmp/openwrt-build`). Steps involving `tmp/openwrt-build` wait for the GDMA build.

## 6. Phase 2 results (2026-11-07, build only, no hardware)

Pin `7e8bfcfe76` (store head, same as phase 1), kernel `v7.4-rc1`, feeds `packages` `1c248d7e25`, `luci` `9a62efcc5a`.

| Item | Result |
|---|---|
| Series on new files-6.18 | all 41 patches apply; only 300-17 (4 hunks) and 300-20 (1 hunk) needed hand work; 300-10/12/25/37 had fuzz-2 hunks, regenerated with `patch_rebase.py` |
| 300-17 (on-link neighbours, default routes) | rebased: includes, v6 host hash in `find_slot()` (regmap read), neighbour hook in the net-event worker, flush worker. Locking: `l3_neigh_update()` and the poll take RTNL then `resource_lock` (upstream order); fib event hooks already run under both. `alloc_egress_intf()` takes `ROUTE_MTU_ID`. Still not upstream |
| 300-10 | regenerated, content unchanged |
| 300-20 (shared NIC core) | `rteth_930x_hw_en_rxtx()` = `rtl930x_nic_enable()` + upstream `CRC_CPU_RC_EN=1` write kept (taken on; no competing write of ours existed; `uboot-port/` has no `MAC_L2_GLOBAL_CTRL0` write either, report only) |
| 300-26 / 11 / 27 / 28 / 38..41 | apply without edits |
| Plain kernel build with the series | `mainline_build_check.py`, 0 warnings, rc 0 |
| `overlay_73` | `-next-` -> `_p` sed deleted; `modules_link` deleted (release string is `7.4-rc1`, kmods land in `lib/modules/7.4-rc1`); `NO_RUST/NO_MYPY` set in `run()` |
| `perf` apk | NOT usable: perf Makefile uses raw `7.4-rc1` as apk version ("package version is invalid"); with a `_rc` fix the image unpacks to 34.0 MiB > 32 MiB `SYS_BOOTM_LEN`. Dropped from SEED; use `scripts/build_perf.py` |
| `--regen-config` | passes; failure cause was `ST1008F_SRAM_BENCH` depending on `CONFIG_SRAM`, now in `PORT73`. `openwrt/kernel-7.3/config-7.3` -> `openwrt/kernel-7.4/config-7.4` |
| Pending 344/644/645/700/701, hack 910/911/940 | apply as in phase 1; `include/image.mk` edit still applies |

Process note: running `mainline_build_check.py` / `patch_rebase.py` rewrites the shared `tmp/linux-v7.4` tree and `tmp/patch_rebase.index`; an in-progress `300-42` snapshot of another session was clobbered (garbage copy: `tmp/300-42-clobbered-by-owrt-bump.patch`), regenerate it on the new base.

Images (`build_openwrt.py --kernel mainline [--debug]`, rc 0 each):

| Image | Size (B) | Unpacked |
|---|---|---|
| `openwrt-ours-initramfs.bin` / `-std` | 8,159,118 | 25.3 MiB |
| `openwrt-ours-debug-initramfs.bin` / `-std` | 8,225,235 | 25.6 MiB |

- Load: TFTP to `0x84f00000`, `bootm` decompresses to `0x80100000`; limit `SYS_BOOTM_LEN=0x2000000` (32 MiB unpacked). Same load address for both.
- Debug kernel: `DEBUG_LIST`, `SLUB_DEBUG_ON` (OpenWrt symbol `KERNEL_SLUB_DEBUG_ON`), `DEBUG_NET`, `PAGE_POOL_STATS`, `DEBUG_VM` (`KERNEL_DEBUG_VM`), `PAGE_POISONING`. MIPS has no KASAN, KFENCE, DEBUG_PAGEALLOC.
- Bench: `./dev.py ramload openwrt-ours`, `./dev.py ramload openwrt-ours-debug`, `./dev.py ramload openwrt-ours-7.3` (old A/B); test list in section 5.

## Bump 2026-11-18: main 7e8bfcfe76 -> 27663a017a, Linux v7.4-rc1 -> v7.4-rc3

- Pins: `OWRT_COMMIT` 27663a017a (2026-11-17, newest main; 282 commits, 73 realtek), feeds packages 3cc304a78e / luci cc975fd147, `kernel_base.PIN` v7.4-rc3. Upstream realtek still has no 7.x kernel: `files-7.4` is our overlay's copy of `files-6.18`.
- Rebased: `openwrt-tree.patch` (05_compat-version, platform.sh: upstream restructured both); 300-26 (common.c init is now an if/else); 300-17 (upstream landed the IPv6 host hash and entry-width slot search, 63d330d047 / 7edc67adad: our hash6, slot_widths, host_slots bitmap and find_slot hunks removed).
- New `300-46`: forward-port of upstream `realtek/patches-6.18/744` (phylink passes the physical media to `pcs_config`; the rewritten `pcs-rtl-otto.c` needs it). Drivers that do not apply on rc3 and are not built are dropped (mxl862xx, macb, fbnic, pcs-mtk-lynxi, pcs-mtk-usxgmii). 7.x flows only; the 6.18 build gets 744 from OpenWrt.
- Built: `./dev.py build-openwrt --kernel mainline --flash --tag rc3` -> `tmp/openwrt-7.4rc3-sysupgrade.bin` (r38460-27663a017a). Flashed to sw2 2026-11-18T15:50+11:00: boots, slot confirmed, PCS driver initialises, SerDes configure, 10G uplink up.
- Upstream PCS commits newer than sw1's image that bear on its stuck RX calibration (#171): e2ed57b957, 15eb30ddfd.
- Not done: sw1 flash (owner request), plain-kernel build on the new pin, NAT re-measure.

## Bump 2026-12-07 dee2ff6a77 -> 35f268a4d4

- Pin `dee2ff6a77` (2026-11-21) -> `35f268a4d4` (2026-12-06, 'realtek: dsa: support MAB on locked ports'): 304 commits, 82 under `target/linux/realtek`. Kernel stays 6.18 upstream; our v7.4-rc4 overlay is ours. Host only, no hardware.
- Done on copies, shared trees untouched (`tmp/openwrt`, `tmp/openwrt-build`, `tmp/linux-v7.4`, `openwrt/patches`): pin tree `/home/dan/st1008f-scratch/openwrt-bump35f-pin`, build tree `.../openwrt-bump35f`, Linux tree `.../linux-bump35f`, rebased series `openwrt/patches-bump35f/` (working copy `tmp/patches-bump35f/`), tree patch `openwrt/patches-bump35f/openwrt-tree.patch` (platform.sh context; working copy `tmp/bump35f-tree/`).
- Env overrides (default = the shared paths): `ST1008F_OWRT_PIN_TREE`, `ST1008F_OWRT_COMMIT`, `ST1008F_PATCH_DIR`, `ST1008F_LINUX_TREE`, `ST1008F_OPENWRT_TREE`, `ST1008F_TREE_PATCH`. Source `tmp/benv.sh` (first four) for `patch_survey.py` / `patch_rebase.py` / `mainline_build_check.py`.
- `scripts/patch_survey.py`: applies the whole series, continues after a failure, prints clean / offset / fuzz / REJECT per patch.
- Adopted 2026-12-10 with the a16b bump (see below): series in `openwrt/patches/`, `openwrt-tree.patch` in `openwrt/backport-6.18/`, `patches-bump35f/` deleted (git history).

### Upstream renames and API changes that hit every patch

- `c59fd6191a`: `drivers/net/dsa/rtl83xx/` -> `rtl_otto/`, files `otto_*` (`l3.c` -> `otto_l3.c`, ...), own Makefile. `mainline_build_check.DSA_DIR` picks the directory from the pin tree (both pins work); the series paths were rewritten.
- `0b2a70ff03`: `rteth_hw_receive(rx_info, budget)`, helpers take the ring struct and the slot (`rx->slot`); `612567579c`: per-SoC `create_skb` (RTL838x header alignment only); `73fbf41590`: `rx_info->more`.
- `c493b63a24`: PCS helper names (`set_ip_mode` -> `set_mode_override`, `set_mac_driven_mode` -> `set_swcore_mode`).
- `043-v7.4` i2c backport, `301` swiotlb (RTL931x), `825` rtl8_4ap tag (RTL960x), `400` ubi: not taken (other SoCs / not needed).

### Series, patch by patch (53 patches on the new pin)

Counts: 34 clean, 18 offset, 3 fuzz (before refresh) -> 9 ported, 1 hunk dropped, 1 new, 0 patches dropped.

| Patch | Upstream overlap | Action | Status | Note |
|---|---|---|---|---|
| 300-01/02/03, 330, 331, 712, 714, 718, 722 (verbatim) | 300-01, 330, 712, 714, 718 (renamed `otto-switch`), 722 touched | keep | offset/fuzz, applies | taken from the pin tree by glob |
| 344, 644 (generic pending) | refreshed only | keep | applies | `PENDING73`/`HACK73` names still exist |
| 300-04/05/07/13/19/21/22/23/24 | none | keep | offset or clean | `board-realtek.c` context moved |
| 300-06, 16, 18, 41, 47-51, 53 | none | keep | clean | |
| 300-08, 09, 46 | 300-46 = 744; 744 changed by line numbers only | keep | 09, 46 refreshed (fuzz) | 300-09 regenerated |
| 300-10 | `81aef51d32` renames `at_least` -> `min_pref_len` | drop 1 of 9 hunks | applies | upstream equivalent |
| 300-11 | `0b2a70ff03` `rteth_hw_receive(rx_q, ...)` | adapt | ported | `tx_pending` hunk in `rteth_poll_rx` |
| 300-12 | `0b2a70ff03` (receive path only) | keep | applies (fuzz 2 hunk, builds) | TX doorbell, reclaim: not upstream |
| 300-17 | l3 rename, `81aef51d32`, `9285edcb61` (debugfs) | keep | offset | no `l3_onlink` / default route upstream |
| 300-20 | `10658eef27` (CPU out of unknown-UC mask), `612567579c` (`create_skb`), `a1aaea30d8` (NEW_SA) | adapt | ported | see below; shared header edited |
| 300-25, 27, 40, 54 | none (RX path changed around them) | keep | offset | |
| 300-26 | `c59fd6191a` rename; storm files not upstream | adapt | ported | `otto_storm.c/.h`, Makefile + include in `otto_dsa.c` |
| 300-28 | `0b2a70ff03` (descriptor access reshaped) | adapt | ported | helper `rteth_rx_frag(rx_data, slot)`; `rteth_create_skb` takes the frag |
| 300-35 | `ba0838f739`, `b71c6e6c90`, ... PCS refactor | keep | fuzz, regenerated | debugfs only reads pages |
| 300-36 | `c493b63a24` rename | adapt | ported | retry calls `rtpcs_93xx_sds_set_mode_override` |
| 300-37 | tc qdisc callbacks prefixed (`dbe5812d55`); no TCP-flags key upstream | keep | offset | |
| 300-38, 45 | `0b2a70ff03` | adapt | ported | `rteth_poll_rx` context |
| 300-39 | `0b2a70ff03`, `73fbf41590` | adapt | ported | flow table block moved above the new `rteth_hw_receive`; `is_tail` -> `!more`, `ring` -> `rx_info->id` |
| 300-43 | `0b2a70ff03` | adapt | ported | `rteth_zc_ring_match(rx_info->id)` |
| 300-52 | PCS refactor around `rxcal` | keep | offset | |
| 300-30 | none | keep | clean | |
| 300-32, 33 | none | keep | not in the 7.x series | 6.18 flow only |
| 300-55 (new) | `043-v7.4` i2c backport (`8962cf8a75`) | add | applies | sda_num set before adapter registration; cage 1 = SDA 0; drop when the base tag has it |

- Shared header `shared/rtl930x-nic/rtl930x_nic.h`: `rtl930x_nic_enable()` writes `L2_UNKN_UC_FLD_PMSK` only when `RTL930X_NIC_UNKN_UC_TO_CPU` (default 1 = U-Boot; Linux defines 0 in 300-20, per `10658eef27`: DSA owns the mask). `rtl930x_nic_rx_tag()`: NEW_SA (`tag[6]` bit 7) without a reason = not offloaded (`a1aaea30d8`).
- `mainline_patch_check.py` still names the old `rtl83xx` path (legacy script, not changed).

### Upstream commits read (git show), by area

RX path (RTL838x-only parts do not touch RTL930x):
- `0b2a70ff03`, `612567579c`, `73fbf41590`: see above. `73fbf41590` fixes a truncated packet: a jumbo frame dropped before its last fragment cleared the skb, and a tail fragment in the next poll was taken as a new head. Relates to #149 and #160 (bad skb reaching GRO); it does not explain the #160 core-608 corruption pattern (`__d_lookup_rcu`, `ipv6_getorigdst`) on its own. Re-test both on the new image.
- `1887aaf819`, `2e0be1910d`: RTL838x only (CPU port enable register, STP table on stop). No effect on RTL930x.
- `a1aaea30d8`: NEW_SA frames from a locked port are not marked offloaded; ported into the shared RX tag decode.
- `10658eef27` (outside the requested list): unknown unicast no longer floods to the CPU; Linux must not set the CPU bit.

PCS (RTL93xx, `pcs-rtl-otto.c`, no register-sequence change except where noted):
- `cf2f741148`, `c2ec830944`, `7e75fb27e5`: analog power control shared; 7e75fb27e5 RTL931x only.
- `ba0838f739`: cached mode/submode updated only after successful programming (failed PLL migration no longer leaves a stale active mode).
- `6796c9d4d4`, `c493b63a24`, `b71c6e6c90`, `35b927e109`, `e2c87fb5e5`: setter consolidation; `b71c6e6c90`: PLL migration now forces local OFF (RTL930x); 35b927e109: migration quiesces with local OFF only. Order of SerDes bring-up changes: verify on hardware.
- `7441449e43`: 10GBase-R link from PCS RX status instead of `MAC_LINK_STS` (RTL9313 DAC stuck MAC bit, reboot cleared it). Same symptom class as #171 (stuck until reboot), different counter; adopted as is (files copy).
- `9d18a2a1b6`: idle SerDes powered down when no port is enabled. Changes cage behaviour on link down / mode switch: verify with `sfpwatch` and the M1/M3 transitions.

DSA:
- `311e9d64ce`: RTL930x force-mode writes keep EEE bits; `ethtool --set-eee` survives phylink reconfig. No overlap with ours.
- `35f268a4d4`: MAB accepted (`BR_PORT_MAB`), nothing else.
- `c59fd6191a`, `936a9a06c8`, `10658eef27`, `8bec91b688`/`617ea11c6a` (RTL838x priority): see above, otherwise RTL838x/839x/931x.

Boards:
- `62de45cdc1` TL-ST5008F v2.0 (RTL9303, 8 SFP+): sibling, no ASIC difference that matters. Differences to our `mainline/tplink-tl-st1008f-v2.dts`: SFP TX-disable sits on the LED shift chain (ours: PCA9534-style I2C expander `gpioexp0` + mode switch, `led-set` per port); `pinmux_disable_spi0` only (ours also CS0/CS1 pins); 256 MiB lowmem + 256 MiB highmem map; console 38400; no `led_set` node. SFP `mod-def0-gpio` GPIO0-7 and `i2c_mst1` with eight channels match ours. Nothing to adopt.
- `rtl930x.dtsi` unchanged in range; our tree patch applies except one `platform.sh` context line (`zyxel,xgs1930-28` added upstream).

Base files (new in range, bear on the image):
- `5e8616ee62`: `ustp` joins the router default packages; `config_generate` sets `stp=1`, `priority=61440` on the generated bridge when `/sbin/ustpd` exists. Our image: `st1008f-linkcheck` and `default-boot` set `stp=1`, `forward_delay=2` (kernel STP). Owner 2026-12-07: `ustp` dropped from our image (see rc6 move).
- `81e046aeb2`, `11d449b51e`, `87b6393560`: `/etc/profile` no longer preserved on upgrade; profile snippets in `/usr/lib/profile.d`. `sysupgrade` / `80_mount_root` gained `profile_migrate`. Our A/B upgrade script (`st1008f-ab.sh`) is unaffected by the diff; re-test one A/B sysupgrade.
- Generic: pending `700`/`701`, hack `911`/`940` refreshed only; 6.18.66.

### Kernel base move v7.4-rc4 -> v7.4-rc6 (2026-12-07, owner)

- `kernel_base.PIN` = `v7.4-rc6`. Series on rc6 (same OpenWrt pin): no reject; fuzz only in verbatim 300-01, 712, 722 and in 300-46 (refreshed).
- 300-55 (i2c sda_num) dropped: the fix is in the rc6 tag. `openwrt/patches-bump35f/` = 52 patches + `openwrt-tree.patch`.
- `config-7.4` unchanged: `--regen-config` on rc6 drops symbols the built image keeps (`TPLINK_ST1008F_LEDS`, `PSTORE`, `ARCH_FORCE_MAX_ORDER` 11, `DEBUG_STACKOVERFLOW`); new rc6 symbols take their defaults in the OpenWrt kernel `.config` (checked in the built tree).
- Plain kernel build rc6: 0 warnings. Apk kernel version `7.4_rc6`.
- `ustp` removed from the image: `# CONFIG_PACKAGE_ustp is not set` in `SEED` (kernel STP + `forward_delay 2` stay; manifest has no `ustp`). Back in from 2026-12-12 (owner, RSTP, #114): [BOOT-TIME.md](BOOT-TIME.md#changes-2026-12-12-owner-114).
- `build_openwrt.py`: the `mdio-netlink` kmod version edit moved into `mdio_netlink_version()`, called after `feeds()` (a fresh tree failed before).

### Build result (host)

Host, 2026-12-07, pin `35f268a4d4`, Linux v7.4-rc4, feeds unchanged (`3cc304a78e` / `cc975fd147`):
- Plain kernel (`mainline_build_check.py`, series on rc4): 0 warnings.
- `build_openwrt.py --kernel mainline --tag=-bump35f`: rc 0 (cold tree: tools + toolchain + world ~35 min; image step 117 s) -> `tmp/tftp/openwrt-ours-bump35f-initramfs.bin` 10,566,941 B (+ `-std`), `tmp/openwrt-ours-bump35f-sysupgrade.bin` 11,272,499 B.
- `--flash --tag=-bump35f-flash`: rc 0 -> `tmp/tftp/openwrt-7.4-bump35f-flash-initramfs.bin` 10,569,425 B, `tmp/openwrt-7.4-bump35f-flash-sysupgrade.bin` 11,272,880 B (A/B layer; not flashed).
- First build failed on `kmod-mdio-netlink` ("package version is invalid", `7.4_rc4.1.3.2`): the `mdio-netlink` version edit in `overlay_73` runs before `feeds update` on a fresh tree and finds no file. Edited by hand, rerun passed. Fix in the script: apply that edit after `feeds()`.
- Rebased series kept in `openwrt/patches-bump35f/` (tree patch included); `openwrt/patches/` untouched.


### sw2 verification list (after the hardware session; images on rc6, `ustp` absent)

- Boot `tmp/tftp/openwrt-ours-bump35f-rc6-initramfs.bin`: kernel `7.4-rc6`, both VPEs, `uname -r`; `./dev.py check-log` against the allowlist (every new line reviewed + tied to an issue).
- SerDes bring-up with the PCS refactor (`ba0838f739`, `6796c9d4d4`, `b71c6e6c90`); 300-36 retry path; no `could not sync clock`; lan1 10G.
- `./dev.py selftest` all PASS.
- NAT: stack nat-ft P4 and zc forward P4, fwd + rev, bench settings of the last NAT-STACK-RESULTS set; 300-45 GRO diagnostics quiet; #149 / #160 retest.
- L3 checks a-k (`l3_offload_ab.py`, 300-17).
- Unknown unicast no longer reaches eth0 (`10658eef27`); L3/NAT unaffected.
- SFP: `st1008f-sfpwatch` (temperature, dead-port reset), DOM, module hotplug and mode switch M1/M3 after idle-SerDes power-down (`9d18a2a1b6`); #171 watch.
- Cage loops: `st1008f-linkcheck` + kernel STP, forward_delay 2 s (no `ustp`).
- Cage 1 (SDA 0) EEPROM read at boot (fix is in the rc6 tag).
- EEE unchanged after phylink config (`311e9d64ce`).
- `--flash` image: A/B sysupgrade to the idle slot, trial boot, `st1008f-slot`.
- 6.18 step-1 image still builds (`build-openwrt` without `--kernel`).
- sw1 not touched, no sw1 flash.

### Build result rc6 (host, 2026-12-07)

- Plain kernel on rc6: 0 warnings.
- `--tag=-bump35f-rc6`: rc 0 (576 s, incl. toolchain reuse) -> `tmp/tftp/openwrt-ours-bump35f-rc6-initramfs.bin` 10,570,694 B (+ `-std`), `tmp/openwrt-ours-bump35f-rc6-sysupgrade.bin`.
- `--flash --tag=-bump35f-rc6-flash`: rc 0 (537 s) -> `tmp/tftp/openwrt-7.4-bump35f-rc6-flash-initramfs.bin` 10,577,990 B, `tmp/openwrt-7.4-bump35f-rc6-flash-sysupgrade.bin` 11,272,880 B (not flashed).
- The rc4 images (`-bump35f`) stay in `tmp/tftp`.

### sw2 session 2026-12-07 (#204; RAM boot of rc6, then flash)

- Unpacked kernel (LZMA header, `bootm` limit 32 MiB): flash sysupgrade kernel 11.53 MiB (rootfs separate squashfs), RAM initramfs rc6 32.96 MiB (> shipped 32 MiB limit: RAM boots need `ST1008F_UBOOT_BIN=uboot-mainline-big.bin`, #202). The flashed image boots through the shipped chain.
- RAM boot: `ST1008F_UBOOT_BIN=uboot-mainline-big.bin ./dev.py ramload uboot-mainline --then openwrt-ours-rc6 --cage 8 --pre "turbo cpu=1325,ddr=662,lx=306,sram=500,swcore=608"` (new ramload key `openwrt-ours-rc6`). Raw `mw.l 0xbb00e220` as a separate `--pre` drops the U-Boot console to 76800 baud (host `switch_console.py baud 76800`); use `swcore=608`.
- Passed on rc6 RAM (CPU 1325 / DDR 662 / LX 306 / SRAM 500 / core 608):
  - `uname` 7.4-rc6, 2 CPUs, no `could not sync clock`; SerDes 2-9 configure (1000base-x/sgmii/10gbase-r), lan5-8 10G up, lan2-4 1G, lan1 no module link (as baseline).
  - `./dev.py selftest`: PASS (22 s, `tmp/logs/rc6-selftest.log`).
  - Cage 1 EEPROM read at boot (sfp-p1 GLC-T MTC106630); DOM on lan5 reads; `st1008f-sfpwatch once dry-run` silent; EEE: `ethtool --show-eee` "Not supported" on lan2-5/8.
  - STP: kernel STP on, forward_delay 2 s, no `ustpd`; lan2 and lan7 blocking.
  - Unknown unicast: `scripts/uuc_check.py` 500 frames, sw2 eth0 rx +26 vs idle window +30: PASS.
  - L3: `l3_offload_ab.py --only v4-onlink -n 1 --secs 5`: checks a-f, i, j, k PASS (g, h not run); on-link TCP -P4 9233 / 9237 Mbit/s offload vs 110 / 112 base.
  - NAT, `scripts/zc_cell.py` (15 s, one run per cell, Selwyn generator via lan8): rc6 nat-ft -P4 fwd/rev 500 / 491, zc forward 1754 / 1771 Mbit/s. Same procedure on `openwrt-ours-zcdef` (rc4, same settings): nat-ft 428 / 472, zc 1762 / 1780. No regression.
- Found on the way: `c158_soak.py` alone does not engage zc (static rule pair missing, `zc_flows` 0). fw4 `flags offload` with more than one lan device failed with EBUSY; fixed in `rc6b` below (#205).
- `check-log` after ramload: only console banner/motd lines and the `bootm` echo (also on zcdef); `=== WARNING! ===` motd line counts as ERROR when ramload ends with the mgmt ping wait (both images).
- Flash: `openwrt-sysupgrade-ssh` from the flash-booted unit (slot b, r38513) -> slot a r38814-35f268a4d4, config kept, backup `private/sysupgrade-backup/192.168.25.56-20261207-190223.tar.gz`, `st1008f-slot` booted a / `good a`, boot selftest PASS (38 s), STP on, awto-terminal `scripts/network/cabling_matrix.py --scan --stp` equal to the earlier baseline (lan2 blocking toward house-switch port 6, lan7 blocking; GLC-T MTC106627 still in lan2).
- Flashed boot `check-log`: ERROR x7 `received packet on lan5 with own address as source` (the #203 finding, unchanged) + UNKNOWN `zc miss` hexdump lines and `config restore -`: not clean, needs allowlist review.
- lan8 bounce on the console: Selwyn enp8s0 carrier stays up, ping/ssh via 192.168.25.56 fine. enp8s0 had no carrier after two RAM boots (reset by `ip link set lan8 down; up`, #203).
- Not verified: M1/M3 mode switch + module hotplug after idle-SerDes power-down, #171 rx-cal watch, #149/#160 retest, GRO diagnostics (300-45) under load, 6.18 step-1 build, g/h L3 checks, sw1 untouched.

### rc6b: zc flowtable bind fix + 1G-10G full-duplex link modes (sw2, RAM boot, 2026-12-07, #205)
- Cause: a flowtable has one flow block for all its devices; DSA passes each lan device's `TC_SETUP_FT` bind to the conduit. `300-39` used `flow_block_cb_setup_simple` with one ident (conduit priv): 2nd bind -> `flow_block_cb_is_busy` -> EBUSY. Block as ident does not help (same block for every device).
- Fix (`300-39`, `zc_ft_setup`): one callback per flow block, refcounted (`flow_block_cb_incref/decref`), removed at the last unbind. Flow table, cookies and counters stay global; flows are added/removed by the flowtable, not per device.
- Link modes (`300-56`, `otto_mac_phylink_get_caps`): `MAC_10 | MAC_100` (incl. half duplex) masked out of the SoC caps; phylink limits every PHY / SFP advertisement to it. `100BASEX` leaves the supported interfaces.
- U-Boot twin: `rtk_sfpmode.c` drops `SFP_IF_100BX` from the chip interface mask (the shared copper-module PHY init already advertises 1000 full only, `sfp_phy.c`). Host build OK; not run on hardware.
- Checks, `./dev.py ramload uboot-mainline --then openwrt-ours-rc6b` (key added; U-Boot `ST1008F_UBOOT_BIN=uboot-mainline.bin`), kernel + U-Boot host builds 0 warnings:
  - `scripts/zc_ft_multi_check.py`, nft flowtable `flags offload` over lan1-8: rc6 EBUSY (`Resource busy`); rc6b loads, fw4's own flowtable binds all 8 devices. Repeated load/delete clean, no dmesg warnings.
  - `NAT_SW_PORT=lan8 NAT_FT_EXTRA_DEVS="lan7, lan5" c158_soak.py --mode nat-hw --secs 10`: flowtable-fed zc, `zc_flowtable_fwd` +2.75 M per direction, `zc_flows` 10 / 20, TCP -P4 1777 / 1777 Mbit/s, tcpdump checksums 20/20 correct.
  - Link modes (`ethtool lanN`): Supported and Advertised hold 1000/2500/5000/10000 full only (lan2 copper `1000baseT/Full 1000baseX/Full`; lan3/4 `1000baseT`, `2500baseT`, `5000baseT`, `10000baseT` + KX/KR); before: 10/100 half+full on every copper port. lan2-4 up at 1 Gbit, lan5-8 at 10 Gbit, as before; lan1 no module (as before). Link-partner lists unchanged (partner side).
  - `check-log` (RAM boot): only the `bootm` echo line. RAM image `tmp/tftp/openwrt-ours-bump35f-rc6b-initramfs.bin`.
- Flash (2026-12-07T23:22+11:00, sw2): `./dev.py openwrt-sysupgrade-ssh --ip 192.168.25.56 --image tmp/openwrt-7.4-bump35f-rc6b-flash-sysupgrade.bin` from the flash-booted slot a (r38814-35f268a4d4, rc6) -> slot b, config kept, backup `private/sysupgrade-backup/192.168.25.56-20261207-232254.tar.gz`; slot b booted, `good b, trial -`, selftest PASS.
  - Image: `--flash --tag=-bump35f-rc6b-flash` (258 s) with the `tmp/benv.sh` pin env + `ST1008F_OPENWRT_TREE`/`ST1008F_TREE_PATCH`, `ST1008F_PATCH_DIR=tmp/patches-bump35f` (no `openwrt-tree.patch` in it); 11,272,880 B, md5 `6a473b45d8ac606a623009e20215d8a9`; contains 887f73b sfpwatch (no rx-silence trigger).
  - `sysupgrade -b` refuses on a RAM-booted unit ("Cannot save config while running from ramdisk"): reboot into flash first.
  - Flash: `ethtool lanN` modes 1000/2500/5000/10000 full only (lan2 1000 full copper/X; lan5-8 10000SR), lan3-8 speeds as before; fw4 flowtable `flags offload` over lan1-8 loaded at boot; `testlink` 10.99.0.2/30 on lan2 removed (uci + address); BogoMIPS 875 (fast profile).
  - lan2 came up at 100 Mbit after the boot (Marvell 88E1111 `lost SGMII: re-init` x3 first); `ip link set lan2 down/up` gave 1000. rc6 flash boot had 1000. Not yet known if 100 Mbit repeats.
  - Cause of the 100 Mbit (#205, 2026-12-08): 300-56 masks only the MAC side. Copper reg 4 (ANAR) is written only by `config_aneg` (phylib `advertising`, 1000 full only). After a module PHY reset (`lost SGMII` x3) reg 4 returns to the module's power-on value (0x0de1 seen on this module, 10/100 bits set); the 300-53 re-init is two steps (`config_init` soft reset starts AN, then `config_aneg`) and an I2C error between them (mid-reset, treated as "no answer") leaves AN running with 10/100. U-Boot `sfp_phy_init` always writes reg 4 = 0x0c01, but `rtk_sfp_copper_phy_check` only looked at HWCFG.
  - Fix rc6c (`300-60`, rc4 series copy too): `m88e1111_read_status` (SGMII, every poll) clears reg 4 bits 10/100 and restarts AN if any set; a 10/100 link result is reported down and AN restarted (bounce). U-Boot twin: `rtk_sfp_copper_phy_check` re-inits when reg 4 has 10/100 bits (`shared/sfp-core` untouched, vendored). Host builds 0 warnings (`sfp_objcheck.py`, `build_uboot_mainline.py`); image `tmp/tftp/openwrt-ours-bump35f-rc6c-initramfs.bin` (ramload key `openwrt-ours-rc6c`). RAM boot on sw2: reg 4 cleared (`10/100 advertised: cleared, AN restarted`), lan2 linked 1G.
  - sfpwatch running, only temperature WARN lines (lan3/lan4 ~66.5 C of 70 C), no reset.

### rc6c: flashed (sw2, 2026-12-08, #205)
- Image: `--flash --tag=-bump35f-rc6c-flash` (1008 s, cold toolchain), rc6b recipe env (`tmp/benv.sh` + `ST1008F_OPENWRT_TREE=.../openwrt-bump35f`, `ST1008F_TREE_PATCH=openwrt/patches-bump35f/openwrt-tree.patch`, `ST1008F_PATCH_DIR=tmp/patches-bump35f`); `300-60` in the build tree `patches-7.4`; `tmp/openwrt-7.4-bump35f-rc6c-flash-sysupgrade.bin` 11,272,880 B, md5 `26cf6198f6739efdb2fd4bec46fc0410`.
- Flash (2026-12-08T07:26+11:00): `uboot-chain-env boot` (RAM -> flash slot b), `openwrt-sysupgrade-ssh` -> idle slot a, config kept, backup `private/sysupgrade-backup/192.168.25.56-20261208-072557.tar.gz`; first attempt failed at `sysupgrade -b` (`/tmp/sysupgrade.conffiles` missing 1 min after boot), second run fine. Slot a `good a, trial -`.
- Checks (boot 1 and boot 2): lan2 1000 Mb/s both boots (`lost SGMII: re-init` x3 / x1, `10/100 advertised: cleared`), lan3/4 1G, lan5-8 10G; modes 1000/2500/5000/10000 full only; fw4 flowtable `flags offload` over lan1-8 loaded; BogoMIPS 875; sfpwatch running, no silence lines.
- `check-log` boot 1: UNKNOWN = zc-miss hexdumps, the `10/100 advertised` line, truncated `config re` / `store` lines; all fixed at the cause in rc6d.
- Chained U-Boot (jffs2-log slot) still holds the earlier build; rc6c `cmd_rtk.c` check rides only in `uboot-mainline.bin`. Updating the slot (`uboot-chain-install`) is a separate decision.

### rc6d: flashed (sw2 slot b, 2026-12-08, #205)
- Causes fixed, no allowlist: `300-58` promoted (zc miss counts only, no hexdump; both series); `300-60` clear message is `phydev_dbg` (recovery is expected, `lost SGMII` already warns); `boot_log_check.py` CUT_MSGS gets `- config restore -` (console line cut by `spurious interrupt` printks).
- Image: `tmp/openwrt-7.4-bump35f-rc6d-flash-sysupgrade.bin` 11,272,880 B, md5 `b7a9c82a6da5108eb0161dd1bd68dc73`; build tree `patches-7.4` holds 300-58 + dbg 300-60. `openwrt-sysupgrade-ssh --image` onto idle slot b, config kept.
- Checks: `good b, trial -`; modes 1000/2500/5000/10000 full only; lan2 1000, lan4 1000, lan5-8 10000, lan1/lan3 no link (no cable); flowtable `flags offload` over lan1-8 loaded; sfpwatch running.
- `check-log` on a software-reboot boot of slot b: ok 434, UNKNOWN 0, ERROR 0 (CLEAN). The flash boot itself was not captured (console daemon was not running; `./dev.py console-restart` first).

### rc6f / rc6g: SPI fast read promoted (sw2, 2026-12-08, #50, #61)
- rc6f = rc6d + 300-59 (0Ch + 8 dummy, `fastread` default on); rc6g = rc6f + 300-61 (`SerDes N powered down` is `dev_dbg`) + selftest SPI limit 122.5 MHz. Image `tmp/openwrt-7.4-bump35f-rc6g-flash-sysupgrade.bin` 11,272,880 B, md5 `857fafd69a8e3852f150353a68cb7d78` (rc6f `71939c3e975b1dd304b417dddf5b8446`).
- Order: both slots carry 300-59, then the U-Boot with `spi=122` in the chain slot; flash boots read at 114.1 MHz (swcore 608 profile). Results: [SPI-LINUX.md](SPI-LINUX.md#end-to-end-result-2026-12-08-sw2-flash-boots).
- lan4 (copper module) flaps 1G up/down about every 80 s; never below 1000 Mb/s when up; cause not investigated (seen on rc6f boots at 25.5 MHz SPI too: coordinator saw a down/up).


### rc6h: per-SerDes RX calibration counters (sw2 slot a, 2026-12-09, #171)
- rc6h = rc6g + `300-62` (`openwrt/patches-bump35f/`, copy in `openwrt/patches/`). Per lane: `runs` (attempts), `fails` (attempts < 0), `final_fails` (after 3 attempts), `last_err`; `realtek_otto_serdes/serdes.N/rx_cal_stats`, read-only, one line. Files are added from the PCS probe into the dirs the SerDes mdio driver creates. Logging unchanged.
- Image `tmp/openwrt-7.4-bump35f-rc6h-flash-sysupgrade.bin` 11,272,880 B, md5 `e9ce986f1da1effd08592b6dc0d6bd7a` (795 s, rc6b recipe env); ramload key `openwrt-ours-rc6h`. Flashed via `openwrt-sysupgrade-ssh --image` onto idle slot a, config kept; `good a, trial -`; boot selftest PASS (27 s).
- Counts after the sysupgrade boot, no cage changes, no extra reboot (2026-12-09T09:00+11:00):
  - serdes 2-4: all 0 (no RX calibration run on those lanes)
  - serdes 5: runs=2 fails=1 final_fails=0 last_err=-67 (first attempt -67, retry passed)
  - serdes 6-9: runs=1 fails=0 final_fails=0
  - dmesg: no `RX calibration did not pass` line
- U-Boot twin not needed: debug counter only, no hardware behaviour change.

### rc6i: routed IPv6 in the zc path (sw2 slot b, 2026-12-09, #158)
- rc6i = rc6h + `300-63` (`openwrt/patches-bump35f/`, copy in `openwrt/patches/`). Image `tmp/openwrt-7.4-bump35f-rc6i-flash-sysupgrade.bin` 11,272,880 B, md5 `2e52d095170a94833477908d36871c70` (723 s, rc6b recipe env, 0 warnings in `rtl838x_eth.c`); ramload key `openwrt-ours-rc6i`.
- Flashed via `openwrt-sysupgrade-ssh --image` onto idle slot b, config kept; `good b, trial -`; boot selftest PASS (26 s). Results: [NAT-STACK-RESULTS.md](NAT-STACK-RESULTS.md#ipv6-in-the-zc-path-rc6i-2026-12-09-158).


### rc6k: AQR113C copper modes only (both units, slots a+b, 2026-12-09, #210)
- rc6k = rc6j + `300-64` (`openwrt/patches-bump35f/`, copy in `openwrt/patches/`). Image `tmp/openwrt-7.4-bump35f-rc6k-flash-sysupgrade.bin` 11,272,880 B, md5 `b72606b99f0de67091323449b5f612c3` (903 s, rc6d recipe env, 0 warnings); ramload key `openwrt-ours-rc6k`.
- Flashed via `openwrt-sysupgrade-ssh --image` to both slots on sw2 and sw1; `ethtool` lists only 1000/2500/5000/10000baseT/Full. State: [DEFAULT-BOOT.md](DEFAULT-BOOT.md).

### rc6l: sfp hwmon DDM block cache + Rust snmp helper (#79, 2026-12-09)

- rc6l = rc6k + `300-65` (`openwrt/patches-bump35f/`, copy in `openwrt/patches/`): `sfp.c` hwmon reads A2h 96..117 once per 1 s per module into `ddm_cache` (mutex, invalidated on remove/probe, failed reads not cached); names/units unchanged. No upstream cache (v7.4-rc6, next-20261009). Compiles 0 warnings at `W=1`. U-Boot twin: none (`rtk sfp` already reads the A2 block in one transfer, no polling).
- Image also carries `st1008f-optics` (+94), the 93 snmp registrar and the Rust `st1008f-snmp-pass` (`scripts/build_snmp_pass.py` overlay, copied into `files/` by `build_openwrt.py` when `tmp/snmp-pass/overlay` exists). Omada agent not in.
- `tmp/openwrt-7.4-bump35f-rc6l-flash-sysupgrade.bin` 11,535,024 B, md5 `c966efdf093c8b889259e3987b4b4fed` (121 s, rc6d recipe env); ramload key `openwrt-ours-rc6l`.
- First 11,000,000 B of firmware_a and firmware_b on sw1 and sw2 = image prefix (md5 `9981ff802d3c84fb1e9a8b397f2b167e`).

### rc6m: sysupgrade trailer trim + optics slow cadence (both units, slots a+b, 2026-12-09, #79, #212)

- rc6m = rc6l + `3cf80fe` (`st1008f-ab.sh` fwtool trailer trim, fwtool in `RAMFS_COPY_BIN`) + `dd6e197` (`st1008f-optics` re-reads slow hwmon dirs every 5th pass) + `head -c -4` (drops the `deadc0de` end marker, #212). Same snmp helper overlay.
- `tmp/openwrt-7.4-bump35f-rc6m-flash-sysupgrade.bin` 11,535,024 B, md5 `7ff86ccec61e934a429f7d952163658f` (417 s, rc6d recipe env); ramload key `openwrt-ours-rc6m`. State: [DEFAULT-BOOT.md](DEFAULT-BOOT.md).
- rc6n = rc6m + `dnsmasq`, `odhcpd-ipv6only` installed without rc.d links (#215, [ER605-TO-1008-MINIMAL.md](ER605-TO-1008-MINIMAL.md)). `tmp/openwrt-7.4-bump35f-rc6n-flash-sysupgrade.bin` 11,797,168 B, md5 `2ec9602e6e75ffbc4c18c8704501c8b4` (361 s, rc6d recipe env); ramload key `openwrt-ours-rc6n`; candidate, not flashed.
- rc6o = rc6n + `st1008f-router-profile` overrides (`st1008f.router.*`), `wan-bpdu` include, NAT helper kmods `nf-nathelper`, `-h323`, `-pptp`, `-sip` (#215). `tmp/openwrt-7.4-bump35f-rc6o-flash-sysupgrade.bin` 11,797,168 B (padded; the 4 kmods are 17,788 + 79,280 + 17,676 + 31,948 B uncompressed), md5 `7b9930382cc86bc3c4c6a4a697122676` (410 s, rc6d recipe env); ramload key `openwrt-ours-rc6o`. Flashed sw2 slots a+b 2026-12-10, check-log CLEAN (pptp deprecation notice allowlisted), selftest PASS. fw4 glob warning (`S19` vs `S21`) left as is: correctness holds ([ER605-TO-1008-MINIMAL.md](ER605-TO-1008-MINIMAL.md#router-profile-opt-in-off-by-default)), changing the init order risks the boot for one fw4 start.


## Bump 2026-12-10 35f268a4d4 -> a16b5d82d7 (#204)

- Pins: OpenWrt main `a16b5d82d7` (2026-12-10, 282 commits, 39 under `target/linux/realtek`); kernel stays `v7.4-rc6` (newest Linus tag in the store after fetch, no rc7 yet); feeds packages `9f4a0dc15a`, luci `26137045e8` (`FEEDS` in `build_openwrt.py`).
- Done on scratch copies as for bump35f: pin tree `/home/dan/st1008f-scratch/openwrt-bumpa16b-pin` (worktree of the store), build tree `.../openwrt-bump35f` moved to the new commit (toolchain reused), Linux tree `.../linux-bump35f`. Env: `tmp/benv-a16b.sh` (pin, `ST1008F_PATCH_DIR=tmp/patches-bumpa16b`) + `ST1008F_OPENWRT_TREE`, `ST1008F_TREE_PATCH`.
- Rebased series: `openwrt/patches-bumpa16b/` (54 patches + `openwrt-tree.patch`, applies unchanged). Adopted 2026-12-10 (below).
- Upstream changes that hit us: L2 table / FDB rewrite (hold records, CAM), `l2_installed` -> `l2_hold`, fast-age route re-placement (`2977cfb8f2`), RX headroom by MTU (`ctrl->rx_headroom`, `skb_headroom` gone from `rteth_cfg`; RTL838x only changes behaviour), 838x/839x/930x/931x `hw_stop` no longer flushes L2, PCS work on `system_dfl_wq`.
- Patches: 47 clean/offset, 3 verbatim with fuzz (300-01, 712, 722), 7 changed:

| Patch | Change |
|---|---|
| 300-17 | `poll_work` init/disable hunks re-placed around the new `fast_age_work`; `nh.l2_installed` -> `nh.l2_hold` |
| 300-20 | `rteth_930x_hw_stop` = `rtl930x_nic_link_down()` (upstream dropped the TODO/flush context); 930x cfg keeps its own `rteth_930x_*` callbacks |
| 300-28 | `rx_data->frag[slot].dma` hunk on `ctrl->rx_headroom` |
| 300-39, 300-43 | `rteth_zc_forward` offset uses `ctrl->rx_headroom` (refreshed, fuzz) |
| 300-52, 300-62 | refreshed / `rxcal_*` counters moved to the new `queue_delayed_work(system_dfl_wq)` block |

- Plain kernel on rc6: 0 warnings. `config-7.4` unchanged.
- Image: `--kernel mainline --flash --tag=-a16b-rc6-flash` rc 0 (1077 s, toolchain reused, rc6d recipe env + `tmp/snmp-pass/overlay`): `tmp/openwrt-7.4-a16b-rc6-flash-sysupgrade.bin` 11,797,168 B, md5 `de788bb299c29b72cb949076a5829d1b`; `tmp/tftp/openwrt-7.4-a16b-rc6-flash-initramfs.bin` 11,018,779 B. Same content as rc6o plus the bump. sw1: candidate, not flashed.
- sw2 (2026-12-10T21:19..21:22+11:00): `openwrt-sysupgrade-ssh --ip 192.168.25.56 --image` onto slot a, then slot b, config kept, r39096-a16b5d82d7, `good b, trial -`.
  - `check-log` on the slot-b boot: ok 442, UNKNOWN 0, ERROR 0 (CLEAN), no allowlist change. `selftest`: PASS.
  - Links: lan2 1G, lan4-7 10G (lan1/3/8 no cable or no link as before); BogoMIPS 875.72; `rx_cal_stats` serdes 5 runs 2 fails 1 final 0 (retry passed), others 0 or 1 run, no final fail.
  - `l3_offload_ab.py --only v4-onlink -n 1 --secs 5`: checks a-f, i, j, k PASS; TCP -P4 on-link 9374 / 9377 Mbit/s offload vs 200 / 219 base.
  - `NAT_SW_PORT=lan4 zc_cell.py --secs 15`: nat-ft 731 / 731, zc forward 1768 / 1765 Mbit/s (rc6 session: 1754 / 1771); generator enp6s0 via lan4 (lan8 not cabled).
- U-Boot twin: none; no shared/SFP/NIC-core change (the 300-20 edit only calls the existing `rtl930x_nic_link_down()`).
- Not run: g/h L3 checks, M1/M3 slide and hotplug (owner at the box), #171 watch, GRO/#149/#160 retests, A/B trial-boot, 6.18 step-1 build, NAT matrices. Upstream fast-age route re-placement (`2977cfb8f2`, RTL839x-motivated; RTL930x leaves routes alone) is untested against our on-link host routes beyond the L3 checks above.

### Adoption 2026-12-10 (#204, owner approved)

- `openwrt/patches/` = the a16b series (54 patches; old 52 removed, 300-56 and 300-61 now in it); `openwrt/backport-6.18/openwrt-tree.patch` replaced by the a16b tree patch; `openwrt/patches-bump35f/` and `patches-bumpa16b/` deleted.
- `OWRT_COMMIT` default (`scripts/mainline_build_check.py`) = `a16b5d82d7` (was still `dee2ff6a77`: the 35f bump only ever ran through env overrides); `FEEDS` in `build_openwrt.py` already pinned; `tmp/openwrt` moved to the pin.
- Default recipe: `./dev.py build-openwrt --kernel mainline --flash --tag <t>` needs no `ST1008F_*` override (`tmp/benv*.sh`, `ST1008F_PATCH_DIR`, `ST1008F_TREE_PATCH`, `ST1008F_OPENWRT_TREE` are for bumps on copies only). `tmp/openwrt-build`: run `build-openwrt --update` before the next default build.
- Ramload key `openwrt-ours-a16b` -> `tmp/tftp/openwrt-7.4-a16b-rc6-flash-initramfs.bin` (needs `ST1008F_UBOOT_BIN=uboot-mainline.bin`).
- Not built or flashed by this change; sw1 stays on rc6m.

### Build rc6p 2026-12-11 (#204, #215)

- Default recipe, no `ST1008F_*` overrides: `build_snmp_pass.py`, then `./dev.py build-openwrt --kernel mainline --flash --tag=-a16b-rc6p-flash` (665 s). Tree at pin `a16b5d82d7`.
- Default needed a fix: `--update` moves `tmp/openwrt-build` to newest OpenWrt main (8e7c59532f), where `300-26` fails on 6.18. `clone()` now resets a tree not at `OWRT_COMMIT` to the pin; use `--update` only to probe newer main.
- Content: a16b series + router profile fixes (syslog restart on `--now`, revert `--now` PD/BPDU cleanup), SNMP v2c + NTP profile (c4c4493), snmp-pass helper. `st1008f-router-profile` in the image is byte-identical to `openwrt/linkcheck/files/usr/sbin/`.
- Image `tmp/openwrt-7.4-a16b-rc6p-flash-sysupgrade.bin`: 11,797,168 B (slot 15,204,352 B), md5 `f8dba1a42ec93da3d262aea5666a92fb`. Initramfs (Realtek magic) md5 `575d08d392ec1b0420b768c556573407`, 11,026,319 B.
- Image has `/usr/libexec/st1008f-snmp-pass`, `/usr/sbin/st1008f-snmp-pass-config`, `/etc/init.d/dnsmasq` + `odhcpd`, no `rc.d` link for either.
- Build warnings: one, `firewall` init START unchanged (init.d/firewall not in buildroot yet at that step).
- Ramload key `openwrt-ours-rc6p` (needs `ST1008F_UBOOT_BIN=uboot-mainline.bin`). Not flashed or ramloaded.

### rc6p flashed on both units 2026-12-11 (#73, #204)

- sw2 (192.168.25.56) then sw1 (192.168.25.48): `openwrt-sysupgrade-ssh` into slot a then slot b, config kept; image md5 `f8dba1a42ec93da3d262aea5666a92fb` verified on host and after upload each time.
- Both units: OpenWrt r39096-a16b5d82d7, kernel 7.4-rc6, `st1008f-slot` good on the booted slot (sw1 a, sw2 b), `st1008f-snmp-pass` present, `init.d/dnsmasq` md5 identical.
- Both units on chained U-Boot 20261211-092146 (md5 `d5d0dd79`). sw1's first boot of it was the slot-a sysupgrade reboot: back on SSH in ~2 min, cmdline `st1008f.boot=trial`, no manual action.
- Link table (lan1..8 state/speed) identical before and after on both units; sw1 lan6/lan7 untouched (10G up).
- sw2: `check-log` CLEAN (no allowlist change), `selftest` PASS.
- sw1 slot-b run: first attempt hit the transient `/tmp/sysupgrade.conffiles` error; rerun passed.

### Build rc6q 2026-12-11 (#226)

- rc6p + 300-48/300-49 as debugfs counters (no printk): `realtek_intc_spurious` (per CPU / parent IP: count, GIMR/GISR both banks, mask, cause, status), `mips/spurious_interrupt` (per CPU: count, Cause.IP histogram, last CP0 snapshot). Allowlist entries for the two dump lines removed.
- Image `tmp/openwrt-7.4-a16b-rc6q-flash-sysupgrade.bin` 11,797,168 B, md5 `9bbb0df4157ba5c1813d9836848e8c1b`; flashed sw2 slot a then b only (sw1 untouched), config kept.
- sw2: `check-log` CLEAN (ok 423, no allowlist addition), `selftest` PASS, debugfs files read. L3 offload re-trigger not run: `nat_bench_peer.py` reconfigures woomera, not done without owner say-so.

## sw2 hardware checks not yet run (from #204 closure, 2026-12-11; gate #228)

- [ ] M1/M3 mode-switch slide: cage transitions after the idle-SerDes power-down (`9d18a2a1b6`).
- [ ] SFP module hotplug: link back after re-insert (`9d18a2a1b6`).
- [ ] NAT matrices: nat-ft P4 fwd + rev, zc forward P4 fwd + rev, same bench settings as the last NAT-STACK-RESULTS set (RX path rewritten: `0b2a70ff03`, `73fbf41590`, 300-28/39/43).
- [ ] GRO: 300-45 diagnostics quiet over the NAT runs; `rx-gro-list` hotplug still applies.
- [ ] A/B trial boot: sysupgrade to the idle slot, trial boot, `st1008f-slot`.
- [ ] #160 retest (core-608 corruption matrix; `73fbf41590` per-ring more-fragments state).
- [ ] #149 retest (truncated jumbo frame reaching GRO).
- [ ] #171 retest (10GBase-R link from PCS RX status, `7441449e43`; RTL9313 DAC).

## sw1 flashed to the rc6r image (2026-12-11T20:57+11:00, #227, #73)

- Image `tmp/openwrt-7.4-a16b-rc6r-flash-sysupgrade.bin` (md5 `8e24a6719355bd52a6b87015579f67b6`, 300-57 included) written to sw1 slot b then slot a (`openwrt-sysupgrade-ssh --image`, config kept, backups in `private/sysupgrade-backup/192.168.25.48-*`). First slot-a attempt hit the `/tmp/sysupgrade.conffiles` transient, rerun passed.
- Both slots read back identical to the image head; booted a, `good a, trial -`, switch-check rc 0, lan1 (GLC-T clone) 1G up on 1000base-x, lan2 up.
- U-Boot `20261211-210216` (GLC-T media 0x04) installed on sw1 + sw2 with `uboot-chain-install-ssh`, read-back PASS (md5 `d72e7334e5a0b49c7ccf49b61af42c22`).
- `check-log` reads the sw2 console only (sw1 has no serial): CLEAN, ok 809.

## sw1 flashed to the rc6s image (2026-12-11T23:51+11:00, #227, #73)

- Image `tmp/openwrt-7.4a16b-rc6s-sysupgrade.bin` (md5 `5e21297cf80d2d2c1b942e8cb46bfc90`, 300-57 forced mode 0x8) written to sw1 slot b then slot a (`openwrt-sysupgrade-ssh --image`, config kept, backups in `private/sysupgrade-backup/192.168.25.48-*`); second run hit the `/tmp/sysupgrade.conffiles` transient once, rerun passed. Both units now rc6s.
- First 11,000,000 B of firmware_a and firmware_b = image prefix (md5 `7a85862c0bb4b6619349b8b5a44f1c30`); booted a, `good a, trial -`.
- U-Boot `20261211-232341` (md5 `0d560e334aa8ae22b43b0fdd63dcb8e5`) installed on sw1 with `uboot-chain-install-ssh`, read-back PASS; both units same.
- `check-runtime-log` after the slot-a boot: ERROR x1 `collectd rrdtool plugin: rrd_update_r failed ... memory-slab_recl.rrd: No such file` (boot-time race, not on sw2); slot-b boot CLEAN. Allowlist not changed.
- lan1/lan2 no carrier afterwards: [GLCT-1000BASEX.md](GLCT-1000BASEX.md#12-lan1-stuck-lowerlayerdown-module-left-in-sgmii-2026-12-11t2300-23451100-227).

## Build rc6t, sw2 flashed (2026-12-12T00:24+11:00, #114, #200)

- rc6s + sfpwatch back-off (4 resets without carrier, #200) + firewall START=21 + deferred boot config save (#114). Recipe: `build-openwrt --kernel mainline --flash --tag=-a16b-rc6t-flash` (default, 660 s).
- Image `tmp/openwrt-7.4-a16b-rc6t-flash-sysupgrade.bin` 11,797,168 B, md5 `d0fe061c0987ba79d32aca8cbba8d32a`; sw2 slot a then b (`openwrt-sysupgrade-ssh`, b needed one rerun after the `/tmp/sysupgrade.conffiles` transient). sw1 not flashed.
- Runtime gate: collectd `rrd_update_r failed: <path>: opening '<path>': No such file or directory` (x1 per boot, varies by boot) does not match the #231 allowlist line (which lacks the `opening` part); same boot race, allowlist change proposed in #114 comment, not applied.
- Timings: [BOOT-TIME.md](BOOT-TIME.md).

## Build rc6u, sw2 flashed (2026-12-12T10:37+11:00, #114, #235)

- rc6t + #114 owner cuts (RSTP via ustpd, `forward_delay 4`, `max_age 6`) + #235 counters 300-66..300-70 (300-69/300-70 default off). Recipe: `build-openwrt --kernel mainline --flash --tag=-a16b-rc6u-flash` (334 s incremental).
- Image `tmp/openwrt-7.4-a16b-rc6u-flash-sysupgrade.bin` 11,797,168 B, md5 `4a56575797f4e75564a99d8c44709e7f`; sw2 slot b then a (`openwrt-sysupgrade-ssh`, both PASS, runtime gate CLEAN). sw1 not flashed (rc6s).
- First rc6u build (md5 `5f0334e7`, sw2 slot a, replaced) had no working RSTP:
  - Our 7.4 kernel has no `brport/bpdu_filter` (OpenWrt generic 710 not ported; it does not apply to 7.4). ustpd read -1 into a `bool` = BPDU filter on for every port: no BPDUs sent or processed, every port forwarding after 3.8 s.
  - Result on sw2: sw2-lan5 and sw2-lan7 (both to sw1) forwarding together, own-MAC frames back on both, multicast storm guard tripped 1 s; sw1 (kernel STP) broke the loop.
  - Fix: `openwrt/ustp/patches/100-bpdu-filter-missing-knob-means-off.patch` (missing knob = no filter, read error not "on"), copied by `build_openwrt.py ustp_patches()`.
- Kept configs had `forward_delay 2` and no `stp_proto`: `90-st1008f-defaults` is only in `--default-boot` images. New `openwrt/linkcheck/files/etc/uci-defaults/95_st1008f_rstp` (every image, every new overlay) sets `stp_proto rstp`, 4 / 6.
- Tests: [BOOT-TIME.md](BOOT-TIME.md#results-rc6u-sw2-2026-12-12), [COUNTERS-AND-IRQS.md](COUNTERS-AND-IRQS.md#test-rc6u-sw2-2026-12-12).

## Build rc6x, sw2 and sw1 flashed (2026-12-12T22:25+11:00, #241)

- rc6w + (1) SFP I2C clock 50 kHz code on all eight cage channels ([hardware.md](hardware.md#sfp-eepromdom-read-errors-2026-12-12-sw2--sw1-openwrt-74-rc6), #241); (2) atomic `/var/etc/collectd.conf` write and `/tmp/collectd.conf` symlink swap (`openwrt/linkcheck/files/etc/init.d/{luci_statistics,collectd}`, #231). Recipe: `build-openwrt --kernel mainline --flash --tag=-a16b-rc6x-flash` (6 min, incremental).
- Image `tmp/openwrt-7.4-a16b-rc6x-flash-sysupgrade.bin` 11,797,168 B, md5 `03fda34b9105b720e5822d892d9cfecc`.
- Flashed: sw2 slot b (`--settle-reboot`) then a; sw1 slot a (`--settle-reboot`) then b. Every `openwrt-sysupgrade-ssh` PASS, runtime gate CLEAN (ERROR 0, UNKNOWN 0) on all 7 boots, `good` = booted slot. sw2 booted slot a, sw1 slot b at the end.
- `--settle-reboot` ([scripts/README.md](../scripts/README.md)): slot `good` 6 s (sw2) / 23 s (sw1) after the flash boot, second boot answers ssh after 42 s / 38 s.
- collectd cause (#231): `/etc/init.d/boot` ends with `reload_config`; the first boot of a fresh slot overlay changes `luci_statistics`, so procd restarts `luci_statistics` (stat-genconfig truncates `/var/etc/collectd.conf`, several seconds) while S79/S80 start collectd; collectd read an empty file, then `/tmp/collectd.conf` was missing between stock `rm -f` and `ln -s`. Matches rc6w sw2 slot-b flash boot only (3 errors); the second boot and slot a were clean. Fix = both writes atomic (write aside + `mv`); fresh-slot boots on rc6x show none (3 of 3 sw2/sw1 flash boots). The `rrd_update_r ... No such file` lines are a different race (one on the sw2 settle boot after the gate): #231 allowlist entries stay.
- U-Boot twin (`sfp_i2c0..7` 50000) edited, not built or flashed.

## Build rc6w, sw2 and sw1 flashed (2026-12-12T22:00+11:00, #240)

- rc6v + `300-26` loop detect fix: 3 s probe holdoff after a port re-opens, netdev carrier dropped while shut ([STORM-PROTECTION.md](STORM-PROTECTION.md#loop-detect-vs-rstp-240)). Recipe: `build-openwrt --kernel mainline --flash --tag=-a16b-rc6w-flash` (964 s).
- Image `tmp/openwrt-7.4-a16b-rc6w-flash-sysupgrade.bin` 11,797,168 B, md5 `ffc382f9d62287cbea73d5daaf39aca3`.
- Flashed: sw2 slot b then a (slot a needed one rerun: `sysupgrade -b` transient), sw1 slot a then b; `good` = booted slot.
- sw2 gates: slot b runtime gate ERROR x3 `collectd: Configuration file /tmp/collectd.conf is empty` (boot race, symlink to `/etc/collectd.conf` present afterwards; not allowlisted); slot a UNKNOWN x2 `storm: lan5/lan7 broadcast over the limit` (1 s at 39 s uptime, not allowlisted). sw1 both CLEAN.

## Build rc6v, sw2 and sw1 flashed (2026-12-12T21:08+11:00, #237)

- rc6u + stall reboots ([hardware.md](hardware.md#watchdog)): `CONFIG_DETECT_HUNG_TASK=y`, `/etc/sysctl.d/11-st1008f-panic.conf` (RCU-stall + hung-task panic), K00 `st1008f-shutdown-wdt` (reboot deadline), DT bootargs `watchdog.stop_on_reboot=0`. Recipe: `build-openwrt --kernel mainline --flash --tag=-a16b-rc6v-flash` (598 s).
- Image `tmp/openwrt-7.4-a16b-rc6v-flash-sysupgrade.bin` 11,797,168 B, md5 `4112998abfb394748f71519f764fe5f3`.
- Flashed with the fixed uploader (per-attempt `/tmp/sysup-<pid>-<n>.bin`, #237): sw2 slot b then a, sw1 slot a then b (slot b needed one rerun: `/tmp/sysupgrade.conffiles` transient, #239). All `openwrt-sysupgrade-ssh` PASS, runtime gate CLEAN, `stall-check` PASS on both; both units booted with `good` = booted slot.
- Boot gate: new cmdline token allowlisted (`watchdog.stop_on_reboot=0`); `check-log` CLEAN on sw2.
- RSTP after sw1's last boot: stp_state 2 on both, sw2-lan7 blocking, sw1-lan5/lan8 forwarding.
- Self-reboot tests (sw2): [hardware.md](hardware.md#tests-rc6v-sw2-2026-12-12).
