import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import price_model as pm  # noqa: E402


class RuleTests(unittest.TestCase):
    def test_big_players(self):
        self.assertEqual(pm.price_after(30.0, 40.0), 30.3)     # ppm 1.33
        self.assertEqual(pm.price_after(30.0, 28.0), 30.1)     # 0.93
        self.assertEqual(pm.price_after(30.0, 25.0), 29.9)     # 0.83
        self.assertEqual(pm.price_after(30.0, 10.0), 29.7)     # 0.33

    def test_small_players_move_twice_as_fast_in_three_steps(self):
        self.assertEqual(pm.price_after(10.0, 15.0), 10.6)
        self.assertEqual(pm.price_after(10.0, 10.0), 10.2)
        self.assertEqual(pm.price_after(10.0, 7.0), 9.8)
        self.assertEqual(pm.price_after(10.0, 3.0), 9.4)

    def test_class_boundary_and_thresholds_are_inclusive_upwards(self):
        self.assertEqual(pm.price_after(18.5, 18.5 * 1.2), 18.8)     # big class starts at 18.5, ppm 1.2 is the top step
        self.assertEqual(pm.price_after(18.4, 18.4 * 1.2), 19.0)     # small class
        self.assertEqual(pm.price_after(20.0, 20.0 * 0.6), 19.9)     # ppm 0.6 is already the second step

    def test_price_limits(self):
        self.assertEqual(pm.price_after(3.2, -10.0), 3.0)             # -0.6 would cross the floor
        self.assertEqual(pm.price_after(33.9, 100.0), 34.0)           # +0.3 would cross the cap
        self.assertEqual(pm.price_after(34.0, 100.0), 34.0)
        self.assertEqual(pm.price_after(3.0, -10.0), 3.0)

    def test_negative_points_lower_the_price(self):
        self.assertLess(pm.price_after(5.0, -20.0), 5.0)


class VerifyTests(unittest.TestCase):
    def test_verify_counts_exact_matches_and_lists_misses(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                for g, pts in ((1, 40), (2, 40), (3, 40), (4, 40)):
                    w.writerow(["a", 1, g, "Race", "Total", pts])
            prices = os.path.join(tmp, "prices.csv")
            with open(prices, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "old_value", "value"])
                w.writerow(["a", 1, 4, 30.0, 30.3])          # ppm 1.33 -> +0.3, matches
                w.writerow(["a", 1, 5, 30.3, 29.0])          # not what the rule says, a miss
                w.writerow(["a", 1, 2, 30.0, 30.0])          # only one race behind it, skipped
            res = pm.verify(events, prices)
        self.assertEqual(res["records"], 2)
        self.assertEqual(res["exact"], 1)
        self.assertEqual(res["misses"][0]["gameday"], 5)


class ExpectedChangeTests(unittest.TestCase):
    def test_certain_good_result_means_certain_rise(self):
        e, p = pm.expected_next_change(30.0, [40.0, 40.0], [40.0])
        self.assertAlmostEqual(e, 0.3)
        self.assertEqual(p, 1.0)

    def test_mixed_outcomes_average_the_change(self):
        e, p = pm.expected_next_change(10.0, [10.0, 10.0], [20.0, -20.0])
        # avg 13.3 -> ppm 1.33 -> +0.6 ; avg 0 -> ppm 0 -> -0.6
        self.assertAlmostEqual(e, 0.0)
        self.assertEqual(p, 0.5)

    def test_fewer_than_two_earlier_races(self):
        e, p = pm.expected_next_change(10.0, [], [12.0])
        self.assertAlmostEqual(e, 0.6)


if __name__ == "__main__":
    unittest.main()
