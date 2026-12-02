import csv
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import baseline_form as bf  # noqa: E402


class FormTests(unittest.TestCase):
    def test_weighted_mean_favours_recent_weekends(self):
        s = bf.form_stats({1: 10.0, 2: 20.0}, halflife=6.0)
        w1 = 0.5 ** (1 / 6)
        self.assertAlmostEqual(s["form"], (w1 * 10 + 20) / (w1 + 1))
        self.assertAlmostEqual(s["season_mean"], 15.0)
        self.assertGreater(s["form"], s["season_mean"])
        self.assertEqual(s["races"], 2)

    def test_last5_uses_the_latest_five(self):
        s = bf.form_stats({g: float(g) for g in range(1, 9)})
        self.assertAlmostEqual(s["last5"], (4 + 5 + 6 + 7 + 8) / 5)

    def test_empty(self):
        self.assertIsNone(bf.form_stats({}))


class BuildTests(unittest.TestCase):
    def test_only_active_players_and_sprint_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            players = {"Data": {"Value": [
                {"PlayerId": 1, "FUllName": "Active Driver", "TeamName": "T", "Skill": 1, "Value": 10.0,
                 "IsActive": 1, "SelectedPercentage": "5"},
                {"PlayerId": 2, "FUllName": "Old Entry", "TeamName": "T", "Skill": 1, "Value": 10.0,
                 "IsActive": 0, "SelectedPercentage": "0"},
                {"PlayerId": 3, "FUllName": "Team", "TeamName": "T", "Skill": 2, "Value": 20.0,
                 "IsActive": 1, "SelectedPercentage": "9"},
            ]}}
            with open(os.path.join(tmp, "players.json"), "w") as f:
                json.dump(players, f)
            with open(os.path.join(tmp, "events.csv"), "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(["player_id", "gameday_id", "session_type", "event", "value"])
                for pid in (1, 2, 3):
                    w.writerow([pid, 1, "Qualifying", "Total", 5])
                    w.writerow([pid, 1, "Race", "Total", 15])
                    w.writerow([pid, 1, "Sprint Qualifying", "Total", 99])
            rows = bf.build(os.path.join(tmp, "events.csv"), os.path.join(tmp, "players.json"))
        names = {r["name"]: r for r in rows}
        self.assertEqual(set(names), {"Active Driver", "Team"})
        self.assertEqual(names["Active Driver"]["form"], 20.0)  # 5 + 15, sprint left out
        self.assertEqual(names["Team"]["type"], "constructor")
        self.assertAlmostEqual(names["Team"]["form_per_million"], 1.0)


class PriorTests(unittest.TestCase):
    """Start of a season: last season as a prior."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.players = os.path.join(d, "players.json")
        feed = {"Data": {"Value": [
            {"PlayerId": 1, "FUllName": "Max Verstappen", "TeamName": "Red Bull Racing", "Skill": 1, "Value": 30.0, "IsActive": 1, "SelectedPercentage": "5"},
            {"PlayerId": 2, "FUllName": "Rookie Newman", "TeamName": "Cadillac", "Skill": 1, "Value": 5.0, "IsActive": 1, "SelectedPercentage": "1"},
            {"PlayerId": 3, "FUllName": "Red Bull Racing", "TeamName": "Red Bull Racing", "Skill": 2, "Value": 30.0, "IsActive": 1, "SelectedPercentage": "9"},
            {"PlayerId": 4, "FUllName": "Short Season", "TeamName": "Other", "Skill": 1, "Value": 8.0, "IsActive": 1, "SelectedPercentage": "1"},
        ]}}
        with open(self.players, "w") as f:
            json.dump(feed, f)
        # last season (canonical keys): verstappen 20 points a weekend, the constructor 50, the short season player only 5 races
        self.prior_events = os.path.join(d, "prior.csv")
        with open(self.prior_events, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
            for g in range(1, 11):
                w.writerow(["verstappen", 1, g, "Race", "Total", 20])
                w.writerow(["redbull", 2, g, "Race", "Total", 50])
                if g <= 5:
                    w.writerow(["short", 1, g, "Race", "Total", 12])
        self.prior = bf.prior_estimates(self.prior_events)

    def tearDown(self):
        self.tmp.cleanup()

    def events(self, weekends, per_weekend):
        path = os.path.join(self.tmp.name, "events_%d.csv" % weekends)
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["player_id", "gameday_id", "session_type", "event", "value"])
            for g in range(1, weekends + 1):
                for pid, v in per_weekend.items():
                    w.writerow([pid, g, "Race", "Total", v])
        return path

    def test_prior_estimates_need_enough_races(self):
        self.assertEqual(set(self.prior), {(1, "verstappen"), (2, "redbull")})
        self.assertAlmostEqual(self.prior[(1, "verstappen")]["p0"], 20.0)

    def test_before_the_first_race_the_prior_is_the_forecast(self):
        rows = bf.build(self.events(0, {}), self.players, prior=self.prior)
        by = {r["name"]: r for r in rows}
        self.assertEqual(set(by), {"Max Verstappen", "Red Bull Racing"})        # no prior and no results: nothing to say
        self.assertEqual(by["Max Verstappen"]["source"], "prior")
        self.assertAlmostEqual(by["Max Verstappen"]["form"], 20.0)
        self.assertAlmostEqual(by["Red Bull Racing"]["season_mean"], 50.0)
        self.assertEqual(by["Max Verstappen"]["races"], 0)

    def test_after_one_and_two_races_the_season_already_counts(self):
        one = {r["name"]: r for r in bf.build(self.events(1, {1: 10, 2: 5, 3: 30}), self.players, prior=self.prior)}
        two = {r["name"]: r for r in bf.build(self.events(2, {1: 10, 2: 5, 3: 30}), self.players, prior=self.prior)}
        self.assertEqual(one["Max Verstappen"]["source"], "prior+season")
        self.assertAlmostEqual(one["Max Verstappen"]["form"], (1 * 20 + 1 * 10) / 2)      # weight 1 after one race
        self.assertAlmostEqual(two["Max Verstappen"]["form"], (3 * 20 + 2 * 10) / 5)      # weight 3 after two races
        self.assertEqual(one["Rookie Newman"]["source"], "season")                       # no prior, his own races
        self.assertAlmostEqual(one["Rookie Newman"]["form"], 5.0)

    def test_from_the_third_race_on_the_prior_weight_is_four(self):
        rows = bf.build(self.events(4, {1: 10, 2: 4, 3: 30}), self.players, prior=self.prior)
        by = {r["name"]: r for r in rows}
        v = by["Max Verstappen"]
        self.assertEqual(v["source"], "prior+season")
        self.assertAlmostEqual(v["form"], (4 * 20 + 4 * 10) / 8, places=6)
        self.assertAlmostEqual(v["season_mean"], (4 * 20 + 4 * 10) / 8, places=6)
        self.assertAlmostEqual(by["Red Bull Racing"]["form"], (4 * 50 + 4 * 30) / 8, places=6)
        self.assertEqual(by["Rookie Newman"]["source"], "season")
        self.assertAlmostEqual(by["Rookie Newman"]["form"], 4.0)

    def test_the_weights(self):
        self.assertEqual([bf.prior_weight_for(n) for n in (1, 2, 3, 4, 10)], [1.0, 3.0, 4.0, 4.0, 4.0])
        self.assertEqual(bf.PRIOR_ALONE_BELOW, 1)

    def test_the_prior_fades_with_more_races(self):
        few = {r["name"]: r for r in bf.build(self.events(4, {1: 10}), self.players, prior=self.prior)}
        many = {r["name"]: r for r in bf.build(self.events(30, {1: 10}), self.players, prior=self.prior)}
        self.assertGreater(few["Max Verstappen"]["form"], many["Max Verstappen"]["form"])
        self.assertLess(many["Max Verstappen"]["form"], 12.0)

    def test_without_a_prior_nothing_changes(self):
        with_none = bf.build(self.events(4, {1: 10, 2: 4, 3: 30}), self.players)
        self.assertTrue(all(r["source"] == "season" for r in with_none))
        self.assertAlmostEqual({r["name"]: r for r in with_none}["Max Verstappen"]["form"], 10.0)

    def test_cli_reads_the_prior_from_the_config_and_writes_the_source_column(self):
        config = os.path.join(self.tmp.name, "sources.json")
        with open(config, "w") as f:
            json.dump({"prior_events": self.prior_events, "deduction_history": []}, f)
        out = os.path.join(self.tmp.name, "baseline.csv")
        bf.main(["--events", self.events(0, {}), "--players", self.players, "--history-config", config, "--out", out])
        with open(out, newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertIn("source", rows[0])
        self.assertEqual({r["source"] for r in rows}, {"prior"})


if __name__ == "__main__":
    unittest.main()
