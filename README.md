# LINE 7 Telemetry

A small web app that shows live and recorded readings from two sensors: the load cells and the Fmoc-UV detector.
Standard library Python only (3.9 or newer); no packages to install for the server.

## Run it on your computer

```powershell
python server.py --port 8000
```

Open http://localhost:8000. With no real data yet it opens a generated **sample run** so every chart and table has
something to show; the page says so. Real runs appear as soon as the bridge sends data.

## What you see
- **Fmoc-UV**: 365 nm and 460 nm absorbance over time, each deprotection peak shaded and numbered, and a table with
  height, area, width at half height and time back to baseline. A cycle is flagged when its peak is wider than the first
  three cycles (a sign of aggregation) or its area is well below them. The thresholds are in `config.json`.
  Three views: **Trace** (the signal over time), **Peaks overlaid** (every cycle's peak lined up at its start with the
  baseline removed, so broadening and shrinking are visible at once), and **Across cycles** (width, area or height
  against cycle number, with the first-cycles reference and the flag limit drawn as dashed lines).
- **Load cell**: weight over time for the dispenser and arm load cells, and a table of each time the weight settled at a
  new value, with fill time (5% to 95% of the change) and average rate for each addition. A second view, **Dose
  curves**, overlays every dose as weight added against time since the rise began.
- **Live or replay**: a run in progress updates live. Any finished run (and the sample) can be replayed with play,
  speed and a position slider. Replay runs in your browser, so it never disturbs anyone else watching.
- **Download**: Fmoc-UV CSV, load cell CSV, or one Excel file with both on separate sheets.

## Send real data
1. STM32 prints JSON lines (see `stm32/README.md`).
2. On the computer the STM32 is plugged into:
```powershell
pip install pyserial
python bridge/bridge.py list
python bridge/bridge.py json --port COM7 --baud 115200 --server http://localhost:8000
```
A run starts with the first reading and ends 60 seconds after the last one. The only simulated data in the app is the
labelled sample run; there is no fake live feed.

## Capture the Fmoc-UV protocol
Connect the detector through a USB-RS232 adapter and run `python bridge/bridge.py scan --port COM5`, then
`python bridge/bridge.py log --port COM5 --baud 9600 --out fmoc_capture.log` while a deprotection peak passes.

## Put it online (Railway)
1. Create a Railway project from this folder (the `Procfile` starts the server).
2. Add a **volume** mounted at `/data` and set variables `DATA_DIR=/data` and `INGEST_TOKEN=<long random text>`.
3. Open the generated domain: the dashboard is viewable by anyone with the link.
4. Point the bridge at it: `--server https://<your-app>.up.railway.app --token <the token>`.

Anyone with the link can view runs and download data. Only a sender with the token can add data.
The first start seeds the sample run into an empty database.

## Tests
```powershell
python -m unittest -v tests.test_analysis
```

## Files
`server.py` web server and live stream, `analysis.py` peak and weight-change analysis, `store.py` SQLite storage,
`xlsx.py` Excel writer, `sample_data.py` generated sample run, `config.json` sensors and thresholds, `web/` the page,
`bridge/` serial tools, `stm32/` microcontroller code.

## Limits to know
- The Fmoc-UV serial protocol is not decoded yet, so no real Fmoc data flows until it is.
- Load cell weight is shown as the raw register times 0.1 in grams; the unit is not confirmed.
- Absorbance is labelled AU until the detector's real output unit is confirmed.
- Peak thresholds (`start_delta`, `end_frac`) were set on generated data and need tuning on real traces.
