import csv
import json
import os
import random
import statistics
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import practice_adjust as pa  # noqa: E402
import practice_calibration as pc  # noqa: E402

TEAMS = ["Mercedes", "Ferrari", "McLaren", "Red Bull Racing", "Alpine", "Williams"]
SUFFIX = {1: "son", 2: "ski"}          # two drivers per team with different last names


def pace_rows(order, sessions="1+2+3"):
    """Driver rows of one weekend: `order` is the list of teams from the fastest to the slowest in practice."""
    rows = []
    for i, team in enumerate(order):
        for n in (1, 2):
            rows.append({"name": f"Pilot {team.split()[0]}{SUFFIX[n]}", "team": team, "sessions": sessions,
                         "best_gap_pct": 0.3 * i + 0.01 * n, "long_run_gap_pct": 0.4 * i + 0.01 * n})
    return rows


def world(weekends=8, seed=1):
    """Points of six constructors and their drivers; Mercedes strongest, Williams weakest."""
    rng = random.Random(seed)
    pts, skill = {}, {}
    for i, team in enumerate(TEAMS):
        key = pc.he.canonical_key(2, team)
        skill[key] = 2
        pts[key] = {g: 60 - 8 * i + rng.gauss(0, 3) for g in range(1, weekends + 1)}
        for n in (1, 2):
            dkey = pc.he.canonical_key(1, f"Pilot {team.split()[0]}{SUFFIX[n]}")
            skill[dkey] = 1
            pts[dkey] = {g: 20 - 3 * i + rng.gauss(0, 3) for g in range(1, weekends + 1)}
    return pts, skill


class CalendarTests(unittest.TestCase):
    def test_meeting_is_found_by_the_date_of_the_race(self):
        sessions = [
            {"session_name": "Practice 1", "meeting_key": 1, "date_start": "2024-03-01T11:30:00+00:00"},
            {"session_name": "Race", "meeting_key": 1, "date_start": "2024-03-03T15:00:00+00:00"},
            {"session_name": "Race", "meeting_key": 2, "date_start": "2024-03-10T15:00:00+00:00"},
        ]
        self.assertEqual(pc.meeting_key_for_date(sessions, "2024-03-03"), 1)
        self.assertEqual(pc.meeting_key_for_date(sessions, "2024-03-04"), 1)         # a day of tolerance for time zones
        self.assertEqual(pc.meeting_key_for_date(sessions, "2024-03-10"), 2)
        self.assertIsNone(pc.meeting_key_for_date(sessions, "2024-04-01"))

    def test_calendar_from_the_game_schedule_and_the_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            sched = os.path.join(tmp, "schedule.json")
            fixtures = [{"GamedayId": 3, "SessionType": "Race", "SessionStartDateISO8601": "2026-04-05T13:00:00+00:00", "MeetingName": "Test GP"},
                        {"GamedayId": 3, "SessionType": "Qualifying", "SessionStartDateISO8601": "2026-04-04T13:00:00+00:00", "MeetingName": "Test GP"},
                        {"GamedayId": 1, "SessionType": "Race", "SessionStartDateISO8601": "2026-03-15T13:00:00+00:00", "MeetingName": "First GP"}]
            with open(sched, "w", encoding="utf-8") as f:
                json.dump({"Data": {"fixtures": fixtures}}, f)
            cal = pc.calendar_from_schedule(sched)
            os.makedirs(os.path.join(tmp, "2024"))
            with open(os.path.join(tmp, "2024", "R02.json"), "w", encoding="utf-8") as f:
                json.dump({"round": 2, "race_name": "Saudi", "date": "2024-03-09"}, f)
            hist = pc.calendar_from_history(tmp, 2024)
        self.assertEqual([c["round"] for c in cal], [1, 3])
        self.assertEqual(cal[1]["date"], "2026-04-05")
        self.assertEqual(hist, [{"round": 2, "race_name": "Saudi", "date": "2024-03-09"}])


class SignalTests(unittest.TestCase):
    def test_practice_rank_per_team(self):
        ranks = pc.team_practice_rank(pace_rows(["Ferrari", "Mercedes", "McLaren", "Red Bull Racing", "Alpine", "Williams"]))
        self.assertEqual(ranks["ferrari"], 1.0)
        self.assertEqual(ranks["mercedes"], 2.0)
        self.assertEqual(ranks["williams"], 6.0)

    def test_a_team_better_in_practice_than_its_form_gets_a_positive_signal(self):
        pts, skill = world()
        # Williams (weakest by form, rank 6) is fastest in practice, Mercedes (rank 1) is slowest
        rows = pace_rows(["Williams", "Ferrari", "McLaren", "Red Bull Racing", "Alpine", "Mercedes"])
        sig = pc.team_signals(pts, skill, 8, rows)
        self.assertGreater(sig["williams"], 0)
        self.assertLess(sig["mercedes"], 0)
        self.assertGreater(sig["williams"], sig["ferrari"])

    def test_a_team_where_practice_confirms_the_form_gets_no_signal(self):
        pts, skill = world()
        sig = pc.team_signals(pts, skill, 8, pace_rows(TEAMS))
        self.assertTrue(all(abs(v) < 1e-9 for v in sig.values()))

    def test_practice_1_alone_halves_the_signal(self):
        pts, skill = world()
        order = ["Williams", "Ferrari", "McLaren", "Red Bull Racing", "Alpine", "Mercedes"]
        full = pc.team_signals(pts, skill, 8, pace_rows(order, "1+2+3"))
        half = pc.team_signals(pts, skill, 8, pace_rows(order, "1"))
        self.assertAlmostEqual(half["williams"], 0.5 * full["williams"])

    def test_not_enough_history_means_no_signal(self):
        pts, skill = world(weekends=8)
        self.assertEqual(pc.team_signals(pts, skill, 3, pace_rows(TEAMS)), {})

    def test_samples_for_constructors_and_for_their_drivers(self):
        pts, skill = world()
        rows = pace_rows(["Williams", "Ferrari", "McLaren", "Red Bull Racing", "Alpine", "Mercedes"])
        samples = pc.weekend_samples(pts, skill, 8, rows, "2024-8")
        kinds = [s["kind"] for s in samples]
        self.assertEqual(kinds.count("constructor"), 6)
        self.assertEqual(kinds.count("driver"), 12)
        williams = [s for s in samples if s["key"] == "williams"][0]
        driver = [s for s in samples if s["key"] == pc.he.canonical_key(1, "Pilot Williamsson")][0]
        self.assertEqual(driver["signal"], williams["signal"])                  # a driver gets the signal of his team
        self.assertTrue(all(s["weekend"] == "2024-8" for s in samples))


class RosterTests(unittest.TestCase):
    def test_a_reserve_driver_who_did_not_race_is_left_out_of_the_team_pace(self):
        pts, skill = world()
        rows = pace_rows(TEAMS) + [{"name": "Reserve RESERVE", "team": "Mercedes", "sessions": "1", "best_gap_pct": -5.0, "long_run_gap_pct": None}]
        kept = pc.racing_rows(rows, pts, 8)
        self.assertEqual(len(kept), 12)
        self.assertNotIn("Reserve RESERVE", [r["name"] for r in kept])

    def test_openf1_name_order_does_not_hide_a_driver(self):
        pts = {"zhou": {8: 5.0}}
        rows = [{"name": "ZHOU Guanyu", "team": "Kick Sauber"}, {"name": "Someone ELSE", "team": "X"}]
        self.assertEqual([r["name"] for r in pc.racing_rows(rows, pts, 8)], ["ZHOU Guanyu"])


class StatisticsTests(unittest.TestCase):
    def synthetic(self, true_slope, n_weekends=60, noise=6.0, seed=3):
        rng = random.Random(seed)
        out = []
        for w in range(n_weekends):
            for k in range(6):
                s = rng.uniform(-10, 10)
                out.append({"kind": "constructor", "key": f"t{k}", "weekend": w, "signal": s,
                            "residual": true_slope * s + rng.gauss(0, noise)})
                for d in range(2):
                    out.append({"kind": "driver", "key": f"d{k}{d}", "weekend": w, "signal": s,
                                "residual": pa.DRIVER_SHARE * true_slope * s + rng.gauss(0, noise / 2)})
        return out

    def test_slope_recovers_the_true_value_with_a_sensible_error(self):
        out = pc.slope([s for s in self.synthetic(0.3) if s["kind"] == "constructor"])
        self.assertAlmostEqual(out["slope"], 0.3, delta=3 * out["se"])
        self.assertGreater(out["se"], 0)
        self.assertEqual(out["weekends"], 60)

    def test_no_effect_gives_a_slope_near_zero_and_no_recommendation(self):
        samples = self.synthetic(0.0)
        rep = pc.report(samples, 60)
        self.assertLess(abs(rep["constructor_slope"]["slope"]), 3 * rep["constructor_slope"]["se"])
        self.assertEqual(rep["recommended_lam"], 0.0)

    def test_a_real_effect_is_found_and_recommended(self):
        rep = pc.report(self.synthetic(0.5), 60)
        self.assertGreater(rep["constructor_slope"]["slope"], 2 * rep["constructor_slope"]["se"])
        self.assertIn(rep["recommended_lam"], (0.25, 0.5, 0.75))
        self.assertAlmostEqual(rep["implied_driver_share"], pa.DRIVER_SHARE, delta=0.1)

    def test_nudge_applies_the_caps_and_the_minimum(self):
        big = {"kind": "constructor", "signal": 100.0}
        self.assertEqual(pc.nudge(big, 1.0), pa.CAP_CONSTRUCTOR)
        # a driver gets 0.4 of the constructor's nudge, which is already capped at 8, so the driver cap of 4 is never reached
        self.assertAlmostEqual(pc.nudge({"kind": "driver", "signal": 100.0}, 1.0), pa.DRIVER_SHARE * pa.CAP_CONSTRUCTOR)
        self.assertEqual(pc.nudge({"kind": "constructor", "signal": 1.0}, 0.25), 0.0)      # below the minimum change
        self.assertEqual(pc.nudge({"kind": "constructor", "signal": -10.0}, 0.5), -5.0)

    def test_lam_zero_is_the_plain_forecast(self):
        samples = self.synthetic(0.3)
        grid = pc.grid_mae(samples)
        plain = statistics.mean(abs(s["residual"]) for s in samples if s["kind"] == "constructor")
        self.assertAlmostEqual(grid[0.0]["constructor"], plain)


class FetchTests(unittest.TestCase):
    def test_fetch_skips_cached_weekends_respects_the_limit_and_notes_missing_meetings(self):
        sessions = [{"session_name": "Race", "meeting_key": 11, "date_start": "2024-03-03T15:00:00+00:00"},
                    {"session_name": "Race", "meeting_key": 12, "date_start": "2024-03-10T15:00:00+00:00"}]
        calendars = {2024: [{"round": 1, "race_name": "A", "date": "2024-03-03"}, {"round": 2, "race_name": "B", "date": "2024-03-10"},
                            {"round": 3, "race_name": "C", "date": "2024-03-17"}]}
        with tempfile.TemporaryDirectory() as tmp:
            with open(pc.cache_path(tmp, 2024, 1), "w", encoding="utf-8") as f:
                json.dump({"rows": [1]}, f)                                  # already there
            with mock.patch.object(pc.pp, "get", return_value=sessions) as get, \
                    mock.patch.object(pc.pp, "collect", return_value=([], {1: {}}, {}, {})) as collect, \
                    mock.patch.object(pc.pp, "build_rows", return_value=[{"name": "x"}]):
                n = pc.fetch([2024], calendars, tmp, max_new=2, log=lambda *_: None)
            self.assertEqual(n, 2)                                           # round 2 and round 3, round 1 was cached
            self.assertEqual(collect.call_count, 1)                          # round 3 has no meeting, nothing to collect
            self.assertEqual(get.call_count, 1)                              # the sessions of a year are fetched once
            with open(pc.cache_path(tmp, 2024, 3), encoding="utf-8") as f:
                self.assertIsNone(json.load(f)["meeting_key"])
            with open(pc.cache_path(tmp, 2024, 2), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["meeting_key"], 12)
            # a second run with a limit of one stops before doing more
            calendars[2024].append({"round": 4, "race_name": "D", "date": "2024-03-24"})
            with mock.patch.object(pc.pp, "get", return_value=sessions), mock.patch.object(pc.pp, "collect", return_value=([], {}, {}, {})), \
                    mock.patch.object(pc.pp, "build_rows", return_value=[]):
                self.assertEqual(pc.fetch([2024], calendars, tmp, max_new=0, log=lambda *_: None), 0)


class CommandLineTests(unittest.TestCase):
    def test_analyse_reads_the_cache_and_writes_the_report(self):
        pts, skill = world(weekends=10)
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
                for key, by_g in pts.items():
                    for g, v in by_g.items():
                        w.writerow([key, skill[key], g, "Race", "Total", round(v, 2)])
            cache = os.path.join(tmp, "cache")
            os.makedirs(cache)
            rng = random.Random(5)
            for g in range(5, 11):
                order = TEAMS[:]
                rng.shuffle(order)
                with open(pc.cache_path(cache, 2024, g), "w", encoding="utf-8") as f:
                    json.dump({"year": 2024, "round": g, "meeting_key": g, "race_name": "x", "rows": pace_rows(order)}, f)
            out = os.path.join(tmp, "calibration.json")
            code = pc.main(["analyse", "--events", f"2024={events}", "--cache", cache, "--out", out])
            with open(out, encoding="utf-8") as f:
                rep = json.load(f)
        self.assertEqual(code, 0)
        self.assertEqual(rep["weekends"], 6)
        self.assertEqual(rep["constructor_samples"], 36)
        self.assertEqual(rep["driver_samples"], 72)
        self.assertIn("recommended_lam", rep)

    def test_a_season_without_an_events_table_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            samples, weekends = pc.collect_samples({2031: os.path.join(tmp, "missing.csv")}, tmp)
        self.assertEqual((samples, weekends), ([], 0))

    def test_analyse_without_data_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
            code = pc.main(["analyse", "--events", f"2024={events}", "--cache", os.path.join(tmp, "none"), "--out", os.path.join(tmp, "o.json")])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
