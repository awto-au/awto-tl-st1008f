#!/usr/bin/env python3
"""Offline extract of a TL-ST5008F V2 update zip into a gitignored private/ dir.

Usage: st5008f_fw_extract.py <update.zip> <out_dir under private/> [DesDecode.c]
Steps: unzip -> DES decode (scripts/node/decode_firmware.mjs) -> unsquashfs -> kernel lzma -> initramfs cpio.
Never flashes or executes anything. Log: tmp/logs/st5008f_fw_extract.log
"""
import lzma, os, subprocess, sys, zipfile
from pathlib import Path


def repo():
    return Path(os.environ.get("ST1008F_REPO") or subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True,
        cwd=Path(__file__).parent).stdout.strip() or Path(__file__).parents[1])


R = repo()
LOG = R / "tmp/logs/st5008f_fw_extract.log"
LOG.parent.mkdir(parents=True, exist_ok=True)


def log(msg):
    print(msg)
    with LOG.open("a") as f:
        f.write(msg + "\n")


def run(cmd, **kw):
    log("$ " + " ".join(map(str, cmd)))
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    log((r.stdout + r.stderr)[-1500:])
    if r.returncode:
        sys.exit(f"failed: {cmd[0]} rc={r.returncode}")
    return r


def main():
    zpath, out = Path(sys.argv[1]), Path(sys.argv[2]).resolve()
    des = sys.argv[3] if len(sys.argv) > 3 else str(
        R / "private/tplink-gpl-sg3218xp-m2-v2/rtk-ms-sdk-4.0.2.55154/loader/u-boot-2011.12/common/DesDecode.c")
    if R / "private" not in out.parents:
        sys.exit("out_dir must be under private/")
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zpath) as z:
        log(f"zip test: {z.testzip()}")
        names = [n for n in z.namelist() if n.lower().endswith(".bin")]
        z.extractall(out / "zip")
    log(f"bin: {names}")
    src = out / "zip" / names[0]
    dec = out / "decrypted.bin"
    if dec.exists():
        dec.unlink()
    run(["node", "--openssl-legacy-provider", str(R / "scripts/node/decode_firmware.mjs"), des, str(src), str(dec)])
    d = dec.read_bytes()
    off = 2560 if d[2560:2564] == b"hsqs" else 512
    run(["unsquashfs", "-o", str(off), "-d", str(out / "rootfs"), "-f", "-no-xattrs", str(dec)])
    sizes = 236 if off == 2560 else 232
    k_off = off + int.from_bytes(d[sizes:sizes + 4], "big")
    k_len = int.from_bytes(d[sizes + 4:sizes + 8], "big")
    k = d[k_off:k_off + k_len]
    payload = k[64:]
    dobj = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
    dk = dobj.decompress(payload)
    (out / "kernel-decoded.bin").write_bytes(dk)
    log(f"kernel decoded {len(dk)} bytes")
    pos = dk.find(b"070701")
    while pos >= 0 and dk[pos + 110:pos + 112] != b"./" and b"." not in dk[pos + 110:pos + 114]:
        pos = dk.find(b"070701", pos + 1)
    log(f"cpio at {pos}")
    ird = out / "initramfs"
    ird.mkdir(exist_ok=True)
    (out / "initramfs.cpio").write_bytes(dk[pos:])
    r = subprocess.run(["cpio", "-idm", "--no-absolute-filenames", "-F", str(out / "initramfs.cpio")],
                       cwd=ird, capture_output=True, text=True)
    log(r.stderr[-500:])


main()
