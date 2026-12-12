"""Temporary tuning view for the camera: a browser page with the live picture and controls.

  python camera/tune.py --source gx          then open http://127.0.0.1:8091/

On the page: exposure, gain, one-shot auto exposure and white balance, and the circle (region of interest) the readings
are measured in. It also shows a sharpness score (higher is sharper: turn the lens focus ring and watch it, the "best"
line remembers the highest value), how much of the circle is blown out or black, and the real picture rate.
The lens focus ring and aperture ring are turned by hand on the camera; this page only shows the effect.

It does not send anything to the dashboard, and it uses the camera exclusively: stop camera.py and run_all.py first.
Press Ctrl+C when you are done, then give the values it shows to camera.py (--exposure-us, --gain, --roi).
"""
import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import camera as cam  # noqa: E402

PAGE = b"""<!doctype html><meta charset=utf-8><title>Camera tuning</title>
<style>
body{margin:0;background:#15181c;color:#e8ecf0;font:14px Segoe UI,system-ui,sans-serif;display:flex;gap:16px;padding:12px}
#pic{flex:1;min-width:0}#pic img{width:100%;border-radius:8px;display:block}
#ctl{width:340px;flex:none}h3{margin:14px 0 6px;font-size:13px;color:#9fb0c3;text-transform:uppercase;letter-spacing:.05em}
label{display:block;margin:8px 0 2px}input[type=range]{width:100%}button{background:#2b7bbf;color:#fff;border:0;border-radius:6px;padding:7px 12px;margin:4px 6px 4px 0;cursor:pointer}
.v{float:right;color:#fff}.box{background:#1f242b;border-radius:8px;padding:8px 10px;margin:6px 0}.big{font-size:22px;font-weight:600}
code{display:block;background:#0e1013;padding:8px;border-radius:6px;word-break:break-all;color:#9fe0a8}small{color:#9fb0c3}
.bad{color:#ff8b7a}.ok{color:#8be0a0}
</style>
<div id=pic><img src="/stream" alt="live camera picture"></div>
<div id=ctl>
<h3>Focus</h3>
<div class=box><span class=big id=sharp>-</span> <small>sharpness (higher = sharper)</small><br><small>best so far: <b id=best>-</b></small> <button onclick="post({reset_best:1})">reset best</button></div>
<h3>Exposure and gain</h3>
<label>Exposure <span class=v id=expv></span></label><input id=exp type=range min=0 max=100 step=0.5>
<label>Gain <span class=v id=gainv></span></label><input id=gain type=range min=0 max=24 step=0.5>
<button onclick="post({auto:1})">Auto once</button> <small>sets exposure, gain and white balance once</small>
<div class=box>Picture rate <b id=fps>-</b> per second<br>Blown out <b id=hi>-</b> &nbsp; Black <b id=lo>-</b> <small>(share of the circle)</small><br>Brightness L* <b id=br>-</b></div>
<h3>Circle (region measured)</h3>
<label>Centre x <span class=v id=xv></span></label><input id=rx type=range min=0 max=1 step=0.01>
<label>Centre y <span class=v id=yv></span></label><input id=ry type=range min=0 max=1 step=0.01>
<label>Radius <span class=v id=rv></span></label><input id=rr type=range min=0.05 max=0.7 step=0.01>
<h3>Use these values</h3>
<code id=cmd></code><small>Add them to camera.py or run_all.py's camera. Exposure is in microseconds.</small>
</div>
<script>
const $=id=>document.getElementById(id), us=p=>Math.round(20*Math.pow(25000,p/100)), pc=u=>100*Math.log(u/20)/Math.log(25000);
let busy=0;function post(o){busy=Date.now();return fetch('/set',{method:'POST',body:JSON.stringify(o)})}
$('exp').oninput=e=>{$('expv').textContent=(us(+e.target.value)/1000).toFixed(1)+' ms';post({exposure_us:us(+e.target.value)})};
$('gain').oninput=e=>{$('gainv').textContent=e.target.value+' dB';post({gain_db:+e.target.value})};
for(const k of ['rx','ry','rr'])$(k).oninput=()=>{post({roi:[+$('rx').value,+$('ry').value,+$('rr').value]})};
async function tick(){const i=await (await fetch('/info')).json();
 $('sharp').textContent=i.sharp.toFixed(0);$('best').textContent=i.best.toFixed(0);$('fps').textContent=i.fps.toFixed(1);
 $('hi').textContent=(i.hi*100).toFixed(1)+'%';$('hi').className=i.hi>.05?'bad':'ok';$('lo').textContent=(i.lo*100).toFixed(1)+'%';$('lo').className=i.lo>.5?'bad':'ok';
 $('br').textContent=i.bright.toFixed(1);
 if(Date.now()-busy>1500){if(i.exposure_us){$('exp').value=pc(i.exposure_us);$('expv').textContent=(i.exposure_us/1000).toFixed(1)+' ms';$('gain').value=i.gain_db;$('gainv').textContent=i.gain_db.toFixed(1)+' dB';}
  $('rx').value=i.roi[0];$('ry').value=i.roi[1];$('rr').value=i.roi[2];$('xv').textContent=i.roi[0].toFixed(2);$('yv').textContent=i.roi[1].toFixed(2);$('rv').textContent=i.roi[2].toFixed(2);}
 $('cmd').textContent='--exposure-us '+Math.round(i.exposure_us||0)+' --gain '+(i.gain_db||0).toFixed(1)+' --roi '+i.roi.map(x=>x.toFixed(2)).join(',');}
setInterval(tick,500);tick();
</script>"""


class State:
    def __init__(self, roi, settings):
        self.lock = threading.Lock()
        self.jpg = None
        self.roi = list(roi)
        self.cmds = []
        self.info = {"sharp": 0.0, "best": 0.0, "fps": 0.0, "hi": 0.0, "lo": 0.0, "bright": 0.0, "roi": list(roi)}
        self.info.update(settings)


def serve(port, st):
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
                        j = st.jpg
                        if j:
                            self.wfile.write(b"--f\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(j) + j + b"\r\n")
                        time.sleep(0.1)
                except OSError:
                    return
            if self.path.startswith("/info"):
                with st.lock:
                    body = json.dumps(st.info).encode()
                ctype = "application/json"
            else:
                body, ctype = PAGE, "text/html"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                cmd = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                cmd = {}
            with st.lock:
                st.cmds.append(cmd)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default="gx")
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--roi", default="0.5,0.5,0.4")
    a = ap.parse_args()
    roi = [float(x) for x in a.roi.split(",")]
    src = cam.open_source(a.source, None)
    has_ctl = hasattr(src, "set_exposure")
    st = State(roi, src.settings() if has_ctl else {})
    serve(a.port, st)
    print("Tuning page: http://127.0.0.1:%d/   (Ctrl+C when done)" % a.port, flush=True)
    meter = cam.Meter(tuple(roi))
    best, frames, t0, last_info = 0.0, 0, time.time(), 0.0
    try:
        while True:
            with st.lock:
                cmds, st.cmds = st.cmds, []
            for c in cmds:
                if "reset_best" in c:
                    best = 0.0
                if "roi" in c:
                    roi = [float(x) for x in c["roi"]]
                    meter.roi, meter.mask = tuple(roi), None
                if has_ctl:
                    try:
                        if "exposure_us" in c:
                            src.set_exposure(c["exposure_us"])
                        if "gain_db" in c:
                            src.set_gain(c["gain_db"])
                        if c.get("auto"):
                            src.auto_once()
                    except Exception as e:                    # an out-of-range value must not stop the page
                        print("camera refused a setting:", e, flush=True)
            frame = src.read()
            if frame is None:
                time.sleep(0.05)
                continue
            frames += 1
            h, w = frame.shape[:2]
            small = cv2.resize(frame, (640, int(h * 640 / w)))
            sh, sw = small.shape[:2]
            grey = small if small.ndim == 2 else cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            mask = cam.roi_mask(small.shape, roi) > 0
            sharp = float(cv2.Laplacian(grey, cv2.CV_64F)[mask].var())
            best = max(best, sharp)
            view = small.copy() if small.ndim == 3 else cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
            cv2.circle(view, (int(roi[0] * sw), int(roi[1] * sh)), int(roi[2] * min(sh, sw)), (0, 200, 0), 2)
            ok, buf = cv2.imencode(".jpg", view, [cv2.IMWRITE_JPEG_QUALITY, 80])
            if ok:
                st.jpg = buf.tobytes()
            now = time.time()
            if now - last_info >= 0.4:
                last_info = now
                vals, _ = meter.measure(frame)
                info = {"sharp": sharp, "best": best, "fps": frames / max(now - t0, 1e-6), "hi": float(np.mean(grey[mask] >= 250)),
                        "lo": float(np.mean(grey[mask] <= 5)), "bright": vals["brightness_l"], "roi": roi}
                if has_ctl:
                    info.update(src.settings())
                with st.lock:
                    st.info.update(info)
                frames, t0 = 0, now
    except KeyboardInterrupt:
        print("\nLast values:", flush=True)
        i = st.info
        print("--exposure-us %d --gain %.1f --roi %s" % (i.get("exposure_us", 0), i.get("gain_db", 0), ",".join("%.2f" % x for x in roi)))
    finally:
        src.close()


if __name__ == "__main__":
    main()
