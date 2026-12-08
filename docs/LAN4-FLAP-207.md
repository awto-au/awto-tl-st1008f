# sw2-lan4 1G flap (#207)

Result: the flaps are the partner (woomera) rebooting, not a sw2 fault. Capture 2026-12-08 15:11-15:16 +11:00, sw2 rc6g slot b.

## Setup
- lan4 = FS SFP-10G-T F2220688305 (AQR113C), host side inband 10gbase-r (SerDes 5), link 1G by rate adaptation; partner = woomera enp0s1 (MAC 74:ac:b9:41:a8:11 in the bridge FDB on lan4).
- Capture: `scripts/lan4_flap_log.py 300 baseline` (carrier lan4/lan2 + PHY temp every 2 s, then dmesg).

## Pattern (300 s)
- 112 lan4 up/down lines; carrier 0 in 43 of 142 samples (30 %); down 3-13 s, up 3-40 s.
- lan2 (GLC-T 1G) carrier 0 samples: 0.
- Never below 1000 Mb/s. `aqr_gen1_read_status failed: -145` seen 2 times in the window, each right before a Down (0.03 s) - a symptom, not a cause (PHY MDIO read timeout while the link is already dropping).
- Pause in the Up line alternates 'rx/tx' and 'off': renegotiated each time.

## Temperature
- PHY (smbussfpp411 temp1_input): 59.5-66.5 C. Mean 63.1 C at down samples, 65.8 C at up samples; downs happen at the cooler readings. No coincidence with the 65-70 C range, not thermal.

## Partner
- woomera unreachable from the lab during the sweep (enp0s1 only via lan4; .41 off); reachable at .40 once it stayed up.
- awto-unvr `ddr-boot-sweep` (#393) was running: power-cycle, stock U-Boot, TFTP chainload (U-Boot NIC init), `ddrtrain: eth0 adapter disabled`, Linux boot (al_eth_1g link-up). ~100 s per cycle, 3-4 link changes per cycle.
- Every lan4 Down/Up in the window lies within 0-4 s of a woomera event (power cut before the 2015.07 U-Boot banner, `TFTP from server`, enp0s1 `Link is Up`). Source: `awto-unvr/tmp/logs/unvr-console.log`.

## lan6 side effect (separate)
- lan6 (SR fibre, no peer) is reconfigured every 16 s (`port 3(lan6) entered disabled`, `SerDes 7 configured for 10gbase-r`). No fixed phase against the lan4 downs (offsets 0-39 s). Not the cause here.

## Control (partner quiet)
- 15:29-15:33, sweep ended, woomera up 5 min, no reboot: 115 samples over ~240 s, lan4 carrier 0 samples: 0, no `lan4: Link is` line in the window.
- woomera `dmesg`: one enp0s1 `Link is Up - 1Gbps/Full` at boot (16.8 s), no later link line; PHY AR8031.
- Same sw2 image (rc6g), same module, same temperature (66 C): the flap goes with the partner cycling.

## Not run
- Pause off / EEE / PHY cooling / rc6d RAM boot: no flap left to separate once the partner is quiet.
