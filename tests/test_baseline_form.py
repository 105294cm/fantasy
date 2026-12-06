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


NAMES = "_abcdefghij"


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

    def test_a_rookie_without_a_prior_is_forecast_from_the_price(self):
        """Price 10 -> prior 10, price 20 -> prior 20 (a line): the rookie priced 15 gets 15, before and after his first race."""
        players = {"Data": {"Value": [
            {"PlayerId": i, "FUllName": f"Driver {NAMES[i]}", "TeamName": "T", "Skill": 1, "Value": 10.0 + i, "IsActive": 1, "SelectedPercentage": "1"}
            for i in range(1, 8)] + [{"PlayerId": 99, "FUllName": "Rookie", "TeamName": "T", "Skill": 1, "Value": 15.0,
                                       "IsActive": 1, "SelectedPercentage": "1"}]}}
        prior = {(1, bf.canonical_key(1, f"Driver {NAMES[i]}")): {"p0": 10.0 + i, "sd": 5.0} for i in range(1, 8)}
        with tempfile.TemporaryDirectory() as tmp:
            pj = os.path.join(tmp, "p.json")
            ev = os.path.join(tmp, "e.csv")
            with open(pj, "w", encoding="utf-8") as f:
                json.dump(players, f)
            with open(ev, "w", encoding="utf-8") as f:
                f.write("player_id,skill,gameday_id,meeting_number,meeting_name,session_type,race_day_id,team_id,played,event,frequency,count,value\n")
            rows = {r["name"]: r for r in bf.build(ev, pj, prior=prior)}
            self.assertEqual(rows["Rookie"]["source"], "price")
            self.assertAlmostEqual(rows["Rookie"]["form"], 15.0, places=1)
            with open(ev, "a", encoding="utf-8") as f:
                f.write("99,1,1,1,A,Race,1,1,1,Total,-,,30\n")
            rows = {r["name"]: r for r in bf.build(ev, pj, prior=prior)}
            self.assertEqual(rows["Rookie"]["source"], "price+season")
            self.assertAlmostEqual(rows["Rookie"]["form"], (1 * 15.0 + 1 * 30.0) / 2, places=1)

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


class MergedEntriesTests(unittest.TestCase):
    """A driver who changes team is a new player in the game: his entries share the season."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.players = os.path.join(d, "players.json")
        feed = {"Data": {"Value": [
            {"PlayerId": 114, "FUllName": "Liam Lawson", "TeamName": "Racing Bulls", "Skill": 1, "Value": 10.0, "IsActive": 0, "SelectedPercentage": "1"},
            {"PlayerId": 116, "FUllName": "Liam Lawson", "TeamName": "Red Bull Racing", "Skill": 1, "Value": 14.0, "IsActive": 1, "SelectedPercentage": "1"},
            {"PlayerId": 130, "FUllName": "Yuki Tsunoda", "TeamName": "Racing Bulls", "Skill": 1, "Value": 9.0, "IsActive": 1, "SelectedPercentage": "1"},
            {"PlayerId": 5, "FUllName": "Esteban Ocon", "TeamName": "Haas", "Skill": 1, "Value": 7.0, "IsActive": 0, "SelectedPercentage": "0"},
        ]}}
        with open(self.players, "w") as f:
            json.dump(feed, f)
        self.events = os.path.join(d, "events.csv")
        with open(self.events, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["player_id", "gameday_id", "session_type", "event", "value"])
            for g in range(1, 6):                       # the old entry scores in weekends 1 to 5
                w.writerow([114, g, "Race", "Total", 10])
            for g in range(6, 9):                       # the new entry in weekends 6 to 8
                w.writerow([116, g, "Race", "Total", 20])
            for g in range(1, 4):
                w.writerow([130, g, "Race", "Total", 4])

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_active_entry_has_the_whole_season_of_the_driver(self):
        rows = {r["player_id"]: r for r in bf.build(self.events, self.players)}
        self.assertNotIn("114", rows)                                   # the inactive entry is not a candidate
        new = rows["116"]
        self.assertEqual(new["races"], 8)                               # 5 + 3 weekends, not only 3
        self.assertEqual(new["entries"], 2)
        self.assertAlmostEqual(new["season_mean"], (5 * 10 + 3 * 20) / 8)
        self.assertEqual(rows["130"]["entries"], 1)

    def test_without_the_merge_the_new_entry_would_have_had_three_weekends(self):
        points = bf.weekend_points(self.events)
        self.assertEqual(len(points["116"]), 3)
        series, entries = bf.merged_series(bf.load_players(self.players), points)
        self.assertEqual(sorted(series["116"]), list(range(1, 9)))
        self.assertIs(series["114"], series["116"])
        self.assertNotIn("130", series)

    def test_two_entries_that_score_in_the_same_weekend_add_up(self):
        with open(self.events, "a", newline="") as f:
            csv.writer(f).writerow([116, 5, "Qualifying", "Total", 3])      # a change in the middle of weekend 5
        series, _ = bf.merged_series(bf.load_players(self.players), bf.weekend_points(self.events))
        # weekend_points only counts qualifying and race, both entries scored in weekend 5
        self.assertEqual(series["116"][5], 10 + 3)

    def test_roster_notes_name_the_inactive_and_the_doubled_players(self):
        notes = bf.roster_notes(self.players)
        self.assertEqual([n["name"] for n in notes["inactive"]], ["Esteban Ocon"])
        self.assertEqual([n["name"] for n in notes["duplicates"]], ["Liam Lawson"])
        entries = {e["id"]: e["active"] for e in notes["duplicates"][0]["entries"]}
        self.assertEqual(entries, {"114": False, "116": True})


if __name__ == "__main__":
    unittest.main()
