# #149: GRO bucket corruption investigation (2026-11-08)

Status: writer **not identified**. The change adds opt-in diagnostics and reuses
existing board tooling. No board run or hardware fix is claimed by this investigation.

- Merged to main (2026-11-17): patch 300-45 only. Compiles W=1 clean on 7.4-rc1 with `DEBUG_NET=y`; `DEBUG_NET=n` object code identical to before (`size` and disassembly).
- Not merged: the trial tooling (`panic_repro_trial.py`, its host test, edits to `stack_normalize.py` / `zc_bench.py` / `st1008_ramload.py`). It conflicts with main's own #149 flags (`--rps`, `--offload`); lives on PR #164 until rebased.
- #149 is closed; the diagnostics are for a recurrence.

- Evidence (issue results, controls), B-clean vs C-clean3 source/config differences: [history/GRO-CORRUPTION-149-experiments-2026-12-07.md](history/GRO-CORRUPTION-149-experiments-2026-12-07.md).


## Receive and scheduling paths

1. `rteth_net_irq()` acknowledges/masks pending ring interrupts and calls
   **`napi_schedule()`**, not raw `__napi_schedule()`, for each ring.
2. Both TX-full paths in `rteth_start_xmit()` can schedule the RX NAPI on the
   transmitting CPU. They also use `napi_schedule()`. In the pinned core,
   `napi_schedule_prep()` atomically acquires SCHED or sets MISSED; only the
   successful acquirer links `poll_list` into that CPU's softnet list.
3. `rteth_poll_rx()` reclaims TX under each txq lock, receives from its ring,
   and returns the full budget while stopped TX queues still have pending DMA.
   This can extend polling and changes timing, but does not release SCHED or
   authorize a second poller. Both RX NAPIs can reclaim either TX ring; the
   txq lock serializes those accesses (`tx_by_cpu` additionally restricts them).
4. RX tests OWN, executes `rmb()`, invalidates/caches the descriptor, checks
   length, and allocates a replacement fragment before consuming the old one.
   Stack RX synchronizes the old page for CPU access and builds a recyclable
   skb. The ring gets the replacement page before OWN is returned with
   `dma_wmb()`. A held GRO skb's old fragment must not reappear in the RX ring.
5. `napi_gro_receive()` hands over skb ownership; the driver then drops its
   local pointer. Fast-path success transfers the old page to a TX slot with
   `RTETH_ZC_MARK`, and skips skb construction/GRO; TX completion returns that
   page through the non-direct page-pool return. Stack fallbacks still use GRO
   during a zc test. `zc=0` therefore separates ZC ownership from stack failure.
6. `napi_complete_done()` flushes GRO and the normal batch **before** removing
   `poll_list` and atomically clearing SCHED (or rescheduling for MISSED).
   A new CPU can legitimately begin polling after SCHED is released while the
   old callback is still returning. The current driver only rearms IRQs after
   a successful completion; it does not touch GRO after completion.
7. A full-budget return leaves core ownership intact; `__napi_poll()` may flush
   GRO and then repoll. A driver-only RX-body guard cannot observe all of that
   core flushing, so its silence cannot exclude a completion/core race.

RPS normally queues already delivered skbs to another CPU's backlog NAPI, not
into the NIC's GRO buckets. With RPS disabled, noqueue can make forwarding/TX
reclaim occur synchronously while GRO delivers a batch. That is a useful timing
and ownership discriminator, not an identified illegal operation.

## Operations that could create the observed list

| Candidate | Specific operation / required failure | What would discriminate it |
|---|---|---|
| Duplicate NAPI list ownership | Two successful schedule/list-add operations on the same `poll_list`, premature SCHED release, or poll/core-flush overlap | DEBUG_LIST / DEBUG_NET first warning; RX overlap diagnostic; compare IRQ VPE0 vs VPE1 while all other settings stay fixed |
| Completion race | GRO receive on one CPU while another flushes/removes that bucket; late write after completion releases ownership | Diagnostic boundary plus first core list error; guard must **not** span callback return and classify legitimate migration as a race |
| skb lifetime error | An skb still linked in `gro.hash[b]` is delivered/freed, recycled through the per-CPU napi skb cache, or reused on a second list | Bucket check around GRO and TX reclaim; SLUB debug; RPS / qdisc arms; inspect first invalid list-op stack |
| Layout / stale object mismatch | Caller and core disagree on `napi_struct`/`gro_node` layout, or core receives the wrong base pointer | Fresh build outputs; compare DWARF `offsetof(napi_struct, gro/poll_list)` and disassembly arguments in the **same** vmlinux; diagnostic prints actual driver addresses |
| Netpoll | `poll(napi, 0)` or emergency TX interleaves with normal polling | Establish NETPOLL/NETCONSOLE in final config, active setup, and zero-budget counts before ranking it highly |
| DMA / fragment ownership | A held fragment is returned twice, an in-flight descriptor points at private memory, or a stray DMA/cache operation overwrites a software list | Reproduce with ZC disabled; capture descriptor DMA ranges and page refs at first failure if software ownership checks remain clean |
| Flowtable lifetime | Concurrent flow removal/replacement or NETDEV_DOWN callback invalidates ZC action/page ownership | Ordinary stack `nat` with ZC disabled vs `nat-ft` / ZC; correlate netifd and device transition logs |

`napi->poll_list` and `skb->list` are different intrusive lists. The core's
`list_add_tail(&napi->poll_list, &sd->poll_list)` does **not** normally write a GRO
bucket. A race allegation still needs a wrong pointer, alias, stale skb, or
invalid ownership transition connecting those operations. DEBUG_LIST detects
bad link operations, not arbitrary DMA overwrites; a bad write can also leave
locally reciprocal links, so it does not guarantee detection of the first writer.

Netpoll is lower priority than the earlier issue analysis assumed: the checked-in
7.4 input has NETPOLL=n and NETCONSOLE=n. If the actual B config agrees, that
mechanism is absent. If enabled, core `poll_owner` serializes poll calls and
NPSVC prevents completion from dequeuing the NAPI. Budget zero skips the RX
loop and completion (`0 < 0` is false), but this driver still reads/writes the
saved partial skb, updates counters and may kick ZC TX; its ZC reclamation also
returns pages. Audit that against the zero-budget API restrictions, rather than
assuming netpoll must corrupt the list. No such contract change is bundled here.

## Diagnostic patch 300-45

- Only CONFIG_DEBUG_NET builds contain the code/extra per-ring state. Enable at
  boot with `rtl838x_eth.gro_diag=1`; the parameter is boot-only, defaults off.
  Ordinary DEBUG_NET=n builds retain the original layout and compiled hot path.
- A per-ring atomic owner catches overlapping positive-budget **RX bodies**.
  It releases ownership before calling completion; it does not serialize or
  repair NAPI. Panic output includes CPU+1 owner, CPU, ring/slot, phase, actual
  NAPI/poll-list/GRO addresses, state/list_owner, CPU poll counts and budget-0 count.
- Bounded bucket checks run at poll entry, after TX reclaim, before/after every
  GRO handoff, and before completion. They check count, bitmask and forward/back
  links, reject NULL/misalignment and **any address inside ctrl** before treating
  a list node as an skb, and bound traversal to 8 (pinned kernel MAX_GRO_SKBS).
  The observed poll_list alias is rejected even if it appears after a valid node.
- Limitations: diagnostic panics deliberately stop the bench; enable only on sw2.
  Arbitrary unmapped addresses can still fault; this is not a safe arbitrary
  memory reader. The RX-body guard misses core flush-only overlap. The final
  pre-completion check cannot observe corruption occurring later inside core
  completion/repoll; the next poll or DEBUG_LIST may detect it. Extra memory and
  timing changes can hide a race. No result from this image is a speed figure.

- Board experiment plan (sw2, RAM boot, `scripts/panic_repro_trial.py` on PR #164) and host validation results: [history/GRO-CORRUPTION-149-experiments-2026-12-07.md](history/GRO-CORRUPTION-149-experiments-2026-12-07.md).
