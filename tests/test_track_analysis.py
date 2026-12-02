import csv
import json
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import track_analysis as ta  # noqa: E402


class CircuitTests(unittest.TestCase):
    def test_the_spanish_grand_prix_moved_to_madrid_in_2026(self):
        self.assertEqual(ta.circuit_key(2024, "Spanish Grand Prix"), "barcelona")
        self.assertEqual(ta.circuit_key(2026, "Barcelona Grand Prix"), "barcelona")
        self.assertEqual(ta.circuit_key(2026, "Spanish Grand Prix"), "madrid")
        self.assertEqual(ta.circuit_key(2025, "São Paulo Grand Prix"), "são paulo")

    def test_calendar_from_history_and_from_the_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "2024"))
            with open(os.path.join(tmp, "2024", "R01.json"), "w", encoding="utf-8") as f:
                json.dump({"round": 1, "race_name": "Bahrain Grand Prix"}, f)
            sched = os.path.join(tmp, "s.json")
            with open(sched, "w", encoding="utf-8") as f:
                json.dump({"Data": {"fixtures": [{"SessionType": "Race", "GamedayId": 4, "MeetingName": "Spanish Grand Prix"},
                                                 {"SessionType": "Qualifying", "GamedayId": 4, "MeetingName": "Spanish Grand Prix"}]}}, f)
            self.assertEqual(ta.calendar(os.path.join(tmp, "2024"), 2024), {1: "bahrain"})
            self.assertEqual(ta.calendar(sched, 2026), {4: "madrid"})


class StatisticsTests(unittest.TestCase):
    def test_persistence_is_high_when_circuits_differ_and_low_when_only_noise(self):
        rng = random.Random(1)
        strong = {f"c{i}": {s: i + rng.gauss(0, 0.3) for s in (2023, 2024, 2025)} for i in range(15)}
        noise = {f"c{i}": {s: rng.gauss(0, 1) for s in (2023, 2024, 2025)} for i in range(15)}
        a, b = ta.persistence(strong), ta.persistence(noise)
        self.assertGreater(a["r"], 0.9)
        self.assertGreater(a["circuit_share"], 0.9)
        self.assertLess(abs(b["r"]), 0.5)
        self.assertLess(b["circuit_share"], 0.5)
        self.assertEqual(a["pairs"], 45)

    def test_a_circuit_in_one_season_only_gives_no_pair(self):
        self.assertEqual(ta.persistence({"a": {2023: 1.0}})["pairs"], 0)

    def test_slope_through_the_origin_with_clusters(self):
        rng = random.Random(2)
        samples = []
        for race in range(40):
            for _ in range(10):
                p = rng.uniform(-5, 5)
                samples.append((p, 0.4 * p + rng.gauss(0, 3), f"r{race}"))
        out = ta.slope_through_origin(samples)
        self.assertAlmostEqual(out["slope"], 0.4, delta=3 * out["se"])
        self.assertEqual(out["races"], 40)
        self.assertTrue(ta.slope_through_origin([(0.0, 1.0, "a")])["slope"] != ta.slope_through_origin([(0.0, 1.0, "a")])["slope"])  # nan

    def test_corr(self):
        self.assertAlmostEqual(ta.corr([1, 2, 3, 4], [2, 4, 6, 8]), 1.0)
        self.assertAlmostEqual(ta.corr([1, 2, 3, 4], [8, 6, 4, 2]), -1.0)
        self.assertTrue(ta.corr([1, 1, 1], [1, 2, 3]) != ta.corr([1, 1, 1], [1, 2, 3]))


def write_race_table(path, rounds=12, drivers=14, seed=3, circuit_effect=None):
    rng = random.Random(seed)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["player_id", "skill", "gameday_id", "session_type", "event", "value"])
        for g in range(1, rounds + 1):
            for i in range(drivers):
                pid = f"d{i}"
                shift = (circuit_effect or {}).get(g, 0.0)
                gain = max(0, int(rng.gauss(2 + shift, 1)))
                lost = -max(0, int(rng.gauss(1 + shift, 1)))
                dnf = -20 if rng.random() < 0.1 else 0
                finish = max(0, 10 - i) if not dnf else 0
                quali = max(0, 10 - i)
                for sess, ev, v in (("Race", "positions_gained", gain), ("Race", "positions_lost", lost), ("Race", "not_classified_dsq", dnf),
                                    ("Race", "result", finish), ("Qualifying", "position", quali)):
                    w.writerow([pid, 1, g, sess, ev, v])
                w.writerow([pid, 1, g, "Race", "Total", 5 + 10 * (i < 3) - 2 * i * 0.2 + rng.gauss(0, 3)])
                w.writerow([pid, 1, g, "Qualifying", "Total", quali])


class CharacteristicsTests(unittest.TestCase):
    def test_race_characteristics_read_both_name_styles(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist = os.path.join(tmp, "h.csv")
            write_race_table(hist)
            game = os.path.join(tmp, "g.csv")
            with open(hist, encoding="utf-8") as f, open(game, "w", newline="", encoding="utf-8") as g:
                names = {"positions_gained": "Race position gained", "positions_lost": "Race Position lost",
                         "not_classified_dsq": "Race not classified", "result": "Race Position", "position": "Qualifying Position"}
                w = csv.writer(g)
                for row in csv.reader(f):
                    row[4] = names.get(row[4], row[4])
                    w.writerow(row)
            a, b = ta.race_characteristics(hist), ta.race_characteristics(game)
        self.assertEqual(sorted(a), list(range(1, 13)))
        for g in a:
            self.assertAlmostEqual(a[g]["mobility"], b[g]["mobility"])
            self.assertAlmostEqual(a[g]["dnf_rate"], b[g]["dnf_rate"])
        self.assertTrue(all(0.0 <= d["dnf_rate"] <= 1.0 for d in a.values()))
        self.assertTrue(all(d["grid_link"] > 0.3 for d in a.values()))      # a better qualifying position gives more race points here

    def test_a_circuit_where_everyone_moves_more_shows_up_in_the_mobility(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "e.csv")
            write_race_table(path, circuit_effect={5: 3.0})
            ch = ta.race_characteristics(path)
        self.assertGreater(ch[5]["mobility"], max(ch[g]["mobility"] for g in ch if g != 5))


class AffinityTests(unittest.TestCase):
    def test_affinity_samples_use_the_other_seasons_only(self):
        errors = {2023: {("a", 1): (1, 4.0)}, 2024: {("a", 1): (1, 2.0)}, 2025: {("a", 1): (1, -3.0)}}
        cal = {s: {1: "bahrain"} for s in errors}
        samples = ta.affinity_samples(errors, cal, 1)
        by_race = {r: (p, o) for p, o, r in samples}
        self.assertEqual(by_race["2023-1"], ((2.0 - 3.0) / 2, 4.0))
        self.assertEqual(by_race["2025-1"], ((4.0 + 2.0) / 2, -3.0))
        self.assertEqual(ta.affinity_samples(errors, cal, 2), [])

    def test_a_real_circuit_effect_is_found_by_the_affinity_test(self):
        rng = random.Random(4)
        errors, cal = {}, {}
        affinity = {f"p{i}": rng.gauss(0, 4) for i in range(12)}
        for s in (2023, 2024, 2025):
            cal[s] = {g: f"c{g % 6}" for g in range(1, 13)}
            errors[s] = {}
            for pid, a in affinity.items():
                for g in range(1, 13):
                    sign = 1 if g % 6 in (0, 1, 2) else -1
                    errors[s][(pid, g)] = (1, sign * a + rng.gauss(0, 2))
        out = ta.slope_through_origin(ta.affinity_samples(errors, cal, 1))
        self.assertGreater(out["slope"], 0.5)

    def test_class_affinity_has_a_control_and_both_are_returned(self):
        rng = random.Random(5)
        errors = {2024: {(f"p{i}", g): (2, rng.gauss(0, 3)) for i in range(8) for g in range(1, 11)}}
        cal = {2024: {g: ("monaco" if g % 2 else "belgian") for g in range(1, 11)}}
        a, c = ta.class_affinity(errors, cal, {"monaco"}, 2)
        self.assertGreater(a["n"], 10)
        self.assertGreater(c["n"], 10)
        self.assertLess(abs(a["slope"]), 3 * a["se"] + 0.3)


class CommandLineTests(unittest.TestCase):
    def test_main_runs_on_small_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = []
            for season in (2023, 2024):
                path = os.path.join(tmp, f"e{season}.csv")
                write_race_table(path, seed=season)
                hist = os.path.join(tmp, str(season))
                os.makedirs(hist)
                for g in range(1, 13):
                    with open(os.path.join(hist, "R%02d.json" % g), "w", encoding="utf-8") as f:
                        json.dump({"round": g, "race_name": f"Circuit{g % 6} Grand Prix"}, f)
                args += ["--events", f"{season}={path}", "--calendar", f"{season}={hist}"]
            self.assertEqual(ta.main(args), 0)


if __name__ == "__main__":
    unittest.main()
