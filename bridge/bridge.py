"""Bridge: moves readings from the STM32 (USB serial) to the telemetry server.

Needs pyserial for the serial modes:  pip install pyserial
It never transmits to the device unless you pass --send, so it is safe on a listen-only line.

Modes
  list   show serial ports
  scan   try common baud rates on a port and report which gives readable data
         (use this on the Fmoc-UV detector's RS232 line, through a USB-RS232 adapter)
  log    save raw bytes with timestamps (hex and text) to a file, for decoding the protocol later
  json   read JSON lines from the STM32 and forward them to the server

Examples
  python bridge.py list
  python bridge.py scan --port COM5
  python bridge.py log  --port COM5 --baud 9600 --out fmoc_capture.log
  python bridge.py json --port COM7 --baud 115200 --server https://your-app.up.railway.app --token SECRET

The token can also come from the environment variable INGEST_TOKEN.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

BAUDS = [9600, 19200, 38400, 57600, 115200, 4800, 2400, 1200]


def need_serial():
    try:
        import serial  # noqa: F401
        import serial.tools.list_ports  # noqa: F401
        return serial
    except ImportError:
        raise SystemExit("pyserial is missing: pip install pyserial")


def cmd_list(a):
    serial = need_serial()
    for p in serial.tools.list_ports.comports():
        print("%-10s %s  [%s]" % (p.device, p.description, p.hwid))


def readable_ratio(data):
    if not data:
        return 0.0
    return sum(1 for b in data if 32 <= b < 127 or b in (9, 10, 13)) / len(data)


def cmd_scan(a):
    serial = need_serial()
    print("Listening %.0f s per baud rate on %s. Make sure the device is sending." % (a.seconds, a.port))
    best = None
    for baud in BAUDS:
        with serial.Serial(a.port, baud, timeout=0.2) as s:
            s.reset_input_buffer()
            buf, t0 = b"", time.time()
            while time.time() - t0 < a.seconds:
                buf += s.read(512)
        r = readable_ratio(buf)
        print("%6d baud: %5d bytes, %3.0f%% readable  %r" % (baud, len(buf), 100 * r, buf[:60]))
        if buf and (best is None or r > best[1]):
            best = (baud, r)
    if best:
        print("Most readable: %d baud (%.0f%%). A binary protocol is unreadable at every rate: use 'log'." % (best[0], 100 * best[1]))
    else:
        print("No bytes at any rate. Check TX/RX, ground, the level converter, and that the device is sending.")


def cmd_log(a):
    serial = need_serial()
    out = a.out or "serial_%s.log" % datetime.now().strftime("%Y%m%d-%H%M%S")
    print("Logging %s at %d baud to %s (Ctrl+C to stop)" % (a.port, a.baud, out))
    with serial.Serial(a.port, a.baud, bytesize=a.bytesize, parity=a.parity, stopbits=a.stopbits, timeout=0.1) as s, \
            open(out, "a", encoding="utf-8") as f:
        if a.send:
            s.write(a.send.encode().decode("unicode_escape").encode("latin-1"))
            f.write("%s TX %r\n" % (datetime.now().isoformat(timespec="milliseconds"), a.send))
        try:
            while True:
                data = s.read(256)
                if data:
                    line = "%s RX %s | %s\n" % (datetime.now().isoformat(timespec="milliseconds"), data.hex(" "),
                                              "".join(chr(b) if 32 <= b < 127 else "." for b in data))
                    f.write(line)
                    f.flush()
                    sys.stdout.write(line)
        except KeyboardInterrupt:
            print("stopped")


class Poster:
    """Sends batches to the server. Failed batches are kept and retried, so a network blip loses nothing."""

    def __init__(self, server, token):
        self.url = server.rstrip("/") + "/api/ingest"
        self.token = token
        self.pending = []

    def send(self, samples):
        self.pending.extend(samples)
        if not self.pending:
            return
        req = urllib.request.Request(self.url, data=json.dumps({"samples": self.pending[:500]}).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                res = json.loads(r.read())
            if res.get("rejected"):
                print("server rejected %d readings (unknown sensor or channel?)" % res["rejected"])
            del self.pending[:500]
        except urllib.error.HTTPError as e:
            print("server said %d: %s" % (e.code, e.read()[:120]))
            if e.code in (400, 401, 413):
                del self.pending[:500]      # retrying will not help
        except (urllib.error.URLError, OSError) as e:
            print("server not reachable (%s); holding %d readings" % (e, len(self.pending)))
        if len(self.pending) > 20000:
            del self.pending[:len(self.pending) - 20000]


class MirrorPoster:
    """Second destination (e.g. the hosted dashboard). Runs in its own thread so a slow or offline
    connection never delays the main destination or the serial reading."""

    def __init__(self, server, token):
        import queue
        import threading
        self.poster = Poster(server, token)
        self.q = queue.Queue(maxsize=2000)
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, samples):
        try:
            self.q.put_nowait(list(samples))
        except Exception:
            pass                                  # queue full: drop for the mirror only

    def _run(self):
        while True:
            self.poster.send(self.q.get())


def serial_lines(port, baud):
    serial = need_serial()
    while True:
        try:
            with serial.Serial(port, baud, timeout=0.5) as s:
                buf = b""
                while True:
                    buf += s.read(512)
                    while b"\n" in buf:
                        raw, buf = buf.split(b"\n", 1)
                        yield raw.decode("utf-8", "replace").strip("\r ")
        except serial.SerialException as e:
            print("serial port problem (%s); retrying in 2 s" % e)
            time.sleep(2)


def cmd_json(a):
    token = a.token or os.environ.get("INGEST_TOKEN", "")
    poster = Poster(a.server, token)
    mirror = MirrorPoster(a.mirror, a.mirror_token or os.environ.get("MIRROR_TOKEN", "")) if a.mirror else None
    batch, last = [], time.time()
    offset, last_tick = None, 0
    print("Forwarding %s to %s%s (Ctrl+C to stop)" % (a.port, a.server, " and " + a.mirror if mirror else ""))
    try:
        for text in serial_lines(a.port, a.baud):
            if text.startswith("{"):
                try:
                    m = json.loads(text)
                except ValueError:
                    print("bad json:", text[:80])
                    m = None
                if m is not None:
                    now_ms = int(time.time() * 1000)
                    for it in (m if isinstance(m, list) else m.get("samples", [m])):
                        tick = it.pop("tick_ms", None)
                        if tick is not None:
                            # Use the board's own clock: offset = laptop time - board tick, keeping the
                            # smallest offset seen (the least delayed line). A tick that goes backwards
                            # means the board was reset, so start the offset again.
                            if tick < last_tick:
                                offset = None
                            last_tick = tick
                            cand = now_ms - tick
                            offset = cand if offset is None else min(offset, cand)
                            it["ts_ms"] = offset + tick
                        it.setdefault("ts_ms", now_ms)
                        batch.append(it)
            elif text:
                print("device:", text)
            if batch and (len(batch) >= 20 or time.time() - last > 0.5):
                if mirror:
                    mirror.send(batch)            # copy first: Poster.send keeps/edits its own list
                poster.send(batch)
                batch, last = [], time.time()
    except KeyboardInterrupt:
        print("stopped")


def main():
    for stream in (sys.stdout, sys.stderr):          # never crash on a stray byte from the device when printing
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["list", "scan", "log", "json"])
    ap.add_argument("--port", default="COM5")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--bytesize", type=int, default=8)
    ap.add_argument("--parity", default="N")
    ap.add_argument("--stopbits", type=float, default=1)
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--out", default="")
    ap.add_argument("--send", default="", help="log mode only: bytes to send once, e.g. '\\r\\n' (off by default)")
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--mirror", default="", help="json mode: also send everything to this second server, e.g. the hosted dashboard")
    ap.add_argument("--mirror-token", default="", help="token for --mirror (or env MIRROR_TOKEN)")
    a = ap.parse_args()
    {"list": cmd_list, "scan": cmd_scan, "log": cmd_log, "json": cmd_json}[a.mode](a)


if __name__ == "__main__":
    main()
