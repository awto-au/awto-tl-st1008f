# GLC-T: 1000BASE-X host mode instead of SGMII (#188)

Question: run the cage SerDes in 1000BASE-X toward the GLC-T (88E1111 at I2C 0x56) so the module's power-on config matches and a PHY revert cannot kill the host link.
Status (2026-12-07): owner decision: losing SGMII speed signalling, half duplex, 10/100 and PHY-signalled carrier (about 1 s PHY poll) is acceptable. Implemented; first hardware run 2026-12-07 (section 7).
- Linux: parked `openwrt/patches/300-57-net-sfp-glc-t-1000basex.patch` (`sfp_select_interface()` returns 1000BASE-X when caps list it without SGMII; quirk `CISCO-FINISAR`/`GLC-T` clears SGMII). Applies after 300-46/47/53 on v7.4-rc6; `scripts/sfp_objcheck.py` (sfp.c, sfp-bus.c, marvell.c, phylink.c) 0 warnings.
- Not matched: the clone GLC-T-TX (vendor `CISCO-EQUIV`): its EEPROM part string is not recorded; add a quirk line once `ethtool -m` gives it.
- U-Boot twin: `rtk_sfpmode.c` picks 1000BASE-X (media 0x04) for `CISCO-FINISAR`/`GLC-T`, so `rtk_sfp_copper_phy_init`/`_check` are skipped (they run only for SGMII). Opt-out: env `rtk_glct_mode=sgmii`. Side build `-glct` compiles clean, 532265 B vs 983007 B chain limit (450711 B slack). Shared `shared/sfp-core` unchanged (vendored, never edited here).
- 300-53 stays: inert for 1000BASE-X (checks HWCFG only when SGMII) and still serves the opt-out/other GLC-T-like modules.
- Experiment list: `tmp/c188-1000basex-run.md`.
Kernel refs: Linux v7.4-rc6 tree `/mnt/1tnvme/git-mirrors/linux`; PCS ref: OpenWrt `target/linux/realtek/files-6.18/drivers/net/pcs/pcs-rtl-otto.c` (`/mnt/1tnvme/git-mirrors/openwrt/openwrt`).

## Answer
- Feasible in principle: power-on HWCFG `0x9088` is already "serial 1000BASE-X with 1000BASE-X AN to copper (GBIC mode)", which is what a 1000BASE-X host expects.
- Not selectable today: no quirk, DT or sysfs path picks 1000BASE-X for a copper SFP; one small kernel patch is needed (below).
- Cost: host side fixed 1 Gb/s full duplex (no 10/100 over the SerDes); copper side already advertises 1000 only in both modes.
- Open: whether the copper side links from the power-on regs (BMCR `0x0140` = AN off, forced 1000) with a real partner. Only hardware can say; step 1 of the experiment list.

## 1. Where the interface mode is chosen
- `sfp-bus.c:165-177` (`sfp_parse_support`): `e1000_base_t` sets 1000baseT Half/Full and puts both `1000BASEX` and `SGMII` into `bus->caps.interfaces`.
- `phylink.c:3703-3752` `phylink_sfp_config_phy()`: for a module with a PHY, interface = `phylink_sfp_select_interface(pl, phy->advertising)` (`phylink.c:2817`), not the caps mask (`pl->sfp_interfaces` is cleared at `:3710`).
- `sfp-bus.c:340-377` `sfp_select_interface()`: any `1000baseT_Half|Full` in the advertisement returns `SGMII` (`:363-365`) before the `1000baseX_Full` test (`:367`). Hard-coded, no quirk consulted.
- MAC-side limit only: `phylink.c:2831` rejects an interface the MAC does not list. Removing SGMII from `supported_interfaces` gives `-EINVAL` ("selection of interface failed"), no fallback to 1000BASE-X.
- `sfp.c:2030-2038` comment: "Clause 22 copper SFP modules normally operate in Cisco SGMII mode ... but some may be in 1000base-X - which is for the PHY driver to determine." The PHY driver cannot influence the choice; `phylink_sfp_connect_phy` (`phylink.c:3920`) runs after the PHY is probed but never asks it.
- Quirk table: `sfp.c:502-592` `sfp_quirks[]`; `.support` hook edits `caps->link_modes/interfaces` (e.g. `sfp_quirk_ubnt_uf_instant`, `sfp.c:478-495`: zeroes interfaces, sets only `1000BASEX`). Our `300-47` adds a `.fixup` entry for `CISCO-FINISAR`/`GLC-SX-MM`. Neither affects the PHY path today because `sfp_select_interface` ignores `bus->caps.interfaces`.
- U-Boot twin: `docs/UBOOT-MAINLINE.md:177` "GLC-T -> SGMII (0x02)", media from `rtk_sfpmode.c`; `rtk sfp <cage> mode` prints it; `rtk 10g <port> fiber1g` sets 1000BASE-X by hand (`docs/RTK-COMMANDS.md:62`, `:192`).

### Minimal kernel change (new patch, next free number after 300-54)
- `sfp-bus.c sfp_select_interface()`: before the SGMII test, `if (1000baseT in link_modes && !test_bit(SGMII, bus->caps.interfaces) && test_bit(1000BASEX, bus->caps.interfaces)) return 1000BASEX;`
- `sfp.c`: `SFP_QUIRK_S("CISCO-FINISAR", "GLC-T", sfp_quirk_1000basex_only)` with `.support` doing `__clear_bit(PHY_INTERFACE_MODE_SGMII, caps->interfaces)`.
- Also the clone: GLC-T-TX reports vendor `CISCO-EQUIV` (`docs/hardware.md:52`); take the exact vendor/part strings from `ethtool -m` (part string not recorded in docs).
- `marvell.c` needs nothing: `m88e1111_inband_caps` (`marvell.c:720-731`) and `m88e1111_config_inband` (`:734-758`) already take `1000BASEX`; `m88e1111_config_init_1000basex` (`:1000-1023`) only moves mode `0xc` -> `0x8`.
- `300-53` `m88e1111_read_status` checks the HWCFG mode only when `phydev->interface == SGMII` (`300-53` hunk), so it goes inert by itself in 1000BASE-X.
- U-Boot twin (same change, per `uboot-linux-in-sync`): default media for 88E1111 modules `0x04`, `m88e1111_sgmii` table in `shared/sfp-core/sfp_phy.c:45-55` not run, `sfp_phy_check` not needed.

## 2. What HWCFG `0x9088` means (88E1111 datasheet MV-S100649-00 Rev. M, `/vendors/marvell/88e1111/sources/88E1111-datasheet.pdf`)
- Reg 27 (Extended PHY Specific Status), Table 103, datasheet p.174-175. Bits of `0x9088`:
  - bit 15 = 1: fibre/copper auto-selection disabled (module is copper only).
  - bit 12 = 1: serial interface AN bypass enabled (default 1 in GBIC mode, p.174).
  - bits 3:0 = `1000`: "1000BASE-X without clock with 1000BASE-X Auto-Neg to copper (GBIC)". Linux name `MII_M1111_HWCFG_MODE_COPPER_1000X_AN` (`marvell.c:85`). `1100` = same without 1000BASE-X AN (`:88`).
- GBIC mode (datasheet p.64, section 2.3.1.6): "supports 1000 Mbps operation only"; the 1000BASE-X AN word from the host controls what the PHY advertises on copper; after copper AN completes the result (duplex, pause) is returned in the 1000BASE-X word. Differs from SGMII mode, where the PHY does all AN and reports speed/duplex.
- Bypass (p.90-91, Table 41): if the host sends idles but no AN codes, after about 200 ms (timer starts after copper link) the link is declared up and copper AN is not restarted. So a host with 1000BASE-X AN off still gets a serial link.
- SGMII mode (`0100`, Linux `SGMII_NO_CLK`): copper AN is by the PHY, 10/100/1000 reported via SGMII word; with bypass copper AN restarts "1000 Mbps only" (Table 41).
- Power-on copper regs from our reads (`docs/UBOOT-MAINLINE.md:339`): reg 0 `0x0140` (1000, full duplex, AN off), reg 4 `0x0c01` (selector + pause, no 10/100 bits), reg 9 `0x0e00` (1000 full duplex, port type multi). So power-on copper is 1000-only too, with AN disabled. Datasheet p.? (copper AN text before Table 59): after hardware reset 0.12 enables/disables AN; AN-off = speed/duplex from regs 0.13/0.6/0.8, and the strap pins (ANEG, section 2.4) pick the default. Strap value of this module not known.
- Copper link in the power-on state is evidenced: `300-53` commit text, "copper up, SGMII host link dead" in the lost-config state (2 of 4 boots). That used a real partner in Linux; not re-measured for the SGMII-free case.
- Linux history: `1887023a5e96` (Finisar FCLF8520P2BTL) added `COPPER_1000X_AN/NOAN`; commit text: these modules default to no 1000BASE-X AN and Finisar FAQ AN-2036 covers the 1000BASE-X vs SGMII setup. `06b334f08b4f` fixes the opposite direction (module switched from 1000BASE-X to SGMII keeps fibre-page AN off), the area our SGMII path lives in.

## 3. Upstream flows for 1000BASE-X copper SFPs
- No quirk that forces 1000BASE-X for a PHY module exists in v7.4-rc6 (`sfp_quirks[]` `sfp.c:502-592` lists only 2500BASE-X, ignore-fault, RollBall fixups).
- `sfp_quirk_ubnt_uf_instant` (`sfp.c:478-495`) is the template for a caps-edit quirk, but optical path only.
- `sfp_fixup_rollball*` / `MDIO_I2C_ROLLBALL` (`sfp.c:396`, `:2058`) = a different I2C-MDIO protocol for 10G-T modules; unrelated to host mode.
- `m88e1111_config_init_1000basex` + `m88e1111_config_aneg` copper-1000X branch (`marvell.c:773-776`) exist so a host that already runs 1000BASE-X works; nothing upstream steers a host into it. Upstream is stated in `sfp.c:2030-2038` as "for the PHY driver to determine", unimplemented.
- phylink core: `phylink.c:1054` `INBAND_...` for 1000BASEX takes the AN bit into account (`pcs_inband_caps`), so inband enable/disable is negotiated with the PCS and `m88e1111_config_inband`.

## 4. Our PCS (pcs-rtl-otto)
- Both modes supported on RTL930x: `pcs-rtl-otto.c:742-754` maps `1000BASEX` and `SGMII` to HW modes `0x04` / `0x02`; `rtpcs_generic_sds_set_autoneg` (`:815-860`) programs ADVERTISE `1000XFULL`+pause and BMCR AN per `neg_mode`; with AN off forces speed 1000 (`:856`).
- `rtpcs_pcs_get_state_c37` (`:4277-4295`) decodes the Clause 37 word for `SGMII`, `1000BASEX`, `2500BASEX` alike; with a PHY attached the carrier follows the PHY (MLO_AN_PHY).
- RX reset/CMU handled for both (`:1098`, `:1133`; `shared/rtl930x-sds-rxcal/rtl930x_sds_rxcal.c:109,130`).
- Already in use: fibre modules (GLC-SX-MM, PTB3370553) run 1000BASE-X (`docs/UBOOT-MAINLINE.md:177`, `docs/SDS-TOOLS.md:69`), so the SerDes path is proven on this board.
- 10/100: in 1000BASE-X `phylink_get_capabilities` limits the MAC to 1000 full, so phylink drops 10/100 from the PHY's supported/advertised set on its own.

## 5. What we lose
- Speed negotiation over the SerDes: link is 1000/full only. Today already: `ANAR_1000TX_ONLY` (`shared/sfp-core/sfp_phy.c:21-23`) and the power-on reg 4/9 values advertise 1000 only; a 10/100 partner does not link either way.
- Half duplex: gone (GBIC mode is full duplex only; datasheet p.64).
- SGMII word as PHY-to-MAC link/speed signal: carrier then relies on phylink's PHY poll (about 1 s, `phy_read_status` over I2C) rather than the serial link; bypass can keep the serial link up while copper is down. Test: criterion C below.
- Gains: no `300-53` / `sfp_phy_check` self-heal for this fault, no SGMII init sequence in U-Boot or Linux, a PHY revert becomes harmless for the host link (copper AN regs may still revert to power-on, see open point).

## 6. Not known
- Whether Linux's config_aneg (copper page write of advertisement + AN restart, `marvell.c:760-790`) on a 1000BASE-X host fully replaces the strap copper state, and whether a later revert (reg 0 back to `0x0140`) still links copper. Experiment steps 2 and 4.
- Cause of the module's PHY reset itself (#188): unaffected by this change; only its effect is removed.
- Datasheet section on CONFIG/ANEG strap table (p.68-72) not read in detail; power-on copper AN-off is as read from the module, not derived.

## 7. Hardware run, sw2 lan2 (MTC106627), 2026-12-07T17:08-17:26+11:00
Conditions: one module, one boot per stack, PHY state EMULATED (not a true power-on: no module power cycle possible). Not a statistic.
- Start state of the module: HWCFG `0x8084`, reg 0 `0x1940`, reg 4 `0x0de1` (SGMII config left by the previous Linux boot; a warm reboot does not reset the module).
- Emulation: reg 27 = `0x9088`, soft reset, reg 4 = `0x0c01`, reg 0 = `0x0140` (reg 9 `0x0e00` already). Writes via `rtk sfp 2 phy REG VAL`, guarded by sn MTC106627 in `scripts/glct_1000basex_uboot.py`.
- Nibble-9 "strap reload" (GLCT-PROBE.md) did NOT revert on this module: reg 27 stayed `0x9089`, reg 0 `0x1140`, reg 4 `0x0de1`, no serial signal.
- U-Boot (`uboot-mainline-glct.bin`, `rtk network on` without PHY init, `rtk 10g 8 fiber1g`, no `phy init`): copper link in about 2-3 s (reg 0x11 `0xbc40`/`0xac40`, 1000 full), `rtk sds status 2` 1000BASE-X rx signal link `0x111`, `rtk port` pcs up, mac up 1G. No ping in U-Boot.
- Linux (rc6 series + 300-57, image `openwrt-ours-glct-rc6`, RAM boot): `lan2: configuring for inband/1000base-x link mode`, Marvell 88E1111 attached, `Link is Up - 1Gbps/Full` 3.7 s after attach, no `lost SGMII`. lan1 (clean GLC-T) also 1000base-x (quirk matches vendor/PN).
- 60 s `ping6 -I lan2 ff02::1` with lan2 out of the bridge: 60 sent, 60 answered, 0 % loss (957 duplicate replies from several house hosts through the SG2008P).
- PHY after the Linux attach (lan2 down): reg 0 `0x1940`, reg 4 `0x0c01`, reg 9 `0x0e00`, reg 20 `0x0468`, reg 25 `0x1234` (marker kept: no hard reset), reg 27 `0x8088`. The driver itself rewrites reg 0/20/27 bit 12: not "no PHY reconfiguration".
- Not done: warm-reboot count under 1000BASE-X, fault window test, unplug test (not requested).
- Side event: the following flash-image (SGMII) boot lost the config: `lost SGMII` at 32 s, reg 25 = 0 (module hard reset). One boot.
- Open: true power-on state untested; whether the fault disappears needs several boots from a true power-on.
- Side effect found: `rtk network on` in U-Boot left the host NIC on lan8 without carrier (switch showed lan8 10G up); `ip link set lan8 down; up` on sw2 restored it. sw2 restored 17:25 via `uboot-chain-env boot`; matrix equals the start except lan2 now 1000M (was 100M).

## 8. Flap check, sw2-lan2 (MTC106627, partner sw1-lan1 (LLDP also shows the EAP245 relayed through the bridges)), 2026-12-09T07:54+11:00 (#180)
- `ethtool`: advertised 1000baseT/Full + 1000baseX/Full only; no 10/100 advertised. Partner advertises 10/100/1000.
- 5 x `ip link set lan2 down/up` (`scripts/copper_flap_check.py`): 1000Mb/s Full every time, link back in 3.5-6.8 s.
- Scope: sw2-lan2 only; the #180 report is sw1-lan1 (lab unit, not touched).

## 9. Baseline, sw2 lan1 + lan4, 2026-12-11T17:05+11:00 (#227, read-only)
Conditions: sw2 slot b, image without 300-57 (both cages SGMII), uptime 32 min, no cabling change, selwyn not configured.
- Modules: lan1 = MTC106630, lan4 = MTC106627, both `CISCO-FINISAR`/`GLC-T` rev 8.0.
- lan1 (SGMII): 1G full, partner advertises 10/100/1000, 128324 rx packets, FDB holds selwyn enp6s0 1c:86:0b:3a:96:ba. RX works.
- lan4 (SGMII): link up 1G, but partner advertises only 10baseT/Full (no pause) and rx 1 packet / 60 B vs tx 123155. Partner/cable on lan4 unknown (cabling not changed; map says no carrier at 15:40, US-48 ge1 at 16:03).
- `lost SGMII`: 0 occurrences in this boot's dmesg for either cage. #227 fault not reproduced.
- Evidence on position vs module:
  - MTC106627 passed frames in sw2-lan2 (2026-12-09) and in sw2-lan4 to US-48 ge1 (cabling map 2026-12-11T16:03).
  - MTC106630 passes frames in lan1 now.
  - So neither module nor cage is dead; the fault is intermittent (module power-on config lost, section 7 side event) and not position-specific.
- Open: lan4 RX 0 with a 10baseT-only partner looks like a far-end/cable state, not the module; needs the lan4 far end identified (owner cabling).
- 300-57 not applied: no reproducing state to test against; section 7 already shows 1000BASE-X link + 60/60 ping on lan2.

## 10. 300-57 in the image, sw2 lan1 + lan4, 2026-12-11T17:12-18:26+11:00 (#227, owner approved)
Conditions: 300-57 moved to `openwrt/patches/`; image `tmp/openwrt-7.4-a16b-rc6r-flash-sysupgrade.bin` (11,797,168 B, md5 `8e24a6719355bd52a6b87015579f67b6`, 565 s build, 0 warnings); flashed sw2 slot a then slot b (`openwrt-sysupgrade-ssh`, config kept; slot b had the known transient `/tmp/sysupgrade.conffiles` error once, rerun passed); sw1 untouched; no cabling change.
- Baseline before flash, lan4 (MTC106627, SGMII image, up 39 min): link 1G/Full, rx 0, tx 5075, partner advertises 10baseT/Full only, no pause, `lost SGMII` 0; PHY reg 0 `0x1140`, 4 `0x0c01`, 5 `0xc141`, 17 `0xac00`, 20 `0x0568`, 25 `0` (marker lost), 27 `0x8084`.
- After flash, boot 1 (no power cycle): lan1 + lan4 both `inband/1000base-x`. lan4: link 1G, rx 0, same partner words, `lost SGMII` 0: lan4 RX 0 is unchanged by 1000BASE-X, so it is a far-end/cable state, not the host SerDes mode.
- lan1 on boot 1: no link. Module was left in SGMII (reg 27 `0x8084`) by the previous image; the driver only maps mode `0xc` to `0x8`, so 1000BASE-X host + SGMII-configured module never links. A module that is really power-on (`0x9088`) is not affected.
- True power-on: not possible. Relay (.49) answered `No route to host` for `./dev.py power off|on`; no unit power cycle done. Emulated as in section 7 (reg 27 `0x9088`, soft reset, reg 4 `0x0c01`, reg 0 `0x0140`, `ip link set lan1 down/up`).
- Emulated power-on result, lan1 (MTC106630, partner selwyn enp6s0 via house LAN): `configuring for inband/1000base-x`, Link up 1Gbps/Full about 4 s after link-up; rx 15 / tx 11 within seconds; FDB holds 1c:86:0b:3a:96:ba; ping to 192.168.25.254 2/2; PHY reg 27 `0x8088`, no `lost SGMII`.
- Software reboot (boot 2, module keeps config): lan1 1000BASE-X link up 30 s after boot, rx 72, FDB learns 1c:86:0b:3a:96:ba, `lost SGMII` 0, slot `good b`, `check-log` CLEAN (ok 430, UNKNOWN 0, ERROR 0).
- Boots: 2 (flash reboot, software reboot) + 1 emulated power-on; 0 true power-ons.
- Not shown: behaviour from a true module power-on, or the `lost SGMII` revert under 1000BASE-X (fault absent in this SGMII boot too).
- Done 2026-12-11 (#227): sw1 slots a+b flashed with this image; U-Boot twin `20261211-210216` installed on both units (no reboot of the U-Boot yet, so not boot-tested). Hardening done in section 12.

## 11. ethtool "Link partner advertised" on GLC-T, sw2 lan1/lan4, 2026-12-11T18:50+11:00 (#230, read-only)
Conditions: sw2 slot b, 300-57 image (`inband/1000base-x`), no cabling change, `phytool read lanN/0x16/REG` (netdev PHY, copper page).
- Source of the field: `marvell_read_status_page_an()` (marvell.c, v7.4-rc6) -> `genphy_read_lpa()` -> copper reg 5 (LPA) + reg 10 (1000BASE-T status). Not from the SerDes/in-band word: `phydev->interface != SGMII` fibre-page branch needs `FIBRE` in `supported` (ports are TP); no patch in `openwrt/patches/` touches `lp_advertising`.
- Meaning: the far end's own copper autoneg advertisement (what the partner OFFERS), not the resolved result. Resolved speed/duplex = reg 17 bits 15:14 / 13.
- lan1 (MTC106630): reg 5 `0xdde1` = 10/100 half+full, sym+asym pause; reg 10 `0x7800` = 1000 full. ethtool: 10/100/1000, pause "Symmetric Receive-only". Matches reg-for-reg. Partner (selwyn NIC) offers everything.
- lan4 (MTC106627): reg 5 `0xc141` = 10 full + 100 full, no pause bits; reg 10 `0x7800` = 1000 full; reg 17 `0xac40` = resolved 1000 full. ethtool: 10/100/1000 full, pause "No". Matches. "Pause: No" = the far end advertises no pause (reg 5 bits 11:10 = 0).
- Local side: reg 4 `0x0c01` (no 10/100 bits, pause), reg 9 `0x0e00`, ethtool "Advertised" 1000 only (#205 policy). The policy applies to what WE offer; the partner list is unaffected.
- Not a misread of an SGMII/1000BASE-X word: the 0x4001-style SGMII word never reaches `lp_advertising` on a copper-page read (the lan1/lan4 values above match reg 5 exactly).
- Verdict: reporting is correct; the 10/100 entries are the partner's offer. Cosmetic as far as the reporting goes.
- Unexplained: section 9/10 recorded lan4 as "10baseT/Full only" while reg 5 was `0xc141` (should list 100 full and 1000 full too). Today the same regs give 10/100/1000. Not reproduced; possible cause = ethtool snapshot taken before the PHY poll refreshed after a state change.
- Real fault stays: lan4 rx 12 pkt vs tx 1.26 M after 2 h with partner AN complete and resolved 1000 full (#227). Far-end silence or host RX; the partner word does not distinguish.
- lan2: no module PHY readable (regs `0xffff`, PHY detached while link down); not read.

## 12. lan1 stuck LOWERLAYERDOWN: module left in SGMII, 2026-12-11T23:00-23:45+11:00 (#227)
Conditions: sw2 (bench, 192.168.25.56), slot b image 300-57 (rc6r), copper link up, no cabling change, relay not used.
- Diagnosis (phytool `lan1/0x16/REG`): reg 27 `0x8084` = mode 4 (SGMII, no clk) + copper/fibre auto; reg 17 `0xac0c` copper up 1000 full; reg 4 `0x0c01`, reg 9 `0x0200`, reg 0 `0x1000`. Host (1000BASE-X) and module (SGMII) modes disagree: no SerDes link.
- Cause 1, U-Boot: `netwin_cage_on()` (bootsel.c) calls `rtk_sfp_copper_phy_init()` unconditionally; that ran the SGMII table (mode 4) on a GLC-T whose host side is 1000BASE-X.
- Cause 2, Linux: `m88e1111_config_init_1000basex()` only converted mode `0xc` to `0x8`; mode `0x4` was left alone.
- Fix, Linux (300-57, new marvell.c hunk): force mode `0x8` + AN bypass whenever not already set; the soft reset in `m88e1111_config_init()` applies it.
- Fix, U-Boot twin (shared/sfp-core `sfp_phy_init_host`/`sfp_phy_check_host`, `cmd_rtk.c`, `rtk_net.c`): host 1000BASE-X (`rtk_sfp_iface` = 1000BX) runs table `m88e1111_1000basex` (mode `0x8` + bypass, reset, ANAR `0x0c01`, reg 9 `0x0200`, AN restart); the check expects mode 8 for that host. `network on` and `rtk_cage_up` now run the PHY init for 1G media too (no-op for fibre: no PHY answers).
- Test: image rc6s (md5 `5e21297cf80d2d2c1b942e8cb46bfc90`) on sw2 slot a then b; U-Boot `20261211-232341` (slot md5 `0d560e334aa8ae22b43b0fdd63dcb8e5`) installed on sw2 only.
  - Flash reboot from the stuck module (reg 27 `0x8084`): lan1 `inband/1000base-x`, link 1G/Full about 8 s after attach, reg 27 `0x8088`. No power cycle.
  - Plain software reboot: lan1 up 1G/Full, reg 27 `0x8088`, `lost SGMII` 0, `check-log` CLEAN (ok 409).
  - `--oneshot` reboot (`m2_boot_observe.py`): lan1 up 1G/Full, reg 27 `0x8088`, reg 17 `0xac4c`, `lost SGMII` 0, `check-log` CLEAN (ok 319). U-Boot `netwin` still prints cage 1 "no link in 3001 ms" (cage 5 wins the scan); U-Boot-side link of cage 1 not investigated.
- Not shown: true module power-on (relay unreachable).
- sw1 (lab, 192.168.25.48), 2026-12-11T23:48-23:55+11:00, owner-approved: rc6s in slot b then a, U-Boot `20261211-232341` installed (read-back md5 `0d560e334aa8ae22b43b0fdd63dcb8e5`), no console.
  - lan1 is the clone `GLC-T-TX` (not quirk-matched): stays host `inband/sgmii`, module reg 27 `0x8084`; the fix does not apply to it. lan3 (clean GLC-T) up 1G on 1000base-x.
  - After the reboots lan1 (reg 17 `0x8140`, copper down) and lan2 (FS SFP-10G-T, AQR113C, `10gbase-r`) have no carrier; cabling map 21:26 had both up. `lost SGMII` 0. Cause not established (no cabling change by us; partner side open).
