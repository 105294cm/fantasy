import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import export_web as ew  # noqa: E402

ROWS = [
    {"type": "driver", "name": "A", "team": "T", "price": "20", "races": "20", "form": "30", "season_mean": "28", "last5": "34"},
    {"type": "driver", "name": "B", "team": "T", "price": "5", "races": "20", "form": "2", "season_mean": "3", "last5": "1"},
    {"type": "constructor", "name": "T", "team": "", "price": "30", "races": "20", "form": "60", "season_mean": "58", "last5": "64"},
]


class ExportTests(unittest.TestCase):
    def test_estimates_and_blend(self):
        out = ew.export(ROWS)
        a = next(p for p in out["players"] if p["name"] == "A")
        self.assertEqual(a["ep"], {"form": 30.0, "season_mean": 28.0, "last5": 34.0, "blend": 29.0})
        self.assertEqual(a["adjustment"], 0.0)
        self.assertEqual(out["models"], ["form", "season_mean", "last5", "blend"])

    def test_adjustments_move_every_estimate_and_are_listed(self):
        adj = [{"name": "T", "delta": -5, "reason": "slow practice", "source": "practice"},
               {"name": "T", "delta": 1.5, "reason": "news"}]
        out = ew.export(ROWS, adj)
        t = next(p for p in out["players"] if p["name"] == "T")
        self.assertEqual(t["ep"]["form"], 56.5)
        self.assertEqual(t["ep"]["last5"], 60.5)
        self.assertEqual(t["adjustment"], -3.5)
        self.assertEqual(len(out["adjustments"]), 2)
        self.assertEqual(out["adjustments"][1]["source"], "manual")

    def test_nothing_personal_in_the_file(self):
        out = ew.export(ROWS)
        self.assertEqual(set(out), {"generated_at", "models", "note", "players", "adjustments"})


    def test_risk_section_is_added_only_when_given(self):
        self.assertNotIn("risk", ew.export(ROWS))
        out = ew.export(ROWS, None, "", {"lam": 0.6, "c": [0.1], "weekends": [8], "players": {}, "teams": []})
        self.assertEqual(out["risk"]["lam"], 0.6)

    def test_sorted_by_type_then_expected_points(self):
        names = [p["name"] for p in ew.export(ROWS)["players"]]
        self.assertEqual(names, ["T", "A", "B"])          # constructor first (type sorts before driver), then by blend


if __name__ == "__main__":
    unittest.main()
