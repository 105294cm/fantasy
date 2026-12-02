#!/usr/bin/env python3
"""How much should practice pace move the expected points? Measured on many weekends instead of one.

  python tools/practice_calibration.py fetch   --years 2023,2024,2025 --history-dir data/history --max-new 30
  python tools/practice_calibration.py analyse --events 2023=data/history/events_2023.csv \
      --events 2024=data/history/events_2024.csv --events 2025=data/history/events_2025.csv

fetch    gets the practice pace of every race weekend from OpenF1 (needs network, so it runs in GitHub Actions) and keeps
         one small file per weekend in data/practice/calibration, weekends that are already there are skipped, so it can be
         run again and again (--max-new limits one run). The weekend is found by the date of its race. For a season whose
         rounds are not in data/history (2026: the game's own gamedays) use --schedule 2026=data/game/raw/schedule.json.
analyse  works offline on the files of fetch and on the events tables (tools/history_events.py).

The signal is exactly the one of tools/practice_adjust.py: for every team the rank of its season form (before the weekend)
minus its practice rank, times the points one rank is worth, halved when only practice 1 was run. The forecast error is
actual points minus the expected points before the weekend. For constructors and for drivers (who get the signal of their
team) it reports the slope of the error on the signal with a standard error that allows for all teams of a weekend moving
together, and the mean absolute error of the forecast with the nudge at several strengths (with the production caps), so the
weight lam in practice_adjust.py (now 0.25, a judgment) can be set from data.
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
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402
import history_events as he  # noqa: E402
import practice_adjust as pa  # noqa: E402
import practice_pace as pp  # noqa: E402

LAMS = (0.0, 0.1, 0.25, 0.5, 0.75, 1.0)
MIN_HISTORY = 3


# ------------------------------------------------------------------------------ calendar and fetching

def calendar_from_history(history_dir, year):
    """[{round, race_name, date}] from data/history/<year>/R*.json."""
    out = []
    for path in sorted(glob.glob(os.path.join(history_dir, str(year), "R*.json"))):
        with open(path, encoding="utf-8") as f:
            r = json.load(f)
        out.append({"round": int(r["round"]), "race_name": r.get("race_name", ""), "date": r["date"]})
    return out


def calendar_from_schedule(schedule_json):
    """The same from the game's schedule feed: the gameday is the round, the race session gives the date."""
    with open(schedule_json, encoding="utf-8") as f:
        fixtures = json.load(f)["Data"]["fixtures"]
    by_g = {}
    for fx in fixtures:
        if fx.get("SessionType") == "Race":
            by_g[int(fx["GamedayId"])] = {"round": int(fx["GamedayId"]), "race_name": fx.get("MeetingName", ""),
                                          "date": fx["SessionStartDateISO8601"][:10]}
    return [by_g[g] for g in sorted(by_g)]


def meeting_key_for_date(sessions, race_date, tolerance_days=1):
    """The OpenF1 meeting whose race session is on race_date (a day either way is allowed for time zones)."""
    target = date.fromisoformat(str(race_date)[:10])
    best = None
    for s in sessions:
        if s.get("session_name") != "Race" or not s.get("date_start"):
            continue
        d = datetime.fromisoformat(str(s["date_start"]).replace("Z", "+00:00")).date()
        gap = abs((d - target).days)
        if gap <= tolerance_days and (best is None or gap < best[0]):
            best = (gap, s["meeting_key"])
    return best[1] if best else None


def cache_path(cache_dir, year, rnd):
    return os.path.join(cache_dir, f"{year}_R{int(rnd):02d}.json")


def fetch(years, calendars, cache_dir, max_new=30, log=print):
    """Fetch the practice pace of the weekends that are not in the cache yet. Returns the number fetched."""
    os.makedirs(cache_dir, exist_ok=True)
    fetched = 0
    for year in years:
        sessions = None
        for entry in calendars[year]:
            path = cache_path(cache_dir, year, entry["round"])
            if os.path.exists(path):
                continue
            if fetched >= max_new:
                log(f"limit of {max_new} new weekends reached, run again to continue")
                return fetched
            if sessions is None:
                sessions = pp.get("sessions", {"year": year})
            key = meeting_key_for_date(sessions, entry["date"])
            if key is None:
                log(f"{year} round {entry['round']} {entry['race_name']}: no OpenF1 meeting on {entry['date']}")
                result = {"year": year, "round": entry["round"], "meeting_key": None, "race_name": entry["race_name"], "rows": []}
            else:
                _, per_session, drivers, diag = pp.collect(year, "", key, True)
                rows = pp.build_rows(per_session, drivers)
                log(f"{year} round {entry['round']} {entry['race_name']}: {len(rows)} drivers with pace")
                result = {"year": year, "round": entry["round"], "meeting_key": key, "race_name": entry["race_name"], "rows": rows}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False)
            fetched += 1
    return fetched


# ------------------------------------------------------------------------------ analysis (offline)

def estimate(by_g, g):
    earlier = {k: v for k, v in by_g.items() if k < g}
    if len(earlier) < MIN_HISTORY:
        return None
    s = bf.form_stats(earlier)
    return (s["form"] + s["season_mean"]) / 2


def team_practice_rank(rows):
    """{canonical team key: mean of the best lap rank and the long run rank} from the driver pace rows of a weekend."""
    out = {}
    for t in pp.team_table(rows):
        ranks = [x for x in (t.get("best_rank"), t.get("long_run_rank")) if x]
        if ranks:
            out[he.canonical_key(2, t["team"])] = sum(ranks) / len(ranks)
    return out


def racing_rows(rows, pts, g):
    """Drop the drivers who did not take part in the race that weekend (a reserve in practice 1): they would distort
    the team averages, the same as filter_to_roster does in production."""
    return [r for r in rows if r.get("name") and g in pts.get(he.canonical_key(1, r["name"]), {})]


def team_signals(pts, skill, g, rows):
    """{canonical team key: signal in points}, the nudge at lam = 1 before the caps (practice_adjust)."""
    forms = {}
    for key, by_g in pts.items():
        if skill.get(key) != 2:
            continue
        earlier = {k: v for k, v in by_g.items() if k < g}
        if len(earlier) >= MIN_HISTORY:
            forms[key] = bf.form_stats(earlier)["form"]
    if len(forms) < 4:
        return {}
    ranked = sorted(forms, key=lambda k: -forms[k])
    form_rank = {k: i for i, k in enumerate(ranked, start=1)}
    per_rank = (forms[ranked[0]] - forms[ranked[-1]]) / (len(forms) - 1)
    practice = team_practice_rank(rows)
    scale = 0.5 if pa.sessions_in(rows) == 1 else 1.0
    return {k: scale * (form_rank[k] - practice[k]) * per_rank for k in forms if k in practice}


def weekend_samples(pts, skill, g, rows, weekend_id):
    """One sample per constructor and per driver that has a forecast and a result: error and the signal of its team."""
    rows = racing_rows(rows, pts, g)
    signals = team_signals(pts, skill, g, rows)
    if not signals:
        return []
    fp1_only = pa.sessions_in(rows) == 1
    team_of_driver = {he.canonical_key(1, r["name"]): he.canonical_key(2, r["team"]) for r in rows if r.get("name") and r.get("team")}
    out = []
    for key, by_g in pts.items():
        if g not in by_g:
            continue
        e = estimate(by_g, g)
        if e is None:
            continue
        kind = skill.get(key)
        team = key if kind == 2 else team_of_driver.get(key)
        if team in signals:
            out.append({"kind": "constructor" if kind == 2 else "driver", "key": key, "weekend": weekend_id,
                        "residual": by_g[g] - e, "signal": signals[team], "fp1_only": fp1_only})
    return out


def slope(samples):
    """Slope of the error on the signal through the origin, with a standard error that lets every weekend be one cluster."""
    sxx = sum(s["signal"] ** 2 for s in samples)
    if sxx <= 0:
        return {"slope": float("nan"), "se": float("nan"), "n": len(samples)}
    b = sum(s["signal"] * s["residual"] for s in samples) / sxx
    clusters = {}
    for s in samples:
        clusters[s["weekend"]] = clusters.get(s["weekend"], 0.0) + s["signal"] * (s["residual"] - b * s["signal"])
    se = math.sqrt(sum(v * v for v in clusters.values())) / sxx
    return {"slope": b, "se": se, "n": len(samples), "weekends": len(clusters)}


def nudge(sample, lam):
    """What practice_adjust would add for this sample at strength lam, caps and minimum change included."""
    delta_c = max(-pa.CAP_CONSTRUCTOR, min(pa.CAP_CONSTRUCTOR, lam * sample["signal"]))
    if sample["kind"] == "constructor":
        delta = delta_c
    else:
        delta = max(-pa.CAP_DRIVER, min(pa.CAP_DRIVER, pa.DRIVER_SHARE * delta_c))
    return delta if abs(delta) >= pa.MIN_DELTA else 0.0


def grid_mae(samples, lams=LAMS):
    """Mean absolute error of the forecast with the nudge at several strengths."""
    out = {}
    for lam in lams:
        row = {}
        for kind in ("constructor", "driver"):
            errs = [abs(s["residual"] - nudge(s, lam)) for s in samples if s["kind"] == kind]
            row[kind] = statistics.mean(errs) if errs else float("nan")
        out[lam] = row
    return out


def load_events(path):
    pts = bf.weekend_points(path)
    skill = {}
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    return pts, skill


def collect_samples(events_by_year, cache_dir):
    samples, weekends = [], 0
    for year, path in events_by_year.items():
        if not os.path.exists(path):
            print(f"{year}: {path} is not in the repo, this season is left out of the analysis")
            continue
        pts, skill = load_events(path)
        for file in sorted(glob.glob(os.path.join(cache_dir, f"{year}_R*.json"))):
            with open(file, encoding="utf-8") as f:
                w = json.load(f)
            if not w.get("rows"):
                continue
            got = weekend_samples(pts, skill, int(w["round"]), w["rows"], f"{year}-{w['round']}")
            if got:
                weekends += 1
                samples += got
    return samples, weekends


def report(samples, weekends):
    cons = [s for s in samples if s["kind"] == "constructor"]
    drivers = [s for s in samples if s["kind"] == "driver"]
    c, d = slope(cons), slope(drivers)
    # the signal of a weekend with only practice 1 is already halved (practice_adjust): if halving is right, the slope of the
    # error on that halved signal is the same as on the full signal of the other weekends
    split = {}
    for label, flag in (("only_practice_1", True), ("practice_2_or_3_too", False)):
        part = slope([s for s in cons if s.get("fp1_only") == flag])
        split[label] = part
    grid = grid_mae(samples)
    best = min(grid, key=lambda lam: grid[lam]["constructor"] * len(cons) + grid[lam]["driver"] * len(drivers))
    significant = c["se"] == c["se"] and c["slope"] > 2 * c["se"]
    return {
        "weekends": weekends, "constructor_samples": len(cons), "driver_samples": len(drivers),
        "constructor_slope": c, "driver_slope": d, "constructor_slope_by_sessions": split,
        "implied_driver_share": (d["slope"] / c["slope"]) if c["slope"] and c["slope"] == c["slope"] and c["slope"] > 0 else None,
        "mae": {str(lam): v for lam, v in grid.items()},
        "best_lam_by_mae": best,
        "recommended_lam": best if significant else 0.0,
        "note": ("the slope of the constructor error on the signal is more than two standard errors above zero"
                 if significant else "no clear evidence that practice pace explains the error: a nudge of 0 is the safe choice"),
        "now_in_production": pa.LAM,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--years", default="2023,2024,2025")
    f.add_argument("--history-dir", default="data/history")
    f.add_argument("--schedule", action="append", default=[], help="YEAR=schedule.json for a season that is not in the history folder")
    f.add_argument("--cache", default="data/practice/calibration")
    f.add_argument("--max-new", type=int, default=30)
    a = sub.add_parser("analyse")
    a.add_argument("--events", action="append", required=True, help="YEAR=events.csv (canonical keys)")
    a.add_argument("--cache", default="data/practice/calibration")
    a.add_argument("--out", default="data/practice/calibration.json")
    args = ap.parse_args(argv)

    if args.cmd == "fetch":
        schedules = dict(item.split("=", 1) for item in args.schedule)
        years = [int(y) for y in args.years.split(",") if y]
        calendars = {}
        for y in years:
            calendars[y] = calendar_from_schedule(schedules[str(y)]) if str(y) in schedules else calendar_from_history(args.history_dir, y)
            if not calendars[y]:
                print(f"{y}: no race calendar found")
        n = fetch(years, calendars, args.cache, args.max_new)
        print(f"{n} new weekends fetched")
        return 0

    events = dict(item.split("=", 1) for item in args.events)
    samples, weekends = collect_samples(events, args.cache)
    if not samples:
        print("no weekends with practice data and forecasts yet: run fetch first")
        return 1
    rep = report(samples, weekends)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as g:
        json.dump(rep, g, ensure_ascii=False, indent=1)
    c, d = rep["constructor_slope"], rep["driver_slope"]
    print(f"{weekends} weekends, {rep['constructor_samples']} constructor and {rep['driver_samples']} driver samples")
    print(f"constructors: slope of the forecast error on the practice signal {c['slope']:.2f} +- {c['se']:.2f} (production lam {pa.LAM})")
    print(f"drivers:      slope {d['slope']:.2f} +- {d['se']:.2f}"
          + (f", implied driver share {rep['implied_driver_share']:.2f} (production {pa.DRIVER_SHARE})" if rep["implied_driver_share"] else ""))
    sp = rep["constructor_slope_by_sessions"]
    print(f"constructor slope on weekends with practice 2 or 3: {sp['practice_2_or_3_too']['slope']:.2f} +- {sp['practice_2_or_3_too']['se']:.2f} "
          f"({sp['practice_2_or_3_too'].get('weekends', 0)} weekends); with only practice 1 (signal already halved): "
          f"{sp['only_practice_1']['slope']:.2f} +- {sp['only_practice_1']['se']:.2f} ({sp['only_practice_1'].get('weekends', 0)} weekends)")
    print("mean absolute error of the forecast with the nudge at strength lam (constructors, drivers):")
    for lam, v in rep["mae"].items():
        print(f"  lam {float(lam):4.2f}: {v['constructor']:6.2f}  {v['driver']:6.2f}")
    print(f"best strength by error: {rep['best_lam_by_mae']}; recommended: {rep['recommended_lam']} ({rep['note']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
