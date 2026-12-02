#!/usr/bin/env python3
"""The best a manager could have done with hindsight, and how close the model's picks get to it.

  python tools/oracle.py --events .../player_events.csv --prices .../player_prices.csv --players .../drivers.json \
      --prior-events data/history/events_2025.csv [--out data/oracle_report.txt]

Three ceilings, from loose to tight:
  1. every race on its own: the best seven players the budget can buy, boost on the best driver (nothing is carried over)
  2. a season with perfect foresight under the real rules: the same budget path, at most three changes a race, free
     transfers carried over, -10 for an extra one, prices as they really moved (a greedy lower bound of the true maximum)
  3. the same plus the chips that would have been worth most (an estimate: x3 Boost, Limitless and Wildcard in different races)
And the model: the lineup its expected points pick every race (same budget), what it really scored, the share of the ceiling it
captured, and how well its expected points are calibrated (actual on expected, by type and by level of the expected points).
Standard library only.
"""
import argparse
import itertools
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import backtest as bt  # noqa: E402
import baseline_form as bf  # noqa: E402
import season_sim as ss  # noqa: E402


def race_players(world, g):
    """{player_id: (kind, price, real total)} of the players that can be bought in race g and score in it."""
    return ss.oracle_pool(world, g)


def lineup_total(world, drivers, constructors, g):
    """Real points of a lineup in race g with the boost on the best driver of it (everything the game scores)."""
    t = world["totals"]
    best = max(t.get(x, {}).get(g, 0.0) for x in drivers)
    return sum(t.get(x, {}).get(g, 0.0) for x in drivers + constructors) + best


def ceiling(world, g, budget):
    """The best lineup of race g within the budget with hindsight: (points, drivers, constructors). budget None = no limit."""
    pool = race_players(world, g)
    drivers = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "d"}
    cons = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "c"}
    if budget is None:
        d = sorted(drivers, key=lambda x: -drivers[x][1])[:5]
        c = sorted(cons, key=lambda x: -cons[x][1])[:2]
        return sum(drivers[x][1] for x in d) + drivers[d[0]][1] + sum(cons[x][1] for x in c), d, c
    best = bt.best_lineup(drivers, cons, budget)
    return best[0], list(best[1]), list(best[2])


def ceilings(world, races, budget):
    return {g: ceiling(world, g, budget)[0] for g in races}


def perfect_foresight_season(world, weight=0.0, start=1, end=22, budget0=100.0, max_k=3):
    """The season with real points known in advance: the lineup of every race is picked by what it really scores.
    weight > 0 adds the value of the real price changes (what the optimizer does with the expected ones)."""
    w = dict(world, oracle_ep=True)
    return ss.simulate(w, weight, True, start, end, budget0, max_k, curves={})


def chip_estimate(world, season, races):
    """Extra points of the chips that would have been worth most, each in a different race, on top of a season with perfect
    foresight: x3 Boost (the boosted driver counts three times instead of two), Limitless (the best seven players of the race,
    no budget), Wildcard (the best lineup the team value of that race can buy, no limit on the changes).
    Autopilot, No Negative and Final Fix are worth about nothing to a manager who knows the points."""
    path = {row["race"]: row for row in season["per_race"]}
    gain = {}
    for g in races:
        row = path[g]
        held = row["points"] + 10.0 * 0   # points of the race with the lineup the season held (penalty already taken off)
        pool = race_players(world, g)
        drivers = [v[2] for v in pool.values() if v[0] == "d"]
        top = max(drivers)
        lim = ceiling(world, g, None)[0]
        wild = ceiling(world, g, row["budget"])[0]
        gain[g] = {"x3": top, "limitless": max(0.0, lim - held), "wildcard": max(0.0, wild - held)}
    best, pick = -1.0, None
    for combo in itertools.permutations(races, 3):
        total = gain[combo[0]]["x3"] + gain[combo[1]]["limitless"] + gain[combo[2]]["wildcard"]
        if total > best:
            best, pick = total, dict(zip(("x3", "limitless", "wildcard"), combo))
    return best, pick, gain


def model_picks(world, races, budget, expected):
    """For every race the lineup the model's expected points pick within the budget (no limit on the changes, nothing carried over).
    expected(world, g) -> {pid: (kind, price, ep)}. Returns {g: real points}."""
    out = {}
    for g in races:
        pool = expected(world, g)
        drivers = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "d"}
        cons = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "c"}
        if len(drivers) < 5 or len(cons) < 2:
            continue
        best = bt.best_lineup(drivers, cons, budget)
        if not best:
            continue
        boost = max(best[1], key=lambda x: drivers[x][1])
        t = world["totals"]
        out[g] = sum(t.get(x, {}).get(g, 0.0) for x in list(best[1]) + list(best[2])) + t.get(boost, {}).get(g, 0.0)
    return out


def skill_pool(world, g):
    """Knowing the true skill: the expected points of a player are his mean over all the OTHER races of the season he scored in
    (leave one out, so the race itself does not count). Players with fewer than five other races get no estimate.
    This is the best a forecast could do if it knew how good everybody is, and still not the luck of the race."""
    out = {}
    for pid, v in ss.oracle_pool(world, g).items():
        others = [x for gg, x in world["totals"].get(pid, {}).items() if gg != g]
        if len(others) >= 5:
            out[pid] = (v[0], v[1], statistics.mean(others))
    return out


def price_pool(world, g):
    """Price as the information: the line from the price to the points (fitted on the races before) as the expected points."""
    out = {}
    for pid, v in ss.oracle_pool(world, g).items():
        line = ss.price_line(world, world["skill"][pid], g)
        if line:
            out[pid] = (v[0], v[1], line[0] + line[1] * v[1])
    return out


def slope_through_zero_centered(pairs):
    """Least squares of actual on expected around the means, with the standard error clustered by race.
    pairs: [(race, expected, actual)]. Returns (slope, se, n)."""
    xs = [p[1] for p in pairs]
    ys = [p[2] for p in pairs]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    clusters = {}
    for r, x, y in pairs:
        clusters[r] = clusters.get(r, 0.0) + (x - mx) * (y - a - b * x)
    se = math.sqrt(sum(v * v for v in clusters.values())) / sxx
    return b, se, len(pairs)


def calibration_pairs(pts, skill, prior, offsets, rounds, weights=bf.prior_weight_for):
    """[(race, kind, expected, actual)] for the players that played in the race: expected points as the model has them
    before the race (prior of last season plus the races of this one, weights of baseline_form), actual qualifying + race points.
    prior: {pid: p0} on the scale of the actual points (offsets already added)."""
    out = []
    for pid, by_g in pts.items():
        kind = skill.get(pid)
        if kind is None:
            continue
        p0 = prior.get(pid)
        for g in rounds:
            if g not in by_g:
                continue
            earlier = {k: v for k, v in by_g.items() if k < g}
            n = len(earlier)
            own = None
            if earlier:
                st = bf.form_stats(earlier)
                own = (st["form"] + st["season_mean"]) / 2
            if p0 is not None and own is not None:
                k = weights(n)
                ep = (k * p0 + n * own) / (k + n)
            elif p0 is not None:
                ep = p0
            elif own is not None and n >= 3:
                ep = own
            else:
                continue
            out.append((g, kind, ep, by_g[g]))
    return out


def load_skill(events_csv):
    import csv
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    return skill


def history_pairs(prev_csv, cur_csv, rounds=range(2, 25)):
    """calibration_pairs for a season of the rebuilt history with last season as the prior (players with six races last season)."""
    prev, cur = bf.weekend_points(prev_csv), bf.weekend_points(cur_csv)
    skill, prev_skill = load_skill(cur_csv), load_skill(prev_csv)
    prior = {}
    for pid, by_g in prev.items():
        st = bf.form_stats(by_g)
        if st and st["races"] >= 6 and skill.get(pid) == prev_skill.get(pid):
            prior[pid] = (st["form"] + st["season_mean"]) / 2
    return calibration_pairs(cur, skill, prior, {}, rounds)


def calibration_table(pairs):
    """{label: (slope, se, n)} overall, by kind, and by level of the expected points (lower and upper half within the race and kind)."""
    rows = {}
    rows["all"] = slope_through_zero_centered([(g, e, a) for g, k, e, a in pairs])
    for kind, name in ((1, "drivers"), (2, "constructors")):
        sel = [(g, e, a) for g, k, e, a in pairs if k == kind]
        if len(sel) > 20:
            rows[name] = slope_through_zero_centered(sel)
        # the top third of the expected points of the race (the players an optimizer picks) against the rest
        by_race = {}
        for g, k, e, a in pairs:
            if k == kind:
                by_race.setdefault(g, []).append((e, a))
        top, rest = [], []
        for g, lst in by_race.items():
            lst = sorted(lst, reverse=True)
            cut = max(1, len(lst) // 3)
            top += [(g, e, a) for e, a in lst[:cut]]
            rest += [(g, e, a) for e, a in lst[cut:]]
        if len(top) > 20:
            mean_gap = statistics.mean(a - e for _, e, a in top), statistics.mean(a - e for _, e, a in rest)
            rows[name + " top third: mean (actual - expected)"] = (mean_gap[0], statistics.pstdev([a - e for _, e, a in top]) / math.sqrt(len(top)), len(top))
            rows[name + " rest: mean (actual - expected)"] = (mean_gap[1], statistics.pstdev([a - e for _, e, a in rest]) / math.sqrt(len(rest)), len(rest))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", default="data/game/tidy/player_events.csv")
    ap.add_argument("--prices", default="data/game/tidy/player_prices.csv")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--prior-events", default="data/history/events_2025.csv")
    ap.add_argument("--races", type=int, default=22)
    ap.add_argument("--budgets", default="100,134.4,150")
    ap.add_argument("--history-dir", default="data/history", help="events_2023..2025.csv for the calibration of earlier seasons")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    lines = []

    def out(s=""):
        print(s)
        lines.append(s)

    world = ss.load_world(args.events, args.prices)
    offsets = ss.level_offsets(args.events)
    ss.load_prior(world, args.prior_events, args.players, offsets)
    races = list(range(1, args.races + 1))
    out(f"== the best a manager could do in races 1 to {args.races} of 2026 (real points and prices, everything the game scores)")

    out("\n1. every race on its own: the best seven players the budget can buy (nothing carried over), boost on the best driver")
    budgets = [float(x) for x in args.budgets.split(",")]
    base = {}
    for b in budgets:
        c = ceilings(world, races, b)
        base[b] = c
        out(f"   budget {b:>6.1f}M: {sum(c.values()):7.0f} points in {len(races)} races, {statistics.mean(c.values()):5.1f} a race (range {min(c.values()):.0f} to {max(c.values()):.0f})")
    unl = ceilings(world, races, None)
    out(f"   no budget limit (what Limitless gives): {sum(unl.values()):7.0f} points, {statistics.mean(unl.values()):5.1f} a race")

    out("\n2. a season with perfect foresight under the real rules (budget 100M at race 1, at most 3 changes a race, 2 free transfers")
    out("   carried over to 3, -10 for an extra one, prices move as they really did)")
    seasons = {}
    for weight in (0.0, 1.0):
        s = perfect_foresight_season(world, weight, 1, args.races)
        seasons[weight] = s
        name = "points only" if weight == 0 else "points and the real price changes (weight 1)"
        out(f"   {name:46s}: {s['points']:7.0f} points, {s['transfers']} changes, penalty {s['penalties']:.0f}, final budget {s['budget']:.1f}M")
    best_w = max(seasons, key=lambda w: seasons[w]["points"])
    season = seasons[best_w]
    out("   budget path of the better one: " + ", ".join(f"{r['budget']:.0f}" for r in season["per_race"][::3]) + " (every third race)")

    out("\n3. plus the chips that would have been worth most, one race each (an estimate)")
    extra, pick, gain = chip_estimate(world, season, races)
    out(f"   x3 Boost in race {pick['x3']} (+{gain[pick['x3']]['x3']:.0f}), Limitless in race {pick['limitless']} (+{gain[pick['limitless']]['limitless']:.0f}), "
        f"Wildcard in race {pick['wildcard']} (+{gain[pick['wildcard']]['wildcard']:.0f}): +{extra:.0f}")
    out(f"   season with chips: about {season['points'] + extra:.0f} points")

    out("\nfor reference: the user 5453 (22 races, with chips), the leader 6454, rank 100 6203, rank 300 6133")

    out("\n== the model against these ceilings")
    out("   the lineup the model's expected points pick every race (no limit on the changes), what it really scored")
    expected = lambda w, g: ss.pool_at(w, g)
    model_races = [g for g in races if g >= 2]
    ceil_100 = base[budgets[0]]
    for b in budgets:
        got = model_picks(world, model_races, b, expected)
        cb = base[b] if b in base else ceilings(world, model_races, b)
        tot = sum(got.values())
        cmax = sum(cb[g] for g in got)
        out(f"   budget {b:>6.1f}M: model {tot:7.0f} of ceiling {cmax:7.0f} = {100 * tot / cmax:4.1f}% in races 2 to {args.races}")
    out("\n   the same picks by other information (budget %.1fM, races 2 to %d):" % (budgets[1], args.races))
    cb = base[budgets[1]]
    for label, fn in (("model (prior of last season + the races so far)", expected),
                      ("price only (the line from price to points)", price_pool),
                      ("knowing the true skill (mean of the other races of the season)", skill_pool)):
        got = model_picks(world, model_races, budgets[1], fn)
        cmax = sum(cb[g] for g in got)
        out(f"   {label:62s}: {sum(got.values()):7.0f} = {100 * sum(got.values()) / cmax:4.1f}% of the ceiling of those races ({len(got)} races)")

    out("\n== calibration of the expected points (actual qualifying + race points on expected, races 2 to 22)")
    skill = world["skill"]
    pairs = calibration_pairs(world["pts"], skill, world["prior"], offsets, model_races)
    for label, (v, se, n) in calibration_table(pairs).items():
        out(f"   {label:52s} {v:+7.2f} (+-{se:.2f}) over {n}")
    if args.history_dir:
        out("\n== the same calibration in the rebuilt seasons (last season as the prior, all races from the second)")
        for y in (2024, 2025):
            prev = os.path.join(args.history_dir, f"events_{y - 1}.csv")
            cur = os.path.join(args.history_dir, f"events_{y}.csv")
            if os.path.exists(prev) and os.path.exists(cur):
                out(f"   {y}")
                for label, (v, se, n) in calibration_table(history_pairs(prev, cur)).items():
                    if "mean (" not in label:
                        out(f"      {label:50s} {v:+7.2f} (+-{se:.2f}) over {n}")
    text = "\n".join(lines) + "\n"
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    return 0


def oracle_prices(world, g):
    """Players that can be bought in race g, with their price (for the price-only floor)."""
    return {pid: v for pid, v in ss.oracle_pool(world, g).items()}


if __name__ == "__main__":
    sys.exit(main())
