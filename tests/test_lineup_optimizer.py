import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import lineup_optimizer as lo  # noqa: E402


def row(kind, name, price, form, season=None, last5=None, races=20):
    season = form if season is None else season
    last5 = form if last5 is None else last5
    return {"type": kind, "name": name, "price": str(price), "races": str(races),
            "form": str(form), "season_mean": str(season), "last5": str(last5)}


ROWS = [
    row("driver", "Star", 20, 30), row("driver", "Mid", 12, 15), row("driver", "Good", 6, 10),
    row("driver", "Ok", 5, 4), row("driver", "Cheap", 3, 1), row("driver", "Bad", 3, -5),
    row("driver", "Pricey", 30, 12), row("driver", "Rookie", 2, 50, races=2),
    row("constructor", "TeamA", 30, 60), row("constructor", "TeamB", 20, 30), row("constructor", "TeamC", 10, 5),
]
LINEUP = {"drivers": ["Star", "Mid", "Ok", "Cheap", "Bad"], "constructors": ["TeamA", "TeamC"],
          "budget": 86.0, "free_transfers": 2, "transfer_penalty": 10, "max_transfers": 3, "min_races": 8}


def best(result, key="mean_gain"):
    return max(result["options"], key=lambda o: (o[key], o["min_gain"]))


class OptimizerTests(unittest.TestCase):
    def test_replaces_the_bad_driver_with_the_best_affordable_one(self):
        o = best(lo.optimize(ROWS, LINEUP))
        self.assertIn("Bad", o["out"])
        self.assertIn("Good", o["in"])
        self.assertTrue(all(g > 0 for g in o["gain_by_model"].values()))
        self.assertLessEqual(o["cost"], 86.0)

    def test_budget_is_respected_and_ineligible_players_are_not_picked(self):
        result = lo.optimize(ROWS, LINEUP)
        for o in result["options"]:
            self.assertLessEqual(o["cost"], 86.0 + 1e-9)
            self.assertNotIn("Rookie", o["in"])       # only 2 races, below min_races

    def test_transfers_beyond_the_free_ones_cost_points(self):
        lineup = dict(LINEUP, free_transfers=0)
        o = best(lo.optimize(ROWS, lineup))
        for oo in lo.optimize(ROWS, lineup)["options"]:
            if oo["transfers"] == 1:
                free_gain = [x for x in lo.optimize(ROWS, LINEUP)["options"]
                             if x["out"] == oo["out"] and x["in"] == oo["in"]][0]["mean_gain"]
                self.assertAlmostEqual(oo["mean_gain"], free_gain - 10, places=1)
        self.assertGreaterEqual(o["mean_gain"], 0)

    def test_adjustment_can_remove_a_recommendation(self):
        adjusted = lo.optimize(ROWS, LINEUP, [{"name": "Good", "delta": -30, "reason": "test"}])
        o = best(adjusted)
        self.assertNotIn("Good", o["in"])

    def test_boost_goes_to_the_highest_average_driver(self):
        self.assertEqual(lo.optimize(ROWS, LINEUP)["current"]["boost"], "Star")

    def test_no_transfer_option_has_zero_gain(self):
        zero = [o for o in lo.optimize(ROWS, LINEUP)["options"] if o["transfers"] == 0]
        self.assertEqual(len(zero), 1)
        self.assertEqual(zero[0]["mean_gain"], 0)


class TrimTests(unittest.TestCase):
    def test_trim_keeps_no_change_and_best_and_is_much_smaller(self):
        result = lo.optimize(ROWS, LINEUP)
        trimmed = lo.trim_options(result["options"], top=3)
        self.assertLess(len(trimmed), len(result["options"]))
        self.assertTrue(any(o["transfers"] == 0 for o in trimmed))
        best_mean = max(result["options"], key=lambda o: (o["mean_gain"], o["min_gain"]))
        self.assertIn((tuple(best_mean["out"]), tuple(best_mean["in"])),
                      {(tuple(o["out"]), tuple(o["in"])) for o in trimmed})


class GrowthInputsTests(unittest.TestCase):
    def test_no_file_or_no_season_means_no_growth_value(self):
        import json
        import tempfile
        self.assertEqual(lo.growth_inputs(None, [], None, {"budget": 100}), ({}, 0.0))
        self.assertEqual(lo.growth_inputs("/does/not/exist.json", [], None, {"budget": 100}), ({}, 0.0))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "web.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"players": [{"name": "A", "price_next": {"expected_change": 0.3}}]}, f)    # no season block
            self.assertEqual(lo.growth_inputs(path, [], None, {"budget": 100}), ({}, 0.0))

    def test_only_half_of_the_value_is_counted(self):
        import budget_model
        self.assertEqual(budget_model.DEFAULT_WEIGHT, 0.5)


class EarlySeasonTests(unittest.TestCase):
    def test_threshold_follows_the_races_played_at_the_start_of_a_season(self):
        meta = {"A": {"races": 3}, "B": {"races": 2}}
        self.assertEqual(lo.default_min_races(meta), 3)
        self.assertEqual(lo.default_min_races({"A": {"races": 22}}), 8)
        self.assertEqual(lo.default_min_races({}), 0)

    def test_there_are_options_after_three_races(self):
        rows = [dict(r, races="3") for r in ROWS]
        lineup = {k: v for k, v in LINEUP.items() if k != "min_races"}
        res = lo.optimize(rows, lineup)
        self.assertGreater(len(res["options"]), 1)

    def test_with_the_old_fixed_threshold_there_were_none(self):
        rows = [dict(r, races="3") for r in ROWS]
        res = lo.optimize(rows, dict(LINEUP, min_races=8))
        self.assertEqual(len(res["options"]), 1)                 # only "no change"


if __name__ == "__main__":
    unittest.main()
