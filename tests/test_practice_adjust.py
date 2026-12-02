import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import practice_adjust as pa  # noqa: E402
import lineup_optimizer as lo  # noqa: E402

BASELINE = [
    {"type": "constructor", "name": "Team A", "team": "", "form": "60", "season_mean": "60", "last5": "60", "price": "30", "races": "20"},
    {"type": "constructor", "name": "Team B", "team": "", "form": "40", "season_mean": "40", "last5": "40", "price": "20", "races": "20"},
    {"type": "constructor", "name": "Team C", "team": "", "form": "20", "season_mean": "20", "last5": "20", "price": "10", "races": "20"},
    {"type": "driver", "name": "A1", "team": "Team A", "form": "30", "season_mean": "30", "last5": "30", "price": "20", "races": "20"},
    {"type": "driver", "name": "A2", "team": "Team A", "form": "20", "season_mean": "20", "last5": "20", "price": "15", "races": "20"},
    {"type": "driver", "name": "C1", "team": "Team C", "form": "10", "season_mean": "10", "last5": "10", "price": "6", "races": "20"},
]


def team(name, shift, form_rank, practice_rank):
    return {"team": name, "team_key": pa.team_key(name), "rank_shift": str(shift), "form_rank": str(form_rank),
            "practice_rank_avg": str(practice_rank)}


class AdjustTests(unittest.TestCase):
    def test_points_per_rank(self):
        self.assertAlmostEqual(pa.points_per_rank(BASELINE), 20.0)       # (60 - 20) / 2

    def test_slower_than_usual_team_loses_points_and_is_capped(self):
        out = pa.adjustments([team("Team A", -2, 1, 3)], BASELINE)
        by = {e["name"]: e["delta"] for e in out}
        self.assertEqual(by["Team A"], -8.0)                  # 0.25 * -2 * 20 = -10, capped at 8
        self.assertEqual(by["A1"], -3.2)                      # 0.4 * -8
        self.assertEqual(by["A2"], -3.2)

    def test_small_effect_is_not_capped(self):
        out = pa.adjustments([team("Team C", 1, 3, 2)], BASELINE)
        by = {e["name"]: e["delta"] for e in out}
        self.assertEqual(by["Team C"], 5.0)                   # 0.25 * 1 * 20
        self.assertEqual(by["C1"], 2.0)

    def test_tiny_shift_gives_no_entry(self):
        self.assertEqual(pa.adjustments([team("Team B", 0, 2, 2)], BASELINE), [])

    def test_only_practice_one_halves_the_effect(self):
        drivers = [{"sessions": "1"}, {"sessions": "1"}]
        out = pa.adjustments([team("Team C", 1, 3, 2)], BASELINE, drivers)
        self.assertEqual({e["name"]: e["delta"] for e in out}["Team C"], 2.5)

    def test_adjustments_feed_the_optimizer(self):
        entries = pa.adjustments([team("Team A", -2, 1, 3)], BASELINE)
        est, _ = lo.build_estimates(BASELINE, entries)
        self.assertAlmostEqual(est["Team A"]["form"], 52.0)
        self.assertAlmostEqual(est["A1"]["form"], 26.8)


if __name__ == "__main__":
    unittest.main()
