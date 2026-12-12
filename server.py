"""LINE 7 telemetry server (standard library only).

  GET  /                          dashboard
  GET  /api/config                sensors, units, scales
  GET  /api/latest                newest raw reading of Fmoc-UV and the load cells (read-only; other web pages may read it only from the origins in config.json cors_origins)
  GET  /api/runs                  list of runs
  GET  /api/runs/<id>/data        full series + analysis for one run
  GET  /api/runs/<id>/fmoc.csv    Fmoc-UV samples
  GET  /api/runs/<id>/loadcell.csv  load cell samples
  GET  /api/runs/<id>/conductivity.csv  conductivity and temperature samples
  GET  /api/runs/<id>/run.xlsx    all of them, one sheet each
  GET  /stream                    live updates (server-sent events)
  POST /api/ingest                samples from the bridge (needs INGEST_TOKEN when set)
  POST /api/camera/frame          latest camera picture (JPEG), kept in memory; GET /api/camera/live.jpg returns it
  POST /api/run/end               end the live run (same token rule)

Environment: PORT (default 8000), DATA_DIR (default ./data), INGEST_TOKEN (default none).
"""
import argparse
import csv
import io
import json
import math
import mimetypes
import os
import queue
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analysis import DoseAnalyzer, PeakAnalyzer, analyze_conductivity, analyze_run, conductivity_analyzer  # noqa: E402
from sample_data import generate  # noqa: E402
from store import Store  # noqa: E402
from xlsx import build_xlsx  # noqa: E402

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
TOKEN = os.environ.get("INGEST_TOKEN", "")
MAX_BODY = 1_000_000
LIVE = {"jpg": None, "t": 0.0}           # latest camera picture, kept in memory only (never stored)

KNOWN = {(CFG["fmoc"]["sensor"], ch) for ch in CFG["fmoc"]["channels"]}
KNOWN |= {(s, "weight_raw") for s in CFG["loadcells"]}
KNOWN |= {(CFG["fmoc"]["sensor"], ch) for ch in CFG["fmoc"].get("aux", {})}   # e.g. detector cell temperature: shown as a value, not plotted with the absorbance
CAM = CFG["camera"]
KNOWN |= {(CAM["sensor"], ch) for ch in CAM["channels"]}
COND = CFG["conductivity"]
KNOWN |= {(COND["sensor"], ch) for ch in COND["channels"]}
SENSORS = [CFG["fmoc"]["sensor"]] + list(CFG["loadcells"]) + [COND["sensor"], CAM["sensor"]]


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class Hub:
    """Holds the live run, runs the analysis as samples arrive, and fans messages out."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.RLock()
        self.subs = []
        self.run = None                 # {"run_id","name","started"(epoch),"source"}
        self.last = {}                  # sensor -> epoch of last sample
        self.latest = {}                # (sensor, channel) -> (value, quality, epoch): newest raw reading, not cleared between runs
        self.last_any = 0.0
        self._reset()

    def _reset(self):
        f = CFG["fmoc"]
        self.peak = PeakAnalyzer(start_delta=f["start_delta"], end_frac=f["end_frac"],
                                 broaden_ratio=f.get("broaden_ratio", 1.2), area_ratio=f.get("area_ratio", 0.5),
                                 ref_cycles=f.get("ref_cycles", 3), saturation=f.get("saturation_au"),
                                 flat_samples=f.get("flat_top_samples", 8))
        self.dose = {s: DoseAnalyzer(**CFG["dose"]) for s in CFG["loadcells"]}
        self.cond = conductivity_analyzer(CFG)

    def subscribe(self):
        q = queue.Queue(maxsize=2000)
        with self.lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)

    def _send(self, msg):
        for q in list(self.subs):
            try:
                q.put_nowait(msg)
            except queue.Full:
                self.subs.remove(q)     # a stalled browser is dropped, it reconnects

    def start_run(self, now):
        with self.lock:
            rid = datetime.fromtimestamp(now).strftime("run-%Y%m%d-%H%M%S")
            self.run = {"run_id": rid, "name": datetime.fromtimestamp(now).strftime("Run %d %b %H:%M"),
                        "started": now, "source": "live"}
            self._reset()
            self.store.put("run_start", (rid, self.run["name"], iso(now), None, "live"))
            self._send({"type": "run", "run": self.public_run()})

    def end_run(self, now=None):
        with self.lock:
            if not self.run:
                return False
            self.store.put("run_end", (iso(now or time.time()), self.run["run_id"]))
            self.run = None
            self._send({"type": "run", "run": None})
            return True

    def public_run(self):
        r = self.run
        return None if not r else {"run_id": r["run_id"], "name": r["name"], "started": iso(r["started"]),
                                   "source": r["source"], "live": True}

    def ingest(self, items):
        """items: list of dicts (sensor, channel, value, quality?, ts_ms?). Returns (accepted, rejected)."""
        ok = bad = 0
        now = time.time()
        with self.lock:
            for it in items:
                try:
                    key = (str(it["sensor"]), str(it["channel"]))
                    v = float(it["value"])
                    if key not in KNOWN or not math.isfinite(v):
                        raise ValueError
                except (KeyError, TypeError, ValueError):
                    bad += 1
                    continue
                ts = now
                if it.get("ts_ms") is not None:
                    try:
                        cand = float(it["ts_ms"]) / 1000.0
                        if abs(cand - now) < 600:       # trust the bridge clock only if close to ours
                            ts = cand
                    except (TypeError, ValueError):
                        pass
                if self.run is None:
                    self.start_run(ts)
                t = max(0.0, ts - self.run["started"])
                q = str(it.get("quality", "ok"))
                if q == "ok":                   # a sensor that only reports errors is not online
                    self.last[key[0]] = now
                self.last_any = now
                self.latest[key] = (v, q, now)
                self.store.put("sample", (self.run["run_id"], round(t, 3), key[0], key[1], v, q))
                self._send({"type": "sample", "sensor": key[0], "channel": key[1], "t": round(t, 3), "v": v, "q": q})
                ok += 1
                if q != "ok":
                    continue
                if key == (CFG["fmoc"]["sensor"], CFG["fmoc"]["primary"]):
                    for pk in self.peak.add(t, v):
                        self._send({"type": "peak", "peak": pk})
                elif key == (COND["sensor"], COND["primary"]):
                    for pk in self.cond.add(t, v):
                        self._send({"type": "cpeak", "peak": pk})
                elif key[1] == "weight_raw":
                    for ev in self.dose[key[0]].add(t, v):
                        self._send({"type": "dose", "sensor": key[0], "dose": ev})
        return ok, bad

    def latest_view(self):
        """Newest raw reading of the Fmoc-UV detector and the load cells, as received (no scaling, no analysis)."""
        now = time.time()
        rows = []

        def add(sensor, channel, label, unit, confirmed):
            got = self.latest.get((sensor, channel))
            rows.append({"sensor": sensor, "channel": channel, "label": label, "unit": unit, "unit_confirmed": confirmed,
                         "value": None if not got else got[0], "quality": None if not got else got[1],
                         "age_s": None if not got else round(now - got[2], 1)})
        f = CFG["fmoc"]
        for ch, c in f["channels"].items():
            add(f["sensor"], ch, "Fmoc-UV " + c["label"], f["unit"], f.get("unit_confirmed", False))
        for ch, c in f.get("aux", {}).items():
            add(f["sensor"], ch, "Fmoc-UV " + c["label"], "\u00b0C" if c["unit"] == "degC" else c["unit"], True)
        for sensor, c in CFG["loadcells"].items():
            add(sensor, "weight_raw", c["label"], "raw", True)
        return {"readings": rows}

    def health(self):
        now = time.time()
        out = {}
        for s in SENSORS:
            last = self.last.get(s)
            out[s] = {"online": bool(last and now - last < 3.0), "age_s": None if not last else round(now - last, 1)}
        return out

    def tick(self):
        while True:
            time.sleep(1.0)
            now = time.time()
            with self.lock:
                if self.run and self.last_any and now - self.last_any > CFG["idle_end_s"]:
                    self.end_run(now)
                self._send({"type": "health", "sensors": self.health(), "run": self.public_run()})


def seed_sample(store):
    rid = "sample-run"
    if any(r["source"] == "sample" for r in store.runs()):
        rows_ = store.samples(rid)
        if any(r["sensor"] == CAM["sensor"] for r in rows_) and not any(r["channel"] in ("swelling_index", "yellow_b") for r in rows_) \
                and any(r["channel"] == "state" for r in rows_) and any(r["sensor"] == COND["sensor"] for r in rows_):
            return
        store.delete_run(rid)                   # an older sample without the camera or conductivity, or with the retired swelling channels: rebuild it
    rows = generate()
    store.put("run_start", (rid, "Sample run (generated, not from the instrument)", "2000-01-01T00:00:00+00:00",
                            "2000-01-01T00:20:00+00:00", "sample"))
    for t, sensor, ch, v, q in rows:
        store.put("sample", (rid, t, sensor, ch, v, q))
    store.flush(10)


def run_data(store, run_id, max_points=12000):
    meta = store.run(run_id)
    if not meta:
        return None
    rows = store.samples(run_id)
    series = {}
    for r in rows:
        series.setdefault((r["sensor"], r["channel"]), []).append((r["t"], r["value"], r["quality"]))
    ok_series = {k: [(t, v) for t, v, q in pts if q == "ok"] for k, pts in series.items()}
    peaks, doses = analyze_run(ok_series, CFG)
    cond_events = analyze_conductivity(ok_series, CFG)
    out = {}
    for (sensor, ch), pts in series.items():
        stride = max(1, math.ceil(len(pts) / max_points))
        pts = pts[::stride]
        out["%s/%s" % (sensor, ch)] = {"t": [p[0] for p in pts], "v": [p[1] for p in pts], "q": [p[2] for p in pts]}
    duration = max((pts[-1][0] for pts in series.values() if pts), default=0.0)
    live = bool(hub.run and hub.run["run_id"] == run_id)
    meta["live"] = live
    return {"run": meta, "series": out, "peaks": peaks, "doses": doses, "cond_events": cond_events, "duration": duration}


def csv_bytes(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def export_rows(store, run_id):
    meta = store.run(run_id)
    rows = store.samples(run_id)
    try:
        start = datetime.fromisoformat(meta["started"]).timestamp()
    except (TypeError, ValueError):
        start = None

    def stamp(t):
        return "" if start is None or meta["source"] == "sample" else iso(start + t)

    fmoc = [(stamp(r["t"]), r["t"], r["channel"], r["value"], r["quality"]) for r in rows
            if r["sensor"] == CFG["fmoc"]["sensor"]]
    lc = []
    for r in rows:
        if r["sensor"] in CFG["loadcells"]:
            c = CFG["loadcells"][r["sensor"]]
            lc.append((stamp(r["t"]), r["t"], c["label"], r["value"], round(r["value"] * c["scale"], 3), c["unit"],
                       r["quality"]))
    cam = [(stamp(r["t"]), r["t"], CAM["channels"][r["channel"]]["label"], r["value"],
            CAM["channels"][r["channel"]]["unit"], r["quality"]) for r in rows
           if r["sensor"] == CAM["sensor"] and r["channel"] in CAM["channels"]]
    cond = [(stamp(r["t"]), r["t"], COND["channels"][r["channel"]]["label"], r["value"],
             "°C" if COND["channels"][r["channel"]]["unit"] == "degC" else COND["channels"][r["channel"]]["unit"].replace("uS", "µS"),
             r["quality"]) for r in rows if r["sensor"] == COND["sensor"] and r["channel"] in COND["channels"]]
    return meta, fmoc, lc, cam, cond


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, OSError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # -- helpers ---------------------------------------------------------------
    def _send(self, code, body, ctype="application/json", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self):
        if not TOKEN:
            return True
        return self.headers.get("Authorization", "") == "Bearer " + TOKEN

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return None
        return self.rfile.read(n) if n else b""

    # -- GET ---------------------------------------------------------------------
    def do_GET(self):
        url = urlparse(self.path)
        p = url.path
        if p == "/api/config":                  # includes the flag thresholds the page draws as reference lines
            return self._send(200, {"title": CFG["title"], "fmoc": CFG["fmoc"], "loadcells": CFG["loadcells"],
                                    "camera": CAM, "conductivity": COND, "live": hub.public_run(), "health": hub.health()})
        if p == "/api/latest":
            origin = self.headers.get("Origin", "")
            extra = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"} if origin in CFG.get("cors_origins", []) else None
            return self._send(200, hub.latest_view(), extra=extra)
        if p == "/api/camera/live.jpg":
            if not LIVE["jpg"]:
                return self._send(404, {"error": "no camera picture yet"})
            return self._send(200, LIVE["jpg"], "image/jpeg", {"X-Age-Seconds": "%.1f" % (time.time() - LIVE["t"])})
        if p == "/api/runs":
            runs = store.runs()
            for r in runs:
                r["live"] = bool(hub.run and hub.run["run_id"] == r["run_id"])
            return self._send(200, runs)
        if p == "/stream":
            return self._stream()
        if p.startswith("/api/runs/"):
            parts = p.split("/")
            rid = parts[3] if len(parts) > 3 else ""
            what = parts[4] if len(parts) > 4 else ""
            if what == "data":
                d = run_data(store, rid)
                return self._send(200, d) if d else self._send(404, {"error": "no such run"})
            if what in ("fmoc.csv", "loadcell.csv", "camera.csv", "conductivity.csv", "run.xlsx"):
                if not store.run(rid):
                    return self._send(404, {"error": "no such run"})
                meta, fmoc, lc, cam, cond = export_rows(store, rid)
                fh = ["time_utc", "t_s", "channel", "value", "quality"]
                lh = ["time_utc", "t_s", "load_cell", "raw", "weight", "unit", "quality"]
                ch = ["time_utc", "t_s", "metric", "value", "unit", "quality"]
                name = "%s" % rid
                if what == "fmoc.csv":
                    return self._send(200, csv_bytes(fh, fmoc), "text/csv",
                                      {"Content-Disposition": 'attachment; filename="%s-fmoc.csv"' % name})
                if what == "loadcell.csv":
                    return self._send(200, csv_bytes(lh, lc), "text/csv",
                                      {"Content-Disposition": 'attachment; filename="%s-loadcell.csv"' % name})
                if what == "conductivity.csv":
                    return self._send(200, csv_bytes(ch, cond), "text/csv",
                                      {"Content-Disposition": 'attachment; filename="%s-conductivity.csv"' % name})
                if what == "camera.csv":
                    return self._send(200, csv_bytes(ch, cam), "text/csv",
                                      {"Content-Disposition": 'attachment; filename="%s-camera.csv"' % name})
                x = build_xlsx([("Fmoc-UV", [fh] + [list(r) for r in fmoc]),
                                ("Load cell", [lh] + [list(r) for r in lc]),
                                ("Conductivity", [ch] + [list(r) for r in cond]),
                                ("Camera", [ch] + [list(r) for r in cam])])
                return self._send(200, x, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                  {"Content-Disposition": 'attachment; filename="%s.xlsx"' % name})
        # static files
        rel = "index.html" if p in ("/", "") else p.lstrip("/")
        f = (WEB / rel).resolve()
        if WEB not in f.parents or not f.is_file():
            return self._send(404, {"error": "not found"})
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        return self._send(200, f.read_bytes(), ctype)

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = hub.subscribe()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15)
                    self.wfile.write(("data: %s\n\n" % json.dumps(msg)).encode("utf-8"))
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except (ConnectionError, OSError):
            pass
        finally:
            hub.unsubscribe(q)
        self.close_connection = True

    # -- POST --------------------------------------------------------------------
    def do_POST(self):
        p = urlparse(self.path).path
        raw = self._body()              # always read the body first, or a kept-alive connection gets out of step
        if raw is None:
            self.close_connection = True
            return self._send(413, {"error": "payload too large"}, extra={"Connection": "close"})
        if p not in ("/api/ingest", "/api/run/end", "/api/camera/frame"):
            return self._send(404, {"error": "not found"})
        if not self._authorised():
            return self._send(401, {"error": "bad or missing token"})
        if p == "/api/camera/frame":
            if raw[:2] != b"\xff\xd8" or len(raw) < 200:
                return self._send(400, {"error": "body is not a JPEG picture"})
            LIVE["jpg"], LIVE["t"] = raw, time.time()
            return self._send(200, {"ok": True})
        if p == "/api/run/end":
            return self._send(200, {"ended": hub.end_run()})
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return self._send(400, {"error": "body is not JSON"})
        items = body if isinstance(body, list) else body.get("samples", [body])
        if not isinstance(items, list):
            return self._send(400, {"error": "samples must be a list"})
        ok, bad = hub.ingest([i for i in items if isinstance(i, dict)])
        return self._send(200, {"accepted": ok, "rejected": bad})


store = hub = None


def main():
    global store, hub
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    ap.add_argument("--data", default=os.environ.get("DATA_DIR", str(ROOT / "data")))
    a = ap.parse_args()
    Path(a.data).mkdir(parents=True, exist_ok=True)
    # First start on a fresh volume (hosting): copy the bundled runs in, once. Never overwrites an existing database.
    db_file, seed_file = Path(a.data) / "telemetry.db", ROOT / "seed" / "telemetry.db"
    if not db_file.exists() and seed_file.exists():
        import shutil
        shutil.copyfile(seed_file, db_file)
        print("seeded %s from %s" % (db_file, seed_file))
    store = Store(db_file)
    seed_sample(store)
    hub = Hub(store)
    threading.Thread(target=hub.tick, daemon=True).start()
    srv = Server((a.host, a.port), Handler)
    print("LINE 7 telemetry on http://localhost:%d  (ingest %s)" % (a.port, "needs token" if TOKEN else "OPEN, set INGEST_TOKEN"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        store.flush()


if __name__ == "__main__":
    main()
