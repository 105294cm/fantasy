import csv
import itertools
import os
import random
import statistics
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import chips as ch  # noqa: E402
import montecarlo as mc  # noqa: E402

NEG = float("-inf")
FIELDS = ["player_id", "skill", "gameday_id", "session_type", "event", "value"]


def brute_plan(gain, chips, races):
    best = (NEG, {})
    for assign in itertools.product([None] + list(range(races)), repeat=len(chips)):
        used = [a for a in assign if a is not None]
        if len(used) != len(set(used)):
            continue
        total = 0.0
        for c, a in zip(chips, assign):
            if a is not None:
                g = gain(c, a)
                if g == NEG:
                    total = NEG
                    break
                total += g
        if total > best[0]:
            best = (total, {c: a for c, a in zip(chips, assign) if a is not None})
    return best


class PlanTests(unittest.TestCase):
    def test_plan_matches_brute_force(self):
        rng = random.Random(4)
        for _ in range(6):
            races = rng.randint(1, 5)
            chips = ["a", "b", "c"]
            table = {(c, i): rng.choice([NEG, rng.uniform(-3, 40)]) for c in chips for i in range(races)}
            gain = lambda c, i: table[(c, i)]
            total, plan = ch.plan_chips(gain, chips, races)
            expected_total, _ = brute_plan(gain, chips, races)
            self.assertAlmostEqual(total, expected_total, places=9)
            self.assertEqual(len(set(plan.values())), len(plan), "one chip per race")

    def test_one_chip_per_race_and_best_races_chosen(self):
        table = {("x", 0): 10, ("x", 1): 50, ("y", 0): 40, ("y", 1): 45}
        total, plan = ch.plan_chips(lambda c, i: table[(c, i)], ["x", "y"], 2)
        self.assertEqual(plan, {"y": 0, "x": 1})
        self.assertEqual(total, 90)

    def test_unavailable_chip_is_not_placed_in_that_race(self):
        table = {("w", 0): NEG, ("w", 1): 5.0, ("z", 0): 3.0, ("z", 1): 1.0}
        total, plan = ch.plan_chips(lambda c, i: table[(c, i)], ["w", "z"], 2)
        self.assertEqual(plan, {"z": 0, "w": 1})

    def test_chip_without_value_can_stay_unused(self):
        total, plan = ch.plan_chips(lambda c, i: -1.0, ["a"], 3)
        self.assertEqual(plan, {})
        self.assertEqual(total, 0.0)


class DeterministicTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(8)
        self.drivers = {f"d{i}": (round(rng.uniform(3, 30), 1), round(rng.uniform(-5, 40), 1)) for i in range(12)}
        self.cons = {f"c{i}": (round(rng.uniform(5, 34), 1), round(rng.uniform(-5, 70), 1)) for i in range(5)}

    def test_limitless_is_at_least_wildcard_and_both_are_not_negative(self):
        cur_d = sorted(self.drivers, key=lambda x: self.drivers[x][0])[:5]
        cur_c = sorted(self.cons, key=lambda x: self.cons[x][0])[:2]
        det = ch.deterministic_gains(self.drivers, self.cons, cur_d, cur_c, 110.0, free=2)
        self.assertGreaterEqual(det["wildcard"], 0.0)
        self.assertGreaterEqual(det["limitless"], det["wildcard"] - 1e-9)

    def test_unlimited_score_takes_the_top_players(self):
        d = sorted((v[1] for v in self.drivers.values()), reverse=True)[:5]
        c = sorted((v[1] for v in self.cons.values()), reverse=True)[:2]
        self.assertAlmostEqual(ch.unlimited_score(self.drivers, self.cons), sum(d) + sum(c) + d[0])

    def test_default_growth_is_kept_in_a_sensible_range(self):
        self.assertEqual(ch.default_growth(134.4, 2), 1.5)
        self.assertAlmostEqual(ch.default_growth(134.4, 23), 34.4 / 22)
        self.assertEqual(ch.default_growth(134.4, 4), 3.0)         # 11.5 per race would be absurd
        self.assertEqual(ch.default_growth(100.0, 10), 0.5)

    def test_interpolation(self):
        curve = {100: 80.0, 120: 60.0, 140: None, 160: 20.0}
        self.assertEqual(ch.interpolate(curve, 90), 80.0)
        self.assertEqual(ch.interpolate(curve, 110), 70.0)
        self.assertAlmostEqual(ch.interpolate(curve, 140), 40.0)
        self.assertEqual(ch.interpolate(curve, 200), 20.0)

    def test_season_gain_function(self):
        now = {c: 10.0 for c in ch.CHIPS}
        future = {c: (lambda i: 10.0) for c in ch.CHIPS}
        gain = ch.season_gain_function(now, future, [False, True, False], 0.5, race_number=1)
        self.assertEqual(gain("wildcard", 0), NEG)                 # not in the first race
        self.assertEqual(gain("wildcard", 1), 10.0)
        self.assertEqual(gain("x3_boost", 1), 15.0)                # sprint factor
        self.assertEqual(gain("x3_boost", 2), 10.0)
        self.assertEqual(gain("x3_boost", 0), 10.0)                # the real value of the current race
        self.assertEqual(gain("limitless", 1), 10.0)               # limitless is not scaled by sprint weekends

    def test_future_gains_can_depend_on_the_race(self):
        now = {c: 0.0 for c in ch.CHIPS}
        future = {c: (lambda i: 0.0) for c in ch.CHIPS}
        future["limitless"] = lambda i: 100.0 - 30.0 * i           # worth less as the budget grows
        gain = ch.season_gain_function(now, future, [False] * 4, 0.4, race_number=5)
        self.assertGreater(gain("limitless", 1), gain("limitless", 3))


def write_events(path, seed=2, weekends=12):
    rng = random.Random(seed)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for g in range(1, weekends + 1):
            for pid, skill, base, sd in (("d1", 1, 30, 10), ("d2", 1, 15, 6), ("d3", 1, 5, 6), ("d4", 1, 3, 6),
                                         ("d5", 1, 2, 5), ("d6", 1, 1, 5), ("c1", 2, 50, 15), ("c2", 2, 10, 10)):
                crash = rng.random() < 0.2                       # a retirement: -20 and fewer points
                v = base + rng.gauss(0, sd) - (20 if crash else 0)
                for sess, share in (("Qualifying", 0.2), ("Race", 0.8)):
                    pts = v * share
                    w.writerow({"player_id": pid, "skill": skill, "gameday_id": g, "session_type": sess, "event": "Total", "value": round(pts, 2)})
                if crash:
                    w.writerow({"player_id": pid, "skill": skill, "gameday_id": g, "session_type": "Race", "event": "Race not classified", "value": -20})
            if g in (3, 7):                                       # sprint weekends
                for pid in ("d1", "d2", "d3", "d4", "d5", "d6"):
                    w.writerow({"player_id": pid, "skill": 1, "gameday_id": g, "session_type": "Sprint Qualifying", "event": "Total", "value": 6})


class SimulationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self.tmp.name, "events.csv")
        write_events(path)
        self.h = mc.build_history(path, start=5)
        self.ep = {"d1": 30.0, "d2": 15.0, "d3": 5.0, "d4": 3.0, "d5": 2.0, "d6": 1.0, "c1": 50.0, "c2": 10.0}
        self.teams = [["c1", "d1", "d2"], ["c2", "d3", "d4"], ["d5"], ["d6"]]
        self.lineup = (["c1", "c2"], ["d1", "d2", "d3", "d4", "d5"])

    def tearDown(self):
        self.tmp.cleanup()

    def test_x3_gain_is_the_top_two_drivers(self):
        sim = ch.simulate_gains(self.h, self.ep, self.teams, *self.lineup, n=12000, lam=0.5, seed=1)
        self.assertAlmostEqual(statistics.mean(sim["x3_boost"]), 30 + 15, delta=1.5)

    def test_autopilot_and_no_negative_never_lose_points(self):
        sim = ch.simulate_gains(self.h, self.ep, self.teams, *self.lineup, n=4000, lam=0.5, seed=2)
        self.assertGreaterEqual(min(sim["autopilot"]), 0.0)
        self.assertGreaterEqual(min(sim["no_negative"]), 0.0)

    def test_no_negative_is_worth_the_average_deductions_with_boost_counted_twice(self):
        sim = ch.simulate_gains(self.h, self.ep, self.teams, *self.lineup, n=15000, lam=0.5, seed=3)
        mean_neg = {p: statistics.mean(self.h.neg.get((p, g), 0.0) for g in self.h.weekends if (p, g) in self.h.w)
                    for p in ["c1", "c2", "d1", "d2", "d3", "d4", "d5"]}
        expected = -(sum(mean_neg.values()) + mean_neg["d1"])
        self.assertAlmostEqual(statistics.mean(sim["no_negative"]), expected, delta=1.2)

    def test_same_seed_same_gains(self):
        a = ch.simulate_gains(self.h, self.ep, self.teams, *self.lineup, n=300, lam=0.5, seed=7)
        b = ch.simulate_gains(self.h, self.ep, self.teams, *self.lineup, n=300, lam=0.5, seed=7)
        self.assertEqual(a, b)

    def test_sprint_ratio_is_the_sprint_session_over_the_expected_points_of_the_drivers_that_matter(self):
        import baseline_form as bf
        path = os.path.join(self.tmp.name, "events.csv")
        pts = bf.weekend_points(path)
        with open(path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        num = den = 0.0
        for r in rows:
            if r["session_type"] != "Sprint Qualifying":
                continue
            pid, g = r["player_id"], int(r["gameday_id"])
            earlier = {k: v for k, v in pts[pid].items() if k < g}
            if len(earlier) < mc.MIN_HISTORY:
                continue
            s_ = bf.form_stats(earlier)
            expected = (s_["form"] + s_["season_mean"]) / 2
            if expected < mc.RELEVANT_EXPECTED_POINTS:
                continue
            num += float(r["value"])
            den += expected
        self.assertGreater(den, 0)
        self.assertAlmostEqual(self.h.sprint_ratio, num / den, places=9)

    def test_no_sprint_weekend_means_no_uplift(self):
        path = os.path.join(self.tmp.name, "nosprint.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            for g in range(1, 6):
                w.writerow({"player_id": "d1", "skill": 1, "gameday_id": g, "session_type": "Race", "event": "Total", "value": 20})
        self.assertEqual(mc.read_sessions(path)[2], 0.0)


if __name__ == "__main__":
    unittest.main()
