#!/usr/bin/env python3
"""Play a season with real points and real prices, to compare ways of picking the lineup.

  python tools/season_sim.py --events data/game/tidy/player_events.csv --prices data/game/tidy/player_prices.csv \
      [--start 4] [--end 22] [--budget 100] [--weights 0,0.5,1,1.5,2]

At every race the team starts from the lineup it holds, its budget is the price of that lineup after the last race
plus the cash, and it may change up to `max_transfers` players: two free transfers per race (one unused free transfer
is kept for the next race, at most three), -10 for every extra one. The first lineup is the best expected-points
lineup of the budget, the same for every policy. Points are the real points of the race (qualifying, race and sprint),
the 2x boost goes to the driver of the lineup with the highest expected points, expected points use only the races
before (no look-ahead).

A policy chooses the transfers by  expected points of the lineup (boost included) - penalty
  + weight * M * (sum of the expected price changes of the seven players)
where M is the points one million of team value is worth over the races after this one (budget_model). Weight 0 is
"points only", weight 1 is what the page does, "oracle" uses the real price changes instead of the expected ones
(what perfect knowledge of the prices would give).

Prices: the price in force when the lineup of a race is picked (the `value` column), the budget of the next race
follows the price changes of the players held. Standard library only.
"""
import argparse
import csv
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
import montecarlo as mc  # noqa: E402
import price_model as pm  # noqa: E402

Z = (-1.28, -0.52, 0.0, 0.52, 1.28)       # five points of the distribution of the next result


def load_world(events_csv, prices_csv):
    pts = bf.weekend_points(events_csv)                    # qualifying + race, the expected points are for these
    totals = pm.gameday_totals(events_csv)                  # everything the game scores, sprint included
    skill, sprint_weekends = {}, set()
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
            if r["session_type"] == "Sprint Qualifying":
                sprint_weekends.add(int(r["gameday_id"]))
    prices = bt.load_prices(prices_csv)
    active = {}
    with open(prices_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                active[(r["player_id"], int(r["gameday_id"]))] = int(float(r.get("active", 1) or 1)) == 1
            except ValueError:
                continue
    return {"pts": pts, "totals": totals, "skill": skill, "prices": prices, "sprint": sprint_weekends, "active": active,
            "sprint_ratio": mc.read_sessions(events_csv)[2]}


def level_offsets(events_csv):
    """Points per weekend that the rebuilt history cannot produce (overtakes, driver of the day, pit stops) as a mean per player
    and weekend, for drivers and for constructors, from the game's own 2026 table. Added to a prior built from the history so
    that it is on the scale of the game's points."""
    import tempfile
    import history_events as he
    with tempfile.TemporaryDirectory() as tmp:
        like = os.path.join(tmp, "like.csv")
        he.like_history(events_csv, like)
        full, light = bf.weekend_points(events_csv), bf.weekend_points(like)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    acc = {1: [], 2: []}
    for pid, by_g in full.items():
        for g, v in by_g.items():
            if g in light.get(pid, {}):
                acc[skill.get(pid, 1)].append(v - light[pid][g])
    return {k: (statistics.mean(v) if v else 0.0) for k, v in acc.items()}


def load_prior(world, prior_events_csv, players_json, offsets):
    """world["prior"] = {player_id: expected points per weekend from last season on the scale of the game's points}.
    Players are matched by canonical key (last name for drivers, team key for constructors); a player without a prior is not in it."""
    import history_events as he
    with open(players_json, encoding="utf-8") as f:
        feed = json.load(f)["Data"]["Value"]
    estimates = bf.prior_estimates(prior_events_csv)
    prior = {}
    for e in feed:
        key = (int(e["Skill"]), he.canonical_key(e["Skill"], e["FUllName"]))
        if key in estimates:
            prior[str(e["PlayerId"])] = estimates[key]["p0"] + offsets.get(int(e["Skill"]), 0.0)
    world["prior"] = prior
    # the entries of one driver (a driver who changes team is a new player in the game) share their weekends, as in baseline_form
    groups = {}
    for e in feed:
        if int(e["Skill"]) == 1:
            groups.setdefault(he.canonical_key(e["Skill"], e["FUllName"]), []).append(str(e["PlayerId"]))
    for ids in groups.values():
        if len(ids) > 1:
            merged = {}
            for pid in ids:
                for g, v in world["pts"].get(pid, {}).items():
                    merged[g] = merged.get(g, 0.0) + v
            for pid in ids:
                world["pts"][pid] = merged
    return prior


def price_line(world, kind, g):
    """Line from the price to the qualifying + race points of that weekend, fitted on the weekends 4 to g-1 (the price in force
    at the time). Returns (intercept, slope) or None when there are too few points."""
    cache = world.setdefault("_price_lines", {})
    if (kind, g) not in cache:
        xs, ys = [], []
        for pid, by_g in world["pts"].items():
            if world["skill"].get(pid) != kind:
                continue
            for gg, v in by_g.items():
                if 4 <= gg < g and (pid, gg) in world["prices"]:
                    xs.append(world["prices"][(pid, gg)])
                    ys.append(v)
        line = None
        if len(xs) >= 40 and statistics.pstdev(xs) > 0:
            mx, my = statistics.mean(xs), statistics.mean(ys)
            b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
            line = (my - b * mx, b)
        cache[(kind, g)] = line
    return cache[(kind, g)]


PRIOR_WEIGHT = bf.prior_weight_for          # the weight of the prior by the number of races played, as in the baseline
PRIOR_ALONE_BELOW = bf.PRIOR_ALONE_BELOW    # the prior alone only before the first race


def oracle_pool(world, g):
    """Perfect foresight: the expected points of every player are the points he really scores in race g (everything the game
    scores, sprint included). Only players that are active and score in that race can be bought."""
    out = {}
    for pid, kind_skill in world["skill"].items():
        if (pid, g) not in world["prices"] or not world["active"].get((pid, g), True):
            continue
        tot = world["totals"].get(pid, {})
        if g not in tot:
            continue
        out[pid] = ("d" if kind_skill == 1 else "c", world["prices"][(pid, g)], tot[g])
    return out


def pool_at(world, g):
    """{player_id: (kind, price, expected points)} of the players that can be bought for race g.
    world["price_mix"] = {"d": w, "c": w} mixes the price-implied points into the expected points with that weight (the
    price is the opinion of all the players of the game and predicted about as well as the expected points did).
    world["prior"] (see load_prior): from the first race on, with fewer than three races played the prior alone, then six
    races of prior and the races played; a player without a prior is expected to score as many points as his price in
    millions (the price rule treats that as neutral). world["ep_noise"] = (sd, seed) adds a fixed random error to every expected
    value, to play many managers that judge the same players a little differently."""
    if world.get("oracle_ep"):
        return oracle_pool(world, g)
    out = {}
    mix = world.get("price_mix") or {}
    prior = world.get("prior")
    noise = world.get("ep_noise")
    players = world["skill"] if prior is not None else world["pts"]
    for pid in players:
        by_g = world["pts"].get(pid, {})
        if (pid, g) not in world["prices"]:
            continue
        kind = "d" if world["skill"].get(pid) == 1 else "c"
        if prior is not None:
            if not world["active"].get((pid, g), True):
                continue
            n = len([k for k in by_g if k < g])
            p0 = prior.get(pid)
            alone_below = world.get("prior_alone_below", PRIOR_ALONE_BELOW)
            weight = world.get("prior_weight", PRIOR_WEIGHT)
            e = None
            if n >= alone_below:
                earlier = {k: v for k, v in by_g.items() if k < g}
                st_ = bf.form_stats(earlier) if earlier else None
                e = {"blend": (st_["form"] + st_["season_mean"]) / 2} if st_ else None
            if e:
                k_now = weight(n) if callable(weight) else weight
                ep = e["blend"] if p0 is None else (k_now * p0 + n * e["blend"]) / (k_now + n)
            elif p0 is not None:
                ep = p0
            else:
                ep = world["prices"][(pid, g)]
        else:
            if (g - 1) not in by_g:
                continue
            e = bt.estimates_before(by_g, g)
            if not e:
                continue
            ep = e["blend"]
        w = mix.get(kind, 0.0)
        if w:
            line = price_line(world, world["skill"].get(pid), g)
            if line:
                ep = (1 - w) * ep + w * (line[0] + line[1] * world["prices"][(pid, g)])
        if noise:
            ep += random.Random(f"{noise[1]}-{pid}-{g}").gauss(0.0, noise[0])
        out[pid] = (kind, world["prices"][(pid, g)], ep)
    return out


def expected_change(world, pid, g, price, ep):
    """Expected price change after race g from the last two real results and the expected result of race g."""
    last = [world["totals"].get(pid, {}).get(k) for k in (g - 2, g - 1)]
    last = [x for x in last if x is not None]
    scale = 1.0 + (world["sprint_ratio"] if g in world["sprint"] else 0.0)
    spread = max(abs(ep) * 0.6, 6.0)                       # a rough spread of a result, the real one is wider for stars
    outcomes = [(ep + spread * z) * scale for z in Z]
    horizon = int(world.get("price_horizon", 1))
    if horizon <= 1:
        return pm.expected_next_change(price, last, outcomes)[0]
    return multi_race_change(world, g, price, last, ep, spread, horizon, world.get("price_discount", 1.0))


Z3 = (-1.0, 0.0, 1.0)                                      # a coarser grid for the later races of the horizon


def multi_race_change(world, g, price, last, ep, spread, horizon, discount=1.0):
    """Expected price change summed over the next `horizon` races (the player is held that long), the later races
    discounted by `discount` per race (the chance that he is still held). The expected result stays ep for every race,
    the results of the later races are independent. Paths are enumerated on a coarse grid."""
    def sc(k):
        return 1.0 + (world["sprint_ratio"] if k in world["sprint"] else 0.0)

    def walk(h, price_now, hist):
        grid = Z if h == 0 else Z3
        total = 0.0
        for z in grid:
            x = (ep + spread * z) * sc(g + h)
            new = pm.price_after(price_now, statistics.mean((hist + [x])[-3:]))
            step = new - price_now
            if h + 1 < horizon:
                step += discount * walk(h + 1, new, (hist + [x])[-2:]) * 1.0
            total += step
        return total / len(grid)
    return walk(0, price, list(last))


def real_change(world, pid, g):
    return world["prices"].get((pid, g + 1), world["prices"].get((pid, g))) - world["prices"][(pid, g)]


def score_lineup(d, c, pool, extra):
    """Expected points with the boost, plus the extra value (price growth) of the seven players."""
    eps = [pool[x][2] for x in d]
    return sum(eps) + max(eps) + sum(pool[x][2] for x in c) + sum(extra.get(x, 0.0) for x in d + c)


def best_change(held_d, held_c, pool, extra, budget, free, penalty, max_k):
    """The best lineup within max_k changes of the held one. Returns (score, drivers, constructors, k)."""
    cur = held_d + held_c
    pool_d = [p for p, v in pool.items() if v[0] == "d"]
    pool_c = [p for p, v in pool.items() if v[0] == "c"]
    best = (score_lineup(held_d, held_c, pool, extra), held_d, held_c, 0)
    for k in range(1, max_k + 1):
        pen = penalty * max(0, k - free)
        for removed in itertools.combinations(cur, k):
            rd = [x for x in removed if x in held_d]
            rc = [x for x in removed if x in held_c]
            keep_d = [x for x in held_d if x not in removed]
            keep_c = [x for x in held_c if x not in removed]
            keep_cost = sum(pool[x][1] for x in keep_d + keep_c)
            for add_d in itertools.combinations([p for p in pool_d if p not in held_d], len(rd)):
                for add_c in itertools.combinations([p for p in pool_c if p not in held_c], len(rc)):
                    cost = keep_cost + sum(pool[x][1] for x in add_d) + sum(pool[x][1] for x in add_c)
                    if cost > budget + 1e-9:
                        continue
                    d, c = keep_d + list(add_d), keep_c + list(add_c)
                    s = score_lineup(d, c, pool, extra) - pen
                    if s > best[0] + 1e-9:
                        best = (s, d, c, k)
    return best


def race_points(world, d, c, g, pool):
    boost = max(d, key=lambda x: pool[x][2])
    t = world["totals"]
    return sum(t.get(x, {}).get(g, 0.0) for x in d + c) + t.get(boost, {}).get(g, 0.0)


def simulate(world, weight=0.0, oracle=False, start=4, end=22, budget0=100.0, max_k=3, penalty=10.0,
             curves=None, track=False):
    """Play races start..end. Returns {"points", "penalties", "budget" (before the race after the last one),
    "per_race": [...], "transfers": n}"""
    budget_state = {"cash": None}
    held_d, held_c = None, None
    free = 2
    total_pts = total_pen = 0.0
    per_race, transfers, decisions = [], 0, []
    for g in range(start, end + 1):
        pool = pool_at(world, g)
        if held_d is None:                                     # first lineup: the best expected-points lineup, same for all
            drivers = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "d"}
            cons = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "c"}
            best = bt.best_lineup(drivers, cons, budget0)
            _, held_d, held_c, _ = best
            held_d, held_c = list(held_d), list(held_c)
            cost = sum(pool[x][1] for x in held_d + held_c)
            budget_state["cash"] = budget0 - cost
            k_used, pen = 0, 0.0
        else:
            # held players may have no estimate now: keep them at the price with the points of the last race
            for x in held_d + held_c:
                if x not in pool:
                    pool[x] = ("d" if x in held_d else "c", world["prices"][(x, g)], 0.0)
            budget = budget_state["cash"] + sum(pool[x][1] for x in held_d + held_c)
            extra = {}
            w_now = weight(g) if callable(weight) else weight      # the weight can change during the season
            if w_now:
                races_left = end - g + 1
                m = curve_multiplier(world, pool, g, budget, races_left, start, curves)
                for x, (kind, price, ep) in pool.items():
                    ch = real_change(world, x, g) if oracle else expected_change(world, x, g, price, ep)
                    extra[x] = w_now * m * ch
            base_score = score_lineup(held_d, held_c, pool, extra)
            before = race_points(world, held_d, held_c, g, pool)
            s, d, c, k_used = best_change(held_d, held_c, pool, extra, budget, free, penalty, max_k)
            pen = penalty * max(0, k_used - free)
            if k_used:
                # what the optimizer promised for this change (expected points, net of the penalty) and what it delivered
                decisions.append({"race": g, "k": k_used, "claimed": s - base_score,
                                  "realized": race_points(world, list(d), list(c), g, pool) - pen - before})
            held_d, held_c = list(d), list(c)
            budget_state["cash"] = budget - sum(pool[x][1] for x in held_d + held_c)
        pts = race_points(world, held_d, held_c, g, pool)
        total_pts += pts - pen
        total_pen += pen
        transfers += k_used
        row = {"race": g, "points": round(pts - pen, 1), "transfers": k_used,
               "budget": round(budget_state["cash"] + sum(pool[x][1] for x in held_d + held_c), 1)}
        if track:
            # how far the lineup that is really held is from the best lineup the budget could buy (expected points)
            eps_d = sorted((pool[x][2] for x in held_d), reverse=True)
            row["held_ep"] = sum(eps_d) + eps_d[0] + sum(pool[x][2] for x in held_c)
            row["held_top2"] = eps_d[0] + eps_d[1]
            dd = {p_: (v[1], v[2]) for p_, v in pool.items() if v[0] == "d"}
            cc = {p_: (v[1], v[2]) for p_, v in pool.items() if v[0] == "c"}
            b_now = row["budget"] if g == start else budget_state["cash"] + sum(pool[x][1] for x in held_d + held_c)
            best_ = bt.best_lineup(dd, cc, b_now)
            if best_:
                e2 = sorted((pool[x][2] for x in best_[1]), reverse=True)
                row["best_ep"], row["best_top2"] = best_[0], e2[0] + e2[1]
        per_race.append(row)
        unused = max(0, free - k_used)
        free = 3 if unused > 0 else 2
    final_budget = budget_state["cash"] + sum(world["prices"].get((x, end + 1), world["prices"][(x, end)])
                                              for x in held_d + held_c)
    return {"points": total_pts, "penalties": total_pen, "budget": final_budget, "per_race": per_race,
            "transfers": transfers, "decisions": decisions}


def curve_multiplier(world, pool, g, budget, races_left, start, curves):
    """Points one more million of team value is worth after race g (budget_model), cached per race."""
    if curves is not None and g in curves:
        curve = curves[g]
    else:
        drivers = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "d"}
        cons = {p: (v[1], v[2]) for p, v in pool.items() if v[0] == "c"}
        curve = bm.value_curve(drivers, cons)
        if curves is not None:
            curves[g] = curve
    path = bm.growth_path({}, g - start + 1, max(1, races_left), budget)
    return bm.growth_multiplier(curve, budget, races_left, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", default="data/game/tidy/player_events.csv")
    ap.add_argument("--prices", default="data/game/tidy/player_prices.csv")
    ap.add_argument("--start", type=int, default=4)
    ap.add_argument("--end", type=int, default=22)
    ap.add_argument("--budget", type=float, default=100.0)
    ap.add_argument("--weights", default="0,0.5,1,1.5,2")
    ap.add_argument("--max-transfers", type=int, default=3)
    ap.add_argument("--starts", default="", help="repeat the whole season from these first races, e.g. 4,5,6,7")
    ap.add_argument("--budgets", default="", help="repeat the whole season with these start budgets, e.g. 96,100,104")
    ap.add_argument("--no-oracle", action="store_true")
    ap.add_argument("--dump", help="write the points and budgets of every season to this json file")
    args = ap.parse_args(argv)
    world = load_world(args.events, args.prices)
    weights = [float(x) for x in args.weights.split(",") if x]
    starts = [int(x) for x in args.starts.split(",") if x] or [args.start]
    budgets = [float(x) for x in args.budgets.split(",") if x] or [args.budget]
    names = [f"points + {w:g} x growth value" if w else "points only" for w in weights]
    if not args.no_oracle:
        names.append("oracle: real price changes, weight 1")
    table = {n: [] for n in names}            # per policy, one result per (start, budget)
    for b in budgets:
        for st in starts:
            curves = {}
            one = []
            for w in weights:
                one.append(simulate(world, w, False, st, args.end, b, args.max_transfers, curves=curves))
            if not args.no_oracle:
                one.append(simulate(world, 1.0, True, st, args.end, b, args.max_transfers, curves=curves))
            for n, r in zip(names, one):
                table[n].append(r)
            if len(starts) * len(budgets) == 1:
                print(f"\nseason from race {st} to {args.end}, start budget {b:g}M, up to {args.max_transfers} transfers a race")
                print(f"  {'policy':40s} {'points':>8s} {'transfers':>9s} {'penalty':>8s} {'final budget':>13s}")
                for n, r in zip(names, one):
                    print(f"  {n:40s} {r['points']:8.0f} {r['transfers']:9d} {r['penalties']:8.0f} {r['budget']:12.1f}M")
    if args.dump:
        import json
        with open(args.dump, "w", encoding="utf-8") as f:
            json.dump({n: [{"points": r["points"], "transfers": r["transfers"], "penalties": r["penalties"], "budget": r["budget"]}
                           for r in rs] for n, rs in table.items()}, f)
    if len(starts) * len(budgets) > 1:
        k = len(table[names[0]])
        print(f"\n{k} seasons: first races {starts}, start budgets {budgets}, up to {args.max_transfers} transfers a race")
        print(f"  {'policy':40s} {'vs points only (mean)':>22s} {'better in':>10s} {'worst':>7s} {'best':>6s} {'transfers':>10s} {'final budget':>13s}")
        base = [r["points"] for r in table[names[0]]]
        for n in names:
            diffs = [r["points"] - b for r, b in zip(table[n], base)]
            wins = sum(1 for d in diffs if d > 0)
            tr = statistics.mean(r["transfers"] for r in table[n])
            bud = statistics.mean(r["budget"] - bb for r, bb in zip(table[n], [x for x in budgets for _ in starts]))
            print(f"  {n:40s} {statistics.mean(diffs):+16.1f} pts {wins:6d}/{k:<3d} {min(diffs):+7.0f} {max(diffs):+6.0f} {tr:10.1f} {bud:+12.1f}M")
    return 0


if __name__ == "__main__":
    sys.exit(main())
