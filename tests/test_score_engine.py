import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import rebuild_history as rh  # noqa: E402
import score_engine as se  # noqa: E402

RULES = se.load_rules(os.path.join(ROOT, "config", "scoring_rules.json"))


def row(driver, team, grid_eff, finish, classified=True, dsq=False, fastest=False):
    return {
        "driver_id": driver, "constructor_id": team, "grid_effective": grid_eff,
        "finish_position": finish, "classified": classified, "dsq": dsq,
        "fastest_lap": fastest,
    }


def quali(driver, team, pos, q2=True, q3=True, no_time=False):
    return {
        "driver_id": driver, "constructor_id": team, "position": pos,
        "reached_q2": q2 and not no_time, "reached_q3": q3 and not no_time, "no_time": no_time,
    }


def sample_race():
    return {
        "race_id": "2099-01",
        "qualifying": [
            quali("A", "X", 1),
            quali("B", "X", 4, no_time=True),
            quali("C", "Y", 2),
            quali("D", "Y", 3, q3=False),
        ],
        "sprint": None,
        "race": [
            row("A", "X", 1, 2, fastest=True),
            row("B", "X", 2, None, classified=False),
            row("C", "Y", 3, 1),
            row("D", "Y", 4, 3),
        ],
        "pit_stops": [],
        "overtakes": None,
        "driver_of_the_day": None,
    }


class NormalizeTests(unittest.TestCase):
    def test_classification_and_pit_lane_grid(self):
        rows = [
            {"Driver": {"driverId": "a"}, "Constructor": {"constructorId": "x"}, "number": "1",
             "grid": "3", "position": "1", "positionText": "1", "status": "Finished",
             "FastestLap": {"rank": "1"}},
            {"Driver": {"driverId": "b"}, "Constructor": {"constructorId": "x"}, "number": "5",
             "grid": "0", "position": "20", "positionText": "R", "status": "Retired",
             "FastestLap": {"rank": "9"}},
            {"Driver": {"driverId": "c"}, "Constructor": {"constructorId": "y"}, "number": "3",
             "grid": "0", "position": "4", "positionText": "4", "status": "Finished"},
            {"Driver": {"driverId": "d"}, "Constructor": {"constructorId": "y"}, "number": "7",
             "grid": "2", "position": "19", "positionText": "D", "status": "Disqualified"},
        ]
        out = {p["driver_id"]: p for p in rh.normalize_classification(rows)}
        self.assertEqual(out["a"]["grid_effective"], 3)
        self.assertEqual(out["d"]["grid_effective"], 2)
        # pit lane starters sit behind the last gridded car (slot 3), by car number
        self.assertEqual(out["c"]["grid_effective"], 4)
        self.assertEqual(out["b"]["grid_effective"], 5)
        self.assertTrue(out["c"]["pit_lane_start"])
        self.assertTrue(out["a"]["classified"])
        self.assertEqual(out["c"]["finish_position"], 4)
        self.assertFalse(out["b"]["classified"])
        self.assertIsNone(out["b"]["finish_position"])
        self.assertTrue(out["d"]["dsq"])
        self.assertFalse(out["d"]["classified"])
        self.assertTrue(out["a"]["fastest_lap"])
        self.assertFalse(out["b"]["fastest_lap"])

    def test_fastest_lap_unknown_when_api_has_none(self):
        rows = [{"Driver": {"driverId": "a"}, "Constructor": {"constructorId": "x"}, "number": "1",
                 "grid": "1", "position": "1", "positionText": "1", "status": "Finished"}]
        self.assertIsNone(rh.normalize_classification(rows)[0]["fastest_lap"])

    def test_qualifying(self):
        rows = [
            {"Driver": {"driverId": "a"}, "Constructor": {"constructorId": "x"}, "position": "1",
             "Q1": "1:20.1", "Q2": "1:19.5", "Q3": "1:18.9"},
            {"Driver": {"driverId": "b"}, "Constructor": {"constructorId": "x"}, "position": "20",
             "Q1": "", "Q2": "", "Q3": ""},
        ]
        out = {p["driver_id"]: p for p in rh.normalize_qualifying(rows)}
        self.assertTrue(out["a"]["reached_q3"])
        self.assertTrue(out["b"]["no_time"])
        self.assertFalse(out["b"]["reached_q2"])

    def test_repair_when_nobody_has_a_qualifying_time(self):
        rows = [{"driver_id": f"d{i}", "constructor_id": "x", "position": i, "q1": None, "q2": None,
                 "q3": None, "reached_q2": False, "reached_q3": False, "no_time": True}
                for i in range(1, 23)]
        fixed, repaired = rh.repair_missing_qualifying_times(rows)
        self.assertTrue(repaired)
        self.assertFalse(any(r["no_time"] for r in fixed))
        self.assertEqual(sum(r["reached_q3"] for r in fixed), 10)
        self.assertEqual(sum(r["reached_q2"] for r in fixed), 16)

    def test_driver_without_qualifying_row_gets_no_time_penalty(self):
        quali_rows = [
            {"driver_id": "A", "constructor_id": "X", "position": 1, "q1": "1:20", "q2": "1:19",
             "q3": "1:18", "reached_q2": True, "reached_q3": True, "no_time": False},
        ]
        race_rows = rh.normalize_classification([
            {"Driver": {"driverId": "A"}, "Constructor": {"constructorId": "X"}, "number": "1",
             "grid": "1", "position": "1", "positionText": "1", "status": "Finished"},
            {"Driver": {"driverId": "B"}, "Constructor": {"constructorId": "X"}, "number": "2",
             "grid": "2", "position": "2", "positionText": "2", "status": "Finished"},
        ])
        fixed, added = rh.add_missing_qualifiers(quali_rows, race_rows)
        self.assertEqual(added, ["B"])
        race = {"race_id": "t", "qualifying": fixed, "sprint": None, "race": race_rows,
                "pit_stops": [], "overtakes": None, "driver_of_the_day": None}
        scored = se.score_race_file(race, RULES)
        self.assertEqual(scored["drivers"]["B"]["items"]["qualifying.no_time_nc_dsq"], -5)
        self.assertEqual(scored["drivers"]["B"]["items"]["qualifying.position"], 0)
        # team has one driver in Q3, so the constructor bonus is the one-in-Q3 tier
        self.assertEqual(scored["constructors"]["X"]["items"]["qualifying.q2_q3_bonus"], 5)

    def test_no_repair_when_some_drivers_have_times(self):
        rows = [
            {"driver_id": "a", "position": 1, "no_time": False, "reached_q2": True, "reached_q3": True},
            {"driver_id": "b", "position": 2, "no_time": True, "reached_q2": False, "reached_q3": False},
        ]
        fixed, repaired = rh.repair_missing_qualifying_times(rows)
        self.assertFalse(repaired)
        self.assertTrue(fixed[1]["no_time"])

    def test_parse_seconds(self):
        self.assertEqual(rh.parse_seconds("22.5"), 22.5)
        self.assertAlmostEqual(rh.parse_seconds("1:02.3"), 62.3)
        self.assertIsNone(rh.parse_seconds(""))
        self.assertIsNone(rh.parse_seconds("abc"))


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.result = se.score_race_file(sample_race(), RULES)

    def test_driver_totals(self):
        d = self.result["drivers"]
        # A: quali 10, race result 18, lost 1 (-1), fastest lap 10
        self.assertEqual(d["A"]["total"], 37)
        self.assertEqual(d["A"]["total_no_negative"], 38)
        # B: no time -5, not classified -20, no positions lost for NC drivers
        self.assertEqual(d["B"]["total"], -25)
        self.assertEqual(d["B"]["total_no_negative"], 0)
        self.assertEqual(d["B"]["items"]["race.positions_lost"], 0)
        # C: quali 9, result 25, gained 2
        self.assertEqual(d["C"]["total"], 36)
        # D: quali 8, result 15, gained 1 (grid slot 4 -> P3)
        self.assertEqual(d["D"]["total"], 24)

    def test_constructor_totals(self):
        c = self.result["constructors"]
        # X: quali 10 - 5 + bonus 5 (one driver in Q3) + race drivers 18 - 20 - 1 + 10
        self.assertEqual(c["X"]["total"], 17)
        self.assertEqual(c["X"]["total_no_negative"], 43)
        # Y: quali 9 + 8 + bonus 5 + race 27 + 16
        self.assertEqual(c["Y"]["total"], 65)
        self.assertEqual(c["Y"]["total_no_negative"], 65)

    def test_flags_for_missing_inputs(self):
        self.assertEqual(
            self.result["flags"], ["driver_of_the_day_missing", "overtakes_missing", "pitstop_missing"]
        )

    def test_overtakes_and_dotd_when_available(self):
        race = sample_race()
        race["overtakes"] = {"race": {"C": 4}}
        race["driver_of_the_day"] = "C"
        r = se.score_race_file(race, RULES)
        self.assertEqual(r["drivers"]["C"]["total"], 36 + 4 + 10)
        # constructor does not get the driver of the day bonus, but does get overtakes
        self.assertEqual(r["constructors"]["Y"]["total"], 65 + 4)

    def test_sprint_positions_lost_cap(self):
        race = sample_race()
        race["sprint"] = [row("A", "X", 1, 20, fastest=None)]
        r = se.score_race_file(race, RULES)
        self.assertEqual(r["drivers"]["A"]["items"]["sprint.positions_lost"], -10)
        self.assertEqual(r["drivers"]["A"]["items"]["sprint.result"], 0)
        self.assertIn("sprint_fastest_lap_missing", r["flags"])

    def test_qualifying_bonus_tiers(self):
        cfg = RULES["sessions"]["qualifying"]["constructor"]
        self.assertEqual(se.qualifying_bonus(0, 0, cfg), ("neither_q2", -1))
        self.assertEqual(se.qualifying_bonus(1, 0, cfg), ("q2_q3_bonus", 1))
        self.assertEqual(se.qualifying_bonus(2, 0, cfg), ("q2_q3_bonus", 3))
        self.assertEqual(se.qualifying_bonus(2, 1, cfg), ("q2_q3_bonus", 5))
        self.assertEqual(se.qualifying_bonus(2, 2, cfg), ("q2_q3_bonus", 10))

    def test_pit_stops(self):
        cfg = RULES["sessions"]["race"]["constructor"]["pitstop"]
        stops = [
            {"constructor_id": "X", "stop_duration_seconds": 1.9},
            {"constructor_id": "X", "stop_duration_seconds": 2.6},
            {"constructor_id": "Y", "stop_duration_seconds": 2.3},
            {"constructor_id": "Y", "stop_duration_seconds": 3.4},
        ]
        out = se.score_pitstops(stops, cfg)
        # game data: one tier item per team and race, for the team's fastest stop (1.9s -> 20)
        self.assertEqual(out["X"]["pitstop"], 20)
        self.assertEqual(out["X"]["fastest_pitstop"], 5)
        every = se.score_pitstops(stops, dict(cfg, scored_stops="every_stop"))
        self.assertEqual(every["X"]["pitstop"], 22)
        self.assertEqual(out["X"]["world_record_bonus"], 0)
        self.assertEqual(out["Y"]["pitstop"], 5)
        record = se.score_pitstops([{"constructor_id": "Z", "stop_duration_seconds": 1.7}], cfg)
        self.assertEqual(record["Z"]["world_record_bonus"], 15)
        self.assertIsNone(se.score_pitstops([{"constructor_id": "Z", "stop_duration_seconds": None}], cfg))

    def test_pit_points_enter_constructor_total(self):
        race = sample_race()
        race["pit_stops"] = [{"constructor_id": "X", "stop_duration_seconds": 2.1}]
        r = se.score_race_file(race, RULES)
        self.assertNotIn("pitstop_missing", r["flags"])
        self.assertEqual(r["constructors"]["X"]["total"], 17 + 10 + 5)

    def test_season_totals(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("R01.json", "R02.json"):
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                    json.dump(sample_race(), f)
            with open(os.path.join(tmp, "_season_totals.json"), "w", encoding="utf-8") as f:
                f.write("{}")  # must be ignored
            season = se.score_season(tmp, RULES)
        self.assertEqual(season["races"], 2)
        self.assertEqual(season["drivers"]["A@X"]["total"], 74)
        self.assertEqual(season["constructors"]["Y"]["total_no_negative"], 130)

    def test_team_change_makes_two_stints(self):
        moved = sample_race()
        for part in ("qualifying", "race"):
            for r in moved[part]:
                if r["driver_id"] == "A":
                    r["constructor_id"] = "Z"
        with tempfile.TemporaryDirectory() as tmp:
            for name, race in (("R01.json", sample_race()), ("R02.json", moved)):
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                    json.dump(race, f)
            season = se.score_season(tmp, RULES)
        self.assertEqual(season["drivers"]["A@X"]["total"], 37)
        self.assertEqual(season["drivers"]["A@Z"]["total"], 37)
        self.assertEqual(season["drivers"]["A@Z"]["driver_id"], "A")
        # constructor Z only gets what A scored while driving for it
        self.assertEqual(season["constructors"]["Z"]["items"]["race.drivers.result"], 18)


if __name__ == "__main__":
    unittest.main()
