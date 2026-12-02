import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import practice_pace as pp  # noqa: E402


def lap(driver, number, seconds, pit_out=False):
    return {"driver_number": driver, "lap_number": number, "lap_duration": seconds, "is_pit_out_lap": pit_out}


class SessionTests(unittest.TestCase):
    def test_practice_number(self):
        self.assertEqual(pp.practice_number("Practice 2"), 2)
        self.assertIsNone(pp.practice_number("Qualifying"))
        self.assertIsNone(pp.practice_number("Race"))

    def test_pick_sessions_by_meeting_and_end_time(self):
        now = datetime(2026, 12, 4, 20, 0, tzinfo=timezone.utc)
        sessions = [
            {"session_key": 1, "session_name": "Practice 1", "meeting_key": 7, "location": "Yas Island",
             "date_start": "2026-12-04T09:30:00+00:00", "date_end": "2026-12-04T10:30:00+00:00"},
            {"session_key": 2, "session_name": "Practice 2", "meeting_key": 7, "location": "Yas Island",
             "date_start": "2026-12-04T13:00:00+00:00", "date_end": "2026-12-04T14:00:00+00:00"},
            {"session_key": 3, "session_name": "Practice 3", "meeting_key": 7, "location": "Yas Island",
             "date_start": "2026-12-05T10:30:00+00:00", "date_end": "2026-12-05T11:30:00+00:00"},
            {"session_key": 4, "session_name": "Qualifying", "meeting_key": 7, "location": "Yas Island",
             "date_start": "2026-12-05T14:00:00+00:00", "date_end": "2026-12-05T15:00:00+00:00"},
            {"session_key": 5, "session_name": "Practice 1", "meeting_key": 6, "location": "Lusail",
             "date_start": "2026-11-27T09:30:00+00:00", "date_end": "2026-11-27T10:30:00+00:00"},
        ]
        finished = pp.pick_sessions(sessions, meeting_text="yas", now=now)
        self.assertEqual([s["session_key"] for s in finished], [1, 2])
        everything = pp.pick_sessions(sessions, meeting_key=7, only_finished=False, now=now)
        self.assertEqual([s["session_key"] for s in everything], [1, 2, 3])


class PaceTests(unittest.TestCase):
    def test_best_laps_skip_out_laps_and_missing_times(self):
        laps = [lap(1, 1, 80.0, pit_out=True), lap(1, 2, 85.0), lap(1, 3, None), lap(2, 1, 84.0)]
        self.assertEqual(pp.best_laps(laps), {1: 85.0, 2: 84.0})

    def test_long_run_removes_out_lap_in_lap_and_outlier(self):
        times = [90.0, 90.2, 90.1, 99.0, 90.3, 90.2, 90.1]       # laps 3 to 9, lap 5 is an outlier
        laps = [lap(1, 2, 100.0, pit_out=True)] + [lap(1, 3 + i, t) for i, t in enumerate(times)]
        laps.append(lap(1, 10, 95.0))                            # in lap, not used
        stints = [{"driver_number": 1, "lap_start": 2, "lap_end": 10, "compound": "MEDIUM"}]
        runs = pp.long_runs(laps, stints)
        self.assertEqual(runs[1]["laps"], 6)
        self.assertAlmostEqual(runs[1]["median"], 90.15)
        self.assertEqual(runs[1]["compound"], "MEDIUM")

    def test_short_stints_are_ignored(self):
        laps = [lap(2, n, 91.0) for n in range(2, 6)]
        stints = [{"driver_number": 2, "lap_start": 2, "lap_end": 6, "compound": "SOFT"}]
        self.assertEqual(pp.long_runs(laps, stints), {})

    def test_gap_percent(self):
        gaps = pp.gap_percent({1: 80.0, 2: 80.8})
        self.assertAlmostEqual(gaps[1], 0.0)
        self.assertAlmostEqual(gaps[2], 1.0)

    def test_session_weights_favour_later_sessions(self):
        per_session = {
            1: {7: {"best_gap_pct": 0.5, "long_run_gap_pct": None}},
            2: {7: {"best_gap_pct": 0.2, "long_run_gap_pct": 0.4}},
        }
        combined = pp.combine_sessions(per_session)
        self.assertAlmostEqual(combined[7]["best_gap_pct"], (0.5 * 0.5 + 1.0 * 0.2) / 1.5)
        self.assertAlmostEqual(combined[7]["long_run_gap_pct"], 0.4)
        self.assertEqual(combined[7]["sessions"], [1, 2])


class TeamTests(unittest.TestCase):
    def test_team_key(self):
        self.assertEqual(pp.team_key("Red Bull Racing"), "red_bull")
        self.assertEqual(pp.team_key("Racing Bulls"), "racing_bulls")
        self.assertEqual(pp.team_key("RB"), "racing_bulls")
        self.assertEqual(pp.team_key("Haas F1 Team"), "haas")
        self.assertEqual(pp.team_key("Kick Sauber"), "audi")
        self.assertEqual(pp.team_key("Audi"), "audi")
        self.assertEqual(pp.team_key("Aston Martin"), "aston_martin")

    def test_team_table_and_comparison(self):
        drivers = [
            {"team": "Mercedes", "best_gap_pct": 0.0, "long_run_gap_pct": 0.3},
            {"team": "Mercedes", "best_gap_pct": 0.2, "long_run_gap_pct": 0.1},
            {"team": "McLaren", "best_gap_pct": 0.1, "long_run_gap_pct": 0.0},
            {"team": "McLaren", "best_gap_pct": 0.3, "long_run_gap_pct": 0.2},
        ]
        teams = pp.team_table(drivers)
        by = {t["team_key"]: t for t in teams}
        self.assertEqual(by["mercedes"]["best_rank"], 1)       # mean 0.1 against 0.2
        self.assertEqual(by["mclaren"]["long_run_rank"], 1)    # mean 0.1 against 0.2
        baseline = [
            {"type": "constructor", "name": "Mercedes", "form": "72.8"},
            {"type": "constructor", "name": "McLaren", "form": "56.6"},
            {"type": "driver", "name": "Someone", "form": "30"},
        ]
        compared = {t["team_key"]: t for t in pp.compare_with_baseline(teams, baseline)}
        self.assertEqual(compared["mercedes"]["form_rank"], 1)
        self.assertEqual(compared["mclaren"]["form_rank"], 2)
        self.assertEqual(compared["mclaren"]["practice_rank_avg"], 1.5)
        self.assertEqual(compared["mclaren"]["rank_shift"], 0.5)


class EndToEndTests(unittest.TestCase):
    def test_main_with_stubbed_api(self):
        import csv as csvmod
        import io
        import tempfile
        from contextlib import redirect_stdout

        def fake_get(path, params=None, **_):
            key = (params or {}).get("session_key")
            if path == "sessions":
                return [{"session_key": 11, "session_name": "Practice 1", "meeting_key": 7, "location": "Yas Island",
                         "date_start": "2026-12-04T09:30:00+00:00", "date_end": "2026-12-04T10:30:00+00:00"}]
            if path == "drivers":
                return [{"driver_number": 1, "full_name": "Driver One", "team_name": "Mercedes", "name_acronym": "ONE"},
                        {"driver_number": 2, "full_name": "Driver Two", "team_name": "McLaren", "name_acronym": "TWO"}]
            if path == "laps" and key == 11:
                laps = []
                for n, base in ((1, 90.0), (2, 90.5)):
                    laps += [lap(n, i, base + 0.05 * i) for i in range(2, 10)]
                    laps.append(lap(n, 11, base - 5.0))     # one fast lap each
                return laps
            if path == "stints" and key == 11:
                return [{"driver_number": 1, "lap_start": 2, "lap_end": 10, "compound": "MEDIUM"},
                        {"driver_number": 2, "lap_start": 2, "lap_end": 10, "compound": "MEDIUM"}]
            return []

        original = pp.get
        pp.get = fake_get
        try:
            with tempfile.TemporaryDirectory() as tmp:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = pp.main(["--year", "2026", "--meeting", "Yas", "--out", tmp, "--include-unfinished"])
                with open(os.path.join(tmp, "driver_pace.csv"), encoding="utf-8") as f:
                    drivers = list(csvmod.DictReader(f))
                with open(os.path.join(tmp, "team_pace.csv"), encoding="utf-8") as f:
                    teams = list(csvmod.DictReader(f))
        finally:
            pp.get = original
        self.assertEqual(code, 0)
        self.assertEqual(drivers[0]["name"], "Driver One")            # faster long run comes first
        self.assertEqual(teams[0]["team"], "Mercedes")
        self.assertIn("TEAMS", buf.getvalue())


class NoSessionTests(unittest.TestCase):
    def test_status_file_when_nothing_matches(self):
        import io
        import json as jsonmod
        import tempfile
        from contextlib import redirect_stdout

        def fake_get(path, params=None, **_):
            if path == "sessions":
                return [{"session_key": 1, "session_name": "Race", "meeting_key": 1, "location": "Lusail",
                         "country_name": "Qatar", "circuit_short_name": "Lusail"}]
            return []

        original = pp.get
        pp.get = fake_get
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with redirect_stdout(io.StringIO()):
                    code = pp.main(["--year", "2026", "--meeting", "Qatar", "--out", tmp])
                with open(os.path.join(tmp, "status.json"), encoding="utf-8") as f:
                    status = jsonmod.load(f)
        finally:
            pp.get = original
        self.assertEqual(code, 1)
        self.assertEqual(status["sessions_returned_for_year"], 1)
        self.assertIn("Lusail / Qatar / Lusail", status["available_places"])


class AliasTests(unittest.TestCase):
    def test_abu_dhabi_matches_yas_marina(self):
        sessions = [
            {"session_key": 1, "session_name": "Practice 1", "meeting_key": 9, "location": "Yas Marina",
             "country_name": "United Arab Emirates", "circuit_short_name": "Yas Marina Circuit",
             "date_start": "2026-12-04T09:30:00+00:00", "date_end": "2026-12-04T10:30:00+00:00"},
            {"session_key": 2, "session_name": "Practice 1", "meeting_key": 8, "location": "Lusail",
             "country_name": "Qatar", "circuit_short_name": "Lusail",
             "date_start": "2026-11-27T13:30:00+00:00", "date_end": "2026-11-27T14:30:00+00:00"},
        ]
        got = pp.pick_sessions(sessions, meeting_text="Abu Dhabi", only_finished=False)
        self.assertEqual([s["session_key"] for s in got], [1])
        got = pp.pick_sessions(sessions, meeting_text="Qatar", only_finished=False)
        self.assertEqual([s["session_key"] for s in got], [2])

    def test_status_says_when_sessions_match_but_have_not_ended(self):
        import io
        import json as jsonmod
        import tempfile
        from contextlib import redirect_stdout

        def fake_get(path, params=None, **_):
            if path == "sessions":
                return [{"session_key": 1, "session_name": "Practice 1", "meeting_key": 9, "location": "Yas Marina",
                         "country_name": "United Arab Emirates", "circuit_short_name": "Yas Marina Circuit",
                         "date_start": "2999-12-04T09:30:00+00:00", "date_end": "2999-12-04T10:30:00+00:00"}]
            return []

        original = pp.get
        pp.get = fake_get
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with redirect_stdout(io.StringIO()):
                    code = pp.main(["--year", "2026", "--meeting", "Abu Dhabi", "--out", tmp])
                with open(os.path.join(tmp, "status.json"), encoding="utf-8") as f:
                    status = jsonmod.load(f)
        finally:
            pp.get = original
        self.assertEqual(code, 1)
        self.assertIn("none has ended yet", status["result"])
        self.assertEqual(len(status["matched_sessions"]), 1)


class EmptyDataTests(unittest.TestCase):
    def test_sessions_found_but_no_laps_leaves_a_summary_and_fails(self):
        import io
        import json as jsonmod
        import tempfile
        from contextlib import redirect_stdout

        def fake_get(path, params=None, **_):
            if path == "sessions":
                return [{"session_key": 5, "session_name": "Practice 1", "meeting_key": 8, "location": "Lusail",
                         "country_name": "Qatar", "circuit_short_name": "Lusail",
                         "date_start": "2026-11-27T13:30:00+00:00", "date_end": "2026-11-27T14:30:00+00:00"}]
            if path == "laps":
                raise RuntimeError("giving up on laps")
            return []

        original = pp.get
        pp.get = fake_get
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with redirect_stdout(io.StringIO()):
                    code = pp.main(["--year", "2026", "--meeting", "Qatar", "--out", tmp])
                with open(os.path.join(tmp, "run_summary.json"), encoding="utf-8") as f:
                    summary = jsonmod.load(f)
        finally:
            pp.get = original
        self.assertEqual(code, 1)
        info = summary["per_session_counts"]["Practice 1 (5)"]
        self.assertEqual(info["laps"], 0)
        self.assertIn("giving up on laps", info["errors"][0])


class RosterTests(unittest.TestCase):
    def test_rookie_outside_the_roster_is_left_out_of_team_averages(self):
        rows = [
            {"name": "Lance STROLL", "team": "Aston Martin", "best_gap_pct": 4.0, "long_run_gap_pct": 6.0},
            {"name": "Jak CRAWFORD", "team": "Aston Martin", "best_gap_pct": 3.7, "long_run_gap_pct": 1.3},
            {"name": "Rafael CAMARA", "team": "Haas F1 Team", "best_gap_pct": 3.0, "long_run_gap_pct": 4.0},
        ]
        baseline = [{"type": "driver", "name": "Lance Stroll"}, {"type": "driver", "name": "Rafael Câmara"},
                    {"type": "constructor", "name": "Aston Martin"}]
        kept, dropped = pp.filter_to_roster(rows, baseline)
        self.assertEqual([r["name"] for r in kept], ["Lance STROLL", "Rafael CAMARA"])
        self.assertEqual(dropped, ["Jak CRAWFORD"])
        teams = {t["team_key"]: t for t in pp.team_table(kept)}
        self.assertAlmostEqual(teams["aston_martin"]["long_run_gap_pct"], 6.0)


class AutoTests(unittest.TestCase):
    SESSIONS = [
        {"session_key": 1, "session_name": "Practice 1", "meeting_key": 7, "location": "Lusail", "country_name": "Qatar",
         "circuit_short_name": "Lusail", "date_start": "2026-11-27T13:30:00+00:00", "date_end": "2026-11-27T14:30:00+00:00"},
        {"session_key": 2, "session_name": "Race", "meeting_key": 7, "location": "Lusail", "country_name": "Qatar",
         "circuit_short_name": "Lusail", "date_start": "2026-11-29T16:00:00+00:00", "date_end": "2026-11-29T18:00:00+00:00"},
        {"session_key": 3, "session_name": "Practice 1", "meeting_key": 8, "location": "Yas Marina",
         "country_name": "United Arab Emirates", "circuit_short_name": "Yas Marina Circuit",
         "date_start": "2026-12-04T09:30:00+00:00", "date_end": "2026-12-04T10:30:00+00:00"},
        {"session_key": 4, "session_name": "Race", "meeting_key": 8, "location": "Yas Marina",
         "country_name": "United Arab Emirates", "circuit_short_name": "Yas Marina Circuit",
         "date_start": "2026-12-06T13:00:00+00:00", "date_end": "2026-12-06T15:00:00+00:00"},
    ]

    def test_auto_meeting_picks_the_weekend_in_progress(self):
        at = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
        self.assertEqual(pp.auto_meeting_key(self.SESSIONS, now=at), 8)
        qatar = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(pp.auto_meeting_key(self.SESSIONS, now=qatar), 7)

    def test_auto_meeting_is_none_between_weekends(self):
        quiet = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.assertIsNone(pp.auto_meeting_key(self.SESSIONS, now=quiet))

    def test_only_new_gate_and_state(self):
        import io
        import json as jsonmod
        import tempfile
        from contextlib import redirect_stdout

        def fake_get(path, params=None, **_):
            key = (params or {}).get("session_key")
            if path == "sessions":
                return [dict(self.SESSIONS[0])]
            if path == "drivers":
                return [{"driver_number": 1, "full_name": "Driver One", "team_name": "Mercedes", "name_acronym": "ONE"}]
            if path == "laps" and key == 1:
                return [lap(1, i, 90.0 + 0.05 * i) for i in range(2, 10)] + [lap(1, 11, 85.0)]
            if path == "stints" and key == 1:
                return [{"driver_number": 1, "lap_start": 2, "lap_end": 10, "compound": "MEDIUM"}]
            return []

        original = pp.get
        pp.get = fake_get
        try:
            with tempfile.TemporaryDirectory() as tmp:
                state = os.path.join(tmp, "state.json")
                args = ["--year", "2026", "--meeting-key", "7", "--meeting", "", "--only-new", "--state", state,
                        "--out", tmp, "--include-unfinished"]
                with redirect_stdout(io.StringIO()):
                    first = pp.main(args)
                with open(state, encoding="utf-8") as f:
                    saved = jsonmod.load(f)
                with redirect_stdout(io.StringIO()):
                    second = pp.main(args[:-1])        # without --include-unfinished
        finally:
            pp.get = original
        self.assertEqual(first, 0)
        self.assertEqual(saved["processed"]["7"], [1])
        self.assertEqual(second, 3)                    # nothing new (and the session is long over anyway)


if __name__ == "__main__":
    unittest.main()
