# History index (kept unchanged, not comparable)

- Old campaigns, experiments and dead ends. Details kept; conclusions live in [../FINDINGS.md](../FINDINGS.md).
- Comparisons come only from controlled runs: [../NAT-STACK-RESULTS.md](../NAT-STACK-RESULTS.md) (owner decision 2026-11-08).
- Raw logs of these campaigns: `tmp/history-logs/` (gitignored).
- Project timeline (not NAT): [../HISTORY.md](../HISTORY.md).

| File | What it is | Dates | Why history |
|---|---|---|---|
| [NAT-HISTORY.md](NAT-HISTORY.md) | NAT / NIC experiments, ledger, dead ends, combinations | 2026-10-09 to 2026-11-17 | mixed clocks, kernels, images per section |
| [NAT-PROGRESS.md](NAT-PROGRESS.md) | pointer stub to the above | 2026-11-07 | superseded by NAT.md + NAT-HISTORY |
| [NAT-STACKS.md](NAT-STACKS.md) | per-stack audit and progression (stock, 6.18, 7.3, 7.4, plain) | 2026-10-08 to 2026-11-08 | rows differ in clocks, generator, uptime |
| [CAMPAIGN-PLAIN-7.4.md](CAMPAIGN-PLAIN-7.4.md) | plain 7.4-rc1 campaign: #149, GDMA, DSS, option re-tests, ceilings | 2026-10-15 to 2026-11-07 | per-boot single runs |
| [NAT-measurements-2026-11.md](NAT-measurements-2026-11.md) | dated tables and image runs split from NAT.md | 2026-11-07 to 2026-11-23 | uncontrolled setups |
| [NAT-STACK-RESULTS-shared-host-2026-11.md](NAT-STACK-RESULTS-shared-host-2026-11.md) | shared-host run (VOID) and local-generator run | 2026-11-08, 2026-11-18 | generator differs from the controlled run |
| [FASTEST-SETTINGS-results-2026-11.md](FASTEST-SETTINGS-results-2026-11.md) | core 608 bisection results per domain | 2026-11-07 | superseded by final settings |
| [OVERCLOCK-experiments-2026-10.md](OVERCLOCK-experiments-2026-10.md) | first overclock survey and Linux runs | 2026-10-10 to 2026-10-13 | pre-608 clocks |
| [CLOCKS-experiments-2026-12-07.md](CLOCKS-experiments-2026-12-07.md) | `clocks fast` hang (#101), UART rate table, U-Boot bench, SPI-NOR Linux ladder, CPU overclock survey, swcore / CPU limits from Linux | 2026-10-10 to 2026-11-23 | dated runs split from CLOCKS.md |
| [CPU-PORT-experiments-2026-12-07.md](CPU-PORT-experiments-2026-12-07.md) | CPU-port rate, frame-size sweep, queue-1 threshold, clock sweeps, ring-split / cache re-tests | 2026-11-06 to 2026-11-07 | picks / core-408 / 608 clocks mixed |
| [PLAIN-KERNEL-TESTS-experiments-2026-12-07.md](PLAIN-KERNEL-TESTS-experiments-2026-12-07.md) | file-by-file change log of the bench variant | 2026-11-07 | change log |
| [GRO-CORRUPTION-149-experiments-2026-12-07.md](GRO-CORRUPTION-149-experiments-2026-12-07.md) | #149 evidence, B-clean vs C-clean3 comparison, board experiment plan, host validation | 2026-11-08 | investigation state, #149 closed |
| [MAINLINE-PORT-experiments-2026-12-07.md](MAINLINE-PORT-experiments-2026-12-07.md) | 7.3-rc6 compile table, first boots, SMP throughput, parked 300-14, latency | 2026-10-10 to 2026-10-12 | 7.3-rc6, CPU 1 GHz, one run each |
| [NAT-experiments-2026-12-07.md](NAT-experiments-2026-12-07.md) | NAT.md tunable effects and hazard counts with raw percentages | 2026-10 to 2026-11 | per-tunable single runs |
| [README-experiments-2026-12-07.md](README-experiments-2026-12-07.md) | README performance snapshot and per-row numbers | 2026-10-12 | superseded by controlled results |
