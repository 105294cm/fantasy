#!/usr/bin/env python3
"""Baseline expected points per active driver and constructor.

  python tools/baseline_form.py --events data/game/tidy/player_events.csv \
      --players data/game/raw/players.json --out data/predictions/baseline.csv

Expected points for a normal (non sprint) race weekend = recency weighted mean of the player's
qualifying + race points over the season (half life 6 races). Sprint points are left out so
sprint and non sprint weekends are comparable. This is a deliberately simple first model: it knows
nothing about the circuit, the weather or penalties, those are applied on top (overrides.json).

Output columns: type, name, team, price, races, form, season_mean, last5, sd, form_per_million,
selected_pct, player_id
"""
import argparse
import csv
import json
import math
import os
import sys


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


def build(events_csv, players_json, halflife=6.0):
    players = load_players(players_json)
    points = weekend_points(events_csv)
    rows = []
    for pid, info in players.items():
        if not info["active"]:
            continue  # stopped players (for example the driver's old team entry) score nothing
        stats = form_stats(points.get(pid, {}), halflife)
        if not stats:
            continue
        rows.append({
            "type": "driver" if info["skill"] == 1 else "constructor",
            "name": info["name"], "team": info["team"], "price": info["price"],
            "races": stats["races"], "form": round(stats["form"], 2),
            "season_mean": round(stats["season_mean"], 2), "last5": round(stats["last5"], 2),
            "sd": round(stats["sd"], 2), "form_per_million": round(stats["form"] / info["price"], 3),
            "selected_pct": info["selected_pct"], "player_id": pid,
        })
    rows.sort(key=lambda r: (r["type"], -r["form"]))
    return rows


FIELDS = ["type", "name", "team", "price", "races", "form", "season_mean", "last5", "sd",
          "form_per_million", "selected_pct", "player_id"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", default="data/game/tidy/player_events.csv")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--out", default="data/predictions/baseline.csv")
    ap.add_argument("--halflife", type=float, default=6.0)
    args = ap.parse_args(argv)
    rows = build(args.events, args.players, args.halflife)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} active players written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
