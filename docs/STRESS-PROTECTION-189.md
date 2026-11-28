# Stress-test thermal and voltage interlocks (#189)

Status: offline implementation. **No live switch configuration changes or hardware
stress tests have been performed.** Hardware validation requires owner approval
of the completed inventory and generated operation plan. Port-down/TX_DISABLE
leave these modules powered; remove unsafe modules to cool them.

## Sources and thresholds

Initially checked main `399a8b6`, issue #189 and its five comments, recent PRs and
branches on 28 November 2026. No newer protection work was present. Before
publication, main `7f869048` was checked: it changes board permissions, not these
monitoring scripts. The task's explicit approval boundary remains in force even
though SW2 is now in `FREE_UNITS` for other workflows.

Sources: [issue #189](https://github.com/awto-au/awto-tl-st1008f/issues/189),
[latest failure](https://github.com/awto-au/awto-tl-st1008f/issues/189#issuecomment-7234341563),
[earlier thermal/voltage/frozen-sensor failure](https://github.com/awto-au/awto-tl-st1008f/issues/189#issuecomment-7232773553),
and [board evidence](SW1-PANICS.md#findings-2026-11-28).
The fixture contains recorded endpoints, not invented intermediate readings.
The [FS SFP-10G-T datasheet](https://resource.fs.com/mall/file/datasheet/10g-t-sfp-plus.pdf),
pages 2 and 4, specifies a 0–70 °C case range and 3.3 V ±5% supply. Confirm the
inserted parts match before applying this example rating.

| Domain | Documented evidence | Example stop |
| --- | --- | --- |
| SFP-10G-T case | Case range 0–70 °C | Below 0 °C or at 65 °C (5 °C operational margin) |
| AQR113C PHY die | Own warning 60 °C, critical 70 °C, #189 | At 60 °C; lower valid sensor thresholds tighten this |
| Module supply | 3.3 V ±5%, documented in SW1-PANICS.md | Outside 3135–3465 mV; valid EEPROM bounds can tighten this |
| SoC | Separate cpu_thermal zone, critical 105 °C | Valid sensor/zone limit; missing/invalid limits refuse a run |

A case rating is not a PHY die rating. The -52.5 °C EEPROM high warning, zero,
non-finite, inverted or implausible thresholds never raise/disable the documented
policy cap. Rejected thresholds are logged. Present but unreadable/nonzero
alarms are unsafe. DDM readings have measurement uncertainty: a conservative
voltage stop does not prove a calibrated electrical failure at the module pins.

## Reviewed inventory is required

`scripts/policies/sw2-189-example.json` is an **incomplete example, not a verified
live inventory**. Cage-3/4 PHY names follow the driver's naming convention and
must be confirmed. Before approving hardware operations, check current cabling,
module PN/SN, hwmon names and ratings with read-only inventory. Add a sourced
entry for every module sensor present. Unknown, duplicate, missing or newly
appearing sensors stop the test. Policy target IP must match the switch.

Review inventory again after each physical module swap: sensor names alone do
not prove serial identity. A down port can detach its PHY hwmon. Missing
required PHY telemetry prevents baseline readiness; this tool will not bounce
the port to discover it. That is expected for the currently-down SW2 pair.
Recovery, replacement or staged reattachment needs its own reviewed operation
plan. The example is not a reason to run the damaged pair to failure again.

## Execution and shutdown

1. Default invocation prints an offline JSON plan. It does not contact a switch,
   build/copy a sampler, start a storm watcher, or touch console/relay state.
2. Execution starts read-only sensor SSH and requires a healthy 5 s baseline.
   Complete snapshots normally take 1–2 s. Partial frames do not refresh the
   5 s watchdog. SSH exit, changed boot ID/uptime, malformed data or sensor
   disappearance stops the run without reconnect or retry.
3. Read-only preflight refuses an existing lp4 namespace, bridged test ports or
   conflicting loop addresses. The fast watcher builds locally if needed,
   uploads to a unique /tmp/<run-token>-vccsample and must provide a valid voltage
   summary before loop activation. Thermal supervision continues throughout.
4. Only then create lp4, move the second loop port, assign temporary MAC/IPs and
   bring the pair up. Supervision continues during every setup/SSH wait and the
   maximum 20 s carrier wait. Both carriers and a passing ping are required
   before starting servers, CPU/RAM load or traffic.
5. Temperature/voltage crossings, absolute out-of-range fast DIP readings or
   sensor alarms stop the run after receipt. The supervisor polls at 100 ms.
   Per-module temperatures unchanged for 60 s stop conservatively, even when
   other sensors remain healthy. Stable legitimate sensors can therefore cause
   a stop: the API offers no independent freshness proof. Today's 66.875 °C
   baseline already fails the production 60 °C limit before that timer expires.
6. One-sided carrier, carrier on an administratively-down end or loss of carrier
   after training stops after 3 s of observed inconsistency/loss. This grace
   permits a single sequential-sampling race during negotiation.
7. Any fault, interrupt or monitor/load failure stops local load groups, then
   only this run's remote groups (TERM then KILL after 200 ms). Activated loop
   ports stay down. Restore the second port's MAC, remove temporary addresses
   and the owned namespace, and never bring ports back up. No global killall,
   port bounce, reboot or relay operation. Existing iperf servers are not killed;
   a bind conflict fails this run.
8. Cleanup SSH is capped at 5 s. Missing ownership records, failed cleanup or
   lost connection mean **unverified shutdown**. Fault reports request physical
   module removal before retry and always record power_removed=false. Port-down
   is never reported as removal of module power.

The exact runtime plan, copied policy, events, fault cause, last complete
snapshot, rejected thresholds and cleanup result go to
`tmp/logs/stress-all-<uuid>/`. The standalone rail-watch returns nonzero and writes
a fault JSON; it is read-only, not an actuator for independently launched jobs.

The existing 10 ms C voltage sampler is retained. Copper PHY cages default to
its once-per-second slow list to limit I2C contention. Both monitors can miss
sub-sample transients. `--no-fast-vcc` explicitly selects only the slower
snapshot monitor. Relative dips that stay within the policy range are logged
rather than treated as absolute voltage failures.

## Operations and approval boundary

[STRESS-PROTECTION-189-plan.json](STRESS-PROTECTION-189-plan.json) shows the exact
SSH sampler, switch configuration, load, unique upload and cleanup commands for
an offline 30 s, no-selftest example. It uses an incomplete policy and is a review
artifact, not approval or a ready-to-run lab plan. Generate a fresh plan with the
completed reviewed inventory:

```sh
./dev.py stress-all 192.168.25.56 --policy scripts/policies/sw2-189-example.json --secs 30 --no-selftest
```

Do not add `--execute --lab-ok` until the owner approves the inventory and exact
operations. Publication approval does not authorize live testing. Required
recovery/topology changes must also be listed before approval.

The former `--loop-teardown` that brought a port up is removed; cleanup is
integrated and leaves loop ports down. CPU/RAM load now runs in an owned,
cancellable group rather than inside stress_trace.py. Its independent trace,
netconsole and post-mortem capture is not launched by this coordinator; that
diagnostic tool is unchanged. `--vcc-slow` and `--no-selftest` remain available.
rail-watch now requires a policy rather than silently recording without
protection.

## Offline validation

```sh
python3 -m unittest discover -s tests -v
python3 -m py_compile dev.py scripts/stress_protection.py scripts/rail_watch.py scripts/stress_all.py scripts/vcc_watch.py
git diff --check
```

All 32 tests pass after restoring the changes onto current main. Tests cover
the recorded 65.6→85.9 °C, 74.3 °C case, 89.4 °C PHY, 3.072 V, frozen 66.875 °C
and one-sided carrier; invalid EEPROM and alarms; missing sensors; reboot/replay;
malformed/partial frames; fast extrema/empty-window failures; no-contact default
planning; early lab rejection; abort during setup before traffic; unreachable
cleanup; and actual group cancellation of a local dummy sleep process.

BusyBox/target process control, current inventory, hardware response latency and
load behavior remain unvalidated. Keep the PR draft until approved hardware
evidence is reviewed.
