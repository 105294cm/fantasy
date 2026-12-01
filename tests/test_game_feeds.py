import csv
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import game_feeds as gf  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return json.load(f)


def find(rows, **conds):
    return [r for r in rows if all(r.get(k) == v for k, v in conds.items())]


class ParseDriverTests(unittest.TestCase):
    def setUp(self):
        self.events, self.prices = gf.parse_player(load("playerstats_131_small.json"))

    def test_australia_race_events(self):
        race = find(self.events, gameday_id=1, session_type="Race")
        by_event = {r["event"]: r for r in race}
        # race session only: 10 + 8 + 14 + 10 + 13 (the gameday total of 50 also includes the -5 from qualifying)
        self.assertEqual(by_event["Total"]["value"], 55)
        parts = sum(r["value"] for r in race if r["event"] != "Total")
        self.assertEqual(parts, 55)
        self.assertEqual(by_event["Driver Of Day"]["value"], 10)
        self.assertEqual(by_event["Race Position"]["value"], 8)
        self.assertEqual(by_event["Race position gained"]["count"], 14)
        self.assertEqual(by_event["race overtake bonus"]["count"], 13)
        self.assertEqual(by_event["Race Fastest lap"]["value"], 10)
        # ordinal frequencies are not counts
        self.assertIsNone(by_event["Race Position"]["count"])

    def test_qualifying_no_time_penalty_has_stripped_event_name(self):
        quali = find(self.events, gameday_id=1, session_type="Qualifying")
        self.assertIn("QF not classified", [r["event"] for r in quali])
        self.assertEqual(find(quali, event="QF not classified")[0]["value"], -5)

    def test_sprint_events_are_attached_to_the_sprint_session(self):
        sprint = find(self.events, gameday_id=2, session_type="Sprint Qualifying")
        by_event = {r["event"]: r for r in sprint}
        self.assertEqual(by_event["Sprint overtake bonus"]["count"], 16)
        self.assertEqual(by_event["Sprint Position lost"]["value"], -1)

    def test_not_classified_race_keeps_overtakes(self):
        race = {r["event"]: r for r in find(self.events, gameday_id=2, session_type="Race")}
        self.assertEqual(race["Race not classified"]["value"], -20)
        self.assertEqual(race["race overtake bonus"]["value"], 16)
        self.assertEqual(race["Total"]["value"], -4)

    def test_team_id_comes_from_the_fixture(self):
        self.assertEqual(find(self.events, gameday_id=1, session_type="Race")[0]["team_id"], 29)

    def test_prices(self):
        g1 = find(self.prices, gameday_id=1)[0]
        g2 = find(self.prices, gameday_id=2)[0]
        self.assertEqual((g1["old_value"], g1["value"]), (27.7, 27.7))
        self.assertEqual((g2["old_value"], g2["value"]), (27.7, 28.0))
        self.assertEqual(g1["team_id"], 29)
        self.assertEqual(len(self.prices), 3)


class ParseConstructorTests(unittest.TestCase):
    def test_pit_stop_and_q3_items(self):
        events, prices = gf.parse_player(load("playerstats_28_small.json"))
        race = {r["event"]: r for r in find(events, gameday_id=1, session_type="Race")}
        self.assertEqual(race["Fastest Pitstop"]["value"], 10)
        self.assertEqual(race["2nd Fastest Pitstop"]["value"], 5)
        quali = {r["event"]: r for r in find(events, gameday_id=1, session_type="Qualifying")}
        self.assertEqual(quali["Both Driver Q3"]["value"], 10)
        self.assertEqual(find(events, skill=2)[0]["skill"], 2)


class GamedayTests(unittest.TestCase):
    def test_first_unfinished_gameday(self):
        fixtures = [{"GamedayId": 1, "GDStatus": 4}, {"GamedayId": 2, "GDStatus": 4},
                    {"GamedayId": 3, "GDStatus": 1}, {"GamedayId": 3, "GDStatus": 1}]
        self.assertEqual(gf.pick_gameday(fixtures), 3)

    def test_season_over_uses_last_gameday(self):
        fixtures = [{"GamedayId": 1, "GDStatus": 4}, {"GamedayId": 2, "GDStatus": 4}]
        self.assertEqual(gf.pick_gameday(fixtures), 2)


class ParseAllTests(unittest.TestCase):
    def test_csv_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = os.path.join(tmp, "raw", "playerstats")
            os.makedirs(raw)
            shutil.copy(os.path.join(FIXTURES, "playerstats_131_small.json"), os.path.join(raw, "131.json"))
            shutil.copy(os.path.join(FIXTURES, "playerstats_28_small.json"), os.path.join(raw, "28.json"))
            gf.parse_all(tmp)
            with open(os.path.join(tmp, "tidy", "player_events.csv"), encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            with open(os.path.join(tmp, "tidy", "player_prices.csv"), encoding="utf-8") as f:
                prices = list(csv.DictReader(f))
        self.assertEqual({r["player_id"] for r in rows}, {"28", "131"})
        self.assertEqual(len(prices), 6)
        total = [r for r in rows if r["player_id"] == "131" and r["gameday_id"] == "1"
                 and r["session_type"] == "Race" and r["event"] == "Total"]
        self.assertEqual(total[0]["value"], "55")


if __name__ == "__main__":
    unittest.main()
