"""Builds a static copy of the dashboard (no server needed) for publishing as a plain web page.

It holds the generated sample run only: charts, views and replay work in the browser, but there is no
live data and no downloads. Output goes to ./static (or the folder given as the first argument).

  python make_static.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import server  # noqa: E402
from store import Store  # noqa: E402


def main():
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "static"
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)

    tmp = tempfile.mkdtemp()
    store = Store(Path(tmp) / "t.db")
    server.store = store
    server.hub = SimpleNamespace(run=None)
    server.seed_sample(store)

    cfg = server.CFG
    (out / "data" / "config.json").write_text(json.dumps({"title": cfg["title"], "fmoc": cfg["fmoc"],
                                                          "loadcells": cfg["loadcells"], "camera": cfg["camera"], "conductivity": cfg["conductivity"], "live": None,
                                                          "health": {}}), encoding="utf-8")
    runs = store.runs()
    for r in runs:
        r["live"] = False
    (out / "data" / "runs.json").write_text(json.dumps(runs), encoding="utf-8")
    for r in runs:
        d = server.run_data(store, r["run_id"])
        (out / "data" / ("run-%s.json" % r["run_id"])).write_text(json.dumps(d, separators=(",", ":")), encoding="utf-8")

    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    html = html.replace('<script src="/app.js"></script>', '<script>window.LINE7_STATIC = true;</script>\n<script src="app.js"></script>')
    html = html.replace('href="/style.css"', 'href="style.css"')
    (out / "index.html").write_text(html, encoding="utf-8")
    shutil.copy(ROOT / "web" / "app.js", out / "app.js")
    shutil.copy(ROOT / "web" / "style.css", out / "style.css")
    store.flush()
    print("static copy written to", out)
    for p in sorted(out.rglob("*")):
        if p.is_file():
            print("  %-28s %8d bytes" % (p.relative_to(out), p.stat().st_size))


if __name__ == "__main__":
    main()
