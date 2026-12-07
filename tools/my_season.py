#!/usr/bin/env python3
"""Rebuild a season of the user from the lineups (config/my_season_2026.json), then ask how it compares with the model.

  python tools/my_season.py --config config/my_season_2026.json --players data/game/raw/players.json \
      --events data/game/tidy/player_events.csv --prices data/game/tidy/player_prices.csv

What it does
  budget       the budget path from the 100M start and the real prices, checked against the known final budget: an error in a
               name or a lineup makes the cash go negative or the end point miss
  transfers    changes of the team before every race, free transfers (2, one unused is carried over, at most 3, none carried
               after Limitless), the 10 point penalty beyond them, nothing for Wildcard, Limitless and Final Fix
  points       the points of the lineup with the real game points of every race (qualifying, race and sprint), the 2x boost,
               and the chips: x3 Boost, Autopilot, No Negative (positive items only), Final Fix (the incoming driver scores the race
               only), inactive drivers (-15 as the user reports)
  comparison   with the same start team, budget and free transfers, what the model would have chosen before the race (expected
               points only, and with the budget growth value) and how that lineup scored, under the same rules without chips
  chips        what each chip returned at the race it was used and in every other race of the season with the lineup the user had

The Limitless race returns to the team and the cash of the race before it, Final Fix returns to the original team (checked: this
reproduces the end budget of the user to the decimal).
Standard library only.
"""
import argparse
import csv
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import backtest as bt  # noqa: E402
import price_model as pm  # noqa: E402
import season_sim as ss  # noqa: E402

FREE = 2
PENALTY = 10.0


def load_ids(players_json):
    with open(players_json, encoding="utf-8") as f:
        feed = json.load(f)["Data"]["Value"]
    ids = {}
    for e in feed:
        name = e["FUllName"]
        # a player that exists twice in the game (a driver who changed team) gets his id in the name: "Liam Lawson 114"
        ids[f"{name} {e['PlayerId']}"] = str(e["PlayerId"])
        ids.setdefault(name, str(e["PlayerId"]))
    return ids


def item_tables(events_csv):
    """Per (player, gameday): points of all sessions, the positive items only, and the race session alone."""
    total, positive, race = {}, {}, {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            key = (r["player_id"], int(r["gameday_id"]))
            v = float(r["value"])
            if r["event"] == "Total":
                total[key] = total.get(key, 0.0) + v
                if r["session_type"] == "Race":
                    race[key] = race.get(key, 0.0) + v
            elif v > 0:
                positive[key] = positive.get(key, 0.0) + v
    return total, positive, race


class Season:
    def __init__(self, cfg, ids, prices, tables):
        self.cfg, self.ids, self.prices = cfg, ids, prices
        self.total, self.positive, self.race = tables
        self.g_max = max(int(g) for g in cfg["gamedays"])

    # --- teams
    def entry(self, g):
        return self.cfg["gamedays"][str(g)]

    def players(self, g):
        e = self.entry(g)
        return [self.ids[n] for n in e["drivers"]], [self.ids[n] for n in e["constructors"]]

    def team(self, g):
        d, c = self.players(g)
        return d + c

    def held_after(self, g):
        """The team the user holds after race g. Limitless returns to the team of the race before, Final Fix to the original team."""
        if self.entry(g).get("chip") == "limitless":
            return self.held_after(g - 1)
        return self.team(g)

    # --- budget
    def budget_path(self):
        cash, rows = None, {}
        for g in range(1, self.g_max + 1):
            held = self.held_after(g - 1) if g > 1 else None
            budget = self.cfg.get("start_budget", 100.0) if g == 1 else cash + sum(self.prices[(p, g)] for p in held)
            cost = sum(self.prices[(p, g)] for p in self.team(g))
            if self.entry(g).get("chip") == "limitless":
                rows[g] = {"budget": budget, "cost": cost, "cash": None}
                continue
            cash = budget - cost
            rows[g] = {"budget": budget, "cost": cost, "cash": cash}
        final = None
        if all((p, self.g_max + 1) in self.prices for p in self.held_after(self.g_max)):
            value = sum(self.prices[(p, self.g_max + 1)] for p in self.held_after(self.g_max))
            final = {"value": value, "cash": cash, "budget": value + cash}
        return rows, final

    # --- transfers
    def transfers(self):
        out, free = {}, FREE
        for g in range(1, self.g_max + 1):
            if g == 1:
                out[g] = {"k": 0, "free": free, "penalty": 0.0}
                continue
            held = set(self.held_after(g - 1))
            k = len([p for p in self.team(g) if p not in held])
            chip = self.entry(g).get("chip")
            if chip in ("wildcard", "limitless"):
                out[g] = {"k": k, "free": None, "penalty": 0.0}
                free = FREE                                   # nothing is carried over after a chip like this
                continue
            used = min(k, free)
            out[g] = {"k": k, "free": free, "penalty": PENALTY * max(0, k - free)}
            free = 3 if used < free else FREE                 # any free transfer left unused gives three in the next race
        return out

    # --- points
    def driver_points(self, g, pid, kind="total"):
        table = {"total": self.total, "positive": self.positive, "race": self.race}[kind]
        return table.get((pid, g), 0.0)

    def lineup_points(self, g, drivers, constructors, boost, kind="total", triple=None, autopilot=False, standard=False):
        """Points of a lineup in race g with a 2x boost driver (3x if `triple`)."""
        pts = lambda p: self.driver_points(g, p, kind)
        total = sum(pts(p) for p in drivers) + sum(pts(p) for p in constructors)
        if autopilot:
            total += max(pts(p) for p in drivers)
        elif boost is not None:
            total += pts(boost)
        if triple is not None:
            total += 2 * pts(triple)
        return total

    def actual_points(self, g):
        """The user's points of race g with everything that happened (chips, inactive driver, Final Fix, transfer penalty)."""
        e = self.entry(g)
        drivers, constructors = self.players(g)
        chip = e.get("chip")
        boost = self.ids[e["boost"]] if e.get("boost") else None
        kind = "positive" if chip == "no_negative" else "total"
        note = ""
        if chip == "final_fix":
            swap = e["final_fix_swap"]
            out, inn = self.ids[swap["out"]], self.ids[swap["in"]]
            pts = lambda p: self.driver_points(g, p, kind)
            total = sum(pts(p) for p in drivers if p != out) + sum(pts(p) for p in constructors)
            total += e.get("inactive_penalty", 0.0) + e.get("final_fix_extra", 0.0) + self.driver_points(g, inn, "race")
            total += pts(boost) if boost and boost != out else 0.0
            note = f"driver {swap['out']} inactive {e.get('inactive_penalty', 0)}, {swap['in']} race only"
        else:
            triple = self.ids[e["triple"]] if e.get("triple") else None
            total = self.lineup_points(g, drivers, constructors, boost, kind, triple, autopilot=(chip == "autopilot"))
        penalty = self.transfers()[g]["penalty"]
        return total - penalty, penalty, note

    def standard_boost(self, g, ep=None):
        """The boost driver for the comparison under standard rules: the declared one, or the driver the user would have chosen."""
        e = self.entry(g)
        if e.get("triple"):
            return self.ids[e["triple"]]
        if e.get("boost"):
            return self.ids[e["boost"]]
        drivers, _ = self.players(g)
        if ep and any(p in ep for p in drivers):
            return max(drivers, key=lambda p: ep.get(p, float("-inf")))      # the highest expected points, known before the race
        return max(drivers, key=lambda p: self.driver_points(g, p))


# ------------------------------------------------------------------------------ the comparison with the model

def compare(season, world, weights=(0.0, 0.5), skip=(5, 12)):
    path, _ = season.budget_path()
    curves = {}
    rows = []
    for g in range(4, season.g_max + 1):
        if g in skip or season.entry(g).get("chip") in ("wildcard", "limitless"):
            continue
        pool = ss.pool_at(world, g)
        held = season.held_after(g - 1)
        if any(p not in pool for p in held):
            continue
        d, c = season.players(g)
        ep = {p: pool[p][2] for p in pool}
        if any(p not in pool for p in d + c):
            continue
        boost = season.standard_boost(g, ep)
        user_std = season.lineup_points(g, d, c, boost)
        user_ep = ss.score_lineup(d, c, pool, {})
        tr = season.transfers()[g]
        # budget available for the transfers: what the held team is worth now plus the cash
        held_value = sum(season.prices[(p, g)] for p in held)
        cash = path[g - 1]["cash"] if path[g - 1]["cash"] is not None else path[g - 2]["cash"]
        budget = held_value + cash
        held_d = [p for p in held if world["skill"].get(p) == 1]
        held_c = [p for p in held if world["skill"].get(p) == 2]
        free = tr["free"] if tr["free"] is not None else FREE
        row = {"gameday": g, "user_std": user_std, "user_ep": user_ep, "user_k": tr["k"], "user_penalty": tr["penalty"]}
        for w in weights:
            extra = {}
            if w:
                m = ss.curve_multiplier(world, pool, g, budget, season.g_max - g + 1, 4, curves)
                for x, (kind, price, e) in pool.items():
                    extra[x] = w * m * ss.expected_change(world, x, g, price, e)
            score, md, mc, k = ss.best_change(held_d, held_c, pool, extra, budget, free, PENALTY, 3)
            m_boost = max(md, key=lambda p: pool[p][2])
            pen = PENALTY * max(0, k - free)
            row[f"model_{w}"] = season.lineup_points(g, md, mc, m_boost) - pen
            row[f"model_{w}_ep"] = ss.score_lineup(md, mc, pool, {}) - pen
            row[f"model_{w}_k"] = k
        user_net = user_std - tr["penalty"]
        row["user_net"] = user_net
        # hindsight: the best lineup the budget could buy knowing the result (an upper bound nobody can reach)
        dd = {p: (season.prices[(p, g)], season.total.get((p, g), 0.0)) for p, v in pool.items() if v[0] == "d"}
        cc = {p: (season.prices[(p, g)], season.total.get((p, g), 0.0)) for p, v in pool.items() if v[0] == "c"}
        best = bt.best_lineup(dd, cc, budget)
        row["hindsight"] = best[0] if best else None
        rows.append(row)
    return rows


def chip_table(season, world=None):
    """Gain of x3 Boost, Autopilot and No Negative in every race with the lineup the user had in it. Without a declared boost
    (the Autopilot race) the boost the user would have chosen is the driver with the highest expected points, never the best
    result of the race, which would make Autopilot worth nothing by construction."""
    out = {}
    for g in range(1, season.g_max + 1):
        d, c = season.players(g)
        tot = {p: season.driver_points(g, p, "total") for p in d}
        top = sorted(tot.values(), reverse=True)
        e = season.entry(g)
        pool = ss.pool_at(world, g) if world is not None else {}
        boost = season.standard_boost(g, {p: v[2] for p, v in pool.items()})
        neg = 0.0
        for p in d + c:
            diff = season.driver_points(g, p, "positive") - season.driver_points(g, p, "total")
            neg += diff * (2 if p == boost else 1)
        out[g] = {"x3_boost": top[0] + top[1] if e.get("chip") != "final_fix" else None,
                  "autopilot": top[0] - tot[boost], "no_negative": neg}
    return out


def boost_regret(season, world):
    """Points lost because the 2x boost did not go to the best driver of the lineup, in the races with a plain declared boost."""
    lost, races = 0.0, []
    for g in range(1, season.g_max + 1):
        e = season.entry(g)
        if e.get("chip") in ("x3_boost", "autopilot", "final_fix") or not e.get("boost"):
            continue
        d, _ = season.players(g)
        tot = {p: season.driver_points(g, p) for p in d}
        regret = max(tot.values()) - tot[season.ids[e["boost"]]]
        lost += regret
        races.append((g, regret))
    return lost, races


def chip_retiming(season, world):
    """The best way to place x3 Boost, Autopilot and No Negative in distinct races, with the lineups the user had, against what he got.
    Races with Wildcard, Limitless or Final Fix are not available (one chip per race)."""
    table = chip_table(season, world)
    used = {c.get("chip"): int(g) for g, c in season.cfg["gamedays"].items() if c.get("chip")}
    blocked = {used[c] for c in ("wildcard", "limitless", "final_fix") if c in used}
    free = [g for g in table if g not in blocked]
    chips = ("x3_boost", "autopilot", "no_negative")
    best = (-1.0, None)
    import itertools
    for combo in itertools.permutations(free, 3):
        vals = [table[g][c] for g, c in zip(combo, chips)]
        if any(v is None for v in vals):
            continue
        if sum(vals) > best[0]:
            best = (sum(vals), dict(zip(chips, combo)))
    actual = sum(table[used[c]][c] for c in chips if c in used and table[used[c]][c] is not None)
    return actual, best[0], best[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config/my_season_2026.json")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--events", default="data/game/tidy/player_events.csv")
    ap.add_argument("--prices", default="data/game/tidy/player_prices.csv")
    ap.add_argument("--known-final-budget", type=float)
    args = ap.parse_args(argv)
    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    ids = load_ids(args.players)
    prices = bt.load_prices(args.prices)
    season = Season(cfg, ids, prices, item_tables(args.events))

    path, final = season.budget_path()
    print("budget path (budget before the race, cost of the team, cash left):")
    for g, r in path.items():
        print(f"  {g:2d}  {r['budget']:7.1f}  {r['cost']:7.1f}  " + ("" if r["cash"] is None else f"{r['cash']:6.1f}") + f"  {season.entry(g).get('chip') or ''}")
    if final:
        print(f"end: team {final['value']:.1f} + cash {final['cash']:.1f} = {final['budget']:.1f}"
              + (f" (known {args.known_final_budget})" if args.known_final_budget else ""))
    tr = season.transfers()
    print("\nrace  changes  free  penalty   points of the user (all rules)")
    total = 0.0
    for g in range(1, season.g_max + 1):
        pts, pen, note = season.actual_points(g)
        total += pts
        free = "-" if tr[g]["free"] is None else tr[g]["free"]
        print(f"  {g:2d}     {tr[g]['k']}      {free}      {pen:3.0f}      {pts:7.1f}   {season.entry(g).get('chip') or ''} {note}")
    print(f"season total (rebuilt from the game's points): {total:.1f}")

    world = ss.load_world(args.events, args.prices)
    rows = compare(season, world)
    if not rows:
        return 0
    print("\nthe user's choice against the model's, from the team the user held, with his budget and free transfers (races 4 on,")
    print("without Wildcard, Limitless and the Final Fix race; standard rules, no chips; model: best expected-points change, w = weight of the budget growth value)")
    print("  race | user: pts ex-ante | model w=0: pts ex-ante | model w=0.5: pts ex-ante | hindsight")
    for r in rows:
        print(f"  {r['gameday']:3d}  | {r['user_net']:6.1f} {r['user_ep']:7.1f} (k={r['user_k']}) | {r['model_0.0']:6.1f} {r['model_0.0_ep']:7.1f} (k={r['model_0.0_k']}) | "
              f"{r['model_0.5']:6.1f} {r['model_0.5_ep']:7.1f} (k={r['model_0.5_k']}) | {r['hindsight'] or float('nan'):6.1f}")
    for key, label in (("model_0.0", "model, expected points only"), ("model_0.5", "model, with the budget growth value")):
        diffs = [r[key] - r["user_net"] for r in rows]
        ex_ante = [r[key + "_ep"] - (r["user_ep"] - r["user_penalty"]) for r in rows]
        se = statistics.pstdev(diffs) / math.sqrt(len(diffs))
        print(f"  {label}: points {statistics.mean(diffs):+.1f} per race (+-{se:.1f}, {sum(1 for d in diffs if d > 0)} of {len(diffs)} races better), "
              f"expected before the race {statistics.mean(ex_ante):+.1f}")
    print(f"  user: mean {statistics.mean(r['user_net'] for r in rows):.1f} per race, hindsight best lineup {statistics.mean(r['hindsight'] for r in rows if r['hindsight']):.1f}")

    chips = chip_table(season, world)
    print("\nchips: gain of the chip in every race with the lineup the user had that race (x3 Boost = points of the two best drivers,")
    print("Autopilot = best driver minus the boosted one, No Negative = all deduction items cancelled)")
    used = {c.get("chip"): int(g) for g, c in cfg["gamedays"].items() if c.get("chip")}
    for chip in ("x3_boost", "autopilot", "no_negative"):
        vals = {g: v[chip] for g, v in chips.items() if v[chip] is not None}
        at = used.get(chip)
        ranked = sorted(vals, key=vals.get, reverse=True)
        print(f"  {chip:12s} used in race {at}: {vals.get(at, float('nan')):6.1f} | median race {statistics.median(vals.values()):6.1f} | "
              f"best races {', '.join(f'{g} ({vals[g]:.0f})' for g in ranked[:3])} | rank of the race used {ranked.index(at) + 1 if at in ranked else '-'} of {len(ranked)}")
    lost, _ = boost_regret(season, world)
    actual, best, placement = chip_retiming(season, world)
    print(f"\nwhere points could have come from, with the lineups the user had:")
    print(f"  boost always on the best driver of the lineup: +{lost:.0f} points over {len(_)} races")
    print(f"  x3 Boost, Autopilot and No Negative in their best races ({placement}): +{best - actual:.0f} points (got {actual:.0f}, best {best:.0f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
