#!/usr/bin/env python3
"""What is each chip worth in this race, and is it better to use it now or wait?

  python tools/chips.py now --baseline data/predictions/baseline_latest.csv --lineup config/my_lineup.json \
      --events data/game/tidy/player_events.csv --players data/game/raw/players.json \
      [--sprint] [--races-left 5 --sprint-left 2,4] [--used wildcard,limitless]

Gain of a chip = extra points over playing the same race without it:
  x3_boost     one more multiplier step on the best driver and the 2x moves to the second best:
               gain = points of the top two drivers of the lineup (simulated)
  autopilot    the 2x goes to the driver who really scored most: gain = best driver points - points of the
               driver that held the boost (simulated)
  no_negative  every deduction item of the weekend is cancelled, the boosted driver counts twice (simulated
               with the deductions of the same historical weekend as the draw, so a retirement and its -20
               happen together)
  wildcard     unlimited changes inside the budget: best lineup - best normal plan (free transfers, -10 each extra)
  limitless    no budget cap either: top 5 drivers and top 2 constructors - best normal plan
  final_fix    one free change after qualifying. In this season's data the qualifying result says nothing
               about the race part (correlation -0.01) and drivers without a qualifying time scored more in the
               race, not less, so no value could be found: it is treated as insurance worth about 0

On a sprint weekend the three simulated chips are scaled by (1 + sprint ratio). The ratio is the sprint session's
points as a share of the expected qualifying + race points of the drivers a team holds (about 0.23 in 2026, measured
over six weekends, so it is noisy and on the optimistic side; see montecarlo.sprint_uplift).

Plan for the rest of the season: only one chip per race, some chips need race 2 or later, three of them are worth
somewhat more on a sprint weekend (about 20%), and Limitless is worth less as the budget grows. The gain of the current race is
the real one, for the lineup you have now. For the races after it the lineup is not assumed to stay the same (it changes
every race): the gain of x3 Boost, Autopilot and No Negative is the gain of the best lineup the budget of that race can
buy (simulated for a grid of budgets and interpolated), and Limitless is recomputed for that budget too (unlimited
lineup minus the best lineup the budget buys). The budget grows after every race: from race 4 on by the team's own
average so far, before that by the profile of a well managed team. Wildcard uses its typical gain from the weekends
already played, Final Fix about 0. The best assignment of the chips still available to distinct races is found exactly,
and a chip assigned to the current race is the one to use now.
Standard library only.
"""
import argparse
import itertools
import json
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import backtest as bt  # noqa: E402
import baseline_form as bf  # noqa: E402
import budget_model as bm  # noqa: E402
from budget_model import default_growth  # noqa: E402,F401
import lineup_optimizer as lo  # noqa: E402
import montecarlo as mc  # noqa: E402

CHIPS = ("x3_boost", "autopilot", "no_negative", "wildcard", "limitless", "final_fix")
SCALES_WITH_SPRINT = ("x3_boost", "autopilot", "no_negative")
FROM_RACE = {"wildcard": 2, "limitless": 2, "final_fix": 2}      # not available in the first race


def simulate_gains(h, ep, teams, constructors, drivers, n=10000, lam=0.6, seed=1):
    """{chip: [gain per simulation]} for x3_boost, autopilot, no_negative of one lineup. ep: {player_id: points}."""
    rng = random.Random(seed)
    weekends = h.weekends
    boost_order = sorted(drivers, key=lambda d: ep[d], reverse=True)
    top, second = boost_order[0], boost_order[1]
    needed = set(constructors) | set(drivers)
    blocks, covered = [], set()
    for team in teams:
        m = [p for p in team if p in needed]
        if m:
            blocks.append(m)
            covered.update(m)
    blocks += [[p] for p in needed if p not in covered]
    present = {p: [g for g in weekends if (p, g) in h.w] for p in needed}
    spread = {p: mc.sd_of(h, p) for p in needed}
    out = {"x3_boost": [0.0] * n, "autopilot": [0.0] * n, "no_negative": [0.0] * n}
    for i in range(n):
        common = lam * h.c[rng.choice(weekends)]
        outcome, negs = {}, {}
        for block in blocks:
            g = rng.choice(weekends)
            for p in block:
                if (p, g) in h.w:
                    w, ng = h.w[(p, g)], h.neg.get((p, g), 0.0)
                elif present[p]:
                    j = rng.choice(present[p])
                    w, ng = h.w[(p, j)], h.neg.get((p, j), 0.0)
                else:
                    w, ng = rng.choice(h.w_pool), 0.0
                ng *= h.neg_scale
                outcome[p] = ep[p] + spread[p] * (common + w - h.wmean.get(p, 0.0))
                negs[p] = ng
        out["x3_boost"][i] = outcome[top] + outcome[second]
        out["autopilot"][i] = max(outcome[d] for d in drivers) - outcome[top]
        out["no_negative"][i] = -(sum(negs[c] for c in constructors) + sum(negs[d] for d in drivers) + negs[top])
    return out


def best_two_transfers(cur_d, cur_c, drivers, constructors, budget, k=2):
    """Best expected score reachable from a lineup with at most k changes.
    drivers / constructors: {id: (price, expected)}. Score = expected points with the 2x boost on the best driver."""
    def score(d, c):
        return sum(drivers[x][1] for x in d) + sum(constructors[x][1] for x in c) + max(drivers[x][1] for x in d)
    cur = list(cur_d) + list(cur_c)
    best = score(cur_d, cur_c)
    for m in range(1, k + 1):
        for removed in itertools.combinations(cur, m):
            rd = [x for x in removed if x in cur_d]
            rc = [x for x in removed if x in cur_c]
            keep_d = [x for x in cur_d if x not in rd]
            keep_c = [x for x in cur_c if x not in rc]
            for add_d in itertools.combinations([x for x in drivers if x not in cur_d], len(rd)):
                for add_c in itertools.combinations([x for x in constructors if x not in cur_c], len(rc)):
                    d, c = keep_d + list(add_d), keep_c + list(add_c)
                    if sum(drivers[x][0] for x in d) + sum(constructors[x][0] for x in c) > budget + 1e-9:
                        continue
                    best = max(best, score(d, c))
    return best


def unlimited_score(drivers, constructors):
    """Top 5 drivers and top 2 constructors by expected points, boost on the best driver, no budget."""
    d = sorted((v[1] for v in drivers.values()), reverse=True)[:5]
    c = sorted((v[1] for v in constructors.values()), reverse=True)[:2]
    return sum(d) + sum(c) + d[0]


def lineup_score(drivers_ids, cons_ids, drivers, constructors):
    return (sum(drivers[x][1] for x in drivers_ids) + sum(constructors[x][1] for x in cons_ids)
            + max(drivers[x][1] for x in drivers_ids))


def deterministic_gains(drivers, constructors, cur_d, cur_c, budget, free=2):
    """wildcard and limitless gains over the best normal plan from the current lineup (transfers beyond the
    free ones are not considered: the normal plan is limited to `free` changes)."""
    normal = best_two_transfers(cur_d, cur_c, drivers, constructors, budget, k=free)
    wild = bt.best_lineup(drivers, constructors, budget)
    return {
        "wildcard": max(0.0, wild[0] - normal) if wild else 0.0,
        "limitless": max(0.0, unlimited_score(drivers, constructors) - normal),
    }


def stats(values):
    xs = sorted(values)
    n = len(xs)
    return {"mean": statistics.mean(xs), "sd": statistics.pstdev(xs),
            "p5": xs[int(0.05 * n)], "p95": xs[min(n - 1, int(0.95 * n))]}


def plan_chips(gain, available, races):
    """Best assignment of distinct races to the chips in `available` (a chip may stay unused).
    gain(chip, i) is the expected gain of the chip in the i-th remaining race (0 = the current race), races the
    number of races left. Chips that cannot be used in a race must return -inf. Exact, by dynamic programming over
    the set of chips already placed. Returns (total, {chip: race index})."""
    chips = list(available)
    k = len(chips)
    NEG = float("-inf")
    best = [[NEG] * (1 << k) for _ in range(races + 1)]
    take = [[None] * (1 << k) for _ in range(races + 1)]
    best[0][0] = 0.0
    for i in range(races):
        for mask in range(1 << k):
            cur = best[i][mask]
            if cur == NEG:
                continue
            if cur > best[i + 1][mask]:                       # use no chip in this race
                best[i + 1][mask] = cur
                take[i + 1][mask] = (mask, None)
            for j in range(k):
                if mask >> j & 1:
                    continue
                g = gain(chips[j], i)
                if g == NEG:
                    continue
                nxt = mask | (1 << j)
                if cur + g > best[i + 1][nxt]:
                    best[i + 1][nxt] = cur + g
                    take[i + 1][nxt] = (mask, j)
    final = max(range(1 << k), key=lambda m: best[races][m])
    total, plan, mask = best[races][final], {}, final
    for i in range(races, 0, -1):
        prev, j = take[i][mask]
        if j is not None:
            plan[chips[j]] = i - 1
        mask = prev
    return total, plan


def limitless_curve(events_csv, players_json, budgets=(100, 110, 120, 130, 140, 150, 160), start=9, prices=None):
    """Mean gain of Limitless (unlimited lineup minus the best lineup under the budget) for each budget."""
    pts = bf.weekend_points(events_csv)
    players = bf.load_players(players_json)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        import csv as _csv
        for r in _csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    current_price = {pid: i["price"] for pid, i in players.items()}
    end = max(g for by_g in pts.values() for g in by_g)
    out = {b: [] for b in budgets}
    for g in range(start, end + 1):
        drivers, cons = {}, {}
        for pid, by_g in pts.items():
            if (g - 1) not in by_g:
                continue
            e = bt.estimates_before(by_g, g)
            price = prices.get((pid, g)) if prices else None
            price = price if price is not None else current_price.get(pid)
            if e and price is not None:
                (drivers if skill.get(pid) == 1 else cons)[pid] = (price, e["blend"])
        if len(drivers) < 8 or len(cons) < 4:
            continue
        top = unlimited_score(drivers, cons)
        for b in budgets:
            best = bt.best_lineup(drivers, cons, b)
            if best:
                out[b].append(top - best[0])
    return {b: (statistics.mean(v) if v else None) for b, v in out.items()}


def interpolate(curve, x):
    """Linear interpolation (flat outside) of {budget: gain}."""
    pts = sorted((b, g) for b, g in curve.items() if g is not None)
    if not pts:
        return 0.0
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def season_gain_function(now, future, sprint_flags, sprint_ratio, race_number):
    """gain(chip, i): the real gain for i = 0 (the current race). For later races future[chip](i) gives the typical
    gain of a normal weekend, scaled by the sprint factor for the three chips that are worth more on a sprint weekend."""
    def gain(chip, i):
        if race_number + i < FROM_RACE.get(chip, 1):
            return float("-inf")
        if i == 0:
            return now[chip]
        mult = 1.0 + (sprint_ratio if sprint_flags[i] and chip in SCALES_WITH_SPRINT else 0.0)
        return future[chip](i) * mult
    return gain


def history_gains(events_csv, players_json, start=9, budget=100.0, prices=None, n=1500, seed=5, free=2, neg_scale=1.0):
    """The gains the chips would have had in each weekend already played, for a representative lineup: the
    best expected-points lineup under the budget (prices from the price file, else today's prices)."""
    pts = bf.weekend_points(events_csv)
    h = mc.build_history(events_csv, players_json)
    h.neg_scale = neg_scale
    skill = h.skill
    players = bf.load_players(players_json)
    current_price = {pid: i["price"] for pid, i in players.items()}
    end = max(g for by_g in pts.values() for g in by_g)
    gains = {c: [] for c in CHIPS}
    prev = None
    for g in range(start, end + 1):
        drivers, cons = {}, {}
        for pid, by_g in pts.items():
            if (g - 1) not in by_g:
                continue
            e = bt.estimates_before(by_g, g)
            price = prices.get((pid, g)) if prices else None
            price = price if price is not None else current_price.get(pid)
            if not e or price is None:
                continue
            (drivers if skill.get(pid) == 1 else cons)[pid] = (price, e["blend"])
        if len(drivers) < 8 or len(cons) < 4:
            continue
        best = bt.best_lineup(drivers, cons, budget)
        if not best:
            continue
        _, d, c, _ = best
        ep = {p: v[1] for p, v in {**drivers, **cons}.items()}
        teams = [[p] for p in list(drivers) + list(cons)]          # no team structure needed for these gains
        sim = simulate_gains(h, ep, teams, c, d, n=n, lam=0.6, seed=seed + g)
        for chip in SCALES_WITH_SPRINT:
            gains[chip].append(statistics.mean(sim[chip]))
        if prev and all(x in drivers for x in prev[0]) and all(x in cons for x in prev[1]):
            det = deterministic_gains(drivers, cons, prev[0], prev[1], budget, free)
            gains["wildcard"].append(det["wildcard"])
            gains["limitless"].append(det["limitless"])
        gains["final_fix"].append(0.0)
        prev = (d, c)
    return gains, h


def chip_report(baseline_rows, lineup, events_csv, players_json, adjustments=None, n=10000, history=None,
                sprint_flags=(False,), used=(), race_number=2, growth=None, lam=None, profile=None, table_n=3000,
                spread_factor=1.0, neg_scale=1.0):
    """Everything the page shows for the lineup in `lineup`. sprint_flags: one flag per race left, the first is the
    current race. growth: budget growth after each race (a number, or a list), default see budget_model.growth_path."""
    est, _ = lo.build_estimates(baseline_rows, adjustments)
    pid_of = {r["name"]: r["player_id"] for r in baseline_rows}
    min_races = min(8, max((int(r["races"]) for r in baseline_rows), default=0))
    drivers = {r["name"]: (float(r["price"]), est[r["name"]]["blend"]) for r in baseline_rows
               if r["type"] == "driver" and (int(r["races"]) >= min_races or r["name"] in lineup["drivers"])}
    cons = {r["name"]: (float(r["price"]), est[r["name"]]["blend"]) for r in baseline_rows if r["type"] == "constructor"}
    budget = float(lineup["budget"])
    det = deterministic_gains(drivers, cons, lineup["drivers"], lineup["constructors"], budget,
                              lineup.get("free_transfers", 2))
    h = mc.build_history(events_csv, players_json)
    ep = {pid_of[nm]: est[nm]["blend"] for nm in est}
    teams = mc.teams_from_baseline(baseline_rows)
    lam_value = lam if lam is not None else _lam(h, baseline_rows)
    h.spread_factor, h.neg_scale = spread_factor, neg_scale          # after the calibration, which uses the raw spreads
    sim = simulate_gains(h, ep, teams, [pid_of[x] for x in lineup["constructors"]],
                         [pid_of[x] for x in lineup["drivers"]], n=n, lam=lam_value)
    ratio = h.sprint_ratio
    flags = list(sprint_flags)
    mult_now = 1.0 + (ratio if flags[0] else 0.0)

    unscaled = {c: stats(sim[c])["mean"] for c in SCALES_WITH_SPRINT}
    now, spread = {}, {}
    for chip in CHIPS:
        if chip in SCALES_WITH_SPRINT:
            s_ = stats(sim[chip])
            spread[chip] = {k: round(v * mult_now, 1) for k, v in s_.items()}
            now[chip] = unscaled[chip] * mult_now
        else:
            now[chip] = det.get(chip, 0.0)

    if growth is None:
        path = bm.growth_path(profile, race_number, len(flags), budget)
    elif isinstance(growth, (list, tuple)):
        path = list(growth)
    else:
        path = [growth] * len(flags)

    def budget_at(i):
        return budget + sum(path[:i])

    top_unlimited = unlimited_score(drivers, cons)

    def limitless_future(i):
        best = bt.best_lineup(drivers, cons, budget_at(i))
        return max(0.0, top_unlimited - best[0]) if best else now["limitless"]

    # the lineup changes every race: for later races use the best lineup that race's budget can buy
    tables = {c: {} for c in SCALES_WITH_SPRINT}
    needed = [budget_at(i) for i in range(1, len(flags))]
    if needed:
        low = int(min(needed) // 10 * 10)
        high = max(low + 10, int(-(-max(needed) // 10) * 10))
        for b in range(low, high + 1, 10):
            best = bt.best_lineup(drivers, cons, b)
            if not best:
                continue
            _, d, c_, _ = best
            sim_b = simulate_gains(h, ep, teams, [pid_of[x] for x in c_], [pid_of[x] for x in d],
                                   n=table_n, lam=lam_value, seed=100 + b)
            for chip in SCALES_WITH_SPRINT:
                tables[chip][b] = statistics.mean(sim_b[chip])

    wildcard_typical = statistics.mean(history["wildcard"]) if history and history.get("wildcard") else now["wildcard"]
    future = {c: (lambda i, c=c: interpolate(tables[c], budget_at(i)) if tables[c] else unscaled[c])
              for c in SCALES_WITH_SPRINT}
    future["limitless"] = limitless_future
    future["wildcard"] = lambda i: wildcard_typical
    future["final_fix"] = lambda i: 0.0

    available = [c for c in CHIPS if c not in used]
    gain = season_gain_function(now, future, flags, ratio, race_number)
    total, plan = plan_chips(gain, available, len(flags))
    schedule = []
    by_race = {i: c for c, i in plan.items()}
    for i in range(len(flags)):
        c = by_race.get(i)
        schedule.append({"race": race_number + i, "sprint": bool(flags[i]), "chip": c,
                         "gain": round(gain(c, i), 1) if c else None})

    # which players the value of a chip comes from
    by_ep = sorted(lineup["drivers"], key=lambda x: drivers[x][1], reverse=True)
    neg_mean = {x: -statistics.mean(h.neg.get((pid_of[x], g), 0.0) for g in h.weekends if (pid_of[x], g) in h.w)
                for x in lineup["drivers"] + lineup["constructors"] if pid_of[x] in h.w_by_player}
    drivers_info = {"x3_boost": by_ep[:2], "autopilot": by_ep[:1],
                    "no_negative": sorted(neg_mean, key=neg_mean.get, reverse=True)[:3]}

    report = {"sprint": flags[0], "sprint_ratio": round(ratio, 3), "races_left": len(flags),
              "plan_total": round(total, 1), "growth_path": [round(x, 2) for x in path], "chips": {},
              "schedule": schedule, "drivers": drivers_info}
    for chip in CHIPS:
        row = {"mean": round(now[chip], 1)}
        row.update(spread.get(chip, {}))
        row["planned_race"] = plan.get(chip)
        if chip in used:
            row["action"] = "used"
        elif race_number < FROM_RACE.get(chip, 1):
            row["action"] = "not_yet"
        elif plan.get(chip) == 0:
            row["action"] = "use"
        elif chip in plan:
            row["action"] = "wait"
        else:
            row["action"] = "optional"
        report["chips"][chip] = row
    return report


def _lam(h, baseline_rows):
    teams = mc.teams_from_baseline(baseline_rows)
    driver_teams = [t for t in ([p for p in team[1:] if p in h.sd] for team in teams if len(team) > 1) if t]
    return mc.calibrate_lam(h, driver_teams, n=1500)[0]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    n_ = sub.add_parser("now")
    n_.add_argument("--baseline", default="data/predictions/baseline_latest.csv")
    n_.add_argument("--lineup", default="config/my_lineup.json")
    n_.add_argument("--events", default="data/game/tidy/player_events.csv")
    n_.add_argument("--players", default="data/game/raw/players.json")
    n_.add_argument("--prices")
    n_.add_argument("--adjustments", action="append")
    n_.add_argument("--race-number", type=int, default=2, help="number of the current race in the season")
    n_.add_argument("--races-left", type=int, default=1, help="races left including this one")
    n_.add_argument("--sprint-left", default="", help="positions (1 = this race) of the sprint weekends among the races left, comma separated")
    n_.add_argument("--used", default="")
    n_.add_argument("--n", type=int, default=10000)
    n_.add_argument("--out", default="data/predictions/chips.json")
    args = ap.parse_args(argv)

    with open(args.lineup, encoding="utf-8") as f:
        lineup = json.load(f)
    prices = bt.load_prices(args.prices) if args.prices else None
    history, _ = history_gains(args.events, args.players, prices=prices, budget=float(lineup["budget"]))
    sprint_pos = {int(x) for x in args.sprint_left.split(",") if x.strip()}
    flags = [(i + 1) in sprint_pos for i in range(args.races_left)]
    report = chip_report(lo.load_baseline(args.baseline), lineup, args.events, args.players,
                         lo.load_adjustments(args.adjustments), n=args.n, history=history,
                         sprint_flags=flags, used=tuple(x for x in args.used.split(",") if x),
                         race_number=args.race_number)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(f"race {args.race_number}, sprint {report['sprint']}, races left {report['races_left']}, "
          f"total value of the plan {report['plan_total']}")
    for chip, row in report["chips"].items():
        extra = f" (90% range {row['p5']} to {row['p95']})" if "p5" in row else ""
        planned = "-" if row["planned_race"] is None else f"race +{row['planned_race']}"
        print(f"  {chip:12s} gain now {row['mean']:6.1f}{extra} | planned {planned} | {row['action']}")
    print("schedule:")
    for r in report["schedule"]:
        print(f"  race {r['race']}{' (sprint)' if r['sprint'] else ''}: {r['chip'] or '-'}" + (f" ({r['gain']})" if r['chip'] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
