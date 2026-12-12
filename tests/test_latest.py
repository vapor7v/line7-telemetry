import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402
from store import Store  # noqa: E402


class LatestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        server.store = Store(Path(self.tmp) / "t.db")
        self.hub = server.Hub(server.store)

    def tearDown(self):
        server.store.flush()

    def test_every_expected_reading_is_listed_even_before_data(self):
        rows = self.hub.latest_view()["readings"]
        self.assertEqual([r["channel"] for r in rows], ["abs_365", "abs_460", "cell_temp", "weight_raw", "weight_raw"])
        self.assertTrue(all(r["value"] is None and r["age_s"] is None for r in rows))

    def test_newest_raw_value_is_returned_unscaled(self):
        self.hub.ingest([{"sensor": "loadcell_disp", "channel": "weight_raw", "value": 54},
                         {"sensor": "loadcell_disp", "channel": "weight_raw", "value": 56},
                         {"sensor": "fmoc_uv", "channel": "abs_365", "value": 0.165}])
        rows = {(r["sensor"], r["channel"]): r for r in self.hub.latest_view()["readings"]}
        self.assertEqual(rows[("loadcell_disp", "weight_raw")]["value"], 56.0)
        self.assertEqual(rows[("loadcell_disp", "weight_raw")]["unit"], "raw")
        self.assertEqual(rows[("fmoc_uv", "abs_365")]["value"], 0.165)
        self.assertIsNone(rows[("loadcell_arm", "weight_raw")]["value"])

    def test_bad_quality_is_reported_not_hidden(self):
        self.hub.ingest([{"sensor": "loadcell_arm", "channel": "weight_raw", "value": 0, "quality": "sensor_error"}])
        rows = {(r["sensor"], r["channel"]): r for r in self.hub.latest_view()["readings"]}
        self.assertEqual(rows[("loadcell_arm", "weight_raw")]["quality"], "sensor_error")

    def test_cors_origins_are_only_his_app(self):
        self.assertEqual(sorted(server.CFG["cors_origins"]), ["http://127.0.0.1:8020", "http://localhost:8020"])


if __name__ == "__main__":
    unittest.main()
