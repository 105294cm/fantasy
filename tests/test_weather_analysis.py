import csv
import json
import os
import random
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import weather_analysis as wa  # noqa: E402


class SummaryTests(unittest.TestCase):
    def test_summary_counts_the_records_with_rain(self):
        recs = [{"date": f"2024-05-05T13:{m:02d}:00+00:00", "rainfall": 1 if m < 15 else 0, "air_temperature": 20.0,
                 "track_temperature": 30.0, "humidity": 60, "wind_speed": 2.0} for m in range(0, 60)]
        s = wa.summarise(recs)
        self.assertEqual(s["records"], 60)
        self.assertEqual(s["rain_records"], 15)
        self.assertAlmostEqual(s["rain_share"], 0.25)
        self.assertEqual(s["track_temperature"], 30.0)

    def test_only_the_session_window_counts(self):
        recs = [{"date": "2024-05-05T12:00:00+00:00", "rainfall": 1}, {"date": "2024-05-05T14:00:00+00:00", "rainfall": 0},
                {"date": "2024-05-05T16:00:00+00:00", "rainfall": 1}]
        start = datetime(2024, 5, 5, 13, 0, tzinfo=timezone.utc)
        end = datetime(2024, 5, 5, 15, 0, tzinfo=timezone.utc)
        s = wa.summarise(recs, start, end)
        self.assertEqual((s["records"], s["rain_records"]), (1, 0))

    def test_no_records_and_odd_values(self):
        self.assertEqual(wa.summarise([]), {"records": 0})
        self.assertEqual(wa.summarise(None), {"records": 0})
        self.assertEqual(wa.summarise([{"rainfall": None}, {"rainfall": "0"}])["rain_records"], 0)

    def test_categories(self):
        self.assertEqual(wa.classify({"records": 60, "rain_records": 0, "rain_share": 0.0}), "dry")
        self.assertEqual(wa.classify({"records": 60, "rain_records": 5, "rain_share": 0.08}), "some rain")
        self.assertEqual(wa.classify({"records": 60, "rain_records": 15, "rain_share": 0.25}), "wet")
        self.assertIsNone(wa.classify({"records": 0}))
        self.assertIsNone(wa.classify(None))

    def test_sessions_of_a_meeting(self):
        sessions = [{"meeting_key": 1, "session_name": "Race", "session_key": 10}, {"meeting_key": 1, "session_name": "Qualifying", "session_key": 9},
                    {"meeting_key": 1, "session_name": "Practice 1", "session_key": 7}, {"meeting_key": 2, "session_name": "Race", "session_key": 20}]
        got = wa.sessions_of_meeting(sessions, 1)
        self.assertEqual(sorted(got), ["Qualifying", "Race"])
        self.assertEqual(got["Race"]["session_key"], 10)


class FetchTests(unittest.TestCase):
    def test_fetch_caches_skips_and_respects_the_limit(self):
        sessions = [{"session_name": "Race", "meeting_key": 5, "session_key": 50, "date_start": "2024-03-03T15:00:00+00:00", "date_end": "2024-03-03T17:00:00+00:00"},
                    {"session_name": "Qualifying", "meeting_key": 5, "session_key": 49, "date_start": "2024-03-02T15:00:00+00:00", "date_end": "2024-03-02T16:00:00+00:00"}]
        weather = [{"date": "2024-03-03T15:30:00+00:00", "rainfall": 1}, {"date": "2024-03-03T16:00:00+00:00", "rainfall": 0}]
        calendars = {2024: [{"round": 1, "race_name": "A", "date": "2024-03-03"}, {"round": 2, "race_name": "B", "date": "2024-03-10"},
                            {"round": 3, "race_name": "C", "date": "2024-03-17"}]}

        def fake_get(path, params=None, **kwargs):
            return sessions if path == "sessions" else weather

        with tempfile.TemporaryDirectory() as tmp:
            with open(wa.cache_path(tmp, 2024, 3), "w", encoding="utf-8") as f:
                json.dump({"year": 2024, "round": 3}, f)                        # round 3 is already there
            with mock.patch.object(wa.pp, "get", side_effect=fake_get) as get:
                n = wa.fetch([2024], calendars, tmp, max_new=5, log=lambda *_: None)
            self.assertEqual(n, 2)
            with open(wa.cache_path(tmp, 2024, 1), encoding="utf-8") as f:
                d = json.load(f)
            with open(wa.cache_path(tmp, 2024, 2), encoding="utf-8") as f:
                self.assertIsNone(json.load(f)["meeting_key"])                   # no meeting on that date
            self.assertEqual(d["meeting_key"], 5)
            self.assertEqual(d["race"]["rain_records"], 1)
            self.assertEqual(sorted(k for k in d if k in ("race", "qualifying")), ["qualifying", "race"])
            self.assertEqual(get.call_count, 1 + 2)                              # the sessions once, the weather of race and qualifying
            with mock.patch.object(wa.pp, "get", side_effect=fake_get):
                self.assertEqual(wa.fetch([2024], calendars, tmp, max_new=0, log=lambda *_: None), 0)


def write_events(path, wet_rounds, rounds=24, drivers=14, wet_noise=2.0, compression=0.0, seed=7):
    """Drivers with a true level; in wet rounds the noise is larger and the field is squeezed together."""
    rng = random.Random(seed)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
        for g in range(1, rounds + 1):
            wet = g in wet_rounds
            for i in range(drivers):
                level = 20 - 1.4 * i
                noise = rng.gauss(0, 4 * (wet_noise if wet else 1.0))
                value = level - (compression * (level - 12) if wet else 0.0) + noise
                pid = f"d{i}"
                w.writerow([pid, 1, g, "Race", "Total", round(max(value, -5) * 0.8, 2)])
                w.writerow([pid, 1, g, "Qualifying", "Total", round(max(value, -5) * 0.2, 2)])
                w.writerow([pid, 1, g, "Race", "Race Position", max(0, 10 - i)])
                w.writerow([pid, 1, g, "Race", "Race not classified", -20 if (wet and rng.random() < 0.25) or rng.random() < 0.05 else 0])
                w.writerow([pid, 1, g, "Race", "Race position gained", max(0, int(rng.gauss(2, 1)))])
                w.writerow([pid, 1, g, "Race", "Race Position lost", -max(0, int(rng.gauss(1, 1)))])
                w.writerow([pid, 1, g, "Qualifying", "Qualifying Position", max(0, 10 - i)])


def write_weather(cache, season, wet_rounds, some_rounds=(), rounds=24):
    os.makedirs(cache, exist_ok=True)
    for g in range(1, rounds + 1):
        if g in wet_rounds:
            race = {"records": 100, "rain_records": 60, "rain_share": 0.6}
        elif g in some_rounds:
            race = {"records": 100, "rain_records": 8, "rain_share": 0.08}
        else:
            race = {"records": 100, "rain_records": 0, "rain_share": 0.0}
        with open(wa.cache_path(cache, season, g), "w", encoding="utf-8") as f:
            json.dump({"year": season, "round": g, "race_name": "x", "meeting_key": g, "race": race, "qualifying": {"records": 50, "rain_records": 0, "rain_share": 0.0}}, f)


class FailureTests(unittest.TestCase):
    """The server sometimes gives up on one request (the run that failed on São Paulo 2026): the other weekends must still be saved."""

    def setUp(self):
        self.sessions = [
            {"session_name": "Race", "meeting_key": 5, "session_key": 50, "date_start": "2024-03-03T15:00:00+00:00", "date_end": "2024-03-03T17:00:00+00:00"},
            {"session_name": "Qualifying", "meeting_key": 5, "session_key": 49, "date_start": "2024-03-02T15:00:00+00:00", "date_end": "2024-03-02T16:00:00+00:00"},
            {"session_name": "Race", "meeting_key": 6, "session_key": 60, "date_start": "2024-03-10T15:00:00+00:00", "date_end": "2024-03-10T17:00:00+00:00"},
            {"session_name": "Qualifying", "meeting_key": 6, "session_key": 59, "date_start": "2024-03-09T15:00:00+00:00", "date_end": "2024-03-09T16:00:00+00:00"},
        ]
        self.calendars = {2024: [{"round": 1, "race_name": "A", "date": "2024-03-03"}, {"round": 2, "race_name": "B", "date": "2024-03-10"}]}
        self.weather = [{"date": "2024-03-03T15:30:00+00:00", "rainfall": 0}, {"date": "2024-03-10T15:30:00+00:00", "rainfall": 1},
                        {"date": "2024-03-03T15:40:00+00:00", "rainfall": 0}, {"date": "2024-03-02T15:30:00+00:00", "rainfall": 0},
                        {"date": "2024-03-09T15:30:00+00:00", "rainfall": 0}]

    def getter(self, failing):
        def fake_get(path, params=None, **kwargs):
            if path == "sessions":
                return self.sessions
            if params["session_key"] in failing:
                raise RuntimeError(f"giving up on weather?session_key={params['session_key']}")
            return self.weather
        return fake_get

    def read(self, tmp, rnd):
        with open(wa.cache_path(tmp, 2024, rnd), encoding="utf-8") as f:
            return json.load(f)

    def test_one_failing_session_does_not_stop_the_other_weekends(self):
        logs = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(wa.pp, "get", side_effect=self.getter({50})):
            n = wa.fetch([2024], self.calendars, tmp, max_new=10, log=logs.append)
            first, second = self.read(tmp, 1), self.read(tmp, 2)
        self.assertEqual(n, 2)
        self.assertIn("Race", first["errors"])
        self.assertEqual(first["attempts"], 1)
        self.assertIn("qualifying", first)                         # the session that worked is kept
        self.assertNotIn("race", first)
        self.assertNotIn("errors", second)                         # the next weekend is complete
        self.assertEqual(second["race"]["rain_records"], 1)
        self.assertTrue(any("tried again" in line for line in logs))

    def test_the_failed_session_is_retried_and_only_that_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(wa.pp, "get", side_effect=self.getter({50})):
                wa.fetch([2024], self.calendars, tmp, max_new=10, log=lambda *_: None)
            calls = []
            inner = self.getter(set())

            def spy(path, params=None, **kwargs):
                calls.append((path, (params or {}).get("session_key")))
                return inner(path, params, **kwargs)

            with mock.patch.object(wa.pp, "get", side_effect=spy):
                n = wa.fetch([2024], self.calendars, tmp, max_new=10, log=lambda *_: None)
            fixed = self.read(tmp, 1)
        self.assertEqual(n, 1)                                     # only the weekend with the failure
        self.assertEqual([c for c in calls if c[0] == "weather"], [("weather", 50)])    # and only its race session
        self.assertNotIn("errors", fixed)
        self.assertNotIn("attempts", fixed)
        self.assertIn("race", fixed)
        self.assertIn("qualifying", fixed)

    def test_after_the_last_attempt_it_is_given_up_and_the_analysis_skips_that_race(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(wa.pp, "get", side_effect=self.getter({50})):
                for _ in range(wa.MAX_ATTEMPTS):
                    wa.fetch([2024], self.calendars, tmp, max_new=10, log=lambda *_: None)
                again = wa.fetch([2024], self.calendars, tmp, max_new=10, log=lambda *_: None)
            self.assertEqual(again, 0)                             # nothing left to try
            self.assertEqual(self.read(tmp, 1)["attempts"], wa.MAX_ATTEMPTS)
            weather = wa.load_weather(tmp)
        self.assertIsNone(weather[(2024, 1)]["race"])              # no weather, left out of the groups
        self.assertEqual(weather[(2024, 2)]["race"], "wet")

    def test_the_limit_counts_weekends_and_failed_ones_count_too(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(wa.pp, "get", side_effect=self.getter({50})):
            self.assertEqual(wa.fetch([2024], self.calendars, tmp, max_new=1, log=lambda *_: None), 1)
            self.assertFalse(os.path.exists(wa.cache_path(tmp, 2024, 2)))


class AnalysisTests(unittest.TestCase):
    WET = {4, 9, 13, 17, 21}

    def run_case(self, **kw):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        events = os.path.join(tmp.name, "events.csv")
        write_events(events, self.WET, **kw)
        cache = os.path.join(tmp.name, "w")
        write_weather(cache, 2024, self.WET)
        return wa.analyse({2024: events}, cache)

    def test_a_noisier_wet_race_shows_a_larger_spread(self):
        res = self.run_case(wet_noise=2.5)
        r = res["spread_ratio_drivers"]
        self.assertGreater(r["ratio"], 1.4)
        self.assertGreater(r["low"], 1.0)
        self.assertEqual(res["groups"]["wet"]["races"] + res["groups"]["dry"]["races"], res["races"])
        self.assertGreater(res["groups"]["wet"]["dnf_rate"], res["groups"]["dry"]["dnf_rate"])

    def test_without_a_weather_effect_the_ratio_is_near_one(self):
        res = self.run_case(wet_noise=1.0)
        r = res["spread_ratio_drivers"]
        self.assertLess(r["low"], 1.0 + 0.05)
        self.assertGreater(r["high"], 1.0 - 0.05)
        self.assertLess(abs(r["ratio"] - 1.0), 0.35)

    def test_a_squeezed_field_shows_as_a_more_negative_compression_slope(self):
        res = self.run_case(wet_noise=1.0, compression=0.5)
        c = res["compression_drivers"]
        self.assertLess(c["wet-ish"]["slope"], c["dry"]["slope"] - 0.2)
        none = self.run_case(wet_noise=1.0, compression=0.0)["compression_drivers"]
        self.assertLess(abs(none["wet-ish"]["slope"] - none["dry"]["slope"]), 0.3)

    def test_counts_per_season_and_the_specialists_test_run(self):
        res = self.run_case()
        self.assertEqual(res["counts"][2024]["wet"], 5)
        self.assertEqual(res["counts"][2024]["dry"], 19)
        self.assertIn("slope", res["wet_specialists"])

    def test_races_without_weather_are_left_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "e.csv")
            write_events(events, self.WET)
            cache = os.path.join(tmp, "w")
            write_weather(cache, 2024, self.WET)
            for g in range(1, 13):
                os.remove(wa.cache_path(cache, 2024, g))
            res = wa.analyse({2024: events}, cache)
        self.assertLess(res["races"], 13)

    def test_too_few_wet_races_gives_no_ratio(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "e.csv")
            write_events(events, {5})
            cache = os.path.join(tmp, "w")
            write_weather(cache, 2024, {5})
            self.assertIsNone(wa.analyse({2024: events}, cache)["spread_ratio_drivers"])


class CommandLineTests(unittest.TestCase):
    def test_analyse_writes_the_report_and_says_so_when_there_is_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = os.path.join(tmp, "e.csv")
            write_events(events, {4, 9, 13, 17, 21})
            cache = os.path.join(tmp, "w")
            write_weather(cache, 2024, {4, 9, 13, 17, 21})
            out = os.path.join(tmp, "analysis.json")
            self.assertEqual(wa.main(["analyse", "--events", f"2024={events}", "--cache", cache, "--out", out]), 0)
            with open(out, encoding="utf-8") as f:
                self.assertIn("groups", json.load(f))
            empty = os.path.join(tmp, "none")
            self.assertEqual(wa.main(["analyse", "--events", f"2024={events}", "--cache", empty, "--out", out]), 1)


if __name__ == "__main__":
    unittest.main()
