import csv
import os
import random
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(__file__))

import history_events as he  # noqa: E402
import score_engine as se  # noqa: E402
import validate_seasons as vs  # noqa: E402
from test_score_engine import sample_race  # noqa: E402

RULES = se.load_rules(os.path.join(ROOT, "config", "scoring_rules.json"))


class ConverterTests(unittest.TestCase):
    def test_session_totals_equal_the_engine_totals(self):
        race = dict(sample_race(), round=3)
        rows = he.rows_for_race(race, RULES)
        scored = se.score_race_file(race, RULES)
        totals = {}
        for pid, skill, rnd, session, event, value in rows:
            if event == "Total":
                totals[(pid, session)] = value
        for kind in ("drivers", "constructors"):
            for pid, entry in scored[kind].items():
                self.assertAlmostEqual(sum(v for (p, s), v in totals.items() if p == pid), entry["total"], places=6)
        self.assertTrue(all(r[2] == 3 for r in rows))
        self.assertEqual({r[3] for r in rows}, {"Qualifying", "Race"})

    def test_item_rows_sum_to_the_total_and_skills_are_set(self):
        rows = he.rows_for_race(dict(sample_race(), round=1), RULES)
        by = {}
        for pid, skill, rnd, session, event, value in rows:
            by.setdefault((pid, session), {"items": 0.0, "total": None, "skill": skill})
            if event == "Total":
                by[(pid, session)]["total"] = value
            else:
                by[(pid, session)]["items"] += value
        for key, d in by.items():
            self.assertAlmostEqual(d["items"], d["total"], places=6)
        self.assertEqual({d["skill"] for k, d in by.items() if k[0] in ("A", "B", "C", "D")}, {1})
        self.assertIn(2, {d["skill"] for d in by.values()})

    def test_build_writes_a_table_the_existing_tools_can_read(self):
        import baseline_form as bf
        import json
        with tempfile.TemporaryDirectory() as tmp:
            hist = os.path.join(tmp, "2099")
            os.makedirs(hist)
            for rnd in (1, 2):
                with open(os.path.join(hist, "R%02d.json" % rnd), "w", encoding="utf-8") as f:
                    json.dump(dict(sample_race(), round=rnd), f)
            out = os.path.join(tmp, "events.csv")
            races, n = he.build(hist, out)
            pts = bf.weekend_points(out)
        self.assertEqual(races, 2)
        self.assertGreater(n, 10)
        self.assertEqual(sorted(pts["A"]), [1, 2])


class CanonicalTests(unittest.TestCase):
    def test_drivers_by_last_name_across_spellings(self):
        self.assertEqual(he.canonical_key(1, "max_verstappen"), "verstappen")
        self.assertEqual(he.canonical_key(1, "Max Verstappen"), "verstappen")
        self.assertEqual(he.canonical_key(1, "Nico Hülkenberg"), "hulkenberg")
        self.assertEqual(he.canonical_key(1, "Sergio Pérez"), "perez")
        self.assertEqual(he.canonical_key(1, "hamilton"), "hamilton")

    def test_openf1_names_with_capitalised_family_names(self):
        self.assertEqual(he.canonical_key(1, "Max VERSTAPPEN"), "verstappen")
        self.assertEqual(he.canonical_key(1, "ZHOU Guanyu"), "zhou")               # the family name comes first
        self.assertEqual(he.canonical_key(1, "ZHOU Guanyu"), he.canonical_key(1, "zhou"))
        self.assertEqual(he.canonical_key(1, "Nyck DE VRIES"), he.canonical_key(1, "de_vries"))
        self.assertEqual(he.canonical_key(1, "Andrea Kimi ANTONELLI"), he.canonical_key(1, "Kimi Antonelli"))
        self.assertEqual(he.canonical_key(1, "LEWIS HAMILTON"), "hamilton")        # all capitals: the last word
        self.assertEqual(he.canonical_key(1, "Nico HÜLKENBERG"), "hulkenberg")

    def test_constructors_and_renamed_teams(self):
        self.assertEqual(he.canonical_key(2, "red_bull"), he.canonical_key(2, "Red Bull Racing"))
        self.assertEqual(he.canonical_key(2, "aston_martin"), he.canonical_key(2, "Aston Martin"))
        self.assertEqual(he.canonical_key(2, "alphatauri"), he.canonical_key(2, "Racing Bulls"))
        self.assertEqual(he.canonical_key(2, "rb"), he.canonical_key(2, "Racing Bulls"))
        self.assertEqual(he.canonical_key(2, "sauber"), he.canonical_key(2, "Audi"))
        self.assertNotEqual(he.canonical_key(2, "mclaren"), he.canonical_key(2, "ferrari"))

    def test_canonicalize_looks_up_numeric_ids(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            feed = os.path.join(tmp, "players.json")
            with open(feed, "w", encoding="utf-8") as f:
                json.dump({"Data": {"Value": [{"PlayerId": 131, "FUllName": "Max Verstappen"}]}}, f)
            src = os.path.join(tmp, "in.csv")
            with open(src, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(he.FIELDS)
                w.writerow(["131", 1, 1, "Race", "Total", 10])
                w.writerow(["max_verstappen", 1, 2, "Race", "Total", 12])
            out = os.path.join(tmp, "out.csv")
            he.canonicalize(src, out, feed)
            with open(out, encoding="utf-8") as g:
                ids = [r["player_id"] for r in csv.DictReader(g)]
        self.assertEqual(ids, ["verstappen", "verstappen"])


class LikeHistoryTests(unittest.TestCase):
    def test_missing_items_are_removed_and_totals_recomputed(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "game.csv")
            with open(src, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(he.FIELDS)
                w.writerow(["1", 1, 1, "Race", "Race Position", 10])
                w.writerow(["1", 1, 1, "Race", "race overtake bonus", 3])
                w.writerow(["1", 1, 1, "Race", "Driver Of Day", 10])
                w.writerow(["1", 1, 1, "Race", "Race Position lost", -2])
                w.writerow(["1", 1, 1, "Race", "Total", 21])
                w.writerow(["7", 2, 1, "Race", "Fastest Pitstop", 20])
                w.writerow(["7", 2, 1, "Race", "Race Position", 5])
                w.writerow(["7", 2, 1, "Race", "Total", 25])
            out = os.path.join(tmp, "like.csv")
            kept = he.like_history(src, out)
            with open(out, encoding="utf-8") as g:
                rows = list(csv.DictReader(g))
        self.assertEqual(kept, 3)
        totals = {r["player_id"]: float(r["value"]) for r in rows if r["event"] == "Total"}
        self.assertEqual(totals, {"1": 8.0, "7": 5.0})
        self.assertFalse(any(r["event"] in he.MISSING_IN_HISTORY for r in rows))


def write_events(path, seasons_weekends=12, seed=1, players=8):
    rng = random.Random(seed)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(he.FIELDS)
        for g in range(1, seasons_weekends + 1):
            for i in range(players):
                base = 4 + 3 * i
                v = base + rng.gauss(0, 3)
                w.writerow(["p%d" % i, 1, g, "Race", "Total", round(v * 0.8, 2)])
                w.writerow(["p%d" % i, 1, g, "Qualifying", "Total", round(v * 0.2, 2)])
                if g in (4, 8):
                    w.writerow(["p%d" % i, 1, g, "Sprint Qualifying", "Total", 3])


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.a = os.path.join(self.tmp.name, "a.csv")
        self.b = os.path.join(self.tmp.name, "b.csv")
        write_events(self.a, seed=1)
        write_events(self.b, seed=2)

    def tearDown(self):
        self.tmp.cleanup()

    def test_estimate_uses_only_earlier_weekends(self):
        by_g = {1: 10.0, 2: 10.0, 3: 10.0, 4: 100.0}
        self.assertAlmostEqual(vs.estimate(by_g, 4), 10.0)
        self.assertIsNone(vs.estimate(by_g, 3))

    def test_estimators_report_every_variant(self):
        w = vs.load(self.a)
        out = vs.estimators(w, start=6)
        self.assertIn("blend half-life 6", out["drivers"])
        self.assertTrue(all(v[1] > 0 for v in out["drivers"].values()))

    def test_calibration_of_a_noise_driven_series_is_near_one(self):
        w = vs.load(self.a)
        z = vs.calibration(w, start=6)[1]
        self.assertGreater(len(z), 10)
        self.assertTrue(0.5 < __import__("statistics").pstdev(z) < 2.0)

    def test_sprint_numbers_read_the_sprint_weekends(self):
        w = vs.load(self.a)
        s = vs.sprint_numbers(w, relevant=3.0, start=4)
        self.assertEqual(s["n_sprint"] > 0, True)
        self.assertGreater(s["uplift"], 0)

    def test_start_of_season_prior_helps_when_players_are_stable(self):
        rows, common = vs.start_of_season(vs.load(self.a), vs.load(self.b), ks=(4,))
        self.assertEqual(common, 8)
        prior = rows["prior only (last season)"]["1-3"][0]
        in_season = rows["in-season only (from race 4)"]["4-7"][0]
        blended = rows["blend prior weight 4"]["4-7"][0]
        self.assertLessEqual(blended, max(prior, in_season) + 1e-9)

    def test_early_weights_cover_one_two_and_later_races(self):
        tab = vs.early_weights(vs.load(self.a), vs.load(self.b), ks=(1, 4))
        self.assertEqual(set(tab), {"prior alone", "in-season alone", "k = 1", "k = 4"})
        for groups in tab.values():
            self.assertEqual(set(groups), {1, 2, "3-6"})
            self.assertTrue(all(len(v) > 0 for v in groups.values()))
        # stable players: last season is a good guide, so a heavy prior beats the single race of this season
        import statistics as st
        self.assertLess(st.mean(tab["k = 4"][1]), st.mean(tab["in-season alone"][1]) + 1e-9)


class SourcesTests(unittest.TestCase):
    def test_missing_config_means_nothing_available(self):
        self.assertEqual(he.load_sources("/does/not/exist.json"), {"prior_events": None, "deduction_history": []})
        self.assertEqual(he.load_sources(None), {"prior_events": None, "deduction_history": []})

    def test_archive_season_keeps_the_table_and_updates_the_config(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            feed = os.path.join(tmp, "players.json")
            with open(feed, "w", encoding="utf-8") as f:
                json.dump({"Data": {"Value": [{"PlayerId": 7, "FUllName": "Lando Norris"}]}}, f)
            events = os.path.join(tmp, "events.csv")
            with open(events, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(he.FIELDS)
                w.writerow(["7", 1, 1, "Race", "Total", 18])
            config = os.path.join(tmp, "config", "history_sources.json")
            os.makedirs(os.path.dirname(config))
            with open(config, "w", encoding="utf-8") as f:
                json.dump({"prior_events": None, "deduction_history": ["data/history/events_2025.csv"]}, f)
            out_dir = os.path.join(tmp, "history")
            rows, cfg = he.archive_season(2026, events, feed, config, out_dir)
            again = he.archive_season(2026, events, feed, config, out_dir)[1]      # running it twice adds nothing
            on_disk = he.load_sources(config)
            with open(os.path.join(out_dir, "game_events_2026.csv"), encoding="utf-8") as g:
                ids = {r["player_id"] for r in csv.DictReader(g)}
        self.assertEqual(rows, 1)
        self.assertEqual(ids, {"norris"})
        self.assertTrue(cfg["prior_events"].endswith("game_events_2026.csv"))
        self.assertEqual(len(cfg["deduction_history"]), 2)
        self.assertEqual(len(again["deduction_history"]), 2)
        self.assertEqual(on_disk["prior_events"], cfg["prior_events"])



if __name__ == "__main__":
    unittest.main()
