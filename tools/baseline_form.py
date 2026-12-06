#!/usr/bin/env python3
"""Baseline expected points per active driver and constructor.

  python tools/baseline_form.py --events data/game/tidy/player_events.csv \
      --players data/game/raw/players.json --out data/predictions/baseline.csv

Expected points for a normal (non sprint) race weekend = recency weighted mean of the player's
qualifying + race points over the season (half life 6 races). Sprint points are left out so
sprint and non sprint weekends are comparable. This is a deliberately simple first model: it knows
nothing about the circuit, the weather or penalties, those are applied on top (overrides.json).

A driver who changes team is a new player in the game (Lawson 2026 had a Racing Bulls and a Red Bull entry, only one active at
a time): the entries of one driver (same name) share their weekends, so the entry that scores now has the whole season of the
driver behind it (column entries). Before this a new entry had no history and no forecast at all.

Output columns: type, name, team, price, races, form, season_mean, last5, sd, form_per_million,
selected_pct, player_id, source, entries

Start of a season: with last season's table (--prior-events, or prior_events in config/history_sources.json) the first
races are not left without a forecast, and the races that have been played count from the second race on:
  no race played yet: the prior alone
  otherwise (prior weight * prior + races * in-season estimate) / (prior weight + races), where the prior weight is
  1 after one race, 3 after two and 4 later (prior_weight_for)
Checked on 2023 to 2025 and 2026 (tools/validate_seasons.py, early_weights): the error of the forecast after one race fell from
about 17 with the prior alone to about 13 with weight 1 (the new season alone gave 12.0 on those three weekends, so the weight
after one race could be lower still), after two races from 10.6 to 9.9, and from the third race on a weight of 4 to 6 is the
best (9.85). The first version used the prior alone until three races had been played and a weight of 6; in the season simulation
from race 1 (tools/season_sim.py, 2026, the first year of new regulations when last season's order was wrong) the faster rule
gave about 520 more points over the season. Only the weight after one race rests on very few weekends (three), it points the same
way in all three season changes. Players without a prior (rookies, new teams, fewer than 6 races last season) only have their
in-season estimate.
`source` says which: season, prior+season or prior. A player with no prior (a rookie, a new team) uses the game's price
instead (price_prior: last season's priors against the price), source price or price+season, blended the same way.
"""
import argparse
import csv
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from history_events import canonical_key, load_sources  # noqa: E402

PRIOR_MIN_RACES = 6      # a player needs this many races last season to have a prior
PRIOR_ALONE_BELOW = 1    # the prior alone only while no race of this season has been played


def prior_weight_for(races):
    """How many races the prior counts for, by the number of races of this season already played."""
    return {1: 1.0, 2: 3.0}.get(races, 4.0)


def load_players(path):
    with open(path, encoding="utf-8") as f:
        feed = json.load(f)
    players = {}
    for e in feed["Data"]["Value"]:
        players[str(e["PlayerId"])] = {
            "name": e["FUllName"], "team": e["TeamName"], "skill": int(e["Skill"]),
            "price": float(e["Value"]), "active": int(e["IsActive"]) == 1,
            "selected_pct": e.get("SelectedPercentage"),
        }
    return players


def weekend_points(events_csv):
    """{player_id: {gameday: qualifying + race points}} (sprint excluded)."""
    out = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["event"] != "Total" or r["session_type"] not in ("Qualifying", "Race"):
                continue
            d = out.setdefault(r["player_id"], {})
            d[int(r["gameday_id"])] = d.get(int(r["gameday_id"]), 0.0) + float(r["value"])
    return out


def form_stats(by_gameday, halflife=6.0):
    """Recency weighted mean and sd, plain season mean and the mean of the last five weekends."""
    if not by_gameday:
        return None
    last = max(by_gameday)
    items = sorted(by_gameday.items())
    weights = [0.5 ** ((last - g) / halflife) for g, _ in items]
    values = [x for _, x in items]
    total_w = sum(weights)
    mean = sum(w * x for w, x in zip(weights, values)) / total_w
    var = sum(w * (x - mean) ** 2 for w, x in zip(weights, values)) / total_w
    tail = values[-5:]
    return {
        "races": len(values), "form": mean, "season_mean": sum(values) / len(values),
        "last5": sum(tail) / len(tail), "sd": math.sqrt(var),
    }


def merged_series(players, points):
    """{player_id: weekends} where the entries of one driver (same name, drivers only) share their weekends, and
    {player_id: number of entries}. Only one entry scores in a weekend, if two do (a change in the middle of a weekend) they add up."""
    groups = {}
    for pid, info in players.items():
        if info["skill"] == 1:
            groups.setdefault(canonical_key(1, info["name"]), []).append(pid)
    series, entries = {}, {}
    for pids in groups.values():
        if len(pids) < 2:
            continue
        merged = {}
        for pid in pids:
            for g, v in points.get(pid, {}).items():
                merged[g] = merged.get(g, 0.0) + v
        for pid in pids:
            series[pid] = merged
            entries[pid] = len(pids)
    return series, entries


def roster_notes(players_json):
    """The entries of the game that can trap a lineup: players that are not active (they score nothing, the game takes 15 points
    off a lineup that keeps one) and names that exist twice (a driver who changed team, only one entry is active)."""
    by_name = {}
    for pid, info in load_players(players_json).items():
        by_name.setdefault(info["name"], []).append({"id": pid, "team": info["team"], "active": info["active"]})
    return {"inactive": [{"name": n, "entries": e} for n, e in sorted(by_name.items()) if not any(x["active"] for x in e)],
            "duplicates": [{"name": n, "entries": e} for n, e in sorted(by_name.items()) if len(e) > 1]}


def prior_estimates(prior_events_csv):
    """{(skill, key): {"p0", "sd"}} from last season's table (canonical keys, see history_events.canonicalize)."""
    skill = {}
    with open(prior_events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    out = {}
    for pid, by_g in weekend_points(prior_events_csv).items():
        stats = form_stats(by_g)
        if stats and stats["races"] >= PRIOR_MIN_RACES:
            out[(skill.get(pid, 1), pid)] = {"p0": (stats["form"] + stats["season_mean"]) / 2, "sd": stats["sd"]}
    return out


def price_prior(players, prior):
    """{skill: (intercept, slope, sd)}: the prior of last season against the game's price, for the players who have a prior. A
    rookie or a new team has no prior but has a price, and the game's price alone forecast about as well as the expected points
    (tools/season_sim.py price_mix test), so the price stands in for the prior of those players."""
    out = {}
    for skill in (1, 2):
        pts = [(info["price"], prior[(skill, canonical_key(skill, info["name"]))])
               for info in players.values() if info["active"] and info["skill"] == skill
               and (skill, canonical_key(skill, info["name"])) in prior]
        if len(pts) < 5:
            continue
        mx = sum(x for x, _ in pts) / len(pts)
        my = sum(q["p0"] for _, q in pts) / len(pts)
        sxx = sum((x - mx) ** 2 for x, _ in pts)
        if sxx <= 0:
            continue
        slope = sum((x - mx) * (q["p0"] - my) for x, q in pts) / sxx
        icpt = my - slope * mx
        sd = sum(q["sd"] for _, q in pts) / len(pts)
        out[skill] = (icpt, slope, sd)
    return out


def build(events_csv, players_json, halflife=6.0, prior=None, prior_weight=None):
    players = load_players(players_json)
    points = weekend_points(events_csv)
    series, entries = merged_series(players, points)
    by_price = price_prior(players, prior) if prior else {}
    rows = []
    for pid, info in players.items():
        if not info["active"]:
            continue  # stopped players (for example the driver's old team entry) score nothing
        stats = form_stats(series.get(pid, points.get(pid, {})), halflife)
        p = (prior or {}).get((info["skill"], canonical_key(info["skill"], info["name"])))
        source = "season"
        priced = False
        if p is None and info["skill"] in by_price:
            icpt, slope, sd = by_price[info["skill"]]
            p, priced = {"p0": max(icpt + slope * info["price"], 0.0), "sd": sd}, True
        if p is not None:
            n = stats["races"] if stats else 0
            if n < PRIOR_ALONE_BELOW:
                stats = {"races": n, "form": p["p0"], "season_mean": p["p0"], "last5": p["p0"], "sd": p["sd"]}
                source = "price" if priced else "prior"
            else:
                k = prior_weight if prior_weight is not None else prior_weight_for(n)
                stats = dict(stats, **{key: (k * p["p0"] + n * stats[key]) / (k + n) for key in ("form", "season_mean", "last5")})
                source = "price+season" if priced else "prior+season"
        if not stats:
            continue
        rows.append({
            "type": "driver" if info["skill"] == 1 else "constructor",
            "name": info["name"], "team": info["team"], "price": info["price"],
            "races": stats["races"], "form": round(stats["form"], 2),
            "season_mean": round(stats["season_mean"], 2), "last5": round(stats["last5"], 2),
            "sd": round(stats["sd"], 2), "form_per_million": round(stats["form"] / info["price"], 3),
            "selected_pct": info["selected_pct"], "player_id": pid, "source": source,
            "entries": entries.get(pid, 1),
        })
    rows.sort(key=lambda r: (r["type"], -r["form"]))
    return rows


FIELDS = ["type", "name", "team", "price", "races", "form", "season_mean", "last5", "sd",
          "form_per_million", "selected_pct", "player_id", "source", "entries"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", default="data/game/tidy/player_events.csv")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--out", default="data/predictions/baseline.csv")
    ap.add_argument("--halflife", type=float, default=6.0)
    ap.add_argument("--prior-events", help="last season's table (canonical keys); default: prior_events of the history config")
    ap.add_argument("--history-config", default="config/history_sources.json")
    args = ap.parse_args(argv)
    prior_path = args.prior_events or load_sources(args.history_config)["prior_events"]
    prior = prior_estimates(prior_path) if prior_path and os.path.exists(prior_path) else None
    rows = build(args.events, args.players, args.halflife, prior)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    by_source = {k: sum(1 for r in rows if r["source"] == k) for k in ("season", "prior+season", "prior", "price+season", "price")}
    print(f"{len(rows)} active players written to {args.out}" + (f", prior from {prior_path}: {by_source}" if prior else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
