#!/usr/bin/env python3
"""Budget growth: what an extra million of team value is worth, and how the budget grows.

Team value is the sum of the prices of the seven players, selling has no fee, and the budget you can spend is the
team value plus the cash. A price that rises after a race therefore stays in your budget for all the races after it.

value_curve      expected points per weekend of the best lineup a budget can buy, for a grid of budgets, and from it
                 the points one more million is worth per race (smoothed so that it never increases with the budget:
                 the same million buys less and less)
growth_multiplier points one extra million of team value is worth over the races after the next one, following the
                 budget as it grows
policy_profile   how the budget grows for a well managed team (it re-picks the best expected-points lineup every race
                 and holds it through the price changes), from the real price history; used as the growth path of a
                 season, the first races of a season start from 100M

  python tools/budget_model.py profile --events data/game/tidy/player_events.csv --prices data/game/tidy/player_prices.csv
Standard library only.
"""
import argparse
import csv
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import backtest as bt  # noqa: E402
import baseline_form as bf  # noqa: E402

GRID = tuple(range(90, 171, 10))
# Only half of the value curve is counted when ranking transfers. Season simulations with the real 2026 points and prices
# (tools/season_sim.py, 15 seasons): the team value at the end is reliably higher (+8M at weight 0.5), the points are
# not clearly higher (weight 0.5 +6, weight 1 -14.5, each +-16 to 24, weight 2 -106 and worse in all 15).
DEFAULT_WEIGHT = 0.5


def pav_nonincreasing(values):
    """The closest non-increasing sequence (pool adjacent violators, equal weights)."""
    blocks = []
    for v in values:
        blocks.append([v, 1])
        while len(blocks) >= 2 and blocks[-2][0] / blocks[-2][1] < blocks[-1][0] / blocks[-1][1]:
            s, c = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += c
    out = []
    for s, c in blocks:
        out += [s / c] * c
    return out


def value_curve(drivers, constructors, budgets=GRID):
    """drivers / constructors: {name: (price, expected points)}. Returns {"mids", "slopes", "scores"}."""
    pts = []
    for b in budgets:
        best = bt.best_lineup(drivers, constructors, b)
        if best:
            pts.append((b, best[0]))
    slopes = [(s1 - s0) / (b1 - b0) for (b0, s0), (b1, s1) in zip(pts, pts[1:])]
    return {"mids": [(b0 + b1) / 2 for (b0, _), (b1, _) in zip(pts, pts[1:])],
            "slopes": pav_nonincreasing(slopes), "scores": pts}


def slope_at(curve, budget):
    """Points per million per race at a budget (flat outside the grid, linear in between)."""
    mids, slopes = curve["mids"], curve["slopes"]
    if not mids:
        return 0.0
    if budget <= mids[0]:
        return slopes[0]
    for i in range(1, len(mids)):
        if budget <= mids[i]:
            return slopes[i - 1] + (slopes[i] - slopes[i - 1]) * (budget - mids[i - 1]) / (mids[i] - mids[i - 1])
    return slopes[-1]


def growth_multiplier(curve, budget, races_left, growth):
    """Points one extra million of team value is worth over the races after the next one.
    races_left counts the next race, growth is the budget growth after each race (a number, or a list that starts
    with the growth after the next race)."""
    total, b = 0.0, budget
    for i in range(1, races_left):
        g = growth[i - 1] if isinstance(growth, (list, tuple)) else growth
        b += g
        total += slope_at(curve, b)
    return total


def default_growth(budget, race_number):
    """Average budget growth per race so far (the season starts at 100M), kept in a sensible range."""
    if race_number < 4:
        return 1.5
    return min(3.0, max(0.5, (budget - 100.0) / (race_number - 1)))


def growth_path(profile, race_number, races_left, budget):
    """Budget growth after each of the races left. From race 4 on it is the team's own average so far; before that
    the team has no history of its own and the profile of a well managed team is used (1.5M where it has no value)."""
    own = default_growth(budget, race_number) if race_number >= 4 else None
    return [own if own is not None else (profile or {}).get(race_number + i, 1.5) for i in range(races_left)]


def policy_profile(events_csv, players_json, prices_csv, start=4, budget0=100.0):
    """{gameday: budget growth after that race} for a team that re-picks the best expected-points lineup every
    race under its budget and holds it through the price changes."""
    pts = bf.weekend_points(events_csv)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    prices = bt.load_prices(prices_csv)
    end = max((g for by_g in pts.values() for g in by_g), default=0)    # a new season has no race yet
    if end < start:
        return {}
    budget, profile = budget0, {}
    for g in range(start, end + 1):
        drivers, cons = {}, {}
        for pid, by_g in pts.items():
            if (g - 1) not in by_g or (pid, g) not in prices:
                continue
            e = bt.estimates_before(by_g, g)
            if e:
                (drivers if skill.get(pid) == 1 else cons)[pid] = (prices[(pid, g)], e["blend"])
        best = bt.best_lineup(drivers, cons, budget) if len(drivers) >= 6 and len(cons) >= 2 else None
        if not best:
            continue
        _, d, c, _ = best
        held = list(d) + list(c)
        if any((p, g + 1) not in prices for p in held):
            break
        growth = sum(prices[(p, g + 1)] - prices[(p, g)] for p in held)
        profile[g] = round(growth, 2)
        budget += growth
    return profile


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("profile")
    p.add_argument("--events", default="data/game/tidy/player_events.csv")
    p.add_argument("--players", default="data/game/raw/players.json")
    p.add_argument("--prices", default="data/game/tidy/player_prices.csv")
    args = ap.parse_args(argv)
    prof = policy_profile(args.events, args.players, args.prices)
    total = 100.0
    print("race: growth after the race -> budget")
    for g, v in sorted(prof.items()):
        total += v
        print(f"  {g:2d}: {v:+5.2f} -> {total:6.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
