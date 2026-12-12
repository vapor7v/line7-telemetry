"""Camera program: reads the vessel camera, measures two raw numbers, saves frames, posts to the dashboard server.

Numbers (sensor "cam_vessel"), once per --interval seconds, measured inside a circular region of interest:
  brightness_l  mean lightness L* (0 to 100) of the region. Mono cameras: grey level scaled to 0 to 100.
  motion        percent of the region that changed since the previous reading (0 to 100)
A reading is posted with quality "glare" when too much of the region is saturated; the dashboard shows it as a gap.

It does NOT post "state" or "bubbles" yet. Those need sample frames from the machine first: save frames into one
folder per state with --save-dir (see below), then build the state checks from them.

Needs:  pip install opencv-python-headless numpy      (plus the Daheng Galaxy SDK and its gxipy for --source gx)
Run:    python camera.py --source gx --server http://127.0.0.1:8000
Test without hardware:  python camera.py --source test --server http://127.0.0.1:8000

Sources
  gx            Daheng camera through the Galaxy SDK (gxipy). First camera found. Untested on real hardware.
  cv:0          any camera OpenCV can open (a webcam); the number is the device index
  folder:PATH   replay the images in a folder, in name order, in a loop
  test          generated moving pictures, for checking the program and the dashboard

Saving frames for later (state detection): --save-dir frames/wet_resin saves a JPEG there every --save-every seconds.
Change the folder name when the vessel changes state, so the folders become labelled sample sets.
The token for a protected server can also come from the environment variable INGEST_TOKEN.
"""
import argparse
import glob
import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bridge"))
from bridge import MirrorPoster, Poster  # noqa: E402  (stdlib only; reuses its retrying poster)

SENSOR = "cam_vessel"
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "camera_settings.json")


def load_settings():
    """Locked camera settings (exposure, gain, white balance, circle) saved from the tuning page."""
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def prepare_gx():
    """Make the Daheng Python files (gxipy) importable on Windows without touching the SDK folder or your settings.

    The SDK installs its Python files under Development/Samples/Python and its libraries under APIDll; this adds both
    for this program only, fills in the SDK's environment variables if this window predates the install, and gives
    the SDK's old numpy import a stand-in so it works with current numpy."""
    import types
    if sys.platform != "win32":
        return
    root = os.environ.get("GALAXY_SDK_ROOT", r"C:\Program Files\Daheng Imaging\GalaxySDK")
    for name, val in {"GALAXY_GENICAM_ROOT": root + r"\GenICam", "GENICAM_GENTL64_PATH": root + r"\GenTL\Win64",
                      "GENICAM_GENTL32_PATH": root + r"\GenTL\Win32", "GALAXY_GENICAM_CACHE": r"C:\ProgramData\Galaxy\xml\cache",
                      "GALAXY_GENICAM_LOG_CONFIG": root + r"\GenICam\log\config\DebugLogging.properties"}.items():
        os.environ.setdefault(name, val)
    os.environ["PATH"] = root + r"\APIDll\Win64;" + root + r"\GenICam\bin\Win64_x64;" + os.environ.get("PATH", "")
    py = root + r"\Development\Samples\Python"
    if os.path.isdir(py) and py not in sys.path:
        sys.path.append(py)
    if not hasattr(np, "compat"):                       # gxipy does "from numpy.compat import long"
        shim = types.ModuleType("numpy.compat")
        shim.long = int
        sys.modules["numpy.compat"] = shim
        np.compat = shim


# ---------- sources: each has read() -> a numpy image (BGR or grey) or None, and close() ----------
class GxSource:
    def __init__(self, exposure_us=None, gain_db=None, auto_once=False, white_balance=None):
        prepare_gx()
        import gxipy as gx
        self.gx = gx
        self.dm = gx.DeviceManager()
        n, _ = self.dm.update_all_device_list()
        if n == 0:
            raise SystemExit("no Daheng camera found (is it plugged in, and is the Galaxy SDK installed?)")
        self.cam = self.dm.open_device_by_index(1)
        self.cam.TriggerMode.set(gx.GxSwitchEntry.OFF)               # free-running
        self.mono = "MONO" in str(self.cam.PixelFormat.get()).upper()
        if auto_once:                                   # let the camera pick exposure, gain and white balance once, then keep them
            self.cam.ExposureAuto.set(gx.GxAutoEntry.ONCE)
            self.cam.GainAuto.set(gx.GxAutoEntry.ONCE)
            if not self.mono:
                self.cam.BalanceWhiteAuto.set(gx.GxAutoEntry.ONCE)
            self.cam.stream_on()
            for _ in range(40):
                self.read()
        else:
            self.cam.ExposureAuto.set(gx.GxAutoEntry.OFF)
            self.cam.GainAuto.set(gx.GxAutoEntry.OFF)
            if exposure_us:
                self.cam.ExposureTime.set(float(exposure_us))
            if gain_db is not None:
                self.cam.Gain.set(float(gain_db))
            if white_balance and not self.mono:           # fixed colour balance, so colours do not drift with the scene
                self.cam.BalanceWhiteAuto.set(gx.GxAutoEntry.OFF)
                for name, key in (("RED", "red"), ("GREEN", "green"), ("BLUE", "blue")):
                    self.cam.BalanceRatioSelector.set(getattr(gx.GxBalanceRatioSelectorEntry, name))
                    self.cam.BalanceRatio.set(float(white_balance[key]))
            self.cam.stream_on()
        print("camera settings: exposure %.0f us, gain %.1f dB (fixed from now on; use --exposure-us and --gain to repeat them)"
              % (self.cam.ExposureTime.get(), self.cam.Gain.get()))

    def settings(self):
        return {"exposure_us": float(self.cam.ExposureTime.get()), "gain_db": float(self.cam.Gain.get())}

    def set_exposure(self, us):
        self.cam.ExposureAuto.set(self.gx.GxAutoEntry.OFF)
        self.cam.ExposureTime.set(float(us))

    def set_gain(self, db):
        self.cam.GainAuto.set(self.gx.GxAutoEntry.OFF)
        self.cam.Gain.set(float(db))

    def auto_once(self, white_balance=True):
        self.cam.ExposureAuto.set(self.gx.GxAutoEntry.ONCE)
        self.cam.GainAuto.set(self.gx.GxAutoEntry.ONCE)
        if white_balance and not self.mono:
            self.cam.BalanceWhiteAuto.set(self.gx.GxAutoEntry.ONCE)

    def read(self):
        try:
            raw = self.cam.data_stream[0].get_image(timeout=2000)
        except Exception as e:                           # a dropped USB transfer must not kill the program
            print("camera read error: %s" % e, flush=True)
            return None
        if raw is None:
            return None
        if self.mono:
            return raw.get_numpy_array()
        rgb = raw.convert("RGB")
        return None if rgb is None else cv2.cvtColor(rgb.get_numpy_array(), cv2.COLOR_RGB2BGR)

    def close(self):
        self.cam.stream_off()
        self.cam.close_device()


class CvSource:
    def __init__(self, index):
        self.cap = cv2.VideoCapture(int(index))
        if not self.cap.isOpened():
            raise SystemExit("OpenCV could not open camera %s" % index)

    def read(self):
        ok, f = self.cap.read()
        return f if ok else None

    def close(self):
        self.cap.release()


class FolderSource:
    def __init__(self, path):
        self.files = sorted(p for p in glob.glob(os.path.join(path, "*")) if p.lower().endswith((".png", ".jpg", ".jpeg", ".bmp")))
        if not self.files:
            raise SystemExit("no images in %s" % path)
        self.i = 0

    def read(self):
        f = cv2.imread(self.files[self.i % len(self.files)], cv2.IMREAD_COLOR)
        self.i += 1
        return f

    def close(self):
        pass


class TestSource:
    """A pale disc that darkens and shakes now and then, with a bright patch once in a while."""

    def __init__(self):
        self.n = 0

    def read(self):
        self.n += 1
        img = np.full((480, 640, 3), 40, np.uint8)
        cv2.circle(img, (320, 240), 200, (150, 170, 190), -1)
        shade = int(30 * np.sin(self.n / 20.0))
        img[:] = np.clip(img.astype(int) + shade, 0, 255).astype(np.uint8)
        if (self.n // 25) % 2:
            for k in range(30):
                x = 320 + int(120 * np.sin(self.n / 3.0 + k)); y = 240 + int(120 * np.cos(self.n / 4.0 + k * 1.7))
                cv2.circle(img, (x, y), 10, (90, 110, 130), -1)
        if self.n % 200 > 190:
            cv2.circle(img, (260, 190), 70, (255, 255, 255), -1)      # glare
        return img

    def close(self):
        pass


def open_source(spec, exposure_us, gain_db=None, auto_once=False, white_balance=None):
    if spec == "gx":
        return GxSource(exposure_us, gain_db, auto_once, white_balance)
    if spec == "test":
        return TestSource()
    if spec.startswith("cv:"):
        return CvSource(spec[3:])
    if spec.startswith("folder:"):
        return FolderSource(spec[7:])
    raise SystemExit("unknown --source %r (gx, cv:N, folder:PATH, test)" % spec)


# ---------- measuring ----------
def roi_mask(shape, roi):
    """roi = (cx, cy, r) as fractions of the width and height; r is a fraction of the shorter side."""
    h, w = shape[:2]
    m = np.zeros((h, w), np.uint8)
    cv2.circle(m, (int(roi[0] * w), int(roi[1] * h)), int(roi[2] * min(h, w)), 255, -1)
    return m


class Meter:
    def __init__(self, roi, glare_frac=0.08, motion_thresh=25):
        self.roi, self.glare_frac, self.motion_thresh = roi, glare_frac, motion_thresh
        self.prev = None
        self.mask = None

    def measure(self, frame):
        """Returns (readings dict, quality). Motion is None for the first frame."""
        if self.mask is None or self.mask.shape != frame.shape[:2]:
            self.mask = roi_mask(frame.shape, self.roi)
            self.prev = None
        sel = self.mask > 0
        if frame.ndim == 2:
            grey = frame
            lightness = grey[sel].astype(np.float32) / 255.0 * 100.0
        else:
            grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            lightness = cv2.cvtColor(frame, cv2.COLOR_BGR2LAB)[:, :, 0][sel].astype(np.float32) * (100.0 / 255.0)
        glare = float(np.mean(grey[sel] >= 250))
        small = cv2.GaussianBlur(grey, (0, 0), 2)
        motion = None
        if self.prev is not None and self.prev.shape == small.shape:
            motion = float(np.mean(cv2.absdiff(small, self.prev)[sel] > self.motion_thresh) * 100.0)
        self.prev = small
        out = {"brightness_l": float(np.mean(lightness))}
        if motion is not None:
            out["motion"] = motion
        return out, ("glare" if glare >= self.glare_frac else "ok")


class PreviewServer:
    """Live picture in a browser tab (works with the headless OpenCV build): http://127.0.0.1:PORT/
    Shows the region of interest in green. Use it to point, focus and light the camera."""

    def __init__(self, port, roi):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.jpg, self.roi, outer = None, roi, self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=f")
                    self.end_headers()
                    try:
                        while True:
                            j = outer.jpg
                            if j:
                                self.wfile.write(b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(j) + j + b"\r\n")
                            time.sleep(0.2)
                    except OSError:
                        return
                page = b"<title>Camera preview</title><body style='margin:0;background:#111'><img src='/stream' style='max-width:100%'>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(page)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def update(self, frame):
        view = frame if frame.ndim == 3 else cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        h, w = view.shape[:2]
        scale = 960.0 / w
        view = cv2.resize(view, (960, int(h * scale)))
        h, w = view.shape[:2]
        cv2.circle(view, (int(self.roi[0] * w), int(self.roi[1] * h)), int(self.roi[2] * min(h, w)), (0, 200, 0), 2)
        ok, buf = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            self.jpg = buf.tobytes()


class FramePoster:
    """Sends the latest picture to a dashboard server (about once a second) from its own thread, so a slow
    connection never delays the readings. Only the newest picture is kept; older ones are dropped."""

    def __init__(self, server, token, width=640, quality=70):
        import threading
        self.url = server.rstrip("/") + "/api/camera/frame"
        self.token, self.width, self.quality = token, width, quality
        self.latest, self.warned = None, False
        self.event = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def push(self, frame):
        view = frame if frame.ndim == 3 else cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        h, w = view.shape[:2]
        view = cv2.resize(view, (self.width, int(h * self.width / w)))
        ok, buf = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if ok:
            self.latest = buf.tobytes()
            self.event.set()

    def _run(self):
        import urllib.error
        import urllib.request
        while True:
            self.event.wait()
            self.event.clear()
            data = self.latest
            req = urllib.request.Request(self.url, data=data, headers={"Content-Type": "image/jpeg"})
            if self.token:
                req.add_header("Authorization", "Bearer " + self.token)
            try:
                urllib.request.urlopen(req, timeout=8).read()
                self.warned = False
            except (urllib.error.URLError, OSError) as e:
                if not self.warned:
                    print("live picture not delivered to %s (%s)" % (self.url, e))
                    self.warned = True


def save_frame(frame, folder):
    os.makedirs(folder, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S") + ".jpg"
    cv2.imwrite(os.path.join(folder, name), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return name


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="gx")
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--mirror", default="", help="also send everything to this second server, e.g. the hosted dashboard")
    ap.add_argument("--mirror-token", default="", help="token for --mirror (or env MIRROR_TOKEN)")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between readings (default 1)")
    ap.add_argument("--roi", default=None, help="circle centre x,y and radius as fractions of the picture (default: the locked value, else 0.5,0.5,0.4)")
    ap.add_argument("--exposure-us", type=float, default=None, help="fixed exposure for the Daheng camera, microseconds")
    ap.add_argument("--gain", type=float, default=None, help="fixed gain for the Daheng camera, dB (0 to 24)")
    ap.add_argument("--auto-once", action="store_true", help="Daheng camera: pick exposure, gain and white balance automatically once at start, then keep them fixed (the program prints the values)")
    ap.add_argument("--no-saved", action="store_true", help="ignore camera_settings.json (the locked exposure, gain, white balance and circle)")
    ap.add_argument("--save-dir", default="", help="save frames into this folder (one folder per vessel state)")
    ap.add_argument("--save-every", type=float, default=10.0)
    ap.add_argument("--live-every", type=float, default=1.0, help="send a picture to the dashboard every N seconds (0 = off)")
    ap.add_argument("--preview", action="store_true", help="show the live picture with the region of interest in a browser tab")
    ap.add_argument("--preview-port", type=int, default=8090)
    a = ap.parse_args()
    saved = {} if a.no_saved else load_settings()
    roi = tuple(float(x) for x in a.roi.split(",")) if a.roi else tuple(saved.get("roi", (0.5, 0.5, 0.4)))
    if a.exposure_us is None:
        a.exposure_us = saved.get("exposure_us")
    if a.gain is None:
        a.gain = saved.get("gain_db")
    token = a.token or os.environ.get("INGEST_TOKEN", "")
    poster = Poster(a.server, token)
    mirror = MirrorPoster(a.mirror, a.mirror_token or os.environ.get("MIRROR_TOKEN", "")) if a.mirror else None
    src = open_source(a.source, a.exposure_us, a.gain, a.auto_once, None if (a.no_saved or a.auto_once) else saved.get("white_balance"))
    meter = Meter(roi)
    live = [FramePoster(a.server, token)]
    if a.mirror:
        live.append(FramePoster(a.mirror, a.mirror_token or os.environ.get("MIRROR_TOKEN", "")))
    last_live = 0.0
    preview = PreviewServer(a.preview_port, roi) if a.preview else None
    if preview:
        print("Live picture: http://127.0.0.1:%d/  (open it in a browser)" % a.preview_port)
    print("Camera %s -> %s every %.1f s (Ctrl+C to stop)" % (a.source, a.server, a.interval))
    last_read = last_save = 0.0
    try:
        last_good = time.time()
        last_warn = 0.0
        while True:
            frame = src.read()
            if frame is None:
                time.sleep(0.05)
                gap = time.time() - last_good
                if gap > 5 and time.time() - last_warn > 5:      # the camera stopped delivering pictures: say so and reconnect
                    last_warn = time.time()
                    print("no picture from the camera for %.0f s; reconnecting" % gap, flush=True)
                    try:
                        src.close()
                    except Exception:
                        pass
                    try:
                        src = open_source(a.source, a.exposure_us, a.gain, a.auto_once, None if (a.no_saved or a.auto_once) else saved.get("white_balance"))
                        meter.prev = None
                        print("camera reconnected", flush=True)
                    except BaseException as e:               # SystemExit too: keep trying every few seconds
                        print("reconnect failed: %s" % e, flush=True)
                continue
            last_good = time.time()
            now = time.time()
            if preview:
                preview.update(frame)
            if a.live_every > 0 and now - last_live >= a.live_every:
                last_live = now
                for lp in live:
                    lp.push(frame)
            if a.save_dir and now - last_save >= a.save_every:
                print("saved", save_frame(frame, a.save_dir))
                last_save = now
            if now - last_read < a.interval:
                continue
            last_read = now
            vals, q = meter.measure(frame)
            ts = int(now * 1000)
            batch = [{"sensor": SENSOR, "channel": ch, "value": round(v, 2), "quality": q, "ts_ms": ts} for ch, v in vals.items()]
            if mirror:
                mirror.send(batch)
            poster.send(batch)
            print("%s  %s  %s" % (time.strftime("%H:%M:%S"), q, "  ".join("%s=%.1f" % kv for kv in vals.items())))
    except KeyboardInterrupt:
        print("stopped")
    finally:
        src.close()


if __name__ == "__main__":
    main()
