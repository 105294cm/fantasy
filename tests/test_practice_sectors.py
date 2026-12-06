import json
import os
import random
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import practice_sectors as ps  # noqa: E402

TEAMS = ["Mercedes", "Ferrari", "McLaren", "Red Bull Racing", "Alpine", "Williams"]


def lap(n, number, dur, s=(30.0, 30.0, 30.0), speeds=(300, 310, 320), pit_out=False):
    return {"driver_number": n, "lap_number": number, "lap_duration": dur, "is_pit_out_lap": pit_out,
            "duration_sector_1": s[0], "duration_sector_2": s[1], "duration_sector_3": s[2],
            "i1_speed": speeds[0], "i2_speed": speeds[1], "st_speed": speeds[2]}


class MetricTests(unittest.TestCase):
    def test_driver_metrics_use_clean_laps_the_best_sectors_and_the_top_speeds(self):
        laps = [lap(1, 1, 95.0, pit_out=True, speeds=(400, 400, 400)),                  # out lap: ignored
                lap(1, 2, 92.0, (30.0, 31.0, 31.0), (300, 310, 320)),
                lap(1, 3, 91.5, (30.2, 30.5, 30.8), (302, 312, 330)),
                lap(1, 4, 91.8, (30.1, 30.6, 31.1), (304, 314, 325)),
                lap(1, 5, 91.9, (30.3, 30.7, 30.9), (298, 308, 310))]
        m = ps.driver_metrics(laps)[1]
        self.assertEqual(m["clean_laps"], 4)
        self.assertAlmostEqual(m["best_lap"], 91.5)
        self.assertAlmostEqual(m["best_s1"], 30.0)
        self.assertAlmostEqual(m["ideal"], 30.0 + 30.5 + 30.8)
        self.assertAlmostEqual(m["v_st"], (330 + 325 + 320) / 3)                       # mean of the three highest readings

    def test_a_lap_without_sector_data_does_not_break_the_ideal_lap(self):
        laps = [dict(lap(1, 2, 92.0), duration_sector_2=None), dict(lap(1, 3, 93.0), duration_sector_2=None)]
        m = ps.driver_metrics(laps)[1]
        self.assertIsNone(m["ideal"])
        self.assertAlmostEqual(m["best_lap"], 92.0)

    def test_team_takes_the_best_of_its_two_drivers(self):
        rows = [{"team": "Mercedes", "best_lap": 91.0, "ideal": 90.5, "best_s2": 30.0, "v_i1": 300, "v_i2": 310, "v_st": 330},
                {"team": "Mercedes", "best_lap": 91.4, "ideal": 90.2, "best_s2": 30.4, "v_i1": 305, "v_i2": 308, "v_st": 325}]
        t = ps.team_metrics(rows)["mercedes"]
        self.assertEqual(t["best_lap"], 91.0)
        self.assertEqual(t["ideal"], 90.2)
        self.assertEqual(t["v_st"], 330)
        self.assertAlmostEqual(t["speed"], (305 + 310 + 330) / 3)

    def test_ranks_share_the_average_rank_on_ties_and_can_run_the_other_way(self):
        self.assertEqual(ps.ranks({"a": 1.0, "b": 2.0, "c": 2.0, "d": 3.0}), {"a": 1.0, "b": 2.5, "c": 2.5, "d": 4.0})
        self.assertEqual(ps.ranks({"a": 300, "b": 310}, higher_is_better=True), {"b": 1.0, "a": 2.0})
        self.assertEqual(ps.ranks({"a": None, "b": 1.0}), {"b": 1.0})

    def test_usual_rank_needs_a_few_weekends(self):
        hist = [{"m": 1.0}, {"m": 2.0}]
        self.assertIsNone(ps.norm_rank(hist, "m", "straight"))
        hist += [{"m": 3.0}, {"m": 2.0}]
        self.assertAlmostEqual(ps.norm_rank(hist, "m", "straight"), 2.0)
        self.assertIsNone(ps.norm_rank(hist, "nobody", "straight"))


def weekend(rnd, order, speed_order=None, labels=("P1", "P2", "P3")):
    """A weekend file: `order` fastest to slowest by lap, `speed_order` fastest to slowest on the straights."""
    speed_order = speed_order or order
    sessions = {}
    for label in labels:
        rows = []
        for i, team in enumerate(order):
            speed = 340 - 2 * speed_order.index(team)
            for n in (1, 2):
                rows.append({"driver_number": n, "acronym": team[:3], "team": team, "clean_laps": 12,
                             "best_lap": 90.0 + 0.3 * i + 0.01 * n, "best_s1": 28 + 0.1 * i, "best_s2": 30 + 0.1 * i,
                             "best_s3": 32 + 0.1 * i, "ideal": 90.0 + 0.3 * i, "v_i1": speed - 20, "v_i2": speed - 10,
                             "v_st": speed})
        sessions[label] = {"session_key": rnd * 10, "rows": rows}
    return {"year": 2026, "round": rnd, "race_name": f"GP {rnd}", "sessions": sessions, "errors": []}


class FeatureTests(unittest.TestCase):
    def test_straight_speed_anomaly_is_positive_when_the_team_is_slower_than_usual(self):
        wk = {r: weekend(r, TEAMS) for r in range(1, 7)}                               # Mercedes always first everywhere
        wk[7] = weekend(7, TEAMS, speed_order=TEAMS[1:] + [TEAMS[0]])                  # ...but last on the straights at 7
        feats = ps.build_features(wk)
        usual = feats[7]["usual"]["straight"]["mercedes"]
        self.assertAlmostEqual(usual, 1.0)
        now = ps.mean_rank(feats[7]["ranks"], "straight")["mercedes"]
        self.assertAlmostEqual(now, 6.0)
        self.assertGreater(now - usual, 4)

    def test_first_weekends_have_no_usual_rank(self):
        wk = {r: weekend(r, TEAMS) for r in range(1, 3)}
        feats = ps.build_features(wk)
        self.assertIsNone(feats[2]["usual"]["straight"].get("mercedes"))
        self.assertEqual(feats[1]["usual"]["straight"], {})


class RegressionTests(unittest.TestCase):
    def test_the_planted_coefficients_are_found(self):
        rng = random.Random(3)
        samples = []
        for w in range(40):
            for t in range(6):
                lap_sig, anom = rng.gauss(0, 5), rng.gauss(0, 5)
                samples.append({"weekend": w, "sig_lap": lap_sig, "anomaly": anom,
                                "residual": 0.3 * lap_sig + 0.4 * anom + rng.gauss(0, 4)})
        r = ps.regress(samples, ["sig_lap", "anomaly"])
        self.assertAlmostEqual(r["coef"][0], 0.3, delta=0.1)
        self.assertAlmostEqual(r["coef"][1], 0.4, delta=0.1)
        self.assertEqual(r["weekends"], 40)
        self.assertTrue(all(s > 0 for s in r["se"]))
        self.assertIn("clear", ps.verdict(r, 1))

    def test_pure_noise_is_within_noise(self):
        rng = random.Random(4)
        samples = [{"weekend": w, "sig_lap": rng.gauss(0, 5), "anomaly": rng.gauss(0, 5), "residual": rng.gauss(0, 6)}
                   for w in range(40) for _ in range(6)]
        r = ps.regress(samples, ["sig_lap", "anomaly"])
        self.assertNotIn("clear", ps.verdict(r, 0) + ps.verdict(r, 1))

    def test_too_few_samples_give_nan_not_a_crash(self):
        r = ps.regress([{"weekend": 1, "sig_lap": 1.0, "residual": 2.0}], ["sig_lap"])
        self.assertEqual(r["n"], 1)
        self.assertNotEqual(r["coef"][0], r["coef"][0])
        self.assertEqual(ps.verdict(r, 0), "not enough data")

    def test_matrix_inverse(self):
        inv = ps.invert([[2.0, 0.0], [0.0, 4.0]])
        self.assertEqual(inv, [[0.5, 0.0], [0.0, 0.25]])
        self.assertIsNone(ps.invert([[1.0, 2.0], [2.0, 4.0]]))


class FetchTests(unittest.TestCase):
    def sessions(self):
        return [{"meeting_key": 7, "session_key": 71, "session_name": "Practice 1", "date_end": "2020-01-01T10:00:00+00:00"},
                {"meeting_key": 7, "session_key": 72, "session_name": "Qualifying", "date_end": "2020-01-01T15:00:00+00:00"},
                {"meeting_key": 7, "session_key": 73, "session_name": "Race", "date_start": "2020-01-02T15:00:00+00:00",
                 "date_end": "2020-01-02T17:00:00+00:00"},
                {"meeting_key": 7, "session_key": 74, "session_name": "Practice 2", "date_end": "2999-01-01T10:00:00+00:00"}]

    def fake_get(self, path, params):
        if path == "drivers":
            return [{"driver_number": 1, "team_name": "Mercedes", "name_acronym": "RUS"}], None
        return [lap(1, 2, 91.0), lap(1, 3, 91.5)], None

    def test_a_weekend_keeps_finished_practice_and_qualifying_only(self):
        entry = {"round": 5, "race_name": "Test GP", "date": "2020-01-02"}
        sessions = self.sessions()
        sessions[2]["date_start"] = "2020-01-02T15:00:00+00:00"
        with mock.patch.object(ps.pp, "safe_get", self.fake_get):
            w = ps.fetch_weekend(2020, entry, sessions, log=lambda *_: None)
        self.assertEqual(sorted(w["sessions"]), ["P1", "Q"])                           # the race and the unfinished P2 are left out
        row = w["sessions"]["P1"]["rows"][0]
        self.assertEqual(row["team"], "Mercedes")
        self.assertAlmostEqual(row["best_lap"], 91.0)

    def test_failing_weekend_is_retried_up_to_three_times_and_others_go_on(self):
        calendars = {2020: [{"round": 1, "race_name": "A", "date": "2020-01-02"}, {"round": 2, "race_name": "B", "date": "2020-02-02"}]}
        calls = []

        def fake_fetch(year, entry, sessions, log=print):
            calls.append(entry["round"])
            if entry["round"] == 1:
                raise RuntimeError("giving up")
            return {"year": year, "round": entry["round"], "race_name": "B", "meeting_key": 1, "attempts": 1, "errors": [], "sessions": {}}

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ps.pp, "get", lambda *a, **k: []), \
                mock.patch.object(ps, "fetch_weekend", fake_fetch):
            for _ in range(5):
                ps.fetch([2020], calendars, tmp, log=lambda *_: None)
            with open(os.path.join(tmp, "2020_R01.json")) as f:
                a = json.load(f)
        self.assertEqual(calls.count(1), 3)                                            # given up after three attempts
        self.assertEqual(calls.count(2), 1)                                            # the good weekend is fetched once
        self.assertEqual(a["attempts"], 3)

    def test_locked_openf1_stops_the_run_quietly(self):
        calendars = {2020: [{"round": 1, "race_name": "A", "date": "2020-01-02"}]}

        def locked(*a, **k):
            raise ps.pp.LiveLocked("HTTP 401")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(ps.pp, "get", locked):
            n = ps.fetch([2020], calendars, tmp, log=lambda *_: None)
            self.assertEqual(n, 0)
            self.assertEqual(os.listdir(tmp), [])


class WeightTests(unittest.TestCase):
    def samples(self, seed=9, late_better=True):
        rng = random.Random(seed)
        out = []
        for w in range(60):
            for t in range(6):
                sig = {l: rng.gauss(0, 5) for l in ("P1", "P2", "P3")}
                truth = rng.gauss(0, 5)
                # every session sees the truth with noise; the later, the less noise
                noise = {"P1": 6.0, "P2": 3.0, "P3": 1.0} if late_better else {"P1": 2.0, "P2": 2.0, "P3": 2.0}
                seen = {l: truth + rng.gauss(0, noise[l]) for l in sig}
                row = {"weekend": w, "residual": 0.5 * truth + rng.gauss(0, 3), "sig_lap": 0.0, "anomaly": 0.0, "sig_ideal": 0.0}
                for name, (_, ww) in ps.WEIGHT_SETS.items():
                    num = sum(x * seen[l] for x, l in zip(ww, ("P1", "P2", "P3")))
                    den = sum(ww)
                    row["w_" + name] = num / den
                out.append(row)
        return out

    def test_weights_that_trust_the_late_sessions_win_when_they_are_less_noisy(self):
        t = ps.weight_table(self.samples())
        self.assertEqual(set(t), set(ps.WEIGHT_SETS))
        self.assertEqual(t["now"]["diff"], 0.0)
        self.assertLess(t["late"]["mae"], t["equal"]["mae"])

    def test_equally_good_sessions_make_no_clear_difference(self):
        t = ps.weight_table(self.samples(seed=4, late_better=False))
        for name, v in t.items():
            if name != "now":
                self.assertLess(abs(v["diff"]), 2 * v["se"] + 1e-9, name)

    def test_the_report_prints_the_weight_table(self):
        samples = self.samples()
        for s in samples:
            s.update({"sig_P1": 0.0, "sig_P2": 0.0, "sig_P3": 0.0})
        text = ps.format_report(ps.report(samples, 60))
        self.assertIn("Session weights compared", text)
        self.assertIn("late sessions 0.25 / 0.6 / 1", text)


class ReportTests(unittest.TestCase):
    def test_report_text_names_the_conclusion(self):
        rng = random.Random(5)
        samples = [{"weekend": w, "sig_lap": rng.gauss(0, 5), "anomaly": rng.gauss(0, 5), "sig_ideal": rng.gauss(0, 5),
                    "sig_P1": rng.gauss(0, 5), "sig_P2": rng.gauss(0, 5), "sig_P3": rng.gauss(0, 5),
                    "residual": rng.gauss(0, 6)} for w in range(40) for _ in range(6)]
        text = ps.format_report(ps.report(samples, 40))
        self.assertIn("Conclusion: no clear evidence", text)
        self.assertIn("P1", text)
        self.assertIn("Mean absolute error", text)


if __name__ == "__main__":
    unittest.main()
