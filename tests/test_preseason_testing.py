import json
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import preseason_testing as pt  # noqa: E402

TEAMS = ["Red Bull Racing", "Mercedes", "Ferrari", "McLaren", "Aston Martin", "Alpine", "Williams"]


def session(order):
    """Driver rows of a test day: two drivers per team, team i is i percent slower than the fastest."""
    rows = []
    for i, team in enumerate(order):
        for k in range(2):
            rows.append({"name": f"{team} {k}", "team": team, "best_gap_pct": i + 0.1 * k, "long_run_gap_pct": i + 0.1 * k})
    return {"name": "Day", "rows": rows}


class SignalTests(unittest.TestCase):
    def test_a_team_better_in_testing_than_last_season_gets_a_positive_signal(self):
        prior = {t: 70.0 - 10 * i for i, t in enumerate(["a", "b", "c", "d", "e"])}      # a best last season
        testing = {"a": 3.0, "b": 1.0, "c": 2.0, "d": 4.0, "e": 5.0}                       # b is the fastest in testing
        self.assertGreater(pt.signal(prior, testing, list(prior), "b"), 0)
        self.assertLess(pt.signal(prior, testing, list(prior), "a"), 0)
        self.assertEqual(pt.signal(prior, testing, list(prior), "d"), 0)                   # same rank in both
        self.assertAlmostEqual(pt.signal(prior, testing, list(prior), "b"), 1 * 10.0)

    def test_estimate_follows_the_production_weights(self):
        self.assertEqual(pt.estimate(50.0, {}, 1), 50.0)
        self.assertAlmostEqual(pt.estimate(50.0, {1: 30.0}, 2), (1 * 50.0 + 30.0) / 2)          # weight 1 after one race
        self.assertAlmostEqual(pt.estimate(50.0, {1: 30.0, 2: 40.0}, 3), (3 * 50.0 + 70.0) / 5)
        self.assertAlmostEqual(pt.estimate(50.0, {1: 30.0, 2: 40.0, 3: 20.0}, 4), (4 * 50.0 + 90.0) / 7)

    def test_testing_variants_from_sessions(self):
        data = {"sessions": [session(TEAMS), session(list(reversed(TEAMS)))]}
        scores = pt.testing_scores(data)
        self.assertEqual(set(scores), set(pt.VARIANTS))
        last = scores["last"]
        self.assertEqual(min(last, key=last.get), pt.he.canonical_key(2, "Williams"))      # last day: Williams fastest
        allv = scores["all"]
        self.assertAlmostEqual(max(allv.values()) - min(allv.values()), 0.0, places=6)     # a swap of the order cancels over both days
        self.assertEqual(pt.testing_scores({"sessions": []}), {})

    def test_is_test(self):
        self.assertTrue(pt.is_test({"meeting_name": "Pre-Season Testing"}))
        self.assertTrue(pt.is_test({"meeting_name": "x", "meeting_official_name": "FORMULA 1 ARAMCO PRE-SEASON TEST 2025"}))
        self.assertFalse(pt.is_test({"meeting_name": "Bahrain Grand Prix"}))


class SlopeTests(unittest.TestCase):
    def test_slope_recovers_a_planted_effect_and_the_verdict_needs_many_weekends(self):
        rng = random.Random(3)
        samples = []
        for w in range(40):
            for t in range(10):
                sig = rng.uniform(-8, 8)
                samples.append({"weekend": f"w{w}", "race": 1, "team": t, "sig_all": sig, "residual": 0.6 * sig + rng.gauss(0, 4)})
        res = pt.slope(samples, "sig_all")
        self.assertAlmostEqual(res["slope"], 0.6, delta=0.15)
        self.assertEqual(pt.verdict(res), "<- clear")
        few = pt.slope([s for s in samples if s["weekend"] in ("w0", "w1", "w2")], "sig_all")
        self.assertEqual(pt.verdict(few), "too few weekends to judge")
        self.assertEqual(pt.slope([], "sig_all")["n"], 0)

    def test_mae_is_lowest_at_the_true_strength(self):
        rng = random.Random(5)
        samples = [{"weekend": "w", "race": 1, "sig_all": s, "residual": 0.5 * s + rng.gauss(0, 1)} for s in [rng.uniform(-8, 8) for _ in range(400)]]
        mae = pt.mae_by_lambda(samples, "sig_all")
        self.assertEqual(min(mae, key=mae.get), 0.5)


class ReportTests(unittest.TestCase):
    def test_analyse_splits_by_season(self):
        rng = random.Random(2)
        with tempfile.TemporaryDirectory() as tmp:
            teams = ["red_bull", "mercedes", "ferrari", "mclaren", "aston_martin", "alpine", "williams"]
            events = {}
            for year in (2023, 2024):
                path = os.path.join(tmp, f"e{year}.csv")
                with open(path, "w", encoding="utf-8") as f:
                    f.write("player_id,skill,gameday_id,meeting_number,meeting_name,session_type,race_day_id,team_id,played,event,frequency,count,value\n")
                    for g in range(1, 11):
                        for i, t in enumerate(teams):
                            f.write(f"{t},2,{g},{g},x,Race,{g},1,1,Total,-,,{60 - 6 * i + rng.gauss(0, 3):.1f}\n")
                events[year] = path
            cache = os.path.join(tmp, "testing")
            os.makedirs(cache)
            with open(os.path.join(cache, "2024.json"), "w", encoding="utf-8") as f:
                json.dump({"year": 2024, "sessions": [session(TEAMS)]}, f)
            rep = pt.analyse(events, cache)
            self.assertEqual(rep["years"], [2024])
            self.assertEqual(set(rep["by_year"]["2024"]), {"races 1-3", "races 4+"})
            self.assertEqual(rep["by_year"]["2024"]["races 1-3"]["weekends"], 3)
            text = pt.format_report(rep)
            self.assertIn("by season", text)


class FetchTests(unittest.TestCase):
    def test_fetch_keeps_a_year_without_test_data_and_gives_up_after_three_tries(self):
        calls = []
        real = pt.pp.get
        pt.pp.get = lambda path, params=None, **kw: calls.append((path, params)) or []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for _ in range(5):
                    pt.fetch([2023], tmp, log=lambda *_: None)
                with open(os.path.join(tmp, "2023.json"), encoding="utf-8") as f:
                    data = json.load(f)
                self.assertEqual(data["attempts"], 3)
                self.assertEqual(len([c for c in calls if c[0] == "meetings"]), 3)
        finally:
            pt.pp.get = real


if __name__ == "__main__":
    unittest.main()
