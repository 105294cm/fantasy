import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import penalty_model as pm  # noqa: E402

FIELDS = ["player_id", "skill", "gameday_id", "session_type", "event", "frequency", "count", "value"]


def write_events(path, races):
    """races: list of (player_id, gameday, grid, finish)  ->  classified driver races."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for pid, g, grid, fin in races:
            gain, lost = max(grid - fin, 0), max(fin - grid, 0)
            result = {1: 25, 2: 18, 3: 15, 4: 12, 5: 10, 6: 8, 7: 6, 8: 4, 9: 2, 10: 1}.get(fin, 0)
            base = {"player_id": pid, "skill": 1, "gameday_id": g, "session_type": "Race", "count": "", "frequency": ""}
            w.writerow(dict(base, event="Race Position", frequency=f"{fin}th", value=result))
            if gain:
                w.writerow(dict(base, event="Race position gained", count=gain, value=gain))
            if lost:
                w.writerow(dict(base, event="Race Position lost", count=lost, value=-lost))
            w.writerow(dict(base, event="Total", value=result + gain - lost))


TABLE = {
    "cap_places": 12, "front_mid_pace_max": 14, "fit_rows": 100,
    "buckets": {"front_mid": {"slope_driver_used": 0.8, "slope_constructor_used": 0.7},
                "back": {"slope_driver_used": 0.0, "slope_constructor_used": 0.0}},
    "driver_pace": {"Driver X": 5.0, "Slow Driver": 18.0},
}
BASELINE = [
    {"type": "driver", "name": "Driver X", "team": "Team A"},
    {"type": "driver", "name": "Slow Driver", "team": "Team B"},
    {"type": "constructor", "name": "Team A", "team": ""},      # like the real baseline: no team on constructor rows
    {"type": "constructor", "name": "Team B", "team": ""},
]


class FitTests(unittest.TestCase):
    def test_slope_of_a_driver_who_always_recovers_to_fifth(self):
        races = [("1", g, 5 + g, 5) for g in range(1, 13)]      # grid 6..17, always finishes fifth
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.csv")
            write_events(path, races)
            table = pm.fit(path)
        # race points = 10 for fifth + one point per place gained, so +1 per place of worse grid
        self.assertAlmostEqual(table["buckets"]["front_mid"]["slope_driver"], 1.0, places=6)
        self.assertAlmostEqual(table["buckets"]["front_mid"]["slope_driver_used"], 1.0, places=6)

    def test_grid_is_rebuilt_from_finish_and_places(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "events.csv")
            write_events(path, [("1", 1, 9, 4), ("1", 2, 2, 6)])
            rows = {r["gameday"]: r for r in pm.driver_races(path)}
        self.assertEqual(rows[1]["grid"], 9)
        self.assertEqual(rows[2]["grid"], 2)


class AdjustTests(unittest.TestCase):
    def test_front_driver_gains_points_and_so_does_the_constructor(self):
        out = pm.adjust(["Driver X=10"], TABLE, BASELINE)
        self.assertEqual(out[0]["name"], "Driver X")
        self.assertAlmostEqual(out[0]["delta"], 8.0)
        self.assertEqual(out[1]["name"], "Team A")
        self.assertAlmostEqual(out[1]["delta"], 7.0)

    def test_effect_is_capped(self):
        out = pm.adjust(["Driver X=20"], TABLE, BASELINE)
        self.assertAlmostEqual(out[0]["delta"], 0.8 * 12)
        pit = pm.adjust(["Driver X=pit"], TABLE, BASELINE)
        self.assertAlmostEqual(pit[0]["delta"], 0.8 * 12)

    def test_back_of_the_field_driver_is_not_adjusted(self):
        out = pm.adjust(["Slow Driver=10"], TABLE, BASELINE)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["delta"], 0.0)

    def test_constructor_name_matching(self):
        names = ["Red Bull Racing", "Haas F1 Team", "Mercedes"]
        self.assertEqual(pm.constructor_for("Red Bull Racing", names), "Red Bull Racing")
        self.assertEqual(pm.constructor_for("Haas", names), "Haas F1 Team")
        self.assertIsNone(pm.constructor_for("", names))
        self.assertIsNone(pm.constructor_for("Unknown", names))

    def test_unknown_driver(self):
        out = pm.adjust(["Nobody=5"], TABLE, BASELINE)
        self.assertEqual(out[0]["delta"], 0.0)
        self.assertIn("pace unknown", out[0]["reason"])


if __name__ == "__main__":
    unittest.main()
