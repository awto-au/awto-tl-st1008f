# Normal NAT: minimal Linux was 2.3 times faster than our OpenWrt build

## What we found

Four simultaneous TCP connections, from LAN to WAN. Each number is the average of three 15-second runs, in megabits per second.

| Test | OpenWrt r38178 / Linux 6.18.60 (A) | OpenWrt r38178 / Linux 7.4-rc1 (B) | Minimal Linux 7.4-rc1 (C) |
|---|---:|---:|---:|
| Normal NAT forwarding | 113.2 | 164.6 | 373.8 |
| NAT with software flow acceleration | 325.8 | 523.7 | 606.1 |
| NAT with our experimental zero-copy path | unavailable | 1,674.4 | 1,674.1 |
| Routing without NAT, directly connected networks, CPU | not measured | 184.5 | not measured |
| Routing without NAT, directly connected networks, switch chip | unavailable | 5,210.7 | not measured |

For this test, minimal Linux was about **2.3 times faster** than our OpenWrt build with normal NAT, and **16% faster** with software flow acceleration. B and C passed the comparison checks, but still differ in their operating-system services and kernel compiler; the test does not establish why C was faster.

Our experimental zero-copy NAT path reached about **1.67 Gbit/s** on both B and C. Routing directly connected networks on the switch chip reached **5.21 Gbit/s** on B; that is a separate test without NAT. A's CPU-routing TCP test was not run, and C was left out by owner decision. The switch-chip option for directly connected networks is not available in A.

OpenWrt r38178 already supports hardware routing for eligible routes **via a gateway**. This project's changes add optional hardware routing for directly connected networks and default routes. Hardware-routed traffic bypasses the CPU firewall and NAT; see [ROUTING-OFFLOAD.md](ROUTING-OFFLOAD.md).

**A is not a fair head-to-head comparison with B/C:** it ran a different Linux version and handled network interrupts on a different CPU core, among other differences. The numbers do not prove how much of the gap comes from our changes.

- **A:** OpenWrt r38178, including its Linux patches but none of this project's changes (Linux 6.18.60).
- **B:** OpenWrt r38178 with this project's switch-driver fixes and performance changes (Linux 7.4-rc1).
- **C:** a minimal Linux test image with this project's switch-driver changes, but without the full OpenWrt system (Linux 7.4-rc1).

## Detailed measurements (TrueNAS, decommissioned 2026-12-07; 2026-11-09)

Plan and comparison checks: [NAT-STACK-TESTS.md](NAT-STACK-TESTS.md).

- 174/174 rows passed: A 45, B 69, C 60. B/C's original 129 rows were preserved. B/C gate: **CONTROLLED (all remaining differences listed)**, report `tmp/controlled/truenas-static/stack_compare_result-20261109-112542.txt`.
- A handled network interrupts on CPU0; B/C used CPU1. The owner chose to preserve the B/C results rather than rerun them. The A/B/C gate is **NOT CONTROLLED** (five unlisted snapshot fields), report `tmp/controlled/truenas-static/stack_compare_result-20261109-125315.txt`.
- The other unlisted fields are `tls-hw-record: off [fixed]` present only on A, on both `eth0` and `lan1`; and six sysctls absent on A but present on B/C: `net.core.bypass_prot_mem=0`, `neigh_inherit_init_net=1`, `qdisc_max_burst=1000`, `txq_reselection_ms=1000`, `net.ipv4.tcp_comp_sack_rtt_percent=33`, `tcp_rcvbuf_low_rtt=1000`. Do not attribute A/B/C gaps solely to the kernel or patch set.
- All three report GRO and `rx-gro-list` on and GSO effectively `off [requested on]`. A's conntrack buckets, `skb_defer_max`, and `tcp_comp_sack_slack_ns` were aligned to B/C. Pinned iperf3/ip/tc/fw4 hashes match; B/C's legacy `sha_pinned` data was recovered from the `v_musl` snapshot field.
- Common clock `e220=0x30626` was read back for each stack. A lacks the CP0 timer fix: switch-side CPU percentages are not comparable; throughput is timed by the TrueNAS endpoints.
- A's flowtable TCP rows passed but recorded 1,092–5,467 retransmissions per 15-second run. A lacks this project's zero-copy NAT and directly connected hardware-routing extensions; the routed TCP rows here are B-only. A drift was limited to the expected nft ruleset changes; B/C also had expected runtime process/rteth changes.
- A initially lost management after CPU1 normalization; the missing `300-18` IRQ fix is a likely, unproven cause. CPU0 normalization retained management and read back the requested affinity. A's 200000-baud handoff garbled some early serial bytes: the captured console and recovered kernel ring passed `check-log`, but the ring cannot prove messages that never reached it.
- The A post-run kernel ring contains 38 reviewed informational `clear_route_hits` messages from the benchmark reset. Its earlier smoke teardown logged `rmmod: module is not loaded` (#161); teardown now checks before unloading.
- TCP: Mbit/s; UDP: kpps; mean (min–max), n=3, with 15 s per TCP row and 10 s per UDP row.

Table labels: `nat` is normal address translation; `nat-ft` adds software flow acceleration. `P1`, `P2` and `P4` are the number of simultaneous TCP connections; `fwd` and `rev` are the two directions. `stack-udp` is routed UDP through the normal network stack; the number is payload bytes. `l3on`/`l3off` compare this project's directly connected hardware routing on/off, and `zcnat` uses this project's zero-copy forwarding path. `kpps` means thousands of packets per second; `-` means not measured or unavailable.

| Cell | A | B | C | Note |
|---|---:|---:|---:|---|
| nat-P1-fwd | 154.1 (146.5-160.6) | 215.0 (212.1-217.1) | 345.6 (344.1-347.1) | |
| nat-P1-rev | 169.6 (165.2-177.9) | 219.9 (213.7-229.3) | 506.0 (496.7-512.9) | |
| nat-P2-fwd | 123.0 (116.9-128.3) | 189.8 (179.0-197.3) | 366.4 (365.8-367.1) | |
| nat-P2-rev | 125.9 (121.3-134.0) | 208.8 (204.7-215.2) | 472.9 (465.2-484.6) | |
| nat-P4-fwd | 113.2 (111.4-115.9) | 164.6 (156.7-169.4) | 373.8 (372.0-374.9) | |
| nat-P4-rev | 119.5 (118.0-120.3) | 189.9 (187.0-195.3) | 431.2 (428.2-433.0) | |
| nat-ft-P1-fwd | 339.9 (338.0-341.3) | 513.7 (507.2-519.1) | 562.8 (560.0-565.1) | |
| nat-ft-P1-rev | 349.5 (348.6-350.4) | 711.5 (703.8-722.7) | 807.2 (802.6-812.1) | |
| nat-ft-P2-fwd | 347.9 (344.8-349.5) | 520.7 (518.6-523.4) | 592.5 (589.7-594.7) | |
| nat-ft-P2-rev | 355.3 (355.2-355.4) | 689.6 (682.0-697.1) | 795.6 (787.1-801.2) | |
| nat-ft-P4-fwd | 325.8 (323.7-327.4) | 523.7 (520.9-526.1) | 606.1 (604.9-607.5) | |
| nat-ft-P4-rev | 333.2 (329.6-336.1) | 664.5 (655.4-672.9) | 777.8 (771.4-783.7) | |
| stack-udp1400 | 16.2 (15.9-16.4) | 19.9 (17.8-21.7) | 46.0 (45.2-47.5) | |
| stack-udp500 | 38.5 (38.2-38.7) | 51.4 (51.3-51.5) | 79.6 (79.2-79.9) | |
| stack-udp64 | 44.4 (44.3-44.6) | 60.8 (60.7-61.0) | 90.0 (88.8-90.6) | |
| l3on-udp1400 | - | 369.3 (296.5-406.4) | - | |
| l3on-tcp-P4-fwd | - | 5210.7 (5193.7-5223.1) | - | |
| l3off-tcp-P4-fwd | - | 184.5 (182.2-186.6) | - | |
| zcnat-udp1400 | - | 157.0 (156.9-157.2) | 157.9 (157.6-158.0) | |
| zcnat-udp500 | - | 329.6 (329.5-329.8) | 325.9 (308.6-334.6) | |
| zcnat-udp64 | - | 433.8 (386.3-458.4) | 425.1 (416.5-430.8) | |
| zcnat-P4-fwd | - | 1674.4 (1673.7-1675.1) | 1674.1 (1672.0-1675.3) | |
| zcnat-P4-rev | - | 1669.9 (1663.8-1673.7) | 1673.4 (1671.4-1676.4) | |

## Separate set: woomera (UNVR) to Selwyn through sw2, plain forwarding (2026-12-07)

Not part of the A/B/C comparison: different generator, different path, no NAT. Source: awto-unvr session (`scripts/iperf-matrix.py`, `./dev.py iperf-matrix --iface enp0s2`; raw `tmp/logs/iperf-matrix-20261207-132651.md` 10G and `-133245.md` 1G in awto-unvr).

- Client: woomera, kernel 7.4.0-rc5-perf-7b3382c+, CPU 2000 MHz, iperf3 3.20, pinned with `-B <nic ip> --bind-dev <nic>`. Server: private iperf3 on Selwyn, `-B 192.168.25.30 --bind-dev enp8s0` (unpinned, it replied out of the 1G NIC and read 941 Mbit/s on the 10G path).
- 10G path: woomera enp0s2 (.41) -> sw2 lan6 -> sw2 lan8 -> Selwyn enp8s0 (.30), link 10000 Mb/s. 1G path: enp0s1 (.40) -> sw2 lan4 -> lan8 -> same server, 1000 Mb/s.
- 15 s per run (2 s omitted), 3 repeats; `-R` = Selwyn sends. Retr = retransmits summed over the 3 runs; CPU = woomera client CPU, percent of one of 4 cores.

| Test | 10G Mbit/s mean (min-max) | Retr | CPU % |
|---|---:|---:|---:|
| TCP -P1 | 9413 (9413-9414) | 979 | 29 |
| TCP -P1 -R | 9389 (9387-9391) | 6311 | 63 |
| TCP -P2 | 9414 (9413-9415) | 101 | 33 |
| TCP -P2 -R | 9395 (9390-9397) | 7559 | 88 |
| TCP -P4 | 9415 (9415-9415) | 0 | 43 |
| TCP -P4 -R | 9396 (9396-9397) | 7443 | 120 |
| UDP 1400 B -b 0 fwd | 2459 (2453-2471) | - | 96 |
| UDP 1400 B -b 0 -R | 7699 (7660-7757) | - | 99 |

| Test | 1G Mbit/s mean (min-max) | Retr | CPU % |
|---|---:|---:|---:|
| TCP -P1 | 941 (941-941) | 0 | 3 |
| TCP -P1 -R | 941 (941-941) | 56 | 10 |
| TCP -P2 | 942 (942-942) | 0 | 3 |
| UDP 1400 B fwd | 962 (955-972) | - | 30 |
| UDP 1400 B -R | 958 (958-958) | - | 15 |

- Line rate in both directions on both links through sw2's bridge.
- 10G `-R` retransmits (6311-7559 per 3 runs) are loss in the Selwyn-to-woomera direction (sender: Selwyn's ConnectX-3); not investigated, not attributed to sw2 or woomera. 10G UDP forward is sender-bound on one woomera core.
- Not measured: 1G TCP -P2 -R, -P4, -P4 -R (woomera panicked at 13:29:25, awto-unvr#394; resumes after woomera's disk erase, about 01:35 on 2026-12-08).

### Follow-up: where the 10G `-R` retransmits come from (#199, 2026-12-07 16:28-16:33 +10:00)

- Tool: `scripts/retr_capture.py --var <name> --run` (counters of woomera, Selwyn, sw2 lan6/lan8 before/after every run; raw `tmp/logs/retr_capture-*.json`).
- Conditions: same path and pinning as above, iperf3 -P2 -R, 15 s (omit 2 s) x 3, private server on Selwyn :5712. Selwyn mlx4_en (16 TX / 16 RX queues, TSO/GSO/GRO on, mq + fq_codel, pause RX/TX on), woomera al_eth_10g (4+4 queues, rings 1024, pause on), sw2 7.4-rc4 running image untouched.
- Baseline (3 runs): 9359-9393 Mbit/s, retransmits 1303 / 2588 / 651 (all on Selwyn, the sender).
- Not lost on the wire:
  - run 2: Selwyn `tx_packets_phy` 13799258, woomera `ec_rxf_in_rx_pkt` 13799867 (woomera received more than was sent; the surplus is other hosts' broadcast/multicast).
  - woomera MAC-level drops 0-5 per run (`ec_rfw_in_mac_drop`), against 651-2588 retransmits.
  - sw2 lan6/lan8: `ifOutDiscards` 0, `DropEvents` 0, `dot1dTpPortInDiscards` 0 on both ports. lan6 `rx_MacDiscards` 0-360 per run, on woomera's ACK direction (woomera to switch), not data.
  - Selwyn qdisc drops 0 (requeues 1688-7404 per run).
- Reordering signs: receiver `TCPOFOQueue` 608-780 per run; Selwyn `TCPSACKReorder` 506-577, `TCPSpuriousRtxHostQueues` 146-446, `TCPFastRetrans` ~ `TcpRetransSegs`, DSACK received 80-171.
- Selwyn spreads one flow over many TX queues (measured, see "One flow, per-queue" below). Packets of one flow leave through different hardware queues and arrive out of order; the sender reads it as loss.
- One variable changed: `ethtool -L enp8s0 tx 1` on Selwyn (restored to `tx 16`):

| Setting | Mbit/s | Retransmits (3 runs) |
|---|---:|---:|
| baseline, TX queues 16 | 9359-9393 | 4542 |
| TX queues 1 | 9349-9383 | 3 |

- Not tried: TSO off, fq pacing, pause off, woomera RX queues/rings, sw2 pause (counters excluded them as the loss point; not needed to explain it).
- Not checked: a second baseline run (run 1 gave 4003 retransmits, 9182 Mbit/s) was cut short when woomera dropped off the network (both NICs, no ping) at about 16:33, probably awto-unvr#394 again. Single baseline set, single tx1 set. 1 TX queue also removes TX parallelism; a per-flow fix that keeps 16 queues (pin the sending thread, or XPS map) is not tested.
- A direct Selwyn-woomera cable: none known; nothing recabled.
- Restored after the runs: Selwyn TX queues 16 (verified by `ethtool -l`), pause, TSO, qdisc unchanged throughout; woomera and sw2 settings never changed.

#### One flow, per-queue (#199, 2026-12-07 16:49-16:52 +10:00)

- Tool: `scripts/retr_queues.py --run [--pin CPU]`: iperf3 -P1 -R 15 s (omit 2 s) woomera <- Selwyn, `ethtool -S` tx<N>_packets every 0.25 s plus busiest iperf3 thread CPU. No setting changed (`--pin` = `taskset` on the iperf3 process only). Raw `tmp/logs/retr_queues-*.json`.
- Selwyn: kernel 7.3.6-300.fc45 (source read at tag v7.3), mlx4_en 16 TX / 16 RX, `mq` + fq_codel, `net.core.txq_reselection_ms` 1000, `tcp_limit_output_bytes` 4194304, irqbalance active.

| Run | Mbit/s | Retransmits | TX queues >1 % of packets | Queue changes |
|---|---:|---:|---:|---:|
| unpinned #1 | 9396 | 945 | 6 | 6 |
| unpinned #2 | 9393 | 4086 | 8 | 12 |
| iperf3 pinned to CPU 4 | 9394 | 1930 | 5 | 13 |

- One flow used 5-8 queues (13-15 non-zero) in a single run: the "spread over queues" inference holds.
- Dwell time on one queue is 1.0 s (4 samples) in nearly every stretch: matches `net.core.txq_reselection_ms` = 1000, not iperf3 CPU migration. Pinning iperf3 to one CPU left the queue changes and the retransmits (other TX contexts: ACK softirq on the RX IRQ's CPU, TSQ/completion softirq).
- Mechanism (`net/core/dev.c` `netdev_pick_tx`, v7.3): `sk_tx_queue_get()` returns -1 once `sk_tx_queue_mapping_jiffies` is older than `txq_reselection_ms`; the flow is then re-picked by XPS from `skb->sender_cpu`, without the `ooo_okay` check. Added by net: allow busy connected flows to switch tx queues (Eric Dumazet, 2025-10-13); its documentation says switching "can introduce reorders".
- mlx4_en: `mlx4_en_select_queue()` is `netdev_pick_tx()` (num_tc 0: `% num_tx_rings_p_up`); `mlx4_en_activate_tx_ring()` installs XPS cpu i -> queue i (`/sys/class/net/enp8s0/queues/tx-*/xps_cpus` = one CPU each, read). The driver has no own hashing; the behaviour is core policy plus the driver's default XPS map.
- IRQ affinity is not the XPS map: irqbalance keeps moving the `mlx4-N` IRQs (effective CPUs differed before/after every run, many on CPUs 1, 2, 9, 11), so TX completion and ACK processing do not run on the CPU whose queue XPS picked.
#### A/B: `net.core.txq_reselection_ms` 1000 vs 0 (#199, 2026-12-07 16:58-17:02 +10:00)

- Tool: `scripts/retr_resel_ab.py --run` (order 1000, 0, 1000; per block `retr_queues.py` -P1 -R 15 s, then `retr_capture.py --var baseline` -P2 -R 3 x 15 s). Same path, pinning and settings as above; only the sysctl differs; original 1000 restored and read back (`sysctl`) after the last block. No NIC setting touched.

| Block | -P1 retransmits | -P1 queues >1 % / queue changes | -P2 retransmits (3 runs) | Mbit/s |
|---|---:|---:|---|---:|
| 1000 | 125 | 6 / 8 | 2939 / 824 / 2004 | 9395-9398 |
| 0 | 0 | 1 / 0 | 0 / 367 / 0 | 9396-9399 |
| 1000 again | 919 | 5 / 4 | 4400 / 2501 / 1088 | 9391-9397 |

- With 0 the -P1 flow stays on one queue for the whole run and has 0 retransmits at 16 queues; throughput unchanged. -P2: 367 retransmits in one run of three, 0 in the other two, against 824-4400 per run at 1000.
- Remaining 367 at 0: not explained (2 flows, other queue switches via `ooo_okay`, or a different cause); one set only.
- Cause attribution: the sysctl is the only variable, but each block is a single set and the 1000 blocks vary 125-919 (-P1); the direction is consistent across both 1000 blocks.
- Not tried: setting 0 permanently (not persisted), no-XPS driver patch (not applied; draft `tmp/mlx4_en-fix/0001-net-mlx4_en-no-default-XPS-map.diff` compiles against 7.3.6 headers, `tmp/logs/mlx4_en_build.log`), repeats.

#### Sender CPU cost of `txq_reselection_ms` 0 vs 1000 (#199, 2026-12-07 17:28-17:35 +10:00)

- Tool: `scripts/retr_cpu_ab.py --run` (summary `scripts/retr_cpu_ab_report.py`; json `tmp/logs/retr_cpu_ab-20261207-172811.json`). Order 1000, 0, 1000, 0; per block -P1 -R and -P2 -R, 3 x 15 s each. Same path as above; only the sysctl differs; ended at 0 (readback `sysctl` = 0).
- Conditions: Selwyn 16 CPUs, normal desktop load (idle reference 4.4-6.3 % busy over 3 s per block, not subtracted); CPU window = 12.5 s inside each 15 s run from `/proc/stat` deltas (all 16 cores), iperf3 server threads and `ksoftirqd/*` from `/proc/<pid>/task` ticks, bytes from `enp8s0` `tx_bytes`. Values are mean (min-max) of 3 runs.

| Block | Mbit/s | Busy % (all cores) | Busiest core % | Softirq % | cpu-s/GB |
|---|---:|---:|---:|---:|---:|
| -P1, 1000 | 9393 | 5.59 (5.33-5.99) | 13.8 (12.6-14.7) | 0.62 | 0.728 |
| -P1, 0 | 9395 | 5.66 (4.95-6.71) | 13.0 (12.4-13.9) | 0.61 | 0.738 |
| -P1, 1000 again | 9392 | 5.62 (5.35-5.84) | 15.7 (14.1-17.5) | 0.57 | 0.732 |
| -P1, 0 again | 9395 | 5.38 (4.97-5.92) | 12.8 (11.1-13.7) | 0.55 | 0.701 |
| -P2, 1000 | 9397 | 5.67 (5.32-5.91) | 15.4 (11.4-20.9) | 0.69 | 0.738 |
| -P2, 0 | 9397 | 5.69 (5.23-6.11) | 12.4 (10.7-14.2) | 0.75 | 0.742 |
| -P2, 1000 again | 9397 | 5.29 (4.87-5.54) | 11.6 (10.6-12.8) | 0.76 | 0.689 |
| -P2, 0 again | 9398 | 5.63 (5.27-6.00) | 10.8 (9.0-12.3) | 0.77 | 0.733 |

- Retransmits per run: -P1 at 1000: 0 / 7288 / 1977, then 400-2874; at 0: 0 in all 6 runs. -P2 at 1000: 0-3483, then 2030-3225; at 0: 5 (one run), 0 otherwise.
- iperf3 busy thread 10.7-12.3 % of one core (-P1) and 5.6-6.2 % per run total (-P2) in every block; `ksoftirqd` 0.00-0.08 % everywhere. Receiver woomera CPU 64.6-71.3 % (-P1), 69.6-89.9 % (-P2), no pattern with the sysctl.
- Result: no CPU difference beyond the run-to-run spread. Total busy %, softirq %, iperf thread %, cpu-s/GB and core % per Gbit/s differ by less between 0 and 1000 than between the two 1000 blocks (busy 5.59 vs 5.62 / 5.67 vs 5.29; cpu-s/GB 0.689-0.742 across all). Busiest core is lower with 0 in both pairs (13.0 / 12.8 vs 13.8 / 15.7 at -P1), within the 1000-vs-1000 spread of ~2 points. Not measurable here: a difference below roughly 0.3 points of total busy % (3 runs, 4-6 % background load).

#### 1 vs 16 TX queues: speed and sender CPU (#199, 2026-12-07 18:00-18:21 +10:00)

- Tool: `scripts/retr_txq_ab.py --run` (summary `--report`; json `tmp/logs/retr_txq_ab-20261207-180007.json`). Variable = `ethtool -L enp8s0 tx N`, order 16, 1, 16, 1; `net.core.txq_reselection_ms` 0 throughout. Selwyn sends (iperf3 `-R`) via sw2 lan8 -> lan6 to woomera. Restored: `ethtool -l` TX 16, sysctl 0 (both read back).
- Conditions: TCP 15 s, UDP 10 s (`-b 0`, omit 2 s), 3 runs per cell, same CPU window and counters as the CPU test above; Selwyn normal desktop load. kpps = `enp8s0` `tx_packets` over the window. Cells are mean of 3 runs, the second figure is the other block of the same setting (spread reference). `-P8 -l 1400` UDP: woomera dropped off the network in both tx 1 / tx 16 blocks 2 and 3 (see below), 0 of 3 runs each.

| Case | tx 16 (2 blocks) | tx 1 (2 blocks) | tx 1 vs 16 |
|---|---|---|---|
| TCP -P1 Mbit/s | 9395 / 9393 | 9395 / 9395 | same |
| TCP -P4 Mbit/s | 9400 / 9400 | 9396 / 9395 | -0.05 % |
| TCP -P8 Mbit/s | 9400 / 9400 | 9397 / 9397 | -0.03 % |
| UDP 64 B -P4 kpps | 2853 / 2813 | 2352 / 2368 | -16 % |
| UDP 64 B -P8 kpps | 3658 / 3612 | 4514 / 4508 | +24 % |
| UDP 1400 B -P4 kpps (Mbit/s 9536) | 851 / 851 | 851 / 852 | same |
| UDP 1400 B -P8 kpps | 851 / (lost) | (lost) / 851 | same |

| Case | Busy % tx 16 | Busy % tx 1 | Busiest core % 16 | Busiest core % 1 | cpu-s/GB 16 | cpu-s/GB 1 |
|---|---|---|---|---|---|---|
| TCP -P1 | 6.7 / 6.1 | 6.5 / 6.5 | 14.3 / 14.6 | 14.5 / 14.6 | 0.87 / 0.80 | 0.85 / 0.85 |
| TCP -P8 | 6.1 / 6.7 | 6.3 / 6.5 | 12.7 / 12.0 | 15.0 / 12.9 | 0.79 / 0.87 | 0.82 / 0.85 |
| UDP 64 B -P4 | 29.2 / 29.8 | 32.0 / 32.0 | 54.0 / 49.0 | 74.5 / 75.5 | 15.5 / 16.0 | 20.5 / 20.4 |
| UDP 64 B -P8 | 39.7 / 40.4 | 58.1 / 58.6 | 59.1 / 59.2 | 99.5 / 96.1 | 16.4 / 16.9 | 19.4 / 19.6 |

- TCP: speed, retransmits (no pattern at tx 1: 0-3135, at tx 16: 0-832; one in about four runs retransmits either way), busy %, softirq % (0.6-0.9) and cpu-s/GB all within the block-to-block spread; the busiest core stays 10-18 %. Receiver cpu_woomera 65 (-P1), 76-129 (-P4), 152-176 (-P8) %, same for both settings. tx 1 does not saturate a core with TCP at 9.4 Gbit/s.
- Queues: at tx 16, TCP -P1 used 1-2 queues (>1 % of packets), -P4 3-7, -P8 4-7, UDP 64 B 13-16, UDP 1400 B 3-10; at tx 1 always 1.
- UDP 64 B: tx 1 saturates one core at -P8 (busiest core 94-100 %, softirq 4.7 %) and, per CPU, is costlier (cpu-s/GB 19.4-20.5 vs 15.5-16.9). Throughput: -P4 16 % lower at tx 1 (busiest core 70-79 %), -P8 24 % higher at tx 1 (4.5 vs 3.6 Mpps), reproduced in both blocks of each setting. The higher rate at tx 1 is not explained (not checked: qdisc/lock contention at tx 16, UDP drops at woomera not examined).
- Not measurable here: any TCP difference below the spread (about 0.3 points busy %, a few Mbit/s).
- Woomera dropped off the network (`No route to host`, ssh) in UDP 1400 B -P4 run 3 (tx 1, block 1) and -P8 runs of blocks 1 and 2, and came back within the next queue change (about 20 s); not at blocks 0 and 3. Cause not checked (probably awto-unvr#394). Single run set; woomera and sw2 not touched.
- Not tested: tx 2/4/8, rx rings, XPS maps, UDP at other sizes, flows through a router (single L2 path only).

## Separate set: openwrt-ours-zcdef, boot defaults as shipped (#158 slice 1, sw2, 2026-12-07)

Not part of the A/B/C comparison and not gated CONTROLLED: one stack (B image `openwrt-ours-zcdef`, 7.4-rc4, kernel with 300-54 and the boot defaults of [NAT.md](NAT.md#defaults)), no A/C snapshots, no `stack_compare` result file.

- Conditions: RAM boot via `ramload uboot-mainline --then openwrt-ours-zcdef --cage 8`, profile cpu 1325 / DDR 662 / LX 306 / SRAM 500, switch core 608; generator = Selwyn Mellanox NIC behind sw2 lan8 (`NAT_SW_PORT=lan8`); Selwyn load1 5-8 on 16 CPUs during the run (the harness flags it uncontrolled); `check-log` CLEAN; 15 s per run, 3 repeats, `stack_compare.py --stacks B --clocks final --run --no-boot`.
- Defaults read on the booted image: `zc` 1, `zc_ring` 1, `tx_by_cpu` 0, `l3_net_route` 1, `flow_offloading` 1, `flow_offloading_hw` 1, `packet_steering` 0, `rx-gro-list` on, `rps_cpus` 0, `/var/run/st1008f-zc` present, no `st1008f-zc` log error.

| Cell | Median | Min-max | Unit |
|---|---:|---:|---|
| nat P1 fwd / rev | 159 / 156 | 154-162 | Mbit/s |
| nat P4 fwd / rev | 138 / 140 | 136-141 | Mbit/s |
| nat-ft P1 fwd / rev | 656 / 642 | 641-658 | Mbit/s |
| nat-ft P4 fwd / rev | 607 / 618 | 605-619 | Mbit/s |
| zcnat P4 fwd / rev | 1839 / 1828 | 1825-1846 | Mbit/s |
| stack UDP 1400 / 500 / 64 | 13.2 / 49.6 / 56.2 | 13.0-56.4 | kpps |
| zcnat UDP 1400 / 500 / 64 | 177.9 / 363.8 / 441.5 | 177.7-441.8 | kpps |
| on-link offload UDP 1400 | 800 | 793-805 | kpps |
| TCP P4 fwd, offload on / off | 9247 / 146 | 9242-9265 / 146-147 | Mbit/s |

- Against the controlled B column above: nat-ft P4 607 / 618 (was 524 / 665), zcnat P4 1839 / 1828 (was 1674 / 1670). The zcnat cells set the static rule pair (`stack_compare` zc cell); the flowtable-fed-only cell is in the 2026-12-09 block below.
- Soak (`scripts/c158_soak.py --secs 60`, nat-ft + zc 1, `-P 4`): fwd 1829 Mbit/s, rev 1819 Mbit/s; iperf bytes tx / rx fwd 13716888340 / 13716259080, rev 13640966880 / 13640096720 (within 0.005 %); zc_fwd +14.6 M / +14.5 M, zc_miss +181 / +182, zc_busy +26435 / +23848; `tx0_pending` 1, `tx1_pending` 0 at idle; dmesg: no oops, no `ring busy`.
- Checksums: `tcpdump -vv -Q in` 20 frames at natwan: fwd 19 correct / 1 incorrect, rev 20 / 0 (10 s runs; the incorrect frame not examined).
- tx_by_cpu reclaim (300-54, `scripts/txbycpu_repro.py`, zc 0, threaded NAPI split, `taskset 2 iperf3` sw2 -> Selwyn 20 s): `tx_by_cpu=1` 144 Mbit/s, 3 retransmits, `tx1_pending` max 5, `foreign_reclaims` 467 / 13 (ring 0 / 1) at the end, pending back to 0-1; control `tx_by_cpu=0` 148 Mbit/s, 0 retransmits. No `ring busy` lines. The "before" run on `openwrt-ours-l3fix3` (no counters) was not made.
- Flowtable-fed zc, functional cells (2026-12-09, same image `openwrt-ours-zcdef` RAM-booted the same way as above, `ramload ... --pre turbo --cage 8`, `scripts/c158_zc_func.py --secs 15`, log `tmp/logs/c158_zc_func.log`; Selwyn load1 4.0 on 16 CPUs: flagged uncontrolled, single run per cell). `nat-bench mode nat-hw` (fw4-style flowtable `flags offload`, no static rule pair), `zc` 1:
  - TCP P4 fwd 1803 / rev 1816 Mbit/s (static-pair cells above: 1839 / 1828); `zc_flowtable_fwd` = `zc_fwd` (+3.74 M / +3.81 M), `zc_flows` 10 / 20, `zc_miss` 423 / 609, `zc_busy` 4582 / 4534; retrans 2060 / 2198.
  - ICMP echo through NAT, 56 / 1400 / 4000 B x10: 10/10 each, `zc_fwd` +0 (stack path, `zc_miss` only).
  - IPv4 fragments (UDP 4000 B x100, SHA-256 trailer): 100/100 intact, `zc_fwd` +0.
  - New flows during a TCP P4 run (300 connections x 4 KiB, SHA-256 trailer): 300/300 intact, 0 timeouts; the P4 run beside them 1817 Mbit/s.
  - `dmesg`: no oops / `ring busy` (the pattern `oops` also matches the `ramoops` boot lines: 4 before and after). `tx0_pending` 1, `tx1_pending` 0 at idle.

## IPv6 in the zc path (rc6i, 2026-12-09, #158)

- Conditions: sw2 flash image rc6i (`300-63` on rc6h, 7.4-rc6; slot b, flashed via `openwrt-sysupgrade-ssh`, selftest PASS, clocks cpu 1325 / ddr 663 / lx 304 / sram 500 as booted), generator Selwyn behind sw2 lan8 (`NAT_SW_PORT=lan8`), load1 3.9 on 16 CPUs (flagged uncontrolled), one run per cell, `scripts/c158_zc_func.py --v6 --secs 15`, log `tmp/logs/c158_zc_func.log`.
- Config: on-link v6 (fd99:1::2 -> fd99:2::2, trapped to the CPU; gateway-routed far /64s are ASIC-forwarded and never reach zc); `nat-bench mode route` with zc 0 (stack) vs `mode route-hw` (flowtable `flags offload`) with zc 1, same boot.

| Cell | Stack (zc 0) | zc (flowtable) | Unit |
|---|---:|---:|---|
| v6 TCP P4 fwd | 107.5 | 1631 | Mbit/s |
| v6 TCP P4 rev | 114.9 | 1636 | Mbit/s |

- zc cells: `zc_flowtable_fwd` = `zc_fwd` (+3.52 M fwd / +3.52 M rev), `zc_flows` 10 / 20, `zc_miss` 141 / 278, `zc_busy` 3800 / 3725; retrans 1865 / 1790 (stack 177 / 254). iperf bytes tx / rx fwd 3058696192 / 3058302976, rev 3068264448 / 3068002304.
- ICMPv6 echo 56 / 1400 / 4000 B x10 (4000 B = IPv6 fragments): 10/10 each on both paths; `zc_fwd` +0 (stack, `zc_miss` only).
- `dmesg` oops / `ring busy` count 4 before and after (`ramoops` boot lines).
- v4 flowtable-fed zc on the same kind of run: 1803 / 1816 Mbit/s (block above); v6 headers are 20 B larger, other cost equal.
- Not run: v6 UDP, v6 TCP through the stack with a software flowtable, hop limit 1 frames, VLAN push/pop cases.

## Stack-path runtime bisect on rc6m (#196, 2026-12-10)

- Question: which runtime-settable factor explains normal NAT (zc off) 200 Mbit/s on the flashed image vs 374 Mbit/s on C?
- Conditions: sw2 flash image rc6m (7.4-rc6, GCC 14.4, no rebuild, no RAM boot), clocks as booted (cpu 1325 / swcore 608), generator = selwyn RTL8127 on sw2 lan4 (`NAT_SW_PORT=lan4`), one NAT interface, `nat_bench mode nat` (masquerade only), iperf3 -P4 fwd, 10 s (omit 2 s), n=3 per point, selwyn load1 1.9-3.5 before every run (gate <= 4, no run flagged uncontrolled). Tool: `./dev.py nat-stack-bisect run` (`scripts/nat_stack_bisect.py`), raw `tmp/logs/nat_stack_bisect.json`.
- Base: zc 0, rxq `l3_net_route 1` (image default), fw4 with `flow add @ft` (flowtable `flags offload`; with zc 0 it does not speed the stack path), fq_codel/mq on eth0, services running, eth0 IRQ affinity both CPUs (lands on CPU0), `nf_conntrack_acct` 1. Base 200.7 / base again 202.4.
- Softirq at every point: the NIC CPU 93-95 %, the other VPE 0 %. `irq_cpu1` moves the 95 % to CPU1, rate unchanged.

| Factor | Alone Mbit/s (3 runs) | Delta vs base | Cumulative Mbit/s |
|---|---|---|---|
| base | 222 / 186 / 194 (mean 200.7) | - | - |
| `rxq rr` (documented zc-off rollback) | 145 / 144 / 141 (143.3) | -57 | 145.0 |
| delete the fw4 `flow add` rule only | 196 / 193 / 214 (201.0) | +0 | - |
| minimal fw4 (`nft delete table inet fw4`, one forward-accept table) | 241 / 248 / 209 (232.6) | +32 | 175.8 |
| eth0 qdisc `noqueue` | 244 / 240 / 241 (241.8) | +41 | 205.4 |
| stop services (optics, metricsd, sfpwatch, linkcheck, uhttpd, collectd, luci_statistics, lldpd, sysntpd, rpcd, cron, sysstat, log forward) | 242 / 199 / 236 (225.5) | +25 | 222.0 |
| eth0 IRQ on CPU1 | 201 / 199 / 179 (192.9) | -8 | 218.5 |
| `nf_conntrack_acct` 0 | 200 / 223 / 218 (213.7) | +13 | 228.4 |
| sysctls of `stack_normalize` (printk, rmem/wmem_default, tcp_ecn, tcp_rmem/wmem, bpf_jit_kallsyms) | 179 / 187 / 209 (191.4) | -9 | 221.2 |

- Cumulative order: rxq rr, fw4_min, qdisc, services, irq1, acct, sysctl. Cumulative best 228 (all factors), 1.9x short of C.
- Spread per point is 20-40 Mbit/s (min-max), so deltas under about 25 are not distinguishable. Only `noqueue` (+41, 240-244) and `rxq rr` (-57, the stack path is faster on ring 1) stand out; fw4 minimal is +32 with a 209-248 spread.
- Result: no runtime factor closes the gap; the best stack of all of them gives 228 vs 374 on C.
- Tooling findings: `snmpd stop`/`start` reloads fw4 (stock init `procd_set_config_changed firewall`), wiping the runtime-inserted `nattest` accept rules, so the SVI traffic was dropped until `mode` re-ran (cause and fix: #214; `nat_bench` now stages them as fw4 includes). A 30 s path wait plus one retry guards a path blip (loop-detector probes, #111).
- Restored after the run: zc 1, rxq `l3_net_route 1`, fw4 reloaded, qdisc mq, services started, IRQ mask 3, sysctls (kernel.printk 15 4 1 15 etc.) read back; nothing flashed, no reboot.
- Not runtime-testable: compiler (GCC 14.4 vs 16.2), kernel config (netfilter modules vs built-in: vmalloc-mapped text, FORTIFY/LIST_HARDENED, cgroup scheduling, STACKPROTECTOR_STRONG), OpenWrt-only kernel patches.
- Proposed rebuild test (not built): one kernel, config bisect in the order of [STACK-PATH-GAP-196.md](STACK-PATH-GAP-196.md): (1) netfilter `NF_CONNTRACK`/`NF_NAT`/`NF_TABLES`/`NF_FLOW_TABLE` built in on the OpenWrt kernel (B with C's built-in netfilter) at the same fw4/services state as the 228 point, (2) then hardening + cgroup options off, (3) then host GCC 16 vs 14.4. Measure with the same tool (`nat-stack-bisect run`, base only).

## History

- Shared-host run (VOID) and local-generator run: [history/NAT-STACK-RESULTS-shared-host-2026-11.md](history/NAT-STACK-RESULTS-shared-host-2026-11.md).
