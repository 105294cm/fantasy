import json
import tempfile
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


    def test_every_player_has_its_team_a_constructor_is_its_own_team(self):
        by = {p["name"]: p for p in ew.export(ROWS)["players"]}
        self.assertEqual(by["A"]["team"], "T")
        self.assertEqual(by["B"]["team"], "T")
        self.assertEqual(by["T"]["team"], "T")

    def test_roster_notes_are_added_only_when_given(self):
        self.assertNotIn("roster", ew.export(ROWS))
        notes = {"inactive": [{"name": "A", "entries": []}], "duplicates": []}
        self.assertEqual(ew.export(ROWS, roster=notes)["roster"], notes)

    def test_budget_section_is_added_only_when_given(self):
        self.assertNotIn("budget", ew.export(ROWS))
        out = ew.export(ROWS, budget={"start": 100.0, "profile": {"4": 1.6}})
        self.assertEqual(out["budget"]["profile"]["4"], 1.6)

    def test_risk_section_is_added_only_when_given(self):
        self.assertNotIn("risk", ew.export(ROWS))
        out = ew.export(ROWS, None, "", {"lam": 0.6, "c": [0.1], "weekends": [8], "players": {}, "teams": []})
        self.assertEqual(out["risk"]["lam"], 0.6)

    def test_sorted_by_type_then_expected_points(self):
        names = [p["name"] for p in ew.export(ROWS)["players"]]
        self.assertEqual(names, ["T", "A", "B"])          # constructor first (type sorts before driver), then by blend


class SeasonAndCarryOverTests(unittest.TestCase):
    def schedule(self, tmp, statuses):
        import json
        fixtures = []
        for g, (status, sprint) in enumerate(statuses, start=1):
            fixtures.append({"GamedayId": g, "GDStatus": status, "SessionType": "Qualifying", "SessionStartDateISO8601": f"2027-03-{g:02d}T05:00:00+00:00", "MeetingName": f"GP {g}"})
            fixtures.append({"GamedayId": g, "GDStatus": status, "SessionType": "Race", "SessionStartDateISO8601": f"2027-03-{g:02d}T14:00:00+00:00", "MeetingName": f"GP {g}"})
            if sprint:
                fixtures.append({"GamedayId": g, "GDStatus": status, "SessionType": "Sprint Qualifying", "SessionStartDateISO8601": f"2027-03-{g:02d}T01:00:00+00:00", "MeetingName": f"GP {g}"})
        path = os.path.join(tmp, "schedule.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"Data": {"fixtures": fixtures}}, f)
        return path

    def test_season_info(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            info = ew.season_info(self.schedule(tmp, [(4, False), (4, True), (1, False), (1, True), (1, False)]))
        self.assertEqual(info["gamedays"], 5)
        self.assertEqual(info["current"], 3)
        self.assertEqual(info["remaining"], 3)
        self.assertEqual(info["sprint_gamedays"], [2, 4])
        self.assertEqual(info["sprint_flags"], [False, True, False])
        self.assertTrue(info["lock"].startswith("2027-03-03T05"))
        self.assertEqual(info["meeting"], "GP 3")
        self.assertEqual([c["gameday"] for c in info["calendar"]], [3, 4, 5])
        self.assertEqual([c["sprint"] for c in info["calendar"]], [False, True, False])
        self.assertEqual(info["calendar"][1]["meeting"], "GP 4")

    def test_season_year_is_the_year_the_season_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "schedule.json")
            fx = [{"GamedayId": 1, "GDStatus": 4, "SessionType": "Race", "SessionStartDateISO8601": "2026-03-08T04:00:00+00:00", "MeetingName": "A"},
                  {"GamedayId": 2, "GDStatus": 4, "SessionType": "Race", "SessionStartDateISO8601": "2026-12-06T13:00:00+00:00", "MeetingName": "B"}]
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"Data": {"fixtures": fx}}, f)
            self.assertEqual(ew.season_info(path)["year"], 2026)

    def test_season_info_after_the_last_race(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            info = ew.season_info(self.schedule(tmp, [(4, False), (4, True)]))
        self.assertEqual(info["current"], 2)
        self.assertEqual(info["remaining"], 1)

    def test_error_data_is_carried_over_when_the_new_season_has_too_few_weekends(self):
        import csv as _csv
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = _csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                for g in (1, 2, 3):
                    w.writerow(["d1", 1, g, "Race", "Total", 10 + g])
            baseline = os.path.join(tmp, "baseline.csv")
            with open(baseline, "w", newline="", encoding="utf-8") as f:
                w = _csv.writer(f)
                w.writerow(["type", "name", "team", "price", "races", "form", "season_mean", "last5", "sd", "form_per_million", "selected_pct", "player_id"])
                w.writerow(["driver", "A", "T", 10, 3, 11, 11, 11, 1, 1, 5, "d1"])
            out = os.path.join(tmp, "web.json")
            with open(out, "w", encoding="utf-8") as f:
                json.dump({"risk": {"lam": 0.6, "weekends": [8], "c": [0.0], "players": {}, "teams": []},
                           "chips": {"base": {"x3_boost": 50}, "history": {"x3_boost": [50]}}}, f)
            code = ew.main(["--baseline", baseline, "--events", events, "--players", os.path.join(tmp, "none.json"), "--out", out])
            with open(out, encoding="utf-8") as f:
                result = json.load(f)
        self.assertEqual(code, 0)
        self.assertTrue(result["risk"]["carried_over"])
        self.assertTrue(result["chips"]["carried_over"])
        self.assertEqual(result["chips"]["base"]["x3_boost"], 50)


class ActualBlockTests(unittest.TestCase):
    def test_points_of_every_race_per_player_sprint_added_to_its_gameday(self):
        import csv as _csv
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = _csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                w.writerow(["a", 1, 1, "Race", "Total", 40])
                w.writerow(["a", 1, 2, "Sprint", "Total", 8])
                w.writerow(["a", 1, 2, "Race", "Total", 30.5])
                w.writerow(["b", 1, 1, "Race", "Total", -3])
            rows = [{"name": "A", "player_id": "a"}, {"name": "B", "player_id": "b"}, {"name": "C", "player_id": "c"}]
            players = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
            out = ew.actual_block(rows, players, events)
        self.assertEqual(out["A"], {"1": 40.0, "2": 38.5})
        self.assertEqual(out["B"], {"1": -3.0})
        self.assertNotIn("C", out)


class ActualPartsTests(unittest.TestCase):
    def test_positive_items_and_race_session_points(self):
        import csv as _csv
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = _csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                w.writerow(["a", 1, 2, "Race", "Position", 25])
                w.writerow(["a", 1, 2, "Race", "Overtakes", 6])
                w.writerow(["a", 1, 2, "Race", "Fastest lap", -5])
                w.writerow(["a", 1, 2, "Race", "Total", 26])
                w.writerow(["a", 1, 2, "Sprint", "Position", 8])
                w.writerow(["a", 1, 2, "Sprint", "Total", 8])
            rows = [{"name": "A", "player_id": "a"}, {"name": "B", "player_id": "b"}]
            out = ew.actual_parts_block(rows, [{"name": "A"}, {"name": "B"}], events)
        self.assertEqual(out["A"]["positive"], {"2": 39.0})
        self.assertEqual(out["A"]["race"], {"2": 26.0})
        self.assertNotIn("B", out)


class PriceBlockTests(unittest.TestCase):
    def test_expected_change_from_last_two_races_and_the_error_spread(self):
        import csv as _csv
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = _csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                for g, pts in ((1, 40), (2, 40), (3, 40)):
                    w.writerow(["a", 1, g, "Race", "Total", pts])
                    w.writerow(["b", 1, g, "Race", "Total", 2])
            rows = [{"name": "A", "player_id": "a"}, {"name": "B", "player_id": "b"}]
            players = [{"name": "A", "price": 30.0, "ep": {"blend": 40.0}}, {"name": "B", "price": 5.0, "ep": {"blend": 2.0}}]
            out = ew.price_block(rows, players, events)
        self.assertEqual(out["A"], {"expected_change": 0.3, "p_up": 1.0})   # ppm 1.33 for a big player
        self.assertLess(out["B"]["expected_change"], 0.0)                    # 2 points on 5M is a fall

    def test_sprint_weekend_scales_the_next_result(self):
        import csv as _csv
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = _csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                for g in (1, 2):
                    w.writerow(["a", 1, g, "Race", "Total", 20])
            rows = [{"name": "A", "player_id": "a"}]
            players = [{"name": "A", "price": 30.0, "ep": {"blend": 20.0}}]
            plain = ew.price_block(rows, players, events)["A"]["expected_change"]
            sprint = ew.price_block(rows, players, events, sprint_ratio=2.0, sprint_next=True)["A"]["expected_change"]
        # next result 20 -> avg 20, ppm 0.67, -0.1; scaled to 60 -> avg 33.3, ppm 1.11, +0.1
        self.assertEqual(plain, -0.1)
        self.assertEqual(sprint, 0.1)


if __name__ == "__main__":
    unittest.main()
