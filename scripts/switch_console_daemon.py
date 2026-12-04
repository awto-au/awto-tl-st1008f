#!/usr/bin/env python3
"""switch_console_daemon — pyserial owner of the TL-ST1008F serial console.

tio drops this PL2303 when launched without a real terminal stdin (it reads
EOF and reports "Disconnected"); pyserial holds it. Contract: ONE owner holds
the tty, a reader thread mirrors everything to the on-disk log, and a unix
socket is the one control channel (send bytes / BREAK / change baud / read
echo). Nothing else opens the tty.

Why a daemon and not the client opening the port each call: repeated open/close
on this adapter is exactly what wedged the previous CH341 session. One long-held
handle, many short client connections.

Protocol (newline-delimited JSON on the unix socket, one request per connect):
    {"op":"send","data":"<base64>"}      inject raw bytes
    {"op":"break"}                        tcsendbreak() — a real UART BREAK
    {"op":"baud","baud":1500000}          reopen tty at new baud (no daemon drop)
    {"op":"read","secs":2.0}              return log bytes captured over window
    {"op":"status"}                       {"baud":..,"bytes":..,"dev":..}
    {"op":"ping"}                         {"ok":true}
Each send/break/read reply: {"ok":true,"captured":"<base64 of new log bytes>"}.

Run (keep it in the background):
    scripts/switch_console_daemon.py --dev /dev/serial/by-id/<adapter> --baud 115200
--dev defaults to $ST1008_SERIAL, else the generic PL2303 by-id name.
Log: logs/serial/st1008-console.log (--log to change).
Stop: send {"op":"quit"} or kill the pid in <sockdir>/tio-st1008.daemon.pid.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import serial  # pyserial

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flash_guard  # noqa: E402  (#81: no console line may write stock LOADER)

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()))
SOCK_PATH = RUNTIME / "tio-st1008.daemon.sock"
PID_PATH = RUNTIME / "tio-st1008.daemon.pid"
DEV = os.environ.get(
    "ST1008_SERIAL",
    "/dev/serial/by-path/pci-0000:00:14.0-usb-0:8.1.1:1.0-port0",  # bench CH340 by USB port; same as scripts/boards.py
)
LOG = Path(__file__).resolve().parent.parent / "logs/serial/st1008-console.log"
# Held [TX] marker: the rest of a prompt line arrives within ~2 ms at 115200 (16 B);
# 0.2 s = generous for a 10.94 MBd/115200 mix, short enough that the log stays live. Expiry: write it.
TX_PENDING_S = 0.2
# Stamped copy: a partial line (prompt) is stamped after this much RX silence; a prompt's last byte arrives within ms.
TS_PARTIAL_S = 0.3
# ms counter restarts at the first line of a boot: stock banner, Linux reboot, U-Boot `reset`.
TS_RESET_MARKS = (b"U-Boot 2011", b"Restarting system", b"resetting (switch-core")


class TeeLog:
    """Raw log file unchanged (tools match on it) + `<name>.ts.log` with `[ ms]` on every line, ms since the last boot start."""

    def __init__(self, path: Path):
        self.raw = path.open("ab", buffering=0)
        self.ts = path.with_suffix(".ts.log").open("ab", buffering=0)
        self.t0 = time.monotonic()
        self.buf = b""
        self.buf_t = 0.0
        self.cont = False  # the partial line already carries its stamp
        self.lock = threading.Lock()  # writes come from the reader and from client threads

    def _emit(self, line: bytes, t: float) -> None:
        if not self.cont:
            if any(m in line for m in TS_RESET_MARKS):
                self.t0 = t
            line = b"[%7d ms] " % int((t - self.t0) * 1000) + line
        self.ts.write(line)
        self.cont = not line.endswith(b"\n")

    def write(self, data: bytes) -> int:
        with self.lock:
            n = self.raw.write(data)
            now = time.monotonic()
            if not self.buf:
                self.buf_t = now
            self.buf += data.replace(b"\r", b"")
            while b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                self._emit(line + b"\n", self.buf_t)
                self.buf_t = now
            return n

    def idle(self) -> None:
        with self.lock:
            if self.buf and time.monotonic() - self.buf_t > TS_PARTIAL_S:
                self._emit(self.buf, self.buf_t)
                self.buf = b""

    def close(self) -> None:
        self.raw.close()
        self.ts.close()


class Owner:
    def __init__(self, dev: str, baud: int, log: Path):
        self.dev = dev
        self.baud = baud
        self.log = log
        self._ser: serial.Serial | None = None
        self._lock = threading.Lock()  # guards the serial handle across reopen
        self._stop = threading.Event()
        self._logfh = TeeLog(log)
        # --- always-on U-Boot autoboot catch ---------------------------
        # The reader thread sees every byte, so banner detection lives here,
        # not in a separate armed script racing the 1 s window. When the
        # autoboot banner appears the daemon sends ESC itself, lands at the
        # RTL9300# prompt, and then applies the policy:
        #   "hold"  — stay at the prompt, let an operator/script decide.
        #   "boota" — issue `boota` to boot the stock kernel normally.
        #   "<cmd>" — any U-Boot command string to run, then (optionally) boota.
        # Set via the "policy" op or --policy (default pass = boot through).
        self.autoboot_policy = "hold"
        self.at_prompt = threading.Event()
        self._rx_tail = b""                 # rolling RX tail for banner match
        self._last_catch = 0.0              # debounce repeated banner hits
        self._dumping = False               # reader pauses during a bulk dump
        self._typed = b""                   # unfinished input line for flash_guard (#81)
        self._tx_line = b""                 # chunks typed since the last [TX] marker
        self._log_lock = threading.Lock()   # RX and [TX] markers interleave in one log
        self._rx_bol = True                 # last RX byte logged was a newline
        self._tx_pending: list[bytes] = []  # markers waiting for the RX line to end
        self._tx_pending_t = 0.0
        self._open()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    AUTOBOOT_BANNER = b"Hit Esc key to stop autoboot"
    PROMPT = b"RTL9300#"
    ESC = b"\x1b"

    def _open(self):
        with self._lock:
            if self._ser:
                try:
                    self._ser.close()
                except Exception:
                    pass
            # timeout small so the reader loop stays responsive; no DTR/RTS
            # games — pyserial defaults keep this PL2303 stable.
            self._ser = serial.Serial(self.dev, self.baud, timeout=0.1)
            stamp = f"\n[daemon] open {self.dev} @ {self.baud} 8N1 {time.strftime('%FT%T%z')}\n"
            self._logfh.write(stamp.encode())

    def _read_loop(self):
        while not self._stop.is_set():
            try:
                if self._dumping:
                    time.sleep(0.05)  # dump owns the serial reads; stand down
                    continue
                # Only read what's actually waiting, and hold the lock just for
                # the read itself. The old `ser.read(n or 1)` did a BLOCKING
                # read(1) under the lock whenever the buffer was empty, hogging
                # the lock ~timeout each idle loop and starving client writes.
                with self._lock:
                    ser = self._ser
                    n = ser.in_waiting if ser else 0
                    data = ser.read(n) if (ser and n) else b""
                if data:
                    self._log_rx(data)
                    self._watch(data)
                else:
                    self._flush_tx_pending()
                    with self._log_lock:
                        self._logfh.idle()
                    time.sleep(0.01)  # nothing waiting; yield without the lock
            except Exception as exc:
                # Adapter powered from the switch header re-enumerates on every
                # power cycle (ttyUSB1->2->...); the old fd then EIOs forever.
                # Reopen the by-id path — it follows to the new ttyUSB — so the
                # daemon self-heals across power cycles (no manual restart).
                self._logfh.write(f"\n[daemon] read error: {exc}; reopening\n".encode())
                time.sleep(0.5)  # let udev re-create the by-id symlink
                try:
                    self._open()
                    self._logfh.write(b"[daemon] reopened OK\n")
                except Exception as e2:
                    self._logfh.write(f"[daemon] reopen failed: {e2}\n".encode())
                    time.sleep(0.5)

    def _watch(self, data: bytes):
        """Banner detection on the live RX stream. Keep a short rolling tail so
        a banner split across two reads still matches."""
        self._rx_tail = (self._rx_tail + data)[-256:]
        if self.PROMPT in self._rx_tail:
            self.at_prompt.set()
        if self.AUTOBOOT_BANNER in self._rx_tail:
            now = time.monotonic()
            if now - self._last_catch < 3.0:
                return  # debounce: one banner burst prints the countdown twice
            self._last_catch = now
            self._rx_tail = b""  # consume so we don't re-fire on the same banner
            self._catch_autoboot()

    def _catch_autoboot(self):
        """Fire ESC into the ~1 s window, then apply the autoboot policy."""
        if self.autoboot_policy == "pass":  # unattended power-up: let stock chain-load ours -> OpenWrt
            self._logfh.write(b"\n[daemon] autoboot banner seen -> policy 'pass', not catching\n")
            return
        self._logfh.write(b"\n[daemon] autoboot banner seen -> sending ESC\n")
        with self._lock:
            self._ser.write(self.ESC)
            self._ser.flush()
        # tiny settle so U-Boot prints the prompt; bounded, not a hardware wait
        time.sleep(0.15)
        with self._lock:
            self._ser.write(b"\r")
            self._ser.flush()
        self.at_prompt.set()
        policy = self.autoboot_policy
        self._logfh.write(f"\n[daemon] at RTL9300#; policy={policy!r}\n".encode())
        if policy and policy != "hold":
            # policy is a U-Boot command line to run (e.g. "boota", or a
            # setenv + boota sequence joined by ';'). Give the prompt a beat.
            time.sleep(0.2)
            self._mark_tx(f"<policy> {policy}")
            with self._lock:
                self._ser.write(policy.encode() + b"\r")
                self._ser.flush()

    # --- operations ---------------------------------------------------
    def _mark_tx(self, label: str):
        """Write a visible TX marker to the log so a tail shows both sides.
        Mid-line (e.g. a prompt still arriving) it waits for the line end so it never splits RX text."""
        marker = f"\n[TX {time.strftime('%T')}] {label}\n".encode()
        with self._log_lock:
            if self._rx_bol:
                self._logfh.write(marker)
            else:
                self._tx_pending.append(marker)
                self._tx_pending_t = self._tx_pending_t or time.monotonic()

    def _log_rx(self, data: bytes):
        """RX to the log; queued [TX] markers go in after the next newline."""
        with self._log_lock:
            if self._tx_pending and b"\n" in data:
                cut = data.index(b"\n") + 1
                self._logfh.write(data[:cut] + b"".join(self._tx_pending))
                self._tx_pending, self._tx_pending_t = [], 0.0
                data = data[cut:]
            if data:
                self._logfh.write(data)
                self._rx_bol = data.endswith(b"\n")

    def _flush_tx_pending(self):
        """A prompt never ends in a newline: after TX_PENDING_S of RX silence write the markers anyway."""
        with self._log_lock:
            if self._tx_pending and time.monotonic() - self._tx_pending_t > TX_PENDING_S:
                self._logfh.write(b"".join(self._tx_pending))
                self._tx_pending, self._tx_pending_t = [], 0.0
                self._rx_bol = True

    def _guard(self, raw: bytes):
        """#81: check each line completed by `raw` (chunked typing included) before it goes out.
        Refused: Ctrl-C drops the typed line on the board; FlashGuardError -> client error."""
        lines = (self._typed + raw).split(b"\x03")[-1].replace(b"\n", b"\r").split(b"\r")
        try:
            for ln in lines[:-1]:
                flash_guard.check_cmd(ln.decode("utf-8", "replace"))
        except flash_guard.FlashGuardError as e:
            self._typed = b""
            self._mark_tx(f"<refused> {e}")
            with self._lock:
                self._ser.write(b"\x03")
                self._ser.flush()
            raise
        self._typed = lines[-1][-1024:]

    def send(self, raw: bytes):
        self._guard(raw)
        # One [TX] line per completed line: chunked typing (#31) would otherwise split the echo.
        self._tx_line += raw
        if re.search(rb"[\r\n\x00-\x08\x0b-\x1f]", raw):
            shown = self._tx_line.decode("utf-8", "replace").replace("\r", "\\r").replace("\n", "\\n")
            self._tx_line = b""
            self._mark_tx(repr(shown))
        with self._lock:
            self._ser.write(raw)
            self._ser.flush()

    def send_break(self, dur: float = 0.3):
        # tcsendbreak via pyserial: a real line BREAK, dur seconds.
        self._mark_tx(f"<BREAK {dur}s>")
        with self._lock:
            self._ser.send_break(dur)

    def break_cmd(self, cmd: bytes, dur: float = 0.25):
        # BREAK then the SysRq command byte with NO gap (same lock hold), so
        # the 8250 console treats `cmd` as the SysRq key. Two separate ops add
        # socket+scheduling latency that can miss the window.
        self._mark_tx(f"<BREAK {dur}s>+{cmd!r}")
        with self._lock:
            self._ser.send_break(dur)
            self._ser.write(cmd)
            self._ser.flush()

    def set_baud(self, baud: int):
        # termios change on the open port: a close/reopen leaves this PL2303 deaf
        self.baud = baud
        with self._lock:
            self._ser.baudrate = baud
        self._logfh.write(f"\n[daemon] baud {baud} {time.strftime('%FT%T%z')}\n".encode())

    # --- bulk flash dump (runs inside the daemon; keeps hex OUT of the log) --
    def dump_range(self, mem_addr: int, length: int, out_path: str,
                   chunk: int = 0x1000, resume: bool = True) -> dict:
        """md.b the given memory range into out_path.partial, parsing hex to raw
        bytes here. The reader thread is paused for the duration (we own reads
        directly), and only a periodic progress line goes to the log — the 15 MB
        of hex never touches it. Returns {bytes, host_crc32, path}.
        """
        import zlib
        line_re = re.compile(rb"([0-9a-fA-F]{8}):\s((?:[0-9a-fA-F]{2}\s?){1,16})")
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        partial = out.with_suffix(out.suffix + ".partial")
        done = (partial.stat().st_size if (resume and partial.exists()) else 0)
        done -= done % chunk
        self._logfh.write(
            f"\n[daemon] dump {mem_addr:#x} len {length:#x} -> {out_path} resume@{done}\n".encode())
        self._dumping = True
        try:
            fh = partial.open("r+b" if partial.exists() else "wb")
            fh.seek(done); fh.truncate(done)
            off = done
            with self._lock:
                self._ser.reset_input_buffer()
            t0 = time.monotonic()
            while off < length:
                n = min(chunk, length - off)
                addr = mem_addr + off
                data = self._md_block(addr, n, line_re)
                fh.write(data); fh.flush()
                off += n
                if off % 0x80000 == 0 or off >= length:
                    el = time.monotonic() - t0
                    rate = (off - done) / el if el else 0
                    self._logfh.write(
                        f"[daemon] dump {off}/{length} ({100*off//length}%) "
                        f"{rate/1024:.1f} KB/s\n".encode())
            fh.close()
            raw = partial.read_bytes()
            partial.rename(out)
            return {"bytes": len(raw),
                    "host_crc32": f"{zlib.crc32(raw) & 0xFFFFFFFF:08x}",
                    "path": str(out)}
        finally:
            self._dumping = False

    def _md_block(self, addr: int, n: int, line_re) -> bytes:
        """Send one md.b, read directly until the prompt returns, parse to bytes.
        Retries once on a short/garbled block."""
        out = bytearray()
        for _ in (1, 2):  # one retry on a short/garbled block
            with self._lock:
                self._ser.reset_input_buffer()
                self._ser.write(f"md.b {addr:x} {n:x}\r".encode())
                self._ser.flush()
                buf = b""
                # read until prompt or a bounded cap (block time scales w/ baud)
                cap_end = time.monotonic() + max(4.0, n / (self.baud / 20))
                while time.monotonic() < cap_end:
                    chunk = self._ser.read(4096)
                    if chunk:
                        buf += chunk
                        if self.PROMPT in buf[-40:]:
                            break
            out = bytearray()
            for m in line_re.finditer(buf):
                out += bytes(int(h, 16) for h in m.group(2).split())
            if len(out) >= n:
                return bytes(out[:n])
        raise RuntimeError(f"md.b {addr:#x} short: {len(out)}/{n} bytes")

    def logsize(self) -> int:
        try:
            return self.log.stat().st_size
        except OSError:
            return 0

    def close(self):
        self._stop.set()
        with self._lock:
            if self._ser:
                try:
                    self._ser.close()
                except Exception:
                    pass
        try:
            self._logfh.close()
        except Exception:
            pass


def _capture_after(owner: Owner, mark: int, secs: float) -> bytes:
    """Return log bytes written after `mark`, waiting up to `secs` for output
    to appear and settle. Bounded — this is the response window, not a hang
    guard."""
    end = time.monotonic() + secs
    last = owner.logsize()
    stable = 0
    while time.monotonic() < end:
        size = owner.logsize()
        if size > last:
            last = size
            stable = 0
        elif size > mark:
            stable += 1
            if stable > 6:
                break
        time.sleep(0.05)
    with owner.log.open("rb") as fh:
        fh.seek(mark)
        return fh.read()


def _capture_until(owner: Owner, mark: int, marker: bytes, cap_secs: float) -> bytes:
    """Return log bytes after `mark`, waiting until `marker` appears in the new
    output or `cap_secs` elapses. Robust for md.b: the block is done exactly
    when the prompt returns, regardless of how long the bytes took."""
    end = time.monotonic() + cap_secs
    while time.monotonic() < end:
        with owner.log.open("rb") as fh:
            fh.seek(mark)
            new = fh.read()
        if marker in new:
            return new
        time.sleep(0.02)
    with owner.log.open("rb") as fh:
        fh.seek(mark)
        return fh.read()


def serve(owner: Owner):
    if SOCK_PATH.exists():
        SOCK_PATH.unlink()
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(SOCK_PATH))
    srv.listen(8)
    srv.settimeout(0.5)
    PID_PATH.write_text(str(os.getpid()))

    def shutdown(*_):
        owner.close()
        try:
            srv.close()
        except Exception:
            pass
        for p in (SOCK_PATH, PID_PATH):
            try:
                p.unlink()
            except OSError:
                pass
        os._exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    while True:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        with conn:
            try:
                conn.settimeout(10)
                buf = b""
                while b"\n" not in buf:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                if not buf:
                    continue
                req = json.loads(buf.decode())
                op = req.get("op")
                reply: dict = {"ok": True}
                if op == "ping":
                    pass
                elif op == "status":
                    reply.update(baud=owner.baud, bytes=owner.logsize(), dev=owner.dev,
                                 policy=owner.autoboot_policy,
                                 at_prompt=owner.at_prompt.is_set())
                elif op == "policy":
                    # Set what the daemon does when it auto-catches the autoboot
                    # banner: "hold", "boota", or any U-Boot command line.
                    flash_guard.check_cmd(str(req.get("policy", "hold")))
                    owner.autoboot_policy = str(req.get("policy", "hold"))
                    reply["policy"] = owner.autoboot_policy
                elif op == "clear_prompt":
                    owner.at_prompt.clear()
                    reply["at_prompt"] = False
                elif op == "send":
                    mark = owner.logsize()
                    owner.send(base64.b64decode(req["data"]))
                    cap = _capture_after(owner, mark, float(req.get("secs", 2.0)))
                    reply["captured"] = base64.b64encode(cap).decode()
                elif op == "break":
                    mark = owner.logsize()
                    owner.send_break(float(req.get("dur", 0.3)))
                    cap = _capture_after(owner, mark, float(req.get("secs", 2.0)))
                    reply["captured"] = base64.b64encode(cap).decode()
                elif op == "break_cmd":
                    mark = owner.logsize()
                    owner.break_cmd(base64.b64decode(req["cmd"]),
                                    float(req.get("dur", 0.25)))
                    cap = _capture_after(owner, mark, float(req.get("secs", 2.0)))
                    reply["captured"] = base64.b64encode(cap).decode()
                elif op == "note":  # log marker for boot_log_check (interactive-begin/-end)
                    owner._logfh.write(f"\n[daemon] note {req['text']}\n".encode())
                elif op == "baud":
                    owner.set_baud(int(req["baud"]))
                    reply["baud"] = owner.baud
                elif op == "dump_range":
                    # Bulk flash dump runs entirely in the daemon: hex parsed to
                    # raw bytes here, only progress to the log. Long-running;
                    # the client sets a generous read timeout.
                    res = owner.dump_range(int(req["mem_addr"]), int(req["length"]),
                                           req["out"], int(req.get("chunk", 0x1000)),
                                           bool(req.get("resume", True)))
                    reply.update(res)
                elif op == "read":
                    mark = owner.logsize()
                    cap = _capture_after(owner, mark, float(req.get("secs", 3.0)))
                    reply["captured"] = base64.b64encode(cap).decode()
                elif op == "quit":
                    conn.sendall((json.dumps({"ok": True}) + "\n").encode())
                    shutdown()
                else:
                    reply = {"ok": False, "error": f"unknown op {op!r}"}
                conn.sendall((json.dumps(reply) + "\n").encode())
            except Exception as exc:
                try:
                    conn.sendall((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
                except Exception:
                    pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--dev", default=DEV)
    ap.add_argument("--log", type=Path, default=LOG)
    ap.add_argument("--policy", default="pass",
                    help="autoboot catch policy: pass (default: boot through) | hold | <uboot cmd>; "
                         "ramload/stock flows restart the daemon with hold")
    args = ap.parse_args()
    args.log.parent.mkdir(parents=True, exist_ok=True)
    owner = Owner(args.dev, args.baud, args.log)
    owner.autoboot_policy = args.policy
    serve(owner)
    return 0


if __name__ == "__main__":
    sys.exit(main())
