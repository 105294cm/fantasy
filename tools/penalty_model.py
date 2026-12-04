#!/usr/bin/env python3
"""What does a grid penalty do to the fantasy points of a driver and his constructor?

  python tools/penalty_model.py fit    --events data/game/tidy/player_events.csv \
        --players data/game/raw/players.json --out config/penalty_table.json
  python tools/penalty_model.py adjust --table config/penalty_table.json \
        --baseline data/predictions/baseline_gameday23.csv --penalty "Lando Norris=10" \
        [--penalty "Lance Stroll=pit"] [--append config/adjustments.json]

The fit uses the game's own per-race events. For every driver it measures, within that driver, how
the race-session points change per place of worse starting grid (position gained points, overtakes,
Driver of the Day and the lost result points are all in there). Qualifying points are not touched,
because a penalty is applied after qualifying. Strong and mid field drivers recover most of the lost
places, so for them the effect is positive: the extra position-gained and overtake points outweigh
the result points they lose. Back of the grid drivers score no result points either way and the data
is too thin, so their effect is set to zero unless it is clearly different from zero.

The effect is capped at `cap_places` places because the straight line is only observed in that range.
The constructor only gets the part of the effect that is not the Driver of the Day (it does not
score that item).
"""
import argparse
import csv
import json
import os
import random
import re
import statistics
import sys

CAP_PLACES = 12
FRONT_MID_PACE_MAX = 14      # average finishing position (classified races) of "strong or mid field" drivers
MIN_RACES_FOR_PACE = 8
MIN_ROWS_PER_DRIVER = 4


def _ordinal(text):
    m = re.match(r"\s*(\d+)", str(text))
    return int(m.group(1)) if m else None


def driver_races(events_csv):
    """One dict per driver and race: grid, finish, race points (with and without Driver of the Day)."""
    per = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["skill"] != "1":
                continue
            key = (r["player_id"], int(r["gameday_id"]))
            d = per.setdefault(key, {})
            s, e = r["session_type"], r["event"]
            if s == "Qualifying" and e == "Qualifying Position":
                d["q"] = _ordinal(r["frequency"])
            elif s == "Race":
                if e == "Race Position":
                    d["fin"] = _ordinal(r["frequency"])
                elif e == "Race position gained":
                    d["gain"] = float(r["count"] or 0)
                elif e == "Race Position lost":
                    d["lost"] = float(r["count"] or 0)
                elif e == "Race not classified":
                    d["nc"] = 1
                elif e == "Driver Of Day":
                    d["dotd"] = float(r["value"])
                elif e == "Total":
                    d["R"] = float(r["value"])
                    d["has_race"] = True
    rows = []
    for (pid, g), d in per.items():
        if not d.get("has_race"):
            continue
        nc = d.get("nc", 0)
        if not nc and d.get("fin"):
            grid = d["fin"] + d.get("gain", 0) - d.get("lost", 0)   # exact official grid for classified drivers
        else:
            grid = d.get("q")                                       # approximation for not classified
        if not grid:
            continue
        rows.append({"pid": pid, "gameday": g, "grid": grid, "fin": None if nc else d.get("fin"), "nc": nc,
                     "R": d["R"], "R_no_dotd": d["R"] - d.get("dotd", 0.0)})
    return rows


def within_slope(rows, key):
    """Pooled within-driver slope of `key` on grid (each driver's own means removed)."""
    by = {}
    for r in rows:
        by.setdefault(r["pid"], []).append(r)
    num = den = 0.0
    for xs in by.values():
        if len(xs) < MIN_ROWS_PER_DRIVER:
            continue
        mg = statistics.mean(x["grid"] for x in xs)
        mk = statistics.mean(x[key] for x in xs)
        num += sum((x["grid"] - mg) * (x[key] - mk) for x in xs)
        den += sum((x["grid"] - mg) ** 2 for x in xs)
    return num / den if den else 0.0


def bootstrap_se(rows, key, n=200, seed=7):
    rng = random.Random(seed)
    pids = sorted({r["pid"] for r in rows})
    by = {p: [r for r in rows if r["pid"] == p] for p in pids}
    vals = []
    for _ in range(n):
        sample = []
        for i, p in enumerate(rng.choices(pids, k=len(pids))):
            sample.extend(dict(r, pid=f"{p}#{i}") for r in by[p])
        vals.append(within_slope(sample, key))
    return statistics.pstdev(vals) if len(vals) > 1 else 0.0


def driver_pace(rows):
    """Average finishing position in classified races, for drivers with enough races."""
    by = {}
    for r in rows:
        if r["fin"]:
            by.setdefault(r["pid"], []).append(r["fin"])
    return {p: statistics.mean(v) for p, v in by.items() if len(v) >= MIN_RACES_FOR_PACE}


def fit(events_csv, players_json=None):
    rows = driver_races(events_csv)
    pace = driver_pace(rows)
    front = [r for r in rows if r["pid"] in pace and pace[r["pid"]] <= FRONT_MID_PACE_MAX]
    back = [r for r in rows if r["pid"] in pace and pace[r["pid"]] > FRONT_MID_PACE_MAX]
    buckets = {}
    for name, sub in (("front_mid", front), ("back", back)):
        if not sub:
            continue
        s_d, s_c = within_slope(sub, "R"), within_slope(sub, "R_no_dotd")
        se_d = bootstrap_se(sub, "R")
        # a slope that is not clearly different from zero is not used
        used_d = s_d if abs(s_d) > 2 * se_d else 0.0
        used_c = s_c if abs(s_d) > 2 * se_d else 0.0
        buckets[name] = {"slope_driver": round(s_d, 3), "se_driver": round(se_d, 3),
                         "slope_constructor_part": round(s_c, 3),
                         "slope_driver_used": round(used_d, 3), "slope_constructor_used": round(used_c, 3),
                         "rows": len(sub), "drivers": len({r["pid"] for r in sub})}
    names = {}
    if players_json:
        with open(players_json, encoding="utf-8") as f:
            for e in json.load(f)["Data"]["Value"]:
                if int(e["Skill"]) == 1 and str(e["PlayerId"]) in pace:
                    n = e["FUllName"]
                    if n not in names or pace[str(e["PlayerId"])] is not None and int(e["IsActive"]) == 1:
                        names[n] = round(pace[str(e["PlayerId"])], 2)
    return {"cap_places": CAP_PLACES, "front_mid_pace_max": FRONT_MID_PACE_MAX, "buckets": buckets,
            "driver_pace": names, "fit_rows": len(rows)}


def penalty_effect(table, name, places):
    """Returns (driver delta, constructor delta, note) for a penalty of `places` grid places."""
    pace = table["driver_pace"].get(name)
    if pace is None:
        return 0.0, 0.0, "pace unknown, no adjustment"
    bucket = "front_mid" if pace <= table["front_mid_pace_max"] else "back"
    b = table["buckets"].get(bucket)
    if not b:
        return 0.0, 0.0, "no fit for this group, no adjustment"
    n = min(places, table["cap_places"])
    return (round(b["slope_driver_used"] * n, 1), round(b["slope_constructor_used"] * n, 1),
            f"{bucket} (average finish {pace:.1f}), {places} places, counted {n}")


PIT_WORDS = ("pit", "pitlane", "pit lane", "back")


def parse_penalty(text, table):
    name, _, value = text.partition("=")
    value = value.strip().lower()
    places = table["cap_places"] if value in PIT_WORDS else int(value)
    return name.strip(), places


def constructor_for(team, constructor_names):
    """The baseline file has no team value on constructor rows, so match the driver's team to the
    constructor name: exact first, then one contained in the other (case insensitive)."""
    if not team:
        return None
    if team in constructor_names:
        return team
    t = team.lower()
    for c in constructor_names:
        if t in c.lower() or c.lower() in t:
            return c
    return None


def adjust(penalties, table, baseline_rows):
    team = {r["name"]: r["team"] for r in baseline_rows if r["type"] == "driver"}
    constructor_names = [r["name"] for r in baseline_rows if r["type"] == "constructor"]
    out = []
    for text in penalties:
        name, places = parse_penalty(text, table)
        d_delta, c_delta, note = penalty_effect(table, name, places)
        pit = text.partition("=")[2].strip().lower() in PIT_WORDS       # the page shows a pit lane start as such
        out.append({"name": name, "delta": d_delta, "reason": f"grid penalty {places}{' (pit lane start)' if pit else ''}: {note}"})
        cname = constructor_for(team.get(name), constructor_names)
        if cname and c_delta:
            out.append({"name": cname, "delta": c_delta, "reason": f"grid penalty of {name}: constructor part"})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("--events", default="data/game/tidy/player_events.csv")
    f.add_argument("--players", default="data/game/raw/players.json")
    f.add_argument("--out", default="config/penalty_table.json")
    a = sub.add_parser("adjust")
    a.add_argument("--table", default="config/penalty_table.json")
    a.add_argument("--baseline", default="data/predictions/baseline_gameday23.csv")
    a.add_argument("--penalty", action="append", required=True, help='"Driver Name=places" or "Driver Name=pit"')
    a.add_argument("--append", help="adjustments.json to extend with the result")
    args = ap.parse_args(argv)

    if args.cmd == "fit":
        table = fit(args.events, args.players)
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(table, fh, ensure_ascii=False, indent=1)
        print(json.dumps({k: v for k, v in table.items() if k != "driver_pace"}, indent=1))
        return 0

    with open(args.table, encoding="utf-8") as fh:
        table = json.load(fh)
    with open(args.baseline, encoding="utf-8") as fh:
        baseline = list(csv.DictReader(fh))
    entries = adjust(args.penalty, table, baseline)
    print(json.dumps(entries, ensure_ascii=False, indent=1))
    if args.append:
        existing = []
        if os.path.exists(args.append):
            with open(args.append, encoding="utf-8") as fh:
                existing = json.load(fh)
        with open(args.append, "w", encoding="utf-8") as fh:
            json.dump(existing + entries, fh, ensure_ascii=False, indent=1)
        print(f"appended {len(entries)} entries to {args.append}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
