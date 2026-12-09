#!/usr/bin/env python3
"""policy_regs: dump + decode the bogus-traffic policy registers of a running OpenWrt unit (#209, docs/BOGUS-TRAFFIC-POLICY.md).

- Default = read-only: devmem over ssh, fields from `sdk_regdump.py` tables, action codes from the GPL SDK dal arrays (ACTS below).
- `--atk-test LAN` (bench unit only, a port with no link): save ATK regs, enable the port bit + a drop set, read back, restore, read back. try/finally restore.
- Target = sw2 (`boards.BENCH_IP`); the lab unit is refused. Log: tmp/logs/policy_regs.log.
- Repo root: $ST1008F_REPO, else `git rev-parse --show-toplevel`, else file-relative.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


def repo_root() -> Path:
    if os.environ.get("ST1008F_REPO"):
        return Path(os.environ["ST1008F_REPO"])
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, cwd=Path(__file__).resolve().parent)
    return Path(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else Path(__file__).resolve().parent.parent


ROOT = repo_root()
sys.path.insert(0, str(ROOT / "scripts"))
from boards import BENCH_IP, LAB_IP  # noqa: E402
import sdk_regdump  # noqa: E402

LOG = ROOT / "tmp/logs/policy_regs.log"
SSH_S = 10  # one ssh + <= 20 devmem forks: < 1 s on the box; 10 s names a stuck link (expiry: SystemExit with the command)
PHYS = 0x1B000000  # KSEG1 0xBB00xxxx = phys 0x1B00xxxx

# drop / trap / trap-master / forward ... index = raw register code (SDK dal_longan_l3.c, dal_longan_ipmcast.c, dal_longan_trap.c)
UC3 = ["drop", "trap", "trap-master"]
HDR6 = ["drop", "trap", "forward(route)", "copy", "trap-master", "copy-master"]
MM6 = ["drop", "trap", "trap-master", "forward(bridge)", "copy", "copy-master"]
HDRERR = ["drop (MC bridged)", "trap", "trap-master", "forward (MC bridged, UC dropped)"]
MC4 = ["hard-drop", "trap+bridge", "trap-master+bridge", "drop (bridge only)"]
MC7 = ["hard-drop", "trap+bridge", "forward(route+bridge)", "copy+route+bridge", "trap-master+bridge", "copy-master+route+bridge", "drop (bridge only)"]
LU3 = ["drop", "trap", "trap-master"]
ACTS = {
    "L3_IPUC_ROUTE_CTRL": {"BAD_SIP_ACT": UC3, "BAD_DIP_ACT": UC3, "ZERO_SIP_ACT": UC3, "DMAC_BC_ACT": MM6[:4], "DMAC_MC_ACT": MM6,
                           "HDR_OPT_ACT": HDR6, "MTU_FAIL_ACT": UC3, "TTL_FAIL_ACT": UC3},
    "L3_IP6UC_ROUTE_CTRL": {"BAD_SIP_ACT": UC3, "BAD_DIP_ACT": UC3, "ZERO_SIP_ACT": UC3, "DMAC_MISMATCH_ACT": MM6, "HBH_ACT": HDR6,
                            "HBH_ERR_ACT": HDR6, "HDR_ROUTE_ACT": HDR6, "MTU_FAIL_ACT": UC3, "HL_FAIL_ACT": UC3},
    "L3_IP_ROUTE_CTRL": {"IP_HDR_ERR_ACT": HDRERR, "IP6_HDR_ERR_ACT": HDRERR, "NONIP_ACT": UC3,
                         "NH_AGE_OUT_ACT": ["drop", "trap", "trap-master", "flood", "flood+copy", "flood+copy-master"]},
    "L3_IPMC_ROUTE_CTRL": {"BAD_SIP_ACT": MC4, "ZERO_SIP_ACT": MC4, "DMAC_MISMATCH_ACT": MC4, "HDR_OPT_ACT": MC7, "MTU_FAIL_ACT": LU3,
                           "TTL_FAIL_ACT": LU3, "LU_MIS_ACT": LU3},
    "L3_IP6MC_ROUTE_CTRL": {"BAD_SIP_ACT": MC4, "ZERO_SIP_ACT": MC4, "DMAC_MISMATCH_ACT": MC4, "HBH_ACT": MC7, "HBH_ERR_ACT": MC7,
                            "HDR_ROUTE_ACT": MC7, "MTU_FAIL_ACT": LU3, "HL_FAIL_ACT": LU3, "LU_MIS_ACT": LU3},
    "L3_PORT_IP_ROUTE_CTRL": {"URPF_FAIL_ACT": HDR6},
    "L3_PORT_IP6_ROUTE_CTRL": {"URPF_FAIL_ACT": HDR6},
}
RMA = ["forward", "drop", "trap", "trap-master"]
# single-bit enable fields: ATK_PRVNT_CTRL bit = check on; ATK_PRVNT_ACT bit: 0 drop, 1 trap (dal_longan_sec.c)
READ = ["L3_IPUC_ROUTE_CTRL", "L3_IP6UC_ROUTE_CTRL", "L3_IP_ROUTE_CTRL", "L3_IPMC_ROUTE_CTRL", "L3_IP6MC_ROUTE_CTRL",
        "L3_PORT_IP_ROUTE_CTRL", "L3_PORT_IP6_ROUTE_CTRL", "ATK_PRVNT_PORT_EN", "ATK_PRVNT_CTRL", "ATK_PRVNT_ACT",
        "ATK_PRVNT_IPV6_CTRL", "ATK_PRVNT_ICMP_CTRL", "ATK_PRVNT_TCP_CTRL", "ATK_PRVNT_SMURF_CTRL", "ATK_PRVNT_STS",
        "ATK_PRVNT_ARP_INVLD_PORT_ACT", "RMA_CTRL_0", "RMA_CTRL_1", "RMA_CTRL_2"]
ATK_PORT_EN, ATK_CTRL, ATK_ACT = "ATK_PRVNT_PORT_EN", "ATK_PRVNT_CTRL", "ATK_PRVNT_ACT"
# drop set for the write test: DA=SA, LAND, UDP blat, TCP blat, POD, NULL, XMAS, SYN+FIN, SYN+RST (no length/threshold checks)
ATK_SET = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0010 | 0x1000 | 0x2000 | 0x4000 | 0x8000


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def sw(cmd: str) -> str:
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                        f"root@{BENCH_IP}", cmd], capture_output=True, text=True, timeout=SSH_S)
    if r.returncode:
        raise SystemExit(f"ssh failed rc {r.returncode} (limit {SSH_S}s): {cmd}: {r.stderr.strip()}")
    return r.stdout.strip()


def read_regs(regs: dict, names: list[str]) -> dict[str, int]:
    cmd = "; ".join(f"devmem 0x{PHYS + regs[n][0]:08x} 32" for n in names)
    out = sw(cmd).split()
    if len(out) != len(names):
        raise SystemExit(f"read {len(out)} values, want {len(names)}")
    return {n: int(v, 16) for n, v in zip(names, out)}


def write_reg(regs: dict, name: str, v: int) -> None:
    sw(f"devmem 0x{PHYS + regs[name][0]:08x} 32 0x{v:08x}")


def decode(regs: dict, fields: dict, name: str, v: int) -> list[str]:
    fl = fields.get(regs[name][3].removesuffix("_RTL9300"), [])
    out = []
    for lsp, ln, fn in fl:
        if fn.startswith("RESERVED"):
            continue
        fv = (v >> lsp) & ((1 << ln) - 1)
        tab = ACTS.get(name, {}).get(fn)
        if name.startswith("RMA_CTRL"):
            tab = RMA
        txt = f" = {tab[fv]}" if tab and fv < len(tab) else (" = (undefined code)" if tab else "")
        out.append(f"  {fn:22s} [{lsp + ln - 1:2d}:{lsp:2d}] = {fv}{txt}")
    return out


def dump(regs, fields) -> dict[str, int]:
    vals = read_regs(regs, READ)
    for n in READ:
        log(f"0x{regs[n][0]:04X} {n} = 0x{vals[n]:08X}")
        for ln in decode(regs, fields, n, vals[n]):
            log(ln)
    return vals


def atk_test(regs, fields, lan: int) -> int:
    pn = sw(f"cat /sys/class/net/lan{lan}/phys_port_name")
    carrier = sw(f"cat /sys/class/net/lan{lan}/carrier")
    log(f"atk-test lan{lan}: {pn} carrier={carrier}")
    if carrier != "0" or lan == 8 or not pn.startswith("p"):
        log("refused: port has carrier (partner) or is lan8 (generator)")
        return 2
    port = int(pn[1:])
    names = [ATK_PORT_EN, ATK_CTRL, ATK_ACT, "ATK_PRVNT_STS"]
    orig = read_regs(regs, names)
    log(f"saved originals: { {k: hex(v) for k, v in orig.items()} }")
    ok = False
    try:
        write_reg(regs, ATK_ACT, orig[ATK_ACT] & ~ATK_SET)  # 0 = drop
        write_reg(regs, ATK_CTRL, orig[ATK_CTRL] | ATK_SET)
        write_reg(regs, ATK_PORT_EN, orig[ATK_PORT_EN] | (1 << port))
        now = read_regs(regs, names)
        log(f"after write: { {k: hex(v) for k, v in now.items()} }")
        for n in names[:3]:
            for ln in decode(regs, fields, n, now[n]):
                log(ln)
        ok = (now[ATK_CTRL] & ATK_SET) == ATK_SET and now[ATK_PORT_EN] >> port & 1 and not now[ATK_ACT] & ATK_SET
        log(f"readback {'OK' if ok else 'MISMATCH'}; STS (status, no traffic) = {now['ATK_PRVNT_STS']:#x}")
    finally:
        for n in (ATK_PORT_EN, ATK_CTRL, ATK_ACT):
            write_reg(regs, n, orig[n])
        back = read_regs(regs, names[:3])
        same = all(back[n] == orig[n] for n in names[:3])
        log(f"restored: { {k: hex(v) for k, v in back.items()} } identical={same}")
    return 0 if ok and same else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--atk-test", type=int, metavar="LAN", help="enable ATK drops on lanN (no link) then restore")
    ap.add_argument("--ip", default=BENCH_IP)
    a = ap.parse_args()
    if a.ip != BENCH_IP or a.ip == LAB_IP:
        print(f"refused: {a.ip} is not the bench unit", file=sys.stderr)
        return 2
    regs, fields = sdk_regdump.load()
    if a.atk_test:
        return atk_test(regs, fields, a.atk_test)
    dump(regs, fields)
    return 0


if __name__ == "__main__":
    sys.exit(main())
