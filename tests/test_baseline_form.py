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


if __name__ == "__main__":
    unittest.main()
