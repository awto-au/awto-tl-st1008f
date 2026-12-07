# Plain-kernel test changes

- Moved unchanged from [PLAIN-KERNEL-TESTS.md](../PLAIN-KERNEL-TESTS.md) on 2026-12-07; the source keeps the conclusions.
- Dated experiments: each section carries its own conditions; not comparable across sections.

## Changes made (2026-11-07)

| File | Change |
|---|---|
| `scripts/mainline_initramfs.py` | `--bench` / env `ST1008F_INITRAMFS_BENCH=1`: ld-musl path, ed25519 host key at boot; output `st1008f-initramfs-bench.cpio.xz`; default unchanged |
| `mainline/st1008f-v2-bench.config` | MODULES, DMA_ENGINE, KALLSYMS_ALL |
| `scripts/mainline_build_check.py`, `dev.py` | `--bench`: merges the fragment + bench initramfs, out dir `tmp/build-mips-bench` |
| `scripts/st1008_ramload.py` | `--mgmt`: `port-up` + ping on plain kernel boots |
| `scripts/perf_push.py` | ssh-stream transport, `--dest`, `--perf-bin`, static perf preferred |
| `scripts/plain_campaign.py` | the campaign driver |
