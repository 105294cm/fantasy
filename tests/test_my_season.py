import csv
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import my_season as ms  # noqa: E402

NAMES = {"A": "1", "B": "2", "C": "3", "D": "4", "E": "5", "F": "6", "G": "7", "X": "20", "Y": "21", "Z": "22"}


def make_season(gamedays, totals=None, positive=None, race=None, prices=None, g_max=None):
    cfg = {"start_budget": 100.0, "gamedays": {str(g): e for g, e in gamedays.items()}}
    prices = prices or {}
    for g in range(1, (g_max or len(gamedays)) + 2):
        for n, pid in NAMES.items():
            prices.setdefault((pid, g), 10.0)
    return ms.Season(cfg, NAMES, prices, (totals or {}, positive or {}, race or {}))


def lineup(drivers, constructors, boost, **extra):
    return dict({"drivers": drivers, "constructors": constructors, "boost": boost}, **extra)


class LoadTests(unittest.TestCase):
    def test_a_driver_who_exists_twice_is_found_by_name_and_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "p.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"Data": {"Value": [{"PlayerId": 114, "FUllName": "Liam Lawson"}, {"PlayerId": 116, "FUllName": "Liam Lawson"},
                                              {"PlayerId": 5, "FUllName": "Kimi Antonelli"}]}}, f)
            ids = ms.load_ids(path)
        self.assertEqual(ids["Liam Lawson 114"], "114")
        self.assertEqual(ids["Liam Lawson 116"], "116")
        self.assertEqual(ids["Kimi Antonelli"], "5")

    def test_item_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "e.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                for row in (["1", 1, 3, "Race", "Total", 12], ["1", 1, 3, "Race", "Race Position", 25], ["1", 1, 3, "Race", "Race not classified", -13],
                            ["1", 1, 3, "Qualifying", "Total", 5], ["1", 1, 3, "Qualifying", "Qualifying Position", 5]):
                    w.writerow(row)
            total, positive, race = ms.item_tables(path)
        self.assertEqual(total[("1", 3)], 17.0)
        self.assertEqual(positive[("1", 3)], 30.0)           # only the positive items
        self.assertEqual(race[("1", 3)], 12.0)


class BudgetTests(unittest.TestCase):
    def test_cash_path_and_the_return_after_limitless(self):
        prices = {(p, g): 10.0 for p in NAMES.values() for g in range(1, 6)}
        for g in range(2, 6):
            prices[("1", g)] = 10.0 + g            # player A rises every race
        season = make_season({
            1: lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A"),
            2: lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A", chip="limitless"),
            3: lineup(["A", "B", "C", "D", "F"], ["X", "Y"], "A"),
        }, prices=prices, g_max=3)
        path, final = season.budget_path()
        self.assertAlmostEqual(path[1]["cash"], 100.0 - 7 * 10.0)                     # seven players at 10M
        self.assertIsNone(path[2]["cash"])                                            # no cap in the Limitless race
        # after Limitless the team and the cash of race 1 are back
        self.assertAlmostEqual(path[3]["budget"], path[1]["cash"] + sum(prices[(p, 3)] for p in season.team(1)))
        self.assertIsNotNone(final)

    def test_final_fix_returns_to_the_original_team(self):
        season = make_season({
            1: lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A", chip="final_fix", final_fix_swap={"out": "E", "in": "F"}),
            2: lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A"),
        }, g_max=2)
        self.assertEqual(season.held_after(1), season.team(1))
        self.assertEqual(season.transfers()[2]["k"], 0)


class TransferTests(unittest.TestCase):
    def test_free_transfers_are_banked_and_extra_ones_cost_ten(self):
        base = ["A", "B", "C", "D", "E"]
        season = make_season({
            1: lineup(base, ["X", "Y"], "A"),
            2: lineup(["A", "B", "C", "D", "F"], ["X", "Y"], "A"),                    # 1 change of 2 free: one is left over
            3: lineup(["G", "B", "C", "D", "F"], ["X", "Z"], "B"),                    # 3 free now: 2 changes
            4: lineup(["G", "A", "E", "D", "F"], ["X", "Z"], "G"),                    # 2 free (nothing was left): 2 changes
            5: lineup(["B", "C", "E", "D", "F"], ["X", "Y"], "B"),                    # 3 changes on 3 free (one was left? no): see asserts
        }, g_max=5)
        t = season.transfers()
        self.assertEqual((t[2]["k"], t[2]["free"], t[2]["penalty"]), (1, 2, 0.0))
        self.assertEqual((t[3]["k"], t[3]["free"], t[3]["penalty"]), (2, 3, 0.0))
        self.assertEqual(t[4]["free"], 3)                                             # race 3 used 2 of 3: one left, so three again
        self.assertEqual(t[4]["k"], 2)
        self.assertGreaterEqual(t[5]["k"], 3)
        self.assertEqual(t[5]["penalty"], 10.0 * max(0, t[5]["k"] - t[5]["free"]))

    def test_an_extra_transfer_costs_ten_points(self):
        season = make_season({
            1: lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A"),
            2: lineup(["F", "G", "C", "D", "E"], ["Z", "Y"], "F"),                    # 3 changes on 2 free
        }, g_max=2)
        self.assertEqual(season.transfers()[2]["penalty"], 10.0)

    def test_wildcard_and_limitless_are_free_and_reset_the_free_transfers(self):
        season = make_season({
            1: lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A"),
            2: lineup(["F", "G", "C", "B", "E"], ["Z", "Y"], "F", chip="wildcard"),
            3: lineup(["F", "G", "A", "B", "E"], ["Z", "Y"], "F"),
        }, g_max=3)
        t = season.transfers()
        self.assertEqual(t[2]["penalty"], 0.0)
        self.assertIsNone(t[2]["free"])
        self.assertEqual(t[3]["free"], 2)


class PointsTests(unittest.TestCase):
    def setUp(self):
        self.totals = {(NAMES[n], 1): v for n, v in {"A": 40, "B": 20, "C": 10, "D": 5, "E": -10, "X": 60, "Y": 30}.items()}
        self.positive = {(NAMES[n], 1): v for n, v in {"A": 40, "B": 20, "C": 12, "D": 8, "E": 0, "X": 70, "Y": 30}.items()}
        self.race = {(NAMES[n], 1): v for n, v in {"A": 30, "B": 15, "C": 8, "D": 4, "E": -10, "F": 9}.items()}

    def season(self, entry):
        return make_season({1: entry}, self.totals, self.positive, self.race, g_max=1)

    def test_normal_race_with_the_boost(self):
        pts, penalty, _ = self.season(lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "B")).actual_points(1)
        self.assertEqual(pts, 40 + 20 + 10 + 5 - 10 + 60 + 30 + 20)
        self.assertEqual(penalty, 0.0)

    def test_x3_boost_gives_the_triple_driver_three_times_and_the_other_two_times(self):
        e = lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "B", chip="x3_boost", triple="A")
        pts, _, _ = self.season(e).actual_points(1)
        self.assertEqual(pts, (40 + 20 + 10 + 5 - 10 + 60 + 30) + 20 + 2 * 40)

    def test_autopilot_boosts_the_best_driver(self):
        e = lineup(["A", "B", "C", "D", "E"], ["X", "Y"], None, chip="autopilot")
        pts, _, _ = self.season(e).actual_points(1)
        self.assertEqual(pts, (40 + 20 + 10 + 5 - 10 + 60 + 30) + 40)

    def test_no_negative_keeps_the_positive_items_only(self):
        e = lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A", chip="no_negative")
        pts, _, _ = self.season(e).actual_points(1)
        self.assertEqual(pts, (40 + 20 + 12 + 8 + 0 + 70 + 30) + 40)

    def test_final_fix_with_an_inactive_driver(self):
        e = lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "A", chip="final_fix", final_fix_swap={"out": "E", "in": "F"}, inactive_penalty=-15)
        pts, _, note = self.season(e).actual_points(1)
        # E is replaced: his -15 stays, F scores the race only (9)
        self.assertEqual(pts, (40 + 20 + 10 + 5) + 60 + 30 + 40 - 15 + 9)
        self.assertIn("race only", note)

    def test_standard_boost_prefers_the_declared_one_then_expected_points(self):
        season = self.season(lineup(["A", "B", "C", "D", "E"], ["X", "Y"], None, chip="autopilot"))
        ep = {NAMES["C"]: 30.0, NAMES["A"]: 10.0}
        self.assertEqual(season.standard_boost(1, ep), NAMES["C"])
        self.assertEqual(season.standard_boost(1), NAMES["A"])                        # no expectation known: the best result
        self.assertEqual(self.season(lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "D")).standard_boost(1, ep), NAMES["D"])

    def test_chip_table_gains(self):
        season = self.season(lineup(["A", "B", "C", "D", "E"], ["X", "Y"], "C"))
        row = ms.chip_table(season)[1]
        self.assertEqual(row["x3_boost"], 40 + 20)                                    # the two best drivers
        self.assertEqual(row["autopilot"], 40 - 10)                                   # best driver minus the boosted one
        self.assertEqual(row["no_negative"], (12 - 10) * 2 + (8 - 5) + (0 - (-10)) + (70 - 60))


class LeverTests(unittest.TestCase):
    def build(self):
        totals = {}
        for g, vals in {1: {"A": 10, "B": 30, "C": 5, "D": 5, "E": 5}, 2: {"A": 40, "B": 20, "C": 5, "D": 5, "E": 5},
                        3: {"A": 20, "B": 20, "C": 20, "D": 5, "E": 5}, 4: {"A": 15, "B": 10, "C": 5, "D": 5, "E": 5},
                        5: {"A": 10, "B": 10, "C": 5, "D": 5, "E": 5}}.items():
            for n, v in vals.items():
                totals[(NAMES[n], g)] = float(v)
            for n in ("X", "Y"):
                totals[(NAMES[n], g)] = 20.0
        team = ["A", "B", "C", "D", "E"]
        return make_season({
            1: lineup(team, ["X", "Y"], "A"),                                   # boosted A (10), B had 30: regret 20
            2: lineup(team, ["X", "Y"], "A", chip="x3_boost", triple="A"),      # x3 race, not counted for the boost
            3: lineup(team, ["X", "Y"], "B", chip="wildcard"),                  # a race that is not available for other chips
            4: lineup(team, ["X", "Y"], "A"),                                   # A 15 against 15: no regret
            5: lineup(team, ["X", "Y"], "C"),                                   # C 5 against 10: regret 5
        }, totals=totals, positive=dict(totals), g_max=5)           # no deduction items: No Negative is worth nothing

    def test_boost_regret_counts_only_plain_boost_races(self):
        lost, races = ms.boost_regret(self.build(), None)
        self.assertEqual([g for g, _ in races], [1, 3, 4, 5])
        self.assertEqual(dict(races), {1: 20.0, 3: 0.0, 4: 0.0, 5: 5.0})
        self.assertEqual(lost, 25.0)

    def test_chip_retiming_never_uses_a_race_taken_by_another_chip_and_beats_the_actual_use(self):
        season = self.build()
        actual, best, placement = ms.chip_retiming(season, None)
        self.assertNotIn(3, placement.values())
        self.assertEqual(len(set(placement.values())), 3)
        self.assertGreaterEqual(best, actual)
        # x3 Boost was used in race 2 (A 40 + B 20 = 60), which is also the best race for it
        self.assertEqual(placement["x3_boost"], 2)


if __name__ == "__main__":
    unittest.main()
