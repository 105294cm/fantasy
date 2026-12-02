#!/usr/bin/env python3
"""Season backtest: does the expected points model pick better lineups than simple alternatives?

  python tools/backtest.py --events data/game/tidy/player_events.csv --players data/game/raw/players.json \
      [--prices data/game/tidy/player_prices.csv] [--budget 100] [--start 9] [--random 500]

Everything uses only what was known before each weekend (earlier weekends only).

Part 1, points: error and correlation of the four estimates and two naive predictors for every player
weekend, plus a momentum check (does the mean error of the last three weekends predict the next one?).

Part 2, lineups: for every weekend a lineup is built from scratch under a fixed budget, no transfer rules,
and scored with the points the players really got (2x boost on the driver with the best expected points).
Strategies: expected points (blend), season mean only, last weekend only, most expensive lineup (price as
the predictor) and `--random` random lineups within the budget for scale. Prices come from the price history
file (the price in force when the lineup is picked); without it the current price is used for every weekend, which is only
an approximation and is flagged in the output.
Standard library only.
"""
import argparse
import csv
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402

MIN_HISTORY = 3


def estimates_before(by_gameday, g):
    """The four estimates of the production baseline, from weekends before g only."""
    earlier = {k: v for k, v in by_gameday.items() if k < g}
    if len(earlier) < MIN_HISTORY:
        return None
    s = bf.form_stats(earlier)
    last = earlier[max(earlier)]
    return {"form": s["form"], "season_mean": s["season_mean"], "last5": s["last5"],
            "blend": (s["form"] + s["season_mean"]) / 2, "last1": last}


def corr(a, b):
    if len(a) < 3:
        return float("nan")
    ma, mb = statistics.mean(a), statistics.mean(b)
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb) if va and vb else float("nan")


def point_backtest(pts, skill, start, end):
    """{model: {"mae", "corr"}} averaged over weekends, separately for drivers and constructors."""
    out = {}
    for kind, label in ((1, "drivers"), (2, "constructors")):
        per_model = {}
        for g in range(start, end + 1):
            rows = []
            for pid, by_g in pts.items():
                if skill.get(pid) == kind and g in by_g:
                    est = estimates_before(by_g, g)
                    if est:
                        rows.append((est, by_g[g]))
            if len(rows) < 8:
                continue
            for model in ("form", "season_mean", "last5", "blend", "last1"):
                xs = [e[model] for e, _ in rows]
                ys = [y for _, y in rows]
                m = per_model.setdefault(model, {"mae": [], "corr": []})
                m["mae"].append(statistics.mean(abs(x - y) for x, y in zip(xs, ys)))
                m["corr"].append(corr(xs, ys))
        out[label] = {m: {"mae": round(statistics.mean(v["mae"]), 2),
                          "corr": round(statistics.mean(c for c in v["corr"] if c == c), 3)} for m, v in per_model.items()}
    return out


def momentum_check(pts, skill, start, end):
    """Correlation between the mean error of the last three weekends and the error of the next weekend."""
    xs, ys = [], []
    for pid, by_g in pts.items():
        if skill.get(pid) != 1:
            continue
        errors = {}
        for g in sorted(by_g):
            est = estimates_before(by_g, g)
            if est:
                errors[g] = by_g[g] - est["blend"]
        for g in range(start, end + 1):
            prev = [errors[k] for k in (g - 3, g - 2, g - 1) if k in errors]
            if g in errors and len(prev) == 3:
                xs.append(statistics.mean(prev))
                ys.append(errors[g])
    return {"corr": round(corr(xs, ys), 3), "n": len(xs)}


# ---------------------------------------------------------------- best lineup under a budget

def best_lineup(drivers, constructors, budget, value=None):
    """drivers / constructors: {id: (price, expected)}. Maximise the sum of expected points of 5 drivers and
    2 constructors, plus the expected points of the best driver again (2x boost), within the budget.
    Prices are used in tenths of a million. `value` overrides the expected points (used for price-as-predictor).
    Returns (score, drivers, constructors, boost) or None."""
    unit = lambda p: int(round(p * 10))
    cap = unit(budget)
    ids = list(drivers)
    score = {i: (value(i) if value else drivers[i][1]) for i in ids}
    cost = {i: unit(drivers[i][0]) for i in ids}
    best = None
    pairs = []
    cl = list(constructors)
    for a in range(len(cl)):
        for b in range(a + 1, len(cl)):
            c1, c2 = cl[a], cl[b]
            pairs.append((c1, c2, unit(constructors[c1][0]) + unit(constructors[c2][0]),
                          (value(c1) if value else constructors[c1][1]) + (value(c2) if value else constructors[c2][1])))
    for boost in ids:
        # best 4 other drivers for every cost, as a prefix maximum over the cost
        NEG = float("-inf")
        dp = [[NEG] * (cap + 1) for _ in range(5)]
        pick = [[None] * (cap + 1) for _ in range(5)]
        dp[0][0] = 0.0
        pick[0][0] = ()
        for i in ids:
            if i == boost:
                continue
            c, v = cost[i], score[i]
            for k in range(3, -1, -1):
                row, nxt, prow, pnxt = dp[k], dp[k + 1], pick[k], pick[k + 1]
                for spent in range(cap - c, -1, -1):
                    if row[spent] != NEG and row[spent] + v > nxt[spent + c]:
                        nxt[spent + c] = row[spent] + v
                        pnxt[spent + c] = prow[spent] + (i,)
        four = dp[4]
        run_best, run_pick, prefix = NEG, None, [(NEG, None)] * (cap + 1)
        for spent in range(cap + 1):
            if four[spent] > run_best:
                run_best, run_pick = four[spent], pick[4][spent]
            prefix[spent] = (run_best, run_pick)
        for c1, c2, ccost, cscore in pairs:
            room = cap - ccost - cost[boost]
            if room < 0:
                continue
            sub, sub_pick = prefix[room]
            if sub_pick is None:
                continue
            total = cscore + score[boost] * 2 + sub
            if best is None or total > best[0]:
                best = (total, sorted(sub_pick + (boost,)), [c1, c2], boost)
    return best


def random_lineup(rng, drivers, constructors, budget, tries=200):
    ids, cl = list(drivers), list(constructors)
    for _ in range(tries):
        d = rng.sample(ids, 5)
        c = rng.sample(cl, 2)
        if sum(drivers[i][0] for i in d) + sum(constructors[i][0] for i in c) <= budget + 1e-9:
            return d, c
    return None


def lineup_actual(lineup_d, lineup_c, boost, actual):
    return sum(actual.get(i, 0.0) for i in lineup_d + lineup_c) + actual.get(boost, 0.0)


def load_prices(path):
    """{(player_id, gameday): price in force when the lineup for that gameday is picked}.
    That is the `value` column of the price table: the game stores for every gameday the price after the
    previous race (value) and the price one gameday earlier (old_value), and the current price shown for the
    next race is the value of the last gameday. Using old_value would be one race too old."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                out[(r["player_id"], int(r["gameday_id"]))] = float(r["value"])
            except (KeyError, ValueError):
                continue
    return out


def lineup_backtest(pts, skill, prices_by_pg, current_price, start, end, budget, n_random=500, seed=1):
    rng = random.Random(seed)
    strategies = ("expected_points", "season_mean", "last_weekend", "most_expensive", "random_mean")
    totals = {s: [] for s in strategies}
    rank_vs_random = []
    for g in range(start, end + 1):
        actual = {pid: by_g[g] for pid, by_g in pts.items() if g in by_g}
        drivers, cons, est = {}, {}, {}
        for pid, by_g in pts.items():
            if (g - 1) not in by_g:                       # must have raced the weekend before to be considered
                continue
            e = estimates_before(by_g, g)
            price = prices_by_pg.get((pid, g)) if prices_by_pg else None
            price = price if price is not None else current_price.get(pid)
            if not e or price is None:
                continue
            est[pid] = e
            (drivers if skill.get(pid) == 1 else cons)[pid] = (price, e["blend"])
        if len(drivers) < 8 or len(cons) < 4:
            continue
        results = {}
        for name, key in (("expected_points", "blend"), ("season_mean", "season_mean"), ("last_weekend", "last1")):
            val = (lambda k: (lambda i: est[i][k]))(key)
            res = best_lineup(drivers, cons, budget, value=val)
            if res:
                _, d, c, boost = res
                results[name] = lineup_actual(d, c, boost, actual)
        res = best_lineup(drivers, cons, budget, value=lambda i: (drivers.get(i) or cons.get(i))[0])
        if res:
            _, d, c, boost = res
            results["most_expensive"] = lineup_actual(d, c, boost, actual)
        sample = []
        for _ in range(n_random):
            lu = random_lineup(rng, drivers, cons, budget)
            if lu:
                d, c = lu
                boost = max(d, key=lambda i: drivers[i][1])
                sample.append(lineup_actual(d, c, boost, actual))
        if not sample or "expected_points" not in results:
            continue
        results["random_mean"] = statistics.mean(sample)
        for s in strategies:
            if s in results:
                totals[s].append(results[s])
        rank_vs_random.append(sum(1 for x in sample if x < results["expected_points"]) / len(sample))
    summary = {s: {"weekends": len(v), "total": round(sum(v), 1), "mean": round(statistics.mean(v), 1) if v else None}
               for s, v in totals.items()}
    summary["expected_points_percentile_among_random"] = round(statistics.mean(rank_vs_random), 3) if rank_vs_random else None
    summary["expected_points_beats_random_mean_in"] = (
        f"{sum(1 for a, b in zip(totals['expected_points'], totals['random_mean']) if a > b)} of {len(totals['expected_points'])} weekends")
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", default="data/game/tidy/player_events.csv")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--prices", help="player_prices.csv, price history. Without it the current price is used")
    ap.add_argument("--budget", type=float, default=100.0)
    ap.add_argument("--start", type=int, default=9)
    ap.add_argument("--random", type=int, default=500)
    args = ap.parse_args(argv)

    pts = bf.weekend_points(args.events)
    skill = {}
    with open(args.events, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    end = max(g for by_g in pts.values() for g in by_g)
    players = bf.load_players(args.players)
    current_price = {pid: i["price"] for pid, i in players.items()}

    print(f"weekends {args.start} to {end}\n")
    pb = point_backtest(pts, skill, args.start, end)
    for label, models in pb.items():
        print(f"POINTS, {label}: error (MAE) and correlation with the real weekend points")
        for m, v in models.items():
            print(f"  {m:12s} MAE {v['mae']:6.2f}  corr {v['corr']:.3f}")
    mc = momentum_check(pts, skill, args.start, end)
    print(f"\nMOMENTUM: error of the last 3 weekends vs error of the next one, corr {mc['corr']} (n={mc['n']})")

    prices = load_prices(args.prices) if args.prices else None
    if not prices:
        print("\nWARNING: no price history, the current price is used for every weekend (approximation)")
    lb = lineup_backtest(pts, skill, prices, current_price, args.start, end, args.budget, args.random)
    print(f"\nLINEUPS from scratch, budget {args.budget}M, real points with 2x boost:")
    for s, v in lb.items():
        if isinstance(v, dict):
            print(f"  {s:18s} {v['weekends']} weekends, total {v['total']}, mean per weekend {v['mean']}")
        else:
            print(f"  {s}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
