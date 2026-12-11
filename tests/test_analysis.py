import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from analysis import DoseAnalyzer, PeakAnalyzer, analyze_run  # noqa: E402
from sample_data import generate  # noqa: E402
from xlsx import build_xlsx  # noqa: E402
import zipfile, io  # noqa: E402,E401


def series_from_rows(rows):
    s = {}
    for t, sensor, ch, v, q in rows:
        s.setdefault((sensor, ch), []).append((t, v))
    return s


CFG = {"fmoc": {"sensor": "fmoc_uv", "primary": "abs_365", "start_delta": 0.05, "end_frac": 0.05},
       "loadcells": {"loadcell_disp": {}}, "dose": {"settle_s": 2.0, "settle_tol": 3.0, "min_delta": 20.0,
                                                    "min_samples": 5}}


class PeakTests(unittest.TestCase):
    def test_sample_run_finds_all_peaks(self):
        peaks, _ = analyze_run(series_from_rows(generate()), CFG)
        self.assertEqual(len(peaks), 12)

    def test_width_is_close_to_truth(self):
        peaks, _ = analyze_run(series_from_rows(generate()), CFG)
        # cycle 1: sigma 4 s left, 6.8 s right -> FWHM = 2.355 * (4 + 6.8) / 2 = 12.7 s
        self.assertAlmostEqual(peaks[0]["fwhm_s"], 12.7, delta=1.0)

    def test_late_cycles_flagged_broadening_early_not(self):
        peaks, _ = analyze_run(series_from_rows(generate()), CFG)
        self.assertEqual([p for p in peaks[:7] if p["flags"]], [])
        self.assertIn("broadening", peaks[-1]["flags"])

    def test_single_spike_does_not_create_or_distort_peak(self):
        peaks, _ = analyze_run(series_from_rows(generate()), CFG)
        self.assertEqual(len(peaks), 12)
        self.assertLess(abs(peaks[2]["height"] - peaks[1]["height"]), 0.05)

    def test_flag_thresholds_come_from_config(self):
        strict = dict(CFG["fmoc"], broaden_ratio=1.01)
        loose = dict(CFG["fmoc"], broaden_ratio=3.0)
        s = series_from_rows(generate())
        flagged = lambda cfg: sum("broadening" in p["flags"] for p in analyze_run(s, dict(CFG, fmoc=cfg))[0])
        self.assertGreater(flagged(strict), flagged(loose))
        self.assertEqual(flagged(loose), 0)

    def _gauss(self, clip=None, dt=0.2):
        import math
        out = []
        for i in range(600):
            t = i * dt
            v = 0.02 + 1.0 * math.exp(-((t - 60) ** 2) / (2 * 4.0 ** 2))
            out.append((t, v if clip is None else min(v, clip)))
        return out

    def test_normal_peaks_not_marked_saturated(self):
        peaks, _ = analyze_run(series_from_rows(generate()), CFG)
        self.assertTrue(all("saturated" not in p["flags"] for p in peaks))

    def test_flat_top_marks_saturated(self):
        pk = PeakAnalyzer()
        for t, v in self._gauss(clip=0.6):
            pk.add(t, v)
        self.assertEqual(len(pk.peaks), 1)
        self.assertIn("saturated", pk.peaks[0]["flags"])

    def test_clean_gaussian_not_saturated(self):
        pk = PeakAnalyzer()
        for t, v in self._gauss():
            pk.add(t, v)
        self.assertEqual(len(pk.peaks), 1)
        self.assertNotIn("saturated", pk.peaks[0]["flags"])

    def test_explicit_limit_marks_saturated(self):
        pk = PeakAnalyzer(saturation=0.9)
        for t, v in self._gauss():
            pk.add(t, v)
        self.assertIn("saturated", pk.peaks[0]["flags"])
    def test_flat_signal_no_peaks(self):
        pk = PeakAnalyzer()
        out = []
        for i in range(400):
            out += pk.add(i * 0.25, 0.02)
        self.assertEqual(out, [])


class DoseTests(unittest.TestCase):
    def feed(self, vals, dt=0.2):
        d = DoseAnalyzer()
        ev = []
        for i, v in enumerate(vals):
            ev += d.add(i * dt, v)
        return ev

    def test_step_up_reported_once(self):
        vals = [100.0] * 30 + [100 + 10 * i for i in range(1, 31)] + [400.0] * 40
        ev = self.feed(vals)
        self.assertEqual(len(ev), 1)
        self.assertAlmostEqual(ev[0]["net"], 300.0, delta=1)
        self.assertEqual(ev[0]["kind"], "added")

    def test_noise_and_slow_drift_ignored(self):
        vals = [100.0 + (i % 3) * 0.7 + i * 0.01 for i in range(300)]
        self.assertEqual(self.feed(vals), [])

    def test_removal(self):
        ev = self.feed([500.0] * 30 + [200.0] * 40)
        self.assertEqual(ev[0]["kind"], "removed")


class ExportTests(unittest.TestCase):
    def test_xlsx_is_valid_zip_with_two_sheets(self):
        data = build_xlsx([("A", [["x", "y"], [1, 2.5]]), ("B", [["z"], ["a<b"]])])
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIn("xl/worksheets/sheet2.xml", z.namelist())
        self.assertIn("a&lt;b", z.read("xl/worksheets/sheet2.xml").decode())


class SampleCameraTest(unittest.TestCase):
    def test_sample_has_camera_channels(self):
        from sample_data import generate
        rows = [r for r in generate() if r[1] == "cam_vessel"]
        self.assertEqual({r[2] for r in rows}, {"brightness_l", "motion", "state", "bubbles"})
        mo = [r[3] for r in rows if r[2] == "motion"]
        self.assertTrue(all(0 <= v <= 100 for v in mo))
        self.assertTrue({r[3] for r in rows if r[2] == "state"} <= {0, 1, 2, 3, 4, 5})
        self.assertTrue({r[3] for r in rows if r[2] == "bubbles"} <= {0, 1})
        self.assertTrue(any(r[4] == "glare" for r in rows))        # the rejected-frame example is present


if __name__ == "__main__":
    unittest.main()
