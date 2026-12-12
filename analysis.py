"""Analysis for the two sensors. Plain statistics, no trained models.

PeakAnalyzer  Fmoc-UV: finds each deprotection peak and measures height, area, width (FWHM)
              and time to return to baseline. Flags cycles whose peak is wider than the
              first three cycles (a standard sign of on-resin aggregation) or much smaller.
DoseAnalyzer  Load cell: reports each time the weight settles at a new value, and how much it
              changed (a dose, when the weight goes up).

Both work one sample at a time, so the same code runs live and when a stored run is opened.
"""
import math
import statistics
from collections import deque


def _median3(a, b, c):
    return sorted((a, b, c))[1]


class PeakAnalyzer:
    def __init__(self, start_delta=0.05, end_frac=0.05, max_peak_s=600.0,
                 broaden_ratio=1.2, area_ratio=0.5, ref_cycles=3,
                 saturation=None, flat_samples=8, flat_tol=0.003, rearm=False):
        self.saturation = saturation        # detector limit in signal units, None = unknown
        self.flat_samples = flat_samples    # this many samples in a row at the top = flat-topped peak
        self.flat_tol = flat_tol
        self.start_delta = start_delta      # rise above baseline that starts a peak (signal units)
        self.end_frac = end_frac            # peak ends when it falls to this fraction of its height
        self.max_peak_s = max_peak_s
        self.broaden_ratio = broaden_ratio
        self.area_ratio = area_ratio
        self.ref_cycles = ref_cycles
        self.rearm = rearm                  # after a peak ends, wait until the signal is back below the start level before looking for the next
        self._armed = True
        self.peaks = []
        self._raw = deque(maxlen=3)         # last raw samples, for the median-of-3 spike filter
        self._warm = []
        self.baseline = None
        self._buf = None                    # samples of the peak in progress
        self._b0 = 0.0

    @property
    def in_peak(self):
        return self._buf is not None

    def add(self, t, v):
        """Add one sample. Returns a list with the peak that just finished, if any."""
        self._raw.append((t, v))
        if len(self._raw) < 3:
            return []
        (_, a), (tm, b), (_, c) = self._raw
        return self._push(tm, _median3(a, b, c))

    def _push(self, t, v):
        if self.baseline is None:
            self._warm.append(v)
            if len(self._warm) >= 8:
                self.baseline = statistics.median(self._warm)
            return []
        if self._buf is None:
            if not self._armed:
                if v - self.baseline < self.start_delta:
                    self._armed = True
                return []
            if v - self.baseline >= self.start_delta:
                self._b0 = self.baseline
                self._buf = [(t, v)]
            else:
                self.baseline += 0.02 * (v - self.baseline)
            return []
        self._buf.append((t, v))
        height = max(x for _, x in self._buf) - self._b0
        t_peak = max(self._buf, key=lambda p: p[1])[0]
        back = (v - self._b0) <= self.end_frac * height and t > t_peak
        too_long = (t - self._buf[0][0]) >= self.max_peak_s
        if back or too_long:
            peak = self._finish(complete=back)
            self._buf = None
            if self.rearm:
                self._armed = False
            return [peak] if peak else []
        return []

    def _finish(self, complete):
        buf, b0 = self._buf, self._b0
        h = [(t, v - b0) for t, v in buf]
        hmax = max(x for _, x in h)
        if len(h) < 3 or hmax <= 0:
            return None
        t_peak = max(h, key=lambda p: p[1])[0]
        area = sum((h[i + 1][0] - h[i][0]) * (h[i + 1][1] + h[i][1]) / 2 for i in range(len(h) - 1))
        half = hmax / 2
        left = right = None
        for i in range(1, len(h)):
            (t0, y0), (t1, y1) = h[i - 1], h[i]
            if left is None and y0 < half <= y1:
                left = t0 + (half - y0) / (y1 - y0) * (t1 - t0)
            if t1 >= t_peak and y0 >= half > y1:
                right = t0 + (y0 - half) / (y0 - y1) * (t1 - t0)
        fwhm = (right - left) if (left is not None and right is not None) else None
        peak = {
            "n": len(self.peaks) + 1,
            "t_start": round(h[0][0], 2), "t_peak": round(t_peak, 2), "t_end": round(h[-1][0], 2),
            "height": round(hmax, 4), "area": round(area, 4),
            "fwhm_s": None if fwhm is None else round(fwhm, 2),
            "recovery_s": round(h[-1][0] - t_peak, 2),
            "baseline": round(b0, 4),
            "complete": bool(complete),
            "flags": [],
        }
        if self._saturated(buf):
            peak["flags"].append("saturated")
        self.peaks.append(peak)
        self._annotate(peak)
        return peak

    def _saturated(self, buf):
        """True if the peak touches the detector limit, or its top is flat (a flat top is the usual
        sign of a saturated detector: width and height then understate the real peak)."""
        vals = [v for _, v in buf]
        top = max(vals)
        if self.saturation is not None and top >= self.saturation:
            return True
        run = best = 0
        for v in vals:
            run = run + 1 if top - v <= self.flat_tol else 0
            best = max(best, run)
        return best >= self.flat_samples

    def _annotate(self, peak):
        ref = self.peaks[:self.ref_cycles]
        if peak["n"] <= self.ref_cycles or len(ref) < self.ref_cycles:
            return
        widths = [p["fwhm_s"] for p in ref if p["fwhm_s"]]
        areas = [p["area"] for p in ref]
        if widths and peak["fwhm_s"] and peak["fwhm_s"] > self.broaden_ratio * statistics.median(widths):
            peak["flags"].append("broadening")
        if areas and peak["area"] < self.area_ratio * statistics.median(areas):
            peak["flags"].append("low_area")
        if not peak["complete"]:
            peak["flags"].append("no_return_to_baseline")


class DoseAnalyzer:
    """Reports each new settled weight. Units are whatever the sensor sends (raw counts)."""

    def __init__(self, settle_s=2.0, settle_tol=3.0, min_delta=20.0, min_samples=5):
        self.settle_s = settle_s
        self.settle_tol = settle_tol        # max spread inside the settle window
        self.min_delta = min_delta          # smallest change that counts as an event
        self.min_samples = min_samples
        self.win = deque()
        self.base = None
        self.events = []

    def add(self, t, v):
        self.win.append((t, v))
        while self.win and t - self.win[0][0] > self.settle_s:
            self.win.popleft()
        if len(self.win) < self.min_samples or t - self.win[0][0] < self.settle_s * 0.75:
            return []
        vals = [x for _, x in self.win]
        if max(vals) - min(vals) > self.settle_tol:
            return []
        settled = statistics.median(vals)
        if self.base is None:
            self.base = settled
            return []
        delta = settled - self.base
        if abs(delta) >= self.min_delta:
            ev = {"n": len(self.events) + 1, "t": round(t, 2), "from": round(self.base, 2),
                  "to": round(settled, 2), "net": round(delta, 2),
                  "kind": "added" if delta > 0 else "removed"}
            self.events.append(ev)
            self.base = settled
            return [ev]
        self.base = settled
        return []


def conductivity_analyzer(cfg):
    """Finds each rise of the conductivity above its baseline (height, area, width, time back to baseline).
    No flags: what a rise means for the process is not validated yet, so nothing is judged."""
    c = cfg.get("conductivity", {})
    return PeakAnalyzer(start_delta=c.get("start_delta", 5.0), end_frac=c.get("end_frac", 0.1),
                        ref_cycles=10 ** 9, flat_samples=10 ** 9, rearm=True)


def analyze_conductivity(series, cfg):
    """series: {(sensor, channel): [(t, v), ...]} -> list of rises."""
    c = cfg.get("conductivity")
    if not c:
        return []
    pk = conductivity_analyzer(cfg)
    for t, v in series.get((c["sensor"], c["primary"]), []):
        pk.add(t, v)
    return pk.peaks


def analyze_run(series, cfg):
    """series: {(sensor, channel): [(t, v), ...]} -> (peaks, doses_by_sensor)."""
    f = cfg.get("fmoc", {})
    pk = PeakAnalyzer(start_delta=f.get("start_delta", 0.05), end_frac=f.get("end_frac", 0.05),
                      broaden_ratio=f.get("broaden_ratio", 1.2), area_ratio=f.get("area_ratio", 0.5),
                      ref_cycles=f.get("ref_cycles", 3), saturation=f.get("saturation_au"),
                      flat_samples=f.get("flat_top_samples", 8))
    for t, v in series.get((f.get("sensor", "fmoc_uv"), f.get("primary", "abs_365")), []):
        pk.add(t, v)
    doses = {}
    for sensor in cfg.get("loadcells", {}):
        d = DoseAnalyzer(**cfg.get("dose", {}))
        for t, v in series.get((sensor, "weight_raw"), []):
            d.add(t, v)
        doses[sensor] = d.events
    return pk.peaks, doses
