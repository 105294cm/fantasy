import csv
import os
import random
import statistics
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import montecarlo as mc  # noqa: E402

FIELDS = ["player_id", "skill", "gameday_id", "session_type", "event", "value"]


def write_events(path, seed=1, weekends=14):
    """One constructor c1 (skill 2) and drivers d1, d2, d3 (skill 1). d1 is far more volatile than d2."""
    rng = random.Random(seed)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for g in range(1, weekends + 1):
            shock = rng.gauss(0, 4)                       # a field wide part
            d1 = 30 + rng.gauss(0, 20) + shock
            d2 = 10 + rng.gauss(0, 4) + shock
            d3 = 5 + rng.gauss(0, 8) + shock
            extra = [(f"e{i}", 1, 8 + i + rng.gauss(0, 6) + shock) for i in range(3)]   # fill the field up
            c1 = d1 + d2 + rng.gauss(0, 3)
            for pid, skill, v in [("d1", 1, d1), ("d2", 1, d2), ("d3", 1, d3), ("c1", 2, c1)] + extra:
                w.writerow({"player_id": pid, "skill": skill, "gameday_id": g, "session_type": "Race",
                            "event": "Total", "value": round(v, 2)})


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "events.csv")
        write_events(path)
        self.h = mc.build_history(path, start=6)

    def tearDown(self):
        self.tmp.cleanup()

    def test_residuals_start_after_enough_history(self):
        self.assertTrue(all(g >= 6 for _, g in self.h.resid))
        self.assertEqual(len(self.h.weekends), 9)
        self.assertEqual(len(self.h.resid), 7 * 9)

    def test_spread_follows_the_volatility_of_the_player(self):
        self.assertGreater(self.h.sd["d1"], 1.5 * self.h.sd["d2"])

    def test_field_shock_has_mean_zero_and_players_are_centred(self):
        self.assertAlmostEqual(statistics.mean(self.h.c.values()), 0.0, places=9)
        for pid, ws in self.h.w_by_player.items():
            self.assertAlmostEqual(self.h.wmean[pid] - statistics.mean(ws), 0.0, places=9)


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "events.csv")
        write_events(path)
        self.h = mc.build_history(path, start=6)
        self.teams = [["c1", "d1", "d2"], ["d3"]]
        self.ep = {"c1": 40.0, "d1": 30.0, "d2": 10.0, "d3": 5.0}

    def tearDown(self):
        self.tmp.cleanup()

    def test_simulated_mean_equals_expected_points(self):
        lu = {"a": {"players": ["c1", "d1", "d2"], "boost": "d1"}}
        for lam in (0.0, 0.6, 1.0):
            t = mc.simulate(self.h, self.ep, self.teams, lu, n=20000, lam=lam, seed=4)["a"]
            expected = 40 + 30 + 10 + 30
            self.assertAlmostEqual(statistics.mean(t), expected, delta=1.5)

    def test_volatile_player_gives_a_wider_total(self):
        lu = {"v": {"players": ["d1"]}, "s": {"players": ["d2"]}}
        t = mc.simulate(self.h, self.ep, self.teams, lu, n=8000, lam=0.6, seed=2)
        self.assertGreater(statistics.pstdev(t["v"]), 1.5 * statistics.pstdev(t["s"]))

    def test_paired_comparison(self):
        lu = {"base": {"players": ["d2", "d3"]}, "better": {"players": ["d2", "d3", "c1"]}, "same": {"players": ["d2", "d3"]}}
        t = mc.simulate(self.h, self.ep, self.teams, lu, n=10000, lam=0.6, seed=3)
        same = mc.compare(t["base"], t["same"])
        self.assertEqual(same["mean_diff"], 0.0)
        self.assertEqual(same["p_better"], 0.0)
        better = mc.compare(t["base"], t["better"])
        self.assertAlmostEqual(better["mean_diff"], 40.0, delta=2.0)
        self.assertGreater(better["p_better"], 0.8)

    def test_same_seed_same_result(self):
        lu = {"a": {"players": ["c1", "d1"], "boost": "d1"}}
        a = mc.simulate(self.h, self.ep, self.teams, lu, n=500, lam=0.5, seed=9)["a"]
        b = mc.simulate(self.h, self.ep, self.teams, lu, n=500, lam=0.5, seed=9)["a"]
        self.assertEqual(a, b)

    def test_calibration_returns_a_grid_value_and_more_shock_widens_the_field(self):
        driver_teams = [["d1", "d2"], ["d3", "e0"], ["e1", "e2"]]
        lam, target, table = mc.calibrate_lam(self.h, driver_teams, n=1500)
        self.assertIn(lam, mc.LAM_GRID)
        self.assertGreater(table[1.0], table[0.0])
        self.assertGreater(target, 0)

    def test_summaries(self):
        s = mc.summarize([1, 2, 3, 4, 5])
        self.assertEqual(set(s), {"mean", "sd", "p5", "p50", "p95"})
        self.assertEqual(s["p50"], 3)


class TeamTests(unittest.TestCase):
    def test_teams_from_baseline_rows(self):
        rows = [
            {"type": "constructor", "name": "Ferrari", "team": "", "player_id": "c1"},
            {"type": "constructor", "name": "Red Bull Racing", "team": "", "player_id": "c2"},
            {"type": "driver", "name": "A", "team": "Ferrari", "player_id": "d1"},
            {"type": "driver", "name": "B", "team": "Ferrari", "player_id": "d2"},
            {"type": "driver", "name": "C", "team": "Red Bull Racing", "player_id": "d3"},
            {"type": "driver", "name": "D", "team": "Unknown Team", "player_id": "d4"},
        ]
        teams = {tuple(sorted(t)) for t in mc.teams_from_baseline(rows)}
        self.assertEqual(teams, {("c1", "d1", "d2"), ("c2", "d3"), ("d4",)})


class MarkdownTests(unittest.TestCase):
    def test_markdown_lists_each_option(self):
        report = {"simulations": 1000, "weekends_used": 15, "lam": 0.6, "lineups": {
            "no change": {"names": {"in": [], "out": [], "boost": "A", "transfers": 0, "mean_gain": 0, "min_gain": 0},
                          "totals": {"mean": 230.0, "sd": 60.0, "p5": 140.0, "p50": 230.0, "p95": 330.0}},
            "mean #1": {"names": {"in": ["X"], "out": ["Y"], "boost": "A", "transfers": 1, "mean_gain": 5, "min_gain": 1},
                        "totals": {"mean": 235.0, "sd": 60.0, "p5": 145.0, "p50": 235.0, "p95": 335.0},
                        "vs_current": {"mean_diff": 5.0, "p_better": 0.57, "p_better_by_5": 0.5, "p_worse_by_5": 0.37,
                                       "diff_p5": -50.0, "diff_p95": 60.0}}}}
        md = mc.markdown(report)
        self.assertIn("Y → X", md)
        self.assertIn("57%", md)
        self.assertIn("標準差 60.0", md)


class ExportRiskTests(unittest.TestCase):
    def test_export_is_aligned_small_and_has_nothing_personal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.csv")
            write_events(path)
            h = mc.build_history(path, start=6)
        rows = [
            {"type": "constructor", "name": "Team A", "team": "", "player_id": "c1"},
            {"type": "driver", "name": "Driver One", "team": "Team A", "player_id": "d1"},
            {"type": "driver", "name": "Driver Two", "team": "Team A", "player_id": "d2"},
            {"type": "driver", "name": "Solo", "team": "Other", "player_id": "d3"},
        ]
        risk = mc.export_risk(h, rows, n_calibrate=800)
        self.assertEqual(risk["weekends"], h.weekends)
        self.assertEqual(len(risk["c"]), len(h.weekends))
        self.assertEqual(set(risk["players"]), {"Team A", "Driver One", "Driver Two", "Solo"})
        for p in risk["players"].values():
            self.assertEqual(len(p["w"]), len(h.weekends))
        self.assertIn(["Team A", "constructor"], risk["teams"][0])
        self.assertIn(["Driver One", "driver"], risk["teams"][0])
        self.assertIn(risk["lam"], mc.LAM_GRID)
        self.assertEqual(set(risk), {"lam", "field_ratio_observed", "weekends", "c", "players", "teams", "type_sd"})


if __name__ == "__main__":
    unittest.main()
