import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)
from analysis import analyze_conductivity, PeakAnalyzer  # noqa: E402
from conductivity import ma_to_value, quality_of, sample_from_ma, value_to_ma  # noqa: E402
from sample_data import generate  # noqa: E402

CFG = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
SPAN = CFG["conductivity"]["loop"]["conductivity"]


def series_from_rows(rows):
    s = {}
    for t, sensor, ch, v, q in rows:
        if q == "ok":
            s.setdefault((sensor, ch), []).append((t, v))
    return s


class ScalingTests(unittest.TestCase):
    def test_ends_and_middle_of_the_loop(self):
        self.assertAlmostEqual(ma_to_value(4.0, SPAN), 0.0)
        self.assertAlmostEqual(ma_to_value(20.0, SPAN), 500.0)
        self.assertAlmostEqual(ma_to_value(12.0, SPAN), 250.0)

    def test_round_trip(self):
        for v in (0.0, 3.0, 57.5, 180.0, 499.0):
            self.assertAlmostEqual(ma_to_value(value_to_ma(v, SPAN), SPAN), v, places=6)

    def test_alarm_and_broken_loop_are_not_measurements(self):
        for ma in (0.0, 3.6):
            self.assertEqual(quality_of(ma), "sensor_error")
        self.assertEqual(quality_of(22.0), "out_of_range")
        self.assertEqual(quality_of(4.0), "ok")
        s = sample_from_ma(22.0, "conductivity", CFG)
        self.assertEqual((s["quality"], s["value"]), ("out_of_range", 0.0))
        self.assertEqual(s["sensor"], CFG["conductivity"]["sensor"])

    def test_temperature_span_is_separate(self):
        s = sample_from_ma(8.0, "cond_temp", CFG)       # 25 % of 0-100 degC
        self.assertAlmostEqual(s["value"], 25.0)


class SampleConductivityTests(unittest.TestCase):
    def setUp(self):
        self.rows = generate()
        self.cond = [r for r in self.rows if r[1] == CFG["conductivity"]["sensor"]]

    def test_channels_and_ranges(self):
        self.assertEqual({r[2] for r in self.cond}, set(CFG["conductivity"]["channels"]))
        good = [r for r in self.cond if r[4] == "ok" and r[2] == "conductivity"]
        self.assertTrue(all(0 < r[3] < CFG["conductivity"]["loop"]["conductivity"]["range"][1] for r in good))
        self.assertTrue(all(10 < r[3] < 40 for r in self.cond if r[4] == "ok" and r[2] == "cond_temp"))

    def test_has_a_sensor_error_gap(self):
        self.assertTrue(any(r[4] == "sensor_error" for r in self.cond))

    def test_two_rises_per_cycle(self):
        ev = analyze_conductivity(series_from_rows(self.rows), CFG)
        self.assertEqual(len(ev), 24)
        self.assertTrue(all(e["complete"] and e["flags"] == [] for e in ev))

    def test_deprotection_rise_follows_the_uv_peak_by_the_tubing_delay(self):
        ev = analyze_conductivity(series_from_rows(self.rows), CFG)
        uv = [r for r in self.rows if r[1] == "fmoc_uv" and r[2] == "abs_365" and r[0] < 100]
        t_uv = max(uv, key=lambda r: r[3])[0]
        self.assertAlmostEqual(ev[0]["t_peak"] - t_uv, CFG["conductivity"]["uv_delay_s"], delta=1.5)

    def test_rises_use_the_values_from_config(self):
        strict = dict(CFG, conductivity=dict(CFG["conductivity"], start_delta=100.0))
        ev = analyze_conductivity(series_from_rows(self.rows), strict)
        self.assertEqual(len(ev), 12)                   # only the coupling-like plateaus are tall enough


class RearmTests(unittest.TestCase):
    def test_a_long_tail_after_a_big_rise_is_not_a_new_rise(self):
        import math
        rows = [(i * 0.5, 3.0 + (180 * math.exp(-(i * 0.5 - 20) / 6) if i * 0.5 >= 20 else 0.0)) for i in range(400)]
        plain, rearm = PeakAnalyzer(start_delta=5.0, end_frac=0.1), PeakAnalyzer(start_delta=5.0, end_frac=0.1, rearm=True)
        got = [[p for t, v in rows for p in a.add(t, v)] for a in (plain, rearm)]
        self.assertEqual(len(got[1]), 1)
        self.assertGreaterEqual(len(got[0]), 1)


class ConfigTests(unittest.TestCase):
    def test_every_channel_has_a_loop_scaling(self):
        c = CFG["conductivity"]
        self.assertEqual(set(c["channels"]), set(c["loop"]))
        for span in c["loop"].values():
            self.assertLess(span["range"][0], span["range"][1])


if __name__ == "__main__":
    unittest.main()
