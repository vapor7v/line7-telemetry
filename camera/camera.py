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
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bridge"))
from bridge import MirrorPoster, Poster  # noqa: E402  (stdlib only; reuses its retrying poster)

SENSOR = "cam_vessel"


# ---------- sources: each has read() -> a numpy image (BGR or grey) or None, and close() ----------
class GxSource:
    def __init__(self, exposure_us=None):
        import gxipy as gx
        self.gx = gx
        self.dm = gx.DeviceManager()
        n, _ = self.dm.update_all_device_list()
        if n == 0:
            raise SystemExit("no Daheng camera found (is it plugged in, and is the Galaxy SDK installed?)")
        self.cam = self.dm.open_device_by_index(1)
        self.cam.TriggerMode.set(gx.GxSwitchEntry.OFF)               # free-running
        if exposure_us:
            self.cam.ExposureAuto.set(gx.GxAutoEntry.OFF)
            self.cam.ExposureTime.set(float(exposure_us))
        self.mono = "MONO" in str(self.cam.PixelFormat.get()).upper()
        self.cam.stream_on()

    def read(self):
        raw = self.cam.data_stream[0].get_image(timeout=2000)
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


def open_source(spec, exposure_us):
    if spec == "gx":
        return GxSource(exposure_us)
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
    ap.add_argument("--roi", default="0.5,0.5,0.4", help="circle centre x,y and radius as fractions of the picture (default 0.5,0.5,0.4)")
    ap.add_argument("--exposure-us", type=float, default=None, help="fixed exposure for the Daheng camera, microseconds")
    ap.add_argument("--save-dir", default="", help="save frames into this folder (one folder per vessel state)")
    ap.add_argument("--save-every", type=float, default=10.0)
    ap.add_argument("--preview", action="store_true", help="show the picture with the region of interest (press q to quit)")
    a = ap.parse_args()
    roi = tuple(float(x) for x in a.roi.split(","))
    token = a.token or os.environ.get("INGEST_TOKEN", "")
    poster = Poster(a.server, token)
    mirror = MirrorPoster(a.mirror, a.mirror_token or os.environ.get("MIRROR_TOKEN", "")) if a.mirror else None
    src = open_source(a.source, a.exposure_us)
    meter = Meter(roi)
    print("Camera %s -> %s every %.1f s (Ctrl+C to stop)" % (a.source, a.server, a.interval))
    last_read = last_save = 0.0
    try:
        while True:
            frame = src.read()
            if frame is None:
                time.sleep(0.05)
                continue
            now = time.time()
            if a.preview:
                view = frame if frame.ndim == 3 else cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
                h, w = view.shape[:2]
                cv2.circle(view, (int(roi[0] * w), int(roi[1] * h)), int(roi[2] * min(h, w)), (0, 200, 0), 2)
                cv2.imshow("camera (q to quit)", view)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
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
