#!/usr/bin/env python3
"""Lineup optimizer for one race.

  python tools/lineup_optimizer.py --baseline data/predictions/baseline_gameday23.csv \
      --lineup config/my_lineup.json [--adjustments config/adjustments.json] [--top 6]

Looks at every legal lineup that changes at most `max_transfers` players, scores it with several
expected-point estimates and ranks the options by their average gain and by their worst-case gain.
One estimate alone is too noisy (a driver's weekend has a typical error of about 10 points), so a
transfer is only worth trusting when it gains under all of them.

lineup.json:
  {"drivers": [5 names], "constructors": [2 names], "budget": 134.4,
   "free_transfers": 2, "transfer_penalty": 10, "max_transfers": 3,
   "min_races": 8, "exclude": ["Name", ...]}

adjustments.json (optional, manual knowledge on top of the data: penalties, practice pace, news):
  [{"name": "Ferrari", "delta": -8, "reason": "slow long runs in practice"}, ...]
  The delta is added to every estimate of that player.

Boost: the 2x multiplier goes to the driver with the highest average estimate, changing it is free.
Standard library only.
"""
import argparse
import csv
import itertools
import json
import os
import statistics
import sys

MODELS = ("form", "season_mean", "last5", "blend")


def load_baseline(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_estimates(rows, adjustments=None):
    """{name: {model: expected points}} plus {name: (type, price, races)}."""
    adj = {}
    for a in adjustments or []:
        adj[a["name"]] = adj.get(a["name"], 0.0) + float(a["delta"])
    estimates, meta = {}, {}
    for r in rows:
        form, season, last5 = float(r["form"]), float(r["season_mean"]), float(r["last5"])
        d = adj.get(r["name"], 0.0)
        estimates[r["name"]] = {"form": form + d, "season_mean": season + d, "last5": last5 + d,
                                "blend": (form + season) / 2 + d}
        meta[r["name"]] = {"type": r["type"], "price": float(r["price"]), "races": int(r["races"])}
    return estimates, meta


def lineup_scores(drivers, constructors, estimates, boost):
    """Expected points of a lineup under every model, boost doubling one driver."""
    out = {}
    for m in MODELS:
        out[m] = (sum(estimates[x][m] for x in drivers) + estimates[boost][m]
                  + sum(estimates[x][m] for x in constructors))
    return out


def optimize(rows, lineup, adjustments=None):
    estimates, meta = build_estimates(rows, adjustments)
    cur_d, cur_c = list(lineup["drivers"]), list(lineup["constructors"])
    budget = float(lineup["budget"])
    free = int(lineup.get("free_transfers", 2))
    penalty = float(lineup.get("transfer_penalty", 10))
    max_t = int(lineup.get("max_transfers", 3))
    min_races = int(lineup.get("min_races", 8))
    excluded = set(lineup.get("exclude", []))

    def eligible(name, kind):
        m = meta[name]
        return m["type"] == kind and name not in excluded and (m["races"] >= min_races or name in cur_d + cur_c)

    pool_d = [n for n in meta if eligible(n, "driver")]
    pool_c = [n for n in meta if eligible(n, "constructor")]
    mean_est = {n: statistics.mean(estimates[n][m] for m in MODELS) for n in estimates}

    def evaluate(d, c):
        boost = max(d, key=lambda x: mean_est[x])
        return lineup_scores(d, c, estimates, boost), boost

    base, base_boost = evaluate(cur_d, cur_c)
    cur_all = cur_d + cur_c
    options = []
    for k in range(0, max_t + 1):
        for removed in itertools.combinations(cur_all, k):
            rd = [x for x in removed if x in cur_d]
            rc = [x for x in removed if x in cur_c]
            keep_d = [x for x in cur_d if x not in rd]
            keep_c = [x for x in cur_c if x not in rc]
            for add_d in itertools.combinations([x for x in pool_d if x not in cur_d], len(rd)):
                for add_c in itertools.combinations([x for x in pool_c if x not in cur_c], len(rc)):
                    d, c = keep_d + list(add_d), keep_c + list(add_c)
                    cost = sum(meta[x]["price"] for x in d + c)
                    if cost > budget + 1e-9:
                        continue
                    scores, boost = evaluate(d, c)
                    pen = penalty * max(0, k - free)
                    gains = {m: scores[m] - base[m] - pen for m in MODELS}
                    vals = list(gains.values())
                    options.append({
                        "transfers": k, "out": list(removed), "in": list(add_d) + list(add_c),
                        "cost": round(cost, 1), "cash_left": round(budget - cost, 1), "boost": boost,
                        "gain_by_model": {m: round(g, 1) for m, g in gains.items()},
                        "mean_gain": round(statistics.mean(vals), 2), "min_gain": round(min(vals), 2),
                    })
    current_cost = sum(meta[x]["price"] for x in cur_all)
    return {
        "current": {"cost": round(current_cost, 1), "cash_left": round(budget - current_cost, 1),
                    "boost": base_boost, "expected_by_model": {m: round(v, 1) for m, v in base.items()}},
        "options": options,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", default="data/predictions/baseline_gameday23.csv")
    ap.add_argument("--lineup", default="config/my_lineup.json")
    ap.add_argument("--adjustments")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--out", default="data/predictions/lineup_options.json")
    args = ap.parse_args(argv)

    with open(args.lineup, encoding="utf-8") as f:
        lineup = json.load(f)
    adjustments = None
    if args.adjustments and os.path.exists(args.adjustments):
        with open(args.adjustments, encoding="utf-8") as f:
            adjustments = json.load(f)
    result = optimize(load_baseline(args.baseline), lineup, adjustments)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)

    cur = result["current"]
    print(f"current lineup: cost {cur['cost']}, cash left {cur['cash_left']}, boost {cur['boost']}, "
          f"expected {cur['expected_by_model']}")
    opts = result["options"]
    for title, key in (("BEST AVERAGE GAIN", lambda o: (o["mean_gain"], o["min_gain"])),
                       ("BEST WORST-CASE GAIN", lambda o: (o["min_gain"], o["mean_gain"]))):
        print(f"\n{title}")
        for o in sorted(opts, key=key, reverse=True)[:args.top]:
            print(f"  mean {o['mean_gain']:+5.1f} min {o['min_gain']:+5.1f} transfers {o['transfers']} "
                  f"cost {o['cost']:5.1f} out {o['out']} in {o['in']} boost {o['boost']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
