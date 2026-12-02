#!/usr/bin/env python3
"""Does the circuit tell anything about the fantasy points that the season form does not?

  python tools/track_analysis.py --events 2023=data/history/events_2023.csv --calendar 2023=data/history/2023 \
      --events 2026=data/history/events_2026_like.csv --calendar 2026=data/game/raw/schedule.json ...

Three questions, each answered with the circuits that appear in more than one season, every season predicted by the others:
  characteristics  is a circuit the same from year to year? (how many places drivers move in the race, how many do not finish,
                   how well the qualifying order predicts the race result)
  level            does the whole field score more or less than its form says at some circuits? (mean forecast error of
                   all players of a race, from the forecast of the weekends before)
  affinity         does a driver or a team score above or below its form at the same circuit, again and again?
                   (the error at this circuit in the other seasons predicts the error in this season)
Nothing is added to the forecasts by this tool, it only measures whether it would be worth doing.
Standard library only.
"""
import argparse
import csv
import glob
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402

MIN_HISTORY = 3

# the same score item has a different name in the game's table and in the rebuilt history
ITEM_KIND = {
    ("Race", "positions_gained"): "gain", ("Race", "Race position gained"): "gain",
    ("Race", "positions_lost"): "loss", ("Race", "Race Position lost"): "loss",
    ("Race", "not_classified_dsq"): "dnf", ("Race", "Race not classified"): "dnf",
    ("Race", "result"): "finish", ("Race", "Race Position"): "finish",
    ("Qualifying", "position"): "quali", ("Qualifying", "Qualifying Position"): "quali",
}


# ------------------------------------------------------------------------------ circuits

def circuit_key(season, race_name):
    """One key per circuit. The Spanish Grand Prix was in Barcelona until 2025; in 2026 the game lists Barcelona as its own
    race and the Spanish Grand Prix is the new circuit in Madrid."""
    name = str(race_name).replace("Grand Prix", "").strip().lower()
    if name == "spanish":
        return "barcelona" if int(season) <= 2025 else "madrid"
    return name


def calendar(path, season):
    """{round: circuit key} from a folder of R*.json (rebuilt history) or from the game's schedule feed."""
    out = {}
    if os.path.isdir(path):
        for f in sorted(glob.glob(os.path.join(path, "R*.json"))):
            with open(f, encoding="utf-8") as g:
                r = json.load(g)
            out[int(r["round"])] = circuit_key(season, r["race_name"])
    else:
        with open(path, encoding="utf-8") as g:
            fixtures = json.load(g)["Data"]["fixtures"]
        for fx in fixtures:
            if fx.get("SessionType") == "Race":
                out[int(fx["GamedayId"])] = circuit_key(season, fx.get("MeetingName", ""))
    return out


# ------------------------------------------------------------------------------ statistics

def corr(a, b):
    if len(a) < 3:
        return float("nan")
    ma, mb = statistics.mean(a), statistics.mean(b)
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) if sa > 0 and sb > 0 else float("nan")


def slope_through_origin(samples):
    """Slope of outcome on predictor through the origin and a standard error that lets each race be one cluster."""
    sxx = sum(p * p for p, _, _ in samples)
    if sxx <= 0:
        return {"slope": float("nan"), "se": float("nan"), "n": len(samples)}
    b = sum(p * o for p, o, _ in samples) / sxx
    clusters = {}
    for p, o, cluster in samples:
        clusters[cluster] = clusters.get(cluster, 0.0) + p * (o - b * p)
    return {"slope": b, "se": math.sqrt(sum(v * v for v in clusters.values())) / sxx, "n": len(samples), "races": len(clusters)}


# ------------------------------------------------------------------------------ the per race numbers

def race_characteristics(events_csv):
    """{round: {"mobility", "dnf_rate", "grid_link"}}: places moved per driver in the race, share of drivers who did not
    finish, and the correlation of the qualifying points with the race result points."""
    skill, per = {}, {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
            kind = ITEM_KIND.get((r["session_type"], r["event"]))
            if kind and skill[r["player_id"]] == 1:
                d = per.setdefault((int(r["gameday_id"]), r["player_id"]), {})
                d[kind] = d.get(kind, 0.0) + float(r["value"])
    by_round = {}
    for (g, pid), d in per.items():
        by_round.setdefault(g, []).append(d)
    out = {}
    for g, rows in by_round.items():
        racers = [d for d in rows if "finish" in d or "dnf" in d]
        if len(racers) < 10:
            continue
        mobility = statistics.mean(d.get("gain", 0.0) + abs(d.get("loss", 0.0)) for d in racers)
        dnf = sum(1 for d in racers if d.get("dnf", 0.0) < 0) / len(racers)
        both = [d for d in racers if "quali" in d]
        link = corr([d["quali"] for d in both], [d.get("finish", 0.0) for d in both])
        out[g] = {"mobility": mobility, "dnf_rate": dnf, "grid_link": link}
    return out


def forecast_errors(events_csv):
    """{(player, round): (kind, actual - forecast)} with the forecast made from the weekends before only."""
    pts = bf.weekend_points(events_csv)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    out = {}
    for pid, by_g in pts.items():
        for g, v in by_g.items():
            earlier = {k: x for k, x in by_g.items() if k < g}
            if len(earlier) < MIN_HISTORY:
                continue
            s = bf.form_stats(earlier)
            out[(pid, g)] = (skill.get(pid, 1), v - (s["form"] + s["season_mean"]) / 2)
    return out


# ------------------------------------------------------------------------------ the three questions

def persistence(values):
    """values: {circuit: {season: number}}. Correlation between a circuit's value in one season and the mean of its values in
    the other seasons, over every circuit-season that has at least one other season. Also the share of the variation
    between circuit-seasons that belongs to the circuit (a one way variance decomposition)."""
    x, y = [], []
    for circuit, seasons in values.items():
        for s, v in seasons.items():
            others = [w for t, w in seasons.items() if t != s and w == w]
            if others and v == v:
                x.append(statistics.mean(others))
                y.append(v)
    grand = [v for seasons in values.values() for v in seasons.values() if v == v]
    groups = [[v for v in seasons.values() if v == v] for seasons in values.values()]
    groups = [g for g in groups if len(g) >= 2]
    share = float("nan")
    if groups and len(grand) > len(groups):
        mean = statistics.mean(grand)
        between = sum(len(g) * (statistics.mean(g) - mean) ** 2 for g in groups) / max(1, len(groups) - 1)
        within = sum(sum((v - statistics.mean(g)) ** 2 for v in g) for g in groups) / max(1, sum(len(g) for g in groups) - len(groups))
        k = statistics.mean(len(g) for g in groups)
        var_circuit = max(0.0, (between - within) / k)
        share = var_circuit / (var_circuit + within) if (var_circuit + within) > 0 else float("nan")
    return {"r": corr(x, y), "pairs": len(x), "circuit_share": share}


def level_values(errors, calendars):
    """{circuit: {season: mean forecast error of all players that race}}."""
    out = {}
    for season, errs in errors.items():
        per_round = {}
        for (pid, g), (kind, e) in errs.items():
            per_round.setdefault(g, []).append(e)
        for g, es in per_round.items():
            if len(es) >= 10 and g in calendars[season]:
                out.setdefault(calendars[season][g], {})[season] = statistics.mean(es)
    return out


def affinity_samples(errors, calendars, kind):
    """(error at the same circuit in the other seasons, error in this season, race id) for every player of that kind."""
    mine = {}
    for season, errs in errors.items():
        for (pid, g), (k, e) in errs.items():
            if k == kind and g in calendars[season]:
                mine.setdefault((pid, calendars[season][g]), {})[season] = (e, f"{season}-{g}")
    out = []
    for (pid, circuit), seasons in mine.items():
        for s, (e, race_id) in seasons.items():
            others = [v[0] for t, v in seasons.items() if t != s]
            if others:
                out.append((statistics.mean(others), e, race_id))
    return out


# A coarse grouping by the kind of circuit. This is a judgment of mine, not measured, and a circuit can be in two groups.
CLASSES = {
    "street circuits": {"monaco", "azerbaijan", "singapore", "saudi arabian", "las vegas", "miami", "madrid"},
    "high speed, low drag": {"italian", "belgian", "las vegas", "azerbaijan", "saudi arabian", "canadian", "austrian"},
    "slow, high downforce": {"monaco", "hungarian", "singapore", "dutch", "mexico city", "abu dhabi"},
}


def class_affinity(errors, calendars, members, kind):
    """Within a season: does the error of a driver or team at the earlier races of this kind of circuit predict its error at the
    next one? Returns (slope for the kind of circuit, slope of the control = its error at the earlier races of other kinds)."""
    with_class, control = [], []
    for season, errs in errors.items():
        by_player = {}
        for (pid, g), (k, e) in errs.items():
            if k == kind and g in calendars[season]:
                by_player.setdefault(pid, []).append((g, e))
        for pid, lst in by_player.items():
            lst.sort()
            for i, (g, e) in enumerate(lst):
                if calendars[season][g] not in members:
                    continue
                before_in = [x for gg, x in lst[:i] if calendars[season][gg] in members]
                before_out = [x for gg, x in lst[:i] if calendars[season][gg] not in members]
                race_id = f"{season}-{g}"
                if before_in:
                    with_class.append((statistics.mean(before_in), e, race_id))
                if before_out:
                    control.append((statistics.mean(before_out), e, race_id))
    return slope_through_origin(with_class), slope_through_origin(control)


def analyse(events_by_season, calendars):
    chars = {s: race_characteristics(p) for s, p in events_by_season.items()}
    errors = {s: forecast_errors(p) for s, p in events_by_season.items()}
    result = {"characteristics": {}, "level": None, "affinity": {}, "classes": {}}
    for measure in ("mobility", "dnf_rate", "grid_link"):
        values = {}
        for s, rounds in chars.items():
            for g, d in rounds.items():
                if g in calendars[s]:
                    values.setdefault(calendars[s][g], {})[s] = d[measure]
        result["characteristics"][measure] = persistence(values)
    result["level"] = persistence(level_values(errors, calendars))
    for kind, label in ((1, "drivers"), (2, "constructors")):
        samples = affinity_samples(errors, calendars, kind)
        result["affinity"][label] = slope_through_origin(samples)
    for name, members in CLASSES.items():
        for kind, label in ((1, "drivers"), (2, "constructors")):
            result["classes"][f"{name} / {label}"] = class_affinity(errors, calendars, members, kind)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", action="append", required=True, help="SEASON=events.csv")
    ap.add_argument("--calendar", action="append", required=True, help="SEASON=folder with R*.json or schedule.json")
    args = ap.parse_args(argv)
    events = {int(k): v for k, v in (i.split("=", 1) for i in args.events)}
    cals = {int(k): calendar(v, int(k)) for k, v in (i.split("=", 1) for i in args.calendar)}
    res = analyse(events, cals)
    print("1) are the characteristics of a circuit the same from year to year? (circuit-seasons predicted by the other seasons)")
    for m, label in (("mobility", "places moved per driver in the race"), ("dnf_rate", "share of drivers not finishing"),
                     ("grid_link", "how well qualifying predicts the race result")):
        p = res["characteristics"][m]
        print(f"   {label:46s} correlation {p['r']:+.2f} over {p['pairs']} circuit-seasons, share that belongs to the circuit {p['circuit_share']:.0%}")
    p = res["level"]
    print("2) does the whole field score above or below its forecast at some circuits, again and again?")
    print(f"   mean forecast error of all players of a race     correlation {p['r']:+.2f} over {p['pairs']} circuit-seasons, share that belongs to the circuit {p['circuit_share']:.0%}")
    print("3) does a driver or team beat or miss its forecast at the same circuit again and again?")
    for label, a in res["affinity"].items():
        print(f"   {label:12s} slope of this season's error on the error at the same circuit in the other seasons {a['slope']:+.2f} +- {a['se']:.2f} ({a['n']} samples, {a.get('races', 0)} races)")
    print("4) does the kind of circuit matter? error at the next race of a kind from the error at its earlier races, against the same")
    print("   thing for the earlier races of other kinds (a real effect of the circuit would be clearly stronger than the control)")
    for key, (a, c) in res["classes"].items():
        print(f"   {key:40s} this kind {a['slope']:+.2f} +- {a['se']:.2f} ({a['n']})   control {c['slope']:+.2f} +- {c['se']:.2f} ({c['n']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
