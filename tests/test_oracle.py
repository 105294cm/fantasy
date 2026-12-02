import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import oracle as oc, season_sim as ss


class W(dict):
    pass


def tiny_world():
    w = {"oracle_ep": True, "active": {}, "totals": {}, "price": {}, "kind": {}, "skill": {}}
    return w


class SlopeTest(unittest.TestCase):
    def test_perfect_line(self):
        pairs = [(g, e, 1.5 * e) for g in (1, 2, 3) for e in (-2.0, 0.0, 2.0, 4.0)]
        s, se, n = oc.slope_through_zero_centered(pairs)
        self.assertAlmostEqual(s, 1.5, places=6)
        self.assertEqual(n, 12)

    def test_noise_free_has_zero_se(self):
        pairs = [(g, e, e) for g in (1, 2) for e in (1.0, 3.0, 5.0)]
        s, se, n = oc.slope_through_zero_centered(pairs)
        self.assertAlmostEqual(s, 1.0, places=6)
        self.assertAlmostEqual(se, 0.0, places=6)


class HooksExist(unittest.TestCase):
    def test_functions(self):
        for name in ("skill_pool", "price_pool", "ceiling", "ceilings", "model_picks",
                     "perfect_foresight_season", "chip_estimate", "history_pairs", "calibration_table"):
            self.assertTrue(callable(getattr(oc, name)), name)
        self.assertTrue(callable(ss.oracle_pool))


if __name__ == "__main__":
    unittest.main()
