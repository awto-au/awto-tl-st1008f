# Stack path gap B vs C (#196)

- Gap: normal NAT forwarding, TCP 4 streams, B (OpenWrt r38178 + our patches) 164.6 vs C (minimal Linux) 373.8 Mbit/s; zc equal ([NAT-STACK-RESULTS.md](NAT-STACK-RESULTS.md)).
- Host-only part: kernel `.config` diff, B built tree `tmp/openwrt-build/.../linux-7.4-rc4/.config` (2026-12-07) vs C `tmp/build-mips-v7.4-rc3-bench-clean-owrt3/.config` (`mainline/st1008f-v2-clean*.config`, 2026-11-18). Kernel generation differs slightly (rc4 vs rc3; the 2026-11-09 run was rc1): re-diff against the exact images before relying on a row.
- Already aligned (no diff): `STACKPROTECTOR`, `HARDENED_USERCOPY`, `SLAB_FREELIST_HARDENED/RANDOM/MERGE`, `MEMCG`, `NAMESPACES`, `HZ` 100, `PREEMPT_VOLUNTARY`, `IP_MULTIPLE_TABLES`, `NF_CONNTRACK_ZONES/MARK`, `NETFILTER_EGRESS` off, `NETFILTER_INGRESS`, `DEFAULT_NET_SCH` fq_codel, `BPF/BPF_JIT`, tracing/perf off. Audit table: [NAT-STACK-TESTS.md](NAT-STACK-TESTS.md#config-audit).
- `NETFILTER_XT_*`: none in either (nftables only).

## Differences left (B vs C)

| Option | B (OpenWrt) | C | Per-packet cost |
|---|---|---|---|
| `NF_CONNTRACK`, `NF_NAT`, `NF_TABLES`, `NF_FLOW_TABLE(_INET)`, `NF_DEFRAG_*`, `NF_REJECT_*` | `m` | `y` | module text lives in vmalloc (TLB-mapped) vs kseg0 (unmapped): TLB refills on every conntrack/NAT/nft call on a 34Kc |
| `STACKPROTECTOR_STRONG` | n (regular only) | y | C pays more canaries; B should be faster |
| `FORTIFY_SOURCE`, `LIST_HARDENED`, `SCHED_STACK_END_CHECK`, `DEBUG_STACKOVERFLOW`, `DEBUG_STACK_USAGE` | y | n | checks on mem*/list ops and every schedule; B pays |
| `CGROUP_SCHED`, `FAIR_GROUP_SCHED`, `RT_GROUP_SCHED`, `CGROUP_BPF`, `CGROUP_CPUACCT`, `CGROUP_PIDS`, `SOCK_CGROUP_DATA` | y | n | group scheduling in the NET_RX softirq/ksoftirqd path; `CGROUP_BPF` adds a static-key branch per socket op |
| `SKB_EXTENSIONS` | y | absent | skb ext handling on clone/free (set by `NET_CLS_ACT`/bridge) |
| `NET_SCH_INGRESS` | `m` | y | module vs built-in, same qdisc hook |
| `COMPACTION`, `SWAP` | y | n | not on the packet path |
| `MPTCP` | y | n | socket-path branch only |
| `SCHED_SMT` | n | y | none on this part |
| Compiler | GCC 14.4.0 (OpenWrt) | host GCC 16.2.1 | codegen; tested last |
| Userland | fw4 12 chains, fq_codel, procd/netifd/services | one table, `noqueue` | covered by `stack_normalize.py` (ruleset, qdisc, services forced equal), so not a config factor |

## Bisect plan (hardware session, one factor at a time)

- Metric: `nat` TCP 4 streams (the row with the 2.3x gap), n=3, same clocks (`--clocks common`), same boot session per factor. Each step runs `./dev.py stack-compare --run --stacks B --clocks common` (normalized: ruleset, qdisc, services, RPS, snapshot gate via `scripts/stack_normalize.py`); build from `./dev.py build-kernel --bench --clean` (C side) with the listed option changed.
- Fastest first: factors 1-2 need no OpenWrt rebuild.
- Step 0 (control, no change): re-run B and C-clean3 back to back on the same rc; confirms the gap on the current tree and that `stack_normalize` reports no uncontrolled difference.

| # | Factor | How | Expected if it is the cause |
|---|---|---|---|
| 1 | Netfilter as modules | C build with `NF_CONNTRACK`, `NF_NAT`, `NF_TABLES`, `NF_FLOW_TABLE`, `NF_DEFRAG_*`, `NF_REJECT_*`, `NET_SCH_INGRESS` = `m` (modules in the initramfs) | C drops toward B; largest single candidate (TLB refills) |
| 2 | Group scheduling / cgroup BPF | C build + `CGROUP_SCHED`, `FAIR_GROUP_SCHED`, `RT_GROUP_SCHED`, `CGROUP_BPF`, `CGROUP_CPUACCT`, `CGROUP_PIDS` | few % |
| 3 | Hardening checks | C build + `FORTIFY_SOURCE`, `LIST_HARDENED`, `SCHED_STACK_END_CHECK`, `DEBUG_STACKOVERFLOW`; separately `STACKPROTECTOR_STRONG` off | few % |
| 4 | Remaining config (`SKB_EXTENSIONS`, `MPTCP`, `SWAP`, `COMPACTION`) | C build with all other B differences | rest of gap if 1-3 do not close it |
| 5 | Compiler | build B's kernel with the host GCC 16 toolchain (or C with OpenWrt GCC 14.4) | codegen difference |
| 6 | Whole config | C with B's `.config` verbatim (`olddefconfig`), initramfs userland unchanged | if gap reappears: config, not userland; if not: userland/services/patches (OpenWrt kernel patches vs plain) |

- Order rationale: 1 has the largest mechanism (module text through TLB), 6 is the closing check and decides whether 4-5 are needed; run 6 first if one run is all there is.
- Stop at the first factor that moves C by more than the n=3 spread; then re-add the rest.
- Userland (fw4 chains, qdisc, services) is already forced equal by `stack_normalize.py`; if 6 shows no gap, bisect OpenWrt-only patches next (B without `300-*` stack patches).
- Needs hardware: all steps (builds are host-side but every measurement is on the bench unit).
