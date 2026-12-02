import itertools
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import backtest as bt  # noqa: E402


def brute(drivers, cons, budget):
    best = None
    for d in itertools.combinations(drivers, 5):
        for c in itertools.combinations(cons, 2):
            cost = sum(drivers[i][0] for i in d) + sum(cons[i][0] for i in c)
            if cost > budget + 1e-9:
                continue
            boost = max(d, key=lambda i: drivers[i][1])
            score = sum(drivers[i][1] for i in d) + sum(cons[i][1] for i in c) + drivers[boost][1]
            if best is None or score > best:
                best = score
    return best


class LineupTests(unittest.TestCase):
    def test_dp_matches_brute_force(self):
        rng = random.Random(11)
        for trial in range(4):
            drivers = {f"d{i}": (round(rng.uniform(3, 30), 1), round(rng.uniform(-5, 40), 1)) for i in range(9)}
            cons = {f"c{i}": (round(rng.uniform(5, 34), 1), round(rng.uniform(-5, 70), 1)) for i in range(4)}
            for budget in (50, 90, 120, 160):
                res = bt.best_lineup(drivers, cons, budget)
                expected = brute(drivers, cons, budget)
                if expected is None:
                    self.assertIsNone(res)
                else:
                    self.assertAlmostEqual(res[0], expected, places=6)

    def test_result_respects_the_budget_and_shape(self):
        rng = random.Random(2)
        drivers = {f"d{i}": (round(rng.uniform(3, 30), 1), round(rng.uniform(-5, 40), 1)) for i in range(12)}
        cons = {f"c{i}": (round(rng.uniform(5, 34), 1), round(rng.uniform(-5, 70), 1)) for i in range(5)}
        score, d, c, boost = bt.best_lineup(drivers, cons, 110)
        self.assertEqual(len(set(d)), 5)
        self.assertEqual(len(set(c)), 2)
        self.assertIn(boost, d)
        self.assertLessEqual(sum(drivers[i][0] for i in d) + sum(cons[i][0] for i in c), 110 + 1e-9)

    def test_value_override_is_used(self):
        drivers = {f"d{i}": (5.0, 10.0 - i) for i in range(6)}
        cons = {"c0": (10.0, 1.0), "c1": (10.0, 2.0), "c2": (10.0, 3.0)}
        by_price = bt.best_lineup(drivers, cons, 100, value=lambda i: (drivers.get(i) or cons.get(i))[0] + (100 if i == "d5" else 0))
        self.assertIn("d5", by_price[1])

    def test_actual_points_double_the_boost_driver(self):
        self.assertEqual(bt.lineup_actual(["a", "b"], ["c"], "a", {"a": 10, "b": 5, "c": 20}), 45)
        self.assertEqual(bt.lineup_actual(["a"], [], "a", {}), 0)


class PredictionTests(unittest.TestCase):
    def test_no_look_ahead(self):
        by_g = {1: 10.0, 2: 12.0, 3: 8.0, 4: 11.0, 5: 500.0}
        a = bt.estimates_before(by_g, 5)
        by_g[5] = -500.0
        b = bt.estimates_before(by_g, 5)
        self.assertEqual(a, b)
        self.assertEqual(a["last1"], 11.0)

    def test_needs_enough_history(self):
        self.assertIsNone(bt.estimates_before({1: 1.0, 2: 2.0}, 3))

    def test_point_backtest_and_momentum_run(self):
        rng = random.Random(3)
        pts, skill = {}, {}
        for i in range(12):
            pid = f"d{i}"
            skill[pid] = 1
            pts[pid] = {g: i * 3 + rng.gauss(0, 5) for g in range(1, 15)}
        pb = bt.point_backtest(pts, skill, 6, 14)
        self.assertGreater(pb["drivers"]["blend"]["corr"], 0.5)
        self.assertLess(pb["drivers"]["blend"]["mae"], pb["drivers"]["last1"]["mae"])
        mom = bt.momentum_check(pts, skill, 6, 14)
        self.assertEqual(set(mom), {"corr", "n"})

    def test_price_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "prices.csv")
            with open(path, "w", encoding="utf-8") as f:
                f.write("player_id,gameday_id,old_value,value\n7,3,12.5,12.9\n7,4,12.9,13.0\nx,y,,\n")
            prices = bt.load_prices(path)
        # the price used to pick the lineup of gameday 3 is its `value` (after the change of race 2), not old_value
        self.assertEqual(prices[("7", 3)], 12.9)
        self.assertEqual(prices[("7", 4)], 13.0)
        self.assertEqual(len(prices), 2)


if __name__ == "__main__":
    unittest.main()
