import os
import sys
import unittest

try:
    import numpy as np
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "camera"))
    import camera as cam
except ImportError:                                   # opencv or numpy not installed: these tests are skipped
    cam = None


@unittest.skipIf(cam is None, "needs opencv-python-headless and numpy")
class MeterTest(unittest.TestCase):
    def frame(self, v):
        return np.full((100, 100, 3), v, np.uint8)

    def test_brightness_and_motion(self):
        m = cam.Meter((0.5, 0.5, 0.4))
        a, q = m.measure(self.frame(100))
        self.assertEqual(q, "ok")
        self.assertNotIn("motion", a)                  # no previous frame yet
        b, _ = m.measure(self.frame(100))
        self.assertEqual(b["motion"], 0.0)
        c, _ = m.measure(self.frame(180))
        self.assertEqual(c["motion"], 100.0)
        self.assertGreater(c["brightness_l"], a["brightness_l"])

    def test_glare_is_flagged(self):
        _, q = cam.Meter((0.5, 0.5, 0.4)).measure(self.frame(255))
        self.assertEqual(q, "glare")


if __name__ == "__main__":
    unittest.main()
