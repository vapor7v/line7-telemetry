"""Simulated conductivity transmitter, to try the dashboard panel before the real sensor is connected.

  python sim_conductivity.py --server http://127.0.0.1:8000          one generated run, in real time
  python sim_conductivity.py --server http://127.0.0.1:8000 --speed 10   ten times faster

It makes the same invented readings as the sample run, turns them into the 4-20 mA currents the transmitter would
output, then back into readings through the same conversion the real input will use (conductivity.py). Nothing in it is
measured. It starts a live run on the server, which ends by itself 60 s after the last reading.
"""
import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "bridge"))
from bridge import Poster  # noqa: E402
from conductivity import sample_from_ma, value_to_ma  # noqa: E402
from sample_data import _conductivity  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--speed", type=float, default=1.0, help="1 = real time, 10 = ten times faster")
    ap.add_argument("--cycles", type=int, default=3)
    ap.add_argument("--token", default=os.environ.get("INGEST_TOKEN", ""))
    a = ap.parse_args()
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    loop = cfg["conductivity"]["loop"]
    rows = _conductivity(random.Random(1), a.cycles, 100.0, a.cycles * 100.0)
    poster = Poster(a.server, a.token)
    print("Simulated conductivity -> %s, %d cycles, speed %gx (Ctrl+C to stop)" % (a.server, a.cycles, a.speed))
    t0, i = time.time(), 0
    try:
        while i < len(rows):
            due, batch = (time.time() - t0) * a.speed, []
            while i < len(rows) and rows[i][0] <= due:
                _, _, ch, v, q = rows[i]
                ma = 0.0 if q != "ok" else value_to_ma(v, loop[ch])        # a sensor error is a dead loop: 0 mA
                batch.append(sample_from_ma(ma, ch, cfg))
                i += 1
            if batch:
                poster.send(batch)
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    print("done")


if __name__ == "__main__":
    main()
