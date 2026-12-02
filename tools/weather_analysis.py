#!/usr/bin/env python3
"""What does rain do to the fantasy points, and is it worth modelling?

  python tools/weather_analysis.py fetch   --years 2023,2024,2025 --history-dir data/history --max-new 40
  python tools/weather_analysis.py analyse --events 2023=data/history/events_2023.csv ...

fetch    gets the weather of the race (and of qualifying) of every race weekend from OpenF1 (needs network, so it runs in
         GitHub Actions): one file per weekend in data/weather, weekends already there are skipped, --max-new limits a run.
         OpenF1 gives one weather record a minute during a session with a rainfall flag (0 or 1).
analyse  works offline on those files and the events tables (tools/history_events.py). A race is "dry" when no record shows
         rain, "wet" when at least a quarter of the records do, and "some rain" in between.
         It compares the groups on  the spread of the forecast errors, retirements, places moved in the race, how well
         qualifying predicts the race, whether the favourites lose and the back of the field gains more than in the dry (the
         order of the field is compressed), and whether the same drivers do better than their forecast in several wet races.
There is no weather forecast in this repository: if rain matters, it can only be used as a switch the user sets by hand from a
weather forecast. This tool only says how large the effect would be.
Standard library only.
"""
import argparse
import csv
import glob
import json
import math
import os
import random
import statistics
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402
import practice_calibration as pc  # noqa: E402
import practice_pace as pp  # noqa: E402
import track_analysis as ta  # noqa: E402

WET_SHARE = 0.25
MIN_HISTORY = 3


# ------------------------------------------------------------------------------ fetching

def summarise(records, start=None, end=None):
    """One weekend's session weather: how many records, how many with rain, mean temperatures and wind."""
    rows = []
    for r in records or []:
        if start or end:
            when = _parse(r.get("date"))
            if when is not None and ((start and when < start) or (end and when > end)):
                continue
        rows.append(r)
    if not rows:
        return {"records": 0}
    rain = [1 if _num(r.get("rainfall")) else 0 for r in rows]

    def mean(field):
        vals = [_num(r.get(field)) for r in rows if _num(r.get(field)) is not None]
        return round(statistics.mean(vals), 2) if vals else None

    return {"records": len(rows), "rain_records": sum(rain), "rain_share": round(sum(rain) / len(rows), 4),
            "air_temperature": mean("air_temperature"), "track_temperature": mean("track_temperature"),
            "humidity": mean("humidity"), "wind_speed": mean("wind_speed")}


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _parse(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def sessions_of_meeting(all_sessions, meeting_key):
    out = {}
    for s in all_sessions:
        if s.get("meeting_key") == meeting_key and s.get("session_name") in ("Race", "Qualifying"):
            out[s["session_name"]] = s
    return out


def cache_path(cache_dir, year, rnd):
    return os.path.join(cache_dir, f"{year}_R{int(rnd):02d}.json")


MAX_ATTEMPTS = 3          # a session whose weather could not be fetched is tried again in this many runs, then given up


def fetch_session_weather(session):
    """(summary, error text). One session that the server cannot answer must not stop the other weekends."""
    try:
        records = pp.get("weather", {"session_key": session["session_key"]}, retries=6, pause=1.0)
    except Exception as e:  # network problem or the server kept answering with an error
        return None, f"{type(e).__name__}: {e}"
    return summarise(records, _parse(session.get("date_start")), _parse(session.get("date_end"))), None


def _load(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return None


def fetch(years, calendars, cache_dir, max_new=40, log=print):
    """Fetch the weather of the weekends that are not complete in the cache. A failed session is noted in the file (errors,
    attempts) and tried again in the next run, up to MAX_ATTEMPTS runs. Returns the number of weekends processed."""
    os.makedirs(cache_dir, exist_ok=True)
    processed, failed = 0, []
    for year in years:
        all_sessions = None
        for entry in calendars[year]:
            path = cache_path(cache_dir, year, entry["round"])
            result = _load(path)
            if result is not None and (not result.get("errors") or result.get("attempts", 0) >= MAX_ATTEMPTS):
                continue                                   # complete, or given up after several tries
            if processed >= max_new:
                log(f"limit of {max_new} weekends reached, run again to continue")
                return processed
            if all_sessions is None:
                all_sessions = pp.get("sessions", {"year": year})
            key = pc.meeting_key_for_date(all_sessions, entry["date"])
            attempts = (result or {}).get("attempts", 0)
            result = result or {"year": year, "round": entry["round"], "race_name": entry["race_name"], "meeting_key": key}
            if key is None:
                log(f"{year} round {entry['round']} {entry['race_name']}: no OpenF1 meeting on {entry['date']}")
                result.pop("errors", None)
            else:
                errors = {}
                for name, session in sessions_of_meeting(all_sessions, key).items():
                    if result.get(name.lower()) is not None and not (result.get("errors") or {}).get(name):
                        continue                           # this session is already in the file
                    summary, error = fetch_session_weather(session)
                    if error:
                        errors[name] = error
                    else:
                        result[name.lower()] = summary
                if errors:
                    result["errors"], result["attempts"] = errors, attempts + 1
                    failed.append(f"{year} round {entry['round']} {entry['race_name']} ({', '.join(errors)}, try {attempts + 1} of {MAX_ATTEMPTS})")
                    log(f"{year} round {entry['round']} {entry['race_name']}: weather failed for {', '.join(errors)}, will be tried again")
                else:
                    result.pop("errors", None)
                    result.pop("attempts", None)
                    log(f"{year} round {entry['round']} {entry['race_name']}: race rain share {result.get('race', {}).get('rain_share')}")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False)
            processed += 1
    if failed:
        log(f"{len(failed)} weekends have a session without weather, they are tried again in the next run:")
        for line in failed:
            log("  " + line)
    return processed


# ------------------------------------------------------------------------------ offline analysis

def classify(summary):
    if not summary or not summary.get("records"):
        return None
    if not summary.get("rain_records"):
        return "dry"
    return "wet" if summary["rain_share"] >= WET_SHARE else "some rain"


def load_weather(cache_dir):
    """{(season, round): {"race": category, "qualifying": category}}"""
    out = {}
    for f in glob.glob(os.path.join(cache_dir, "*_R*.json")):
        with open(f, encoding="utf-8") as g:
            d = json.load(g)
        out[(int(d["year"]), int(d["round"]))] = {"race": classify(d.get("race")), "qualifying": classify(d.get("qualifying")),
                                                  "race_share": (d.get("race") or {}).get("rain_share")}
    return out


def forecast_table(events_csv):
    """{(player, round): (kind, forecast, actual)}, the forecast from the weekends before only."""
    pts = bf.weekend_points(events_csv)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    out = {}
    for pid, by_g in pts.items():
        for g, v in by_g.items():
            earlier = {k: x for k, x in by_g.items() if k < g}
            if len(earlier) >= MIN_HISTORY:
                s = bf.form_stats(earlier)
                out[(pid, g)] = (skill.get(pid, 1), (s["form"] + s["season_mean"]) / 2, v)
    return out


def race_rows(events_by_season, weather):
    """One row per race with weather, characteristics and the forecast errors of its players."""
    rows = []
    for season, path in events_by_season.items():
        chars = ta.race_characteristics(path)
        table = forecast_table(path)
        per_round = {}
        for (pid, g), (kind, ep, actual) in table.items():
            per_round.setdefault(g, []).append((pid, kind, ep, actual))
        for g, players in per_round.items():
            w = weather.get((season, g))
            if not w or not w["race"] or g not in chars or len(players) < 10:
                continue
            rows.append({"season": season, "round": g, "race": w["race"], "qualifying": w["qualifying"], "players": players,
                         **chars[g]})
    return rows


def _sd(xs):
    return statistics.pstdev(xs) if len(xs) > 1 else float("nan")


def _mean(xs):
    xs = [x for x in xs if x == x]
    return statistics.mean(xs) if xs else float("nan")


def group_stats(rows):
    """Per weather group: number of races and the mean of the race level numbers."""
    out = {}
    for cat in ("dry", "some rain", "wet"):
        sel = [r for r in rows if r["race"] == cat]
        if not sel:
            continue
        err_d = [a - e for r in sel for (_, k, e, a) in r["players"] if k == 1]
        err_c = [a - e for r in sel for (_, k, e, a) in r["players"] if k == 2]
        out[cat] = {
            "races": len(sel), "dnf_rate": _mean([r["dnf_rate"] for r in sel]),
            "mobility": _mean([r["mobility"] for r in sel]),
            "grid_link": _mean([r["grid_link"] for r in sel]),
            "driver_error_sd": _sd(err_d), "constructor_error_sd": _sd(err_c),
            "driver_error_mean": _mean(err_d),
        }
    return out


def spread_ratio(rows, kind=1, repeats=1000, seed=1):
    """Standard deviation of the forecast errors in wet-ish races (wet and some rain) over the dry ones, with a bootstrap
    interval that resamples whole races."""
    wetish = [r for r in rows if r["race"] in ("wet", "some rain")]
    dry = [r for r in rows if r["race"] == "dry"]
    if len(wetish) < 3 or len(dry) < 3:
        return None

    def sd(sel):
        errs = [a - e for r in sel for (_, k, e, a) in r["players"] if k == kind]
        return _sd(errs)

    if sd(wetish) != sd(wetish) or sd(dry) != sd(dry):
        return None                                  # no players of this kind
    rng = random.Random(seed)
    ratios = sorted(sd([rng.choice(wetish) for _ in wetish]) / sd([rng.choice(dry) for _ in dry]) for _ in range(repeats))
    return {"ratio": sd(wetish) / sd(dry), "low": ratios[int(0.05 * repeats)], "high": ratios[int(0.95 * repeats)],
            "wet_races": len(wetish), "dry_races": len(dry)}


def compression(rows, kind=1):
    """Does the forecast error depend on how good the player is expected to be, more so in the rain? Slope of the error on the
    forecast minus the mean forecast of that race, for dry and for wet-ish races (negative = favourites do worse than expected,
    the back of the field better)."""
    out = {}
    for label, cats in (("dry", ("dry",)), ("wet-ish", ("wet", "some rain"))):
        samples = []
        for r in rows:
            if r["race"] not in cats:
                continue
            mine = [(e, a) for (_, k, e, a) in r["players"] if k == kind]
            if len(mine) < 8:
                continue
            m = statistics.mean(e for e, _ in mine)
            samples += [(e - m, a - e, f"{r['season']}-{r['round']}") for e, a in mine]
        out[label] = ta.slope_through_origin(samples)
    return out


def wet_specialists(rows):
    """For drivers: does the error in the other wet-ish races predict the error in this one?"""
    per = {}
    for r in rows:
        if r["race"] in ("wet", "some rain"):
            for pid, k, e, a in r["players"]:
                if k == 1:
                    per.setdefault(pid, []).append((a - e, f"{r['season']}-{r['round']}"))
    samples = []
    for pid, lst in per.items():
        for i, (e, race_id) in enumerate(lst):
            others = [x for j, (x, _) in enumerate(lst) if j != i]
            if others:
                samples.append((statistics.mean(others), e, race_id))
    return ta.slope_through_origin(samples)


def analyse(events_by_season, cache_dir):
    weather = load_weather(cache_dir)
    rows = race_rows(events_by_season, weather)
    counts = {}
    for (season, g), w in weather.items():
        if season in events_by_season and w["race"]:
            counts.setdefault(season, {}).setdefault(w["race"], 0)
            counts[season][w["race"]] += 1
    return {"races": len(rows), "counts": counts, "groups": group_stats(rows),
            "spread_ratio_drivers": spread_ratio(rows, 1), "spread_ratio_constructors": spread_ratio(rows, 2),
            "compression_drivers": compression(rows, 1), "compression_constructors": compression(rows, 2),
            "wet_specialists": wet_specialists(rows)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--years", default="2023,2024,2025")
    f.add_argument("--history-dir", default="data/history")
    f.add_argument("--schedule", action="append", default=[], help="YEAR=schedule.json for a season that is not in the history folder")
    f.add_argument("--cache", default="data/weather")
    f.add_argument("--max-new", type=int, default=40)
    a = sub.add_parser("analyse")
    a.add_argument("--events", action="append", required=True, help="YEAR=events.csv")
    a.add_argument("--cache", default="data/weather")
    a.add_argument("--out", default="data/weather/analysis.json")
    args = ap.parse_args(argv)

    if args.cmd == "fetch":
        schedules = dict(item.split("=", 1) for item in args.schedule)
        years = [int(y) for y in args.years.split(",") if y]
        calendars = {y: (pc.calendar_from_schedule(schedules[str(y)]) if str(y) in schedules else pc.calendar_from_history(args.history_dir, y))
                     for y in years}
        print(f"{fetch(years, calendars, args.cache, args.max_new)} new weekends fetched")
        return 0

    events = {int(k): v for k, v in (i.split("=", 1) for i in args.events)}
    events = {k: v for k, v in events.items() if os.path.exists(v)}
    res = analyse(events, args.cache)
    if not res["races"]:
        print("no races with weather and forecasts yet: run fetch first")
        return 1
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as g:
        json.dump(res, g, ensure_ascii=False, indent=1)
    print(f"{res['races']} races with weather")
    for season, c in sorted(res["counts"].items()):
        print(f"  {season}: " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    print(f"\n  {'group':10s}{'races':>6s}{'not finishing':>15s}{'places moved':>14s}{'qual->race':>12s}{'driver error sd':>17s}{'constructor sd':>16s}")
    for cat, s in res["groups"].items():
        print(f"  {cat:10s}{s['races']:6d}{s['dnf_rate']:15.0%}{s['mobility']:14.2f}{s['grid_link']:12.2f}{s['driver_error_sd']:17.2f}{s['constructor_error_sd']:16.2f}")
    for label, key in (("drivers", "spread_ratio_drivers"), ("constructors", "spread_ratio_constructors")):
        r = res[key]
        if r:
            print(f"\n  spread of the forecast errors, wet-ish over dry races, {label}: x{r['ratio']:.2f} (90% interval {r['low']:.2f} to {r['high']:.2f}; "
                  f"{r['wet_races']} wet-ish and {r['dry_races']} dry races)")
    for label, key in (("drivers", "compression_drivers"), ("constructors", "compression_constructors")):
        c = res[key]
        print(f"  order compression, {label}: slope of the error on (forecast - race mean): dry {c['dry']['slope']:+.2f} +- {c['dry']['se']:.2f}, "
              f"wet-ish {c['wet-ish']['slope']:+.2f} +- {c['wet-ish']['se']:.2f}")
    w = res["wet_specialists"]
    print(f"  drivers who beat their forecast in other wet races: slope {w['slope']:+.2f} +- {w['se']:.2f} ({w['n']} samples)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
