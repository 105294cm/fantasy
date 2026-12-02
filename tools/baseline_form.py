#!/usr/bin/env python3
"""Baseline expected points per active driver and constructor.

  python tools/baseline_form.py --events data/game/tidy/player_events.csv \
      --players data/game/raw/players.json --out data/predictions/baseline.csv

Expected points for a normal (non sprint) race weekend = recency weighted mean of the player's
qualifying + race points over the season (half life 6 races). Sprint points are left out so
sprint and non sprint weekends are comparable. This is a deliberately simple first model: it knows
nothing about the circuit, the weather or penalties, those are applied on top (overrides.json).

Output columns: type, name, team, price, races, form, season_mean, last5, sd, form_per_million,
selected_pct, player_id, source

Start of a season: with last season's table (--prior-events, or prior_events in config/history_sources.json) the first
races are not left without a forecast. Checked on 2023 to 2025 and 2026 (tools/validate_seasons.py): blending last
season's average into the in-season estimate with a weight of 4 to 8 races cut the error of races 4 to 7 by 9 to 17%
in every season, also in the first year of new regulations, and the prior alone is the only forecast for races 1 to 3.
  fewer than 3 races played: the prior alone
  from 3 races on: (6 * prior + races * in-season estimate) / (6 + races)
Players without a prior (rookies, new teams, fewer than 6 races last season) only have their in-season estimate.
`source` says which: season, prior+season or prior.
"""
import argparse
import csv
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from history_events import canonical_key, load_sources  # noqa: E402

PRIOR_WEIGHT = 6.0       # the prior counts like this many races
PRIOR_MIN_RACES = 6      # a player needs this many races last season to have a prior
PRIOR_ALONE_BELOW = 3    # below this many races of this season the prior alone is used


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


def build(events_csv, players_json, halflife=6.0, prior=None, prior_weight=PRIOR_WEIGHT):
    players = load_players(players_json)
    points = weekend_points(events_csv)
    rows = []
    for pid, info in players.items():
        if not info["active"]:
            continue  # stopped players (for example the driver's old team entry) score nothing
        stats = form_stats(points.get(pid, {}), halflife)
        p = (prior or {}).get((info["skill"], canonical_key(info["skill"], info["name"])))
        source = "season"
        if p is not None:
            n = stats["races"] if stats else 0
            if n < PRIOR_ALONE_BELOW:
                stats = {"races": n, "form": p["p0"], "season_mean": p["p0"], "last5": p["p0"], "sd": p["sd"]}
                source = "prior"
            else:
                k = prior_weight
                stats = dict(stats, **{key: (k * p["p0"] + n * stats[key]) / (k + n) for key in ("form", "season_mean", "last5")})
                source = "prior+season"
        if not stats:
            continue
        rows.append({
            "type": "driver" if info["skill"] == 1 else "constructor",
            "name": info["name"], "team": info["team"], "price": info["price"],
            "races": stats["races"], "form": round(stats["form"], 2),
            "season_mean": round(stats["season_mean"], 2), "last5": round(stats["last5"], 2),
            "sd": round(stats["sd"], 2), "form_per_million": round(stats["form"] / info["price"], 3),
            "selected_pct": info["selected_pct"], "player_id": pid, "source": source,
        })
    rows.sort(key=lambda r: (r["type"], -r["form"]))
    return rows


FIELDS = ["type", "name", "team", "price", "races", "form", "season_mean", "last5", "sd",
          "form_per_million", "selected_pct", "player_id", "source"]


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
    by_source = {k: sum(1 for r in rows if r["source"] == k) for k in ("season", "prior+season", "prior")}
    print(f"{len(rows)} active players written to {args.out}" + (f", prior from {prior_path}: {by_source}" if prior else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
