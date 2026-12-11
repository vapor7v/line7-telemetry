"""One command for the whole set-up: dashboard server + STM32 bridge + camera, with everything also sent to Railway.

  python run_all.py --port COM7 --camera gx --railway https://your-app.up.railway.app

What it starts (each in its own process; Ctrl+C stops all of them):
  server   the dashboard on http://127.0.0.1:8000 (your laptop's copy; open it in the browser)
  bridge   reads JSON lines from the STM32 on --port and sends them to the local server AND to Railway
  camera   reads the camera and sends brightness and motion to the local server AND to Railway

Tokens are never typed on the command line or saved in a file: set them in the PowerShell window first.
  $env:INGEST_TOKEN = "token of your LOCAL server (leave out if the local server has none)"
  $env:MIRROR_TOKEN = "INGEST_TOKEN of the Railway app"

Leave a part out with  --port none  (no STM32)  or  --camera none  (no camera)  or  --railway "" (local only).
Camera choices are the --source values of camera/camera.py: gx, cv:0, folder:PATH, test.
This sends live readings to Railway. It does not redeploy the Railway app: new code reaches Railway only when it is
pushed to the GitHub repository that Railway builds from.
"""
import argparse
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def start(name, cmd, procs):
    p = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                         env=dict(os.environ, PYTHONUNBUFFERED="1"))
    procs.append((name, p))

    def pump():
        for line in p.stdout:
            print("[%s] %s" % (name, line.rstrip()), flush=True)
    threading.Thread(target=pump, daemon=True).start()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="none", help="STM32 serial port, e.g. COM7, or none")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--camera", default="none", help="gx, cv:0, folder:PATH, test, or none")
    ap.add_argument("--railway", default="", help="hosted dashboard address; everything is also sent there")
    ap.add_argument("--data", default="", help="data folder of the local server (default: data/)")
    ap.add_argument("--web-port", type=int, default=8000)
    a = ap.parse_args()
    local = "http://127.0.0.1:%d" % a.web_port
    py = sys.executable
    procs = []
    srv = [py, "server.py", "--port", str(a.web_port)] + (["--data", a.data] if a.data else [])
    start("server", srv, procs)
    time.sleep(2.0)
    mirror = ["--mirror", a.railway] if a.railway else []
    if a.port.lower() != "none":
        start("bridge", [py, "bridge/bridge.py", "json", "--port", a.port, "--baud", str(a.baud), "--server", local] + mirror, procs)
    if a.camera.lower() != "none":
        start("camera", [py, "camera/camera.py", "--source", a.camera, "--server", local] + mirror, procs)
    print("Dashboard: %s   Railway mirror: %s" % (local, a.railway or "off"), flush=True)
    try:
        while True:
            for name, p in procs:
                if p.poll() is not None:
                    print("[%s] stopped (exit %s); stopping the rest" % (name, p.returncode), flush=True)
                    raise KeyboardInterrupt
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for _, p in procs:
            if p.poll() is None:
                p.terminate()
        print("all stopped")


if __name__ == "__main__":
    main()
