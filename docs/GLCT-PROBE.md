# GLC-T MTC106627: programmability probe (#188, #197)

Target: sn MTC106627 (CISCO-FINISAR GLC-T rev 8.0, dc 2007-08-17), sw2 lan2 = I2C bus 1 (cage N = bus N-1), 2026-12-07, owner-authorised sacrifice.
Tool: `scripts/glct_probe.py` (dry-run default, `--write` for writes; every write guarded by `ethtool -m` SN + SN read from 0x50). Raw output: `tmp/glct_probe/s2/` (gitignored). Log: `tmp/logs/glct_probe.log`.

## Conclusion
- No programming found that removes the fault. Nothing the host can write is non-volatile on the PHY side; the fault is a PHY hard reset that wipes every register.
- The only writable non-volatile thing is the MCU-emulated ID EEPROM at 0x50 (plain data, survives the fault); no evidence the MCU or PHY reads configuration from it.
- Fault stays with `300-53` / `sfp_phy_check` (heal) or a host mode that tolerates the power-on config ([GLCT-1000BASEX.md](GLCT-1000BASEX.md)).

## Access paths
- I2C bus 1 scan (`i2cdetect -a -r`, all addresses 0x00-0x7f, read probe only): answers 0x50 (ID EEPROM, MCU) and 0x56 (88E1111 PHY). Nothing else. Same on MTC106630 (bus 0).
- 0x51: no answer (read and write NAK). No A2 page, so no SFF-8472 password at A2 0x7B-0x7E; no DDM.
- 0x50 byte read `i2cdump b`: 3 dumps identical. Word read returns `XX`. Reads beyond 0xFF not tried.
- 0x56 PHY: only usable as two 1-byte reads/writes of the same register, MSB then LSB (`mdio-i2c` SMBus path). `i2cget w` gives LSB `0xff`; ID1 can read `0x4101` (off by one): realign with one extra byte read (`al` in the script).
- Raw reads during kernel PHY attach (after `ip link set up`) corrupt the kernel's ID read (`id 0xffff0cc2`, `sfp_add_phy failed -EINVAL`, no PHY driver). Port down/up again re-attaches.
- With the port down, raw access still works (kernel PHY detached).

## EEPROM 0x50
- SFF-8472 checksums valid: CC_BASE `0x5f`, CC_EXT `0x71`. 0x80-0xFF all `0xff`.
- Differs from sibling MTC106630 only in: SN (0x44-0x4C), CC_EXT (0x5F: `71` vs `6b`), 0x63-0x72 and 0x7C-0x7F (Cisco-style signature/hash area, 0x60-0x7F vendor bytes).
- Writes accepted: `0x78` 0x00 -> 0xA5 and `0xF0` 0xFF -> 0x5A (SMBus write byte, instant read-back, 6 reads stable, other 254 bytes unchanged).
- Persistence: survives port down/up, PHY soft reset, two warm reboots (one with the fault: PHY lost all registers, EEPROM kept both bytes, md5 unchanged).
- Not tested: module power cycle (no way to cut cage power; warm reboot does not cut it as far as known; owner reseat needed), writes into 0x00-0x5F/0x60-0x7F signature bytes (SN field not touched: it is the guard), whether any byte value changes MCU behaviour.
- Both bytes restored (0x78 = 0x00, 0xF0 = 0xFF); dump identical to baseline.

## PHY 88E1111 (0x56)
ID `0x01410cc2`. Pages via reg 22: all 0-15 select (readback = page). Page 0 copper, page 1 fibre (own regs 0/1/4/5/6/17/19/28); pages 2-15 read as the page-0 shared regs (20, 22, 24-27) plus zeros; page 5 reg 28 = `0x0030` (only non-zero oddity, unexplained). Per-bit flip test, port down, restored after each bit.

| reg | page 0 writable bits (15..0, S = sticks) | note |
|---|---|---|
| 0 | `.SSSSSHSSSHHHHHH` | bit 15 skipped (reset); bit 11 = power-down; bit 9/10/13 etc. stick |
| 4 | `SHSSSSSSSSSSSSSH` | advertisement |
| 7 | `SHSSHSSSSSSSSSSS` | next page |
| 9 | all S | 1000T control |
| 16, 18, 20, 24, 25, 29 | all S | 20 = ext control, 24 = LED, 25 = free scratch (kernel does not write) |
| 26 | all but bit 2 | |
| 28 | bit 15 only | |
| 30 | all but bit 10 | |
| 1,2,3,5,6,8,10-15,17,21,23,31 | read-only | 19 bit 1 flips to X (status, self-clearing) |

Page 1 differs: reg 0 `.SHSSSHSSHHHHHHH`, 16 bit 0 read-only, 18 `HSSSSSSSSHHSHHHH`, 28 bit 15 only, 30 `HSSSSHSSSSSSSSSS`, 9 bit 13 read-only.
- No register reads as non-volatile or EEPROM-like. No extended command interface found (regs 29/30 are plain R/W latches, nothing responds).

### Reg 27 HWCFG mode sweep (nibble 3:0, soft reset after each, port down)
- Writes stick and survive soft reset for nibbles 0-8, a, e, f (readback = written; bit 13 flickers = status). Power-on is `0x9088`.
- Nibbles 9, b, c, d: after soft reset the PHY is back in the power-on state (NOT reproduced 2026-12-07 for nibble 9 from U-Boot: reg 27 stayed `0x9089`, reg 0 `0x1140`, reg 4 `0x0de1`; see GLCT-1000BASEX.md section 7) (reg 27 `0x9088`, reg 0 `0x0140`, reg 20 `0x0c68`, link not up within 4.4 s). I.e. an unsupported mode makes the reset reload the strap config.
- Copper link time after reset (reg 17 bit 10): nibble 0 2.4 s, 4 (SGMII no clock) 2.6 s, 8 1.9 s, a 3.3 s, f 2.6 s. Nibbles 1, 3, 5, 7 report link at once (fibre-page/serial link bit, not a measured copper link). 2, 6, e: no link in 4.4 s.
- Link up for the copper side is independent of the host SerDes; a mode that matches an SGMII host without being written each boot does not exist: the strap is fixed.

### Persistence of registers (marker reg 25 = `0x1234`)
| event | marker kept |
|---|---|
| port down/up incl. kernel PHY attach | yes (reg 24, 18 are rewritten by the kernel; 25 is not) |
| PHY soft reset (reg 0 bit 15) | yes (reg 24 too); reg 0 returns to `0x1140`, reg 27 bit 12 may flip |
| warm reboot, clean boot | yes |
| warm reboot, boot with the fault (`lost SGMII` x2 at 31 s and 34 s uptime) | no, reg 25 = 0, reg 27 `0x9084`/`0x9088` |
- Reg 25 is a usable discriminator: lost after a boot = module hard reset, not the SoC.

## MTC106630 sibling (read only)
- Same bus layout, no 0x51. EEPROM diffs as above. PHY page 0 regs equal except runtime ones (0, 7, 9, 17, 19, 20, 27 differ by link/config state at read time; no structural difference).
- GLC-T-TX clone: not in any cage of sw2 during this session.

## Unverified
- Module power cycle (EEPROM/PHY after VccT off): not possible from here.
- Whether any EEPROM byte (0x00-0x7F) feeds the MCU or PHY straps; only 0x78 and 0xF0 were written.
- Cause of the PHY hard reset itself (MCU, supply, reset line): no register shows it.
- Fault statistics: 1 fault in 2 warm reboots here, not a sample.
