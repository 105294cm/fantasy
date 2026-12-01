#!/usr/bin/env python3
"""Rebuild per-race fantasy scoring events from the Jolpica-F1 API (Ergast compatible).

Output: one normalized JSON per race at <out>/<season>/R<round>.json

What is rebuilt here: qualifying (position, Q2/Q3 reach, no time), official starting
grid (with pit lane starters placed behind the last car), finishing position,
classified / not classified / disqualified, race fastest lap, sprint results, and the
pit lane durations.

What is NOT available from this source and is left as null for later steps:
  - overtakes                      (needs an estimate, see score_engine flags)
  - driver of the day              (official fan vote, needs another source)
  - stationary pit stop time       (Jolpica only has pit lane time, OpenF1 has stop_duration)
  - sprint fastest lap             (only filled if the API returns it)

Standard library only, so it runs on a bare GitHub Actions runner.
"""
import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://api.jolpi.ca/ergast/f1"
USER_AGENT = "f1-fantasy-helper/0.1 (history rebuild)"
PAGE_LIMIT = 100


# --------------------------------------------------------------------------- http

def _cache_name(path, params):
    key = path.strip("/").replace("/", "__")
    if params:
        key += "__" + "_".join(f"{k}-{v}" for k, v in sorted(params.items()))
    return key + ".json"


def fetch_json(path, params=None, raw_dir=None, retries=6, pause=0.4):
    """GET one API page. Returns parsed JSON, or None on 404. Caches raw responses."""
    params = params or {}
    cache_file = None
    if raw_dir:
        os.makedirs(raw_dir, exist_ok=True)
        cache_file = os.path.join(raw_dir, _cache_name(path, params))
        if os.path.exists(cache_file):
            with open(cache_file, encoding="utf-8") as f:
                return json.load(f)

    url = f"{BASE_URL}/{path.strip('/')}.json"
    if params:
        url += "?" + urllib.parse.urlencode(params)

    delay = 2.0
    for _ in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.load(resp)
            time.sleep(pause)  # be polite, the API is rate limited
            if cache_file:
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(data, f)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"giving up on {url}")


def fetch_all(path, items_getter, raw_dir=None):
    """Fetch every page of a race-level table. Returns (race_meta, items)."""
    offset = 0
    items = []
    race_meta = None
    while True:
        data = fetch_json(path, {"limit": PAGE_LIMIT, "offset": offset}, raw_dir)
        if not data:
            break
        mr = data["MRData"]
        races = mr.get("RaceTable", {}).get("Races", [])
        if races:
            race_meta = race_meta or races[0]
            items.extend(items_getter(races[0]))
        total = int(mr.get("total", 0))
        offset += PAGE_LIMIT
        if offset >= total:
            break
    return race_meta, items


# ------------------------------------------------------------------ normalization

def _to_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_seconds(text):
    """'22.456' or '1:02.300' -> seconds as float, None when empty or invalid."""
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return None
    try:
        if ":" in text:
            minutes, seconds = text.split(":")
            return int(minutes) * 60 + float(seconds)
        return float(text)
    except ValueError:
        return None


def normalize_classification(rows):
    """Normalize Ergast Results / SprintResults rows.

    Classified means the API gives a numeric positionText. Everything else that is not
    a disqualification counts as Not Classified (retired, not classified, withdrew,
    did not start), which is what the fantasy NC penalty uses.

    grid_effective: official grid slot, but pit lane starters (grid 0) are placed behind
    the last gridded car, in car number order (the exact order is an approximation).
    """
    has_fastest_lap_info = any("FastestLap" in r for r in rows)
    parsed = []
    for r in rows:
        pos_text = str(r.get("positionText", "")).strip()
        status = r.get("status", "") or ""
        dsq = pos_text in ("D", "E") or status.strip().lower() in ("disqualified", "excluded")
        classified = pos_text.isdigit() and not dsq
        if has_fastest_lap_info:
            fastest = str((r.get("FastestLap") or {}).get("rank", "")) == "1"
        else:
            fastest = None
        parsed.append({
            "driver_id": r["Driver"]["driverId"],
            "constructor_id": r["Constructor"]["constructorId"],
            "number": _to_int(r.get("number"), 999),
            "grid_official": _to_int(r.get("grid"), 0),
            "finish_position": _to_int(r.get("position")) if classified else None,
            "classified": classified,
            "dsq": dsq,
            "status": status,
            "fastest_lap": fastest,
        })

    last_slot = max((p["grid_official"] for p in parsed if p["grid_official"] > 0), default=0)
    pit_starters = sorted((p for p in parsed if p["grid_official"] == 0), key=lambda p: p["number"])
    for offset, p in enumerate(pit_starters, start=1):
        p["grid_effective"] = last_slot + offset
        p["pit_lane_start"] = True
    for p in parsed:
        if p["grid_official"] > 0:
            p["grid_effective"] = p["grid_official"]
            p["pit_lane_start"] = False
    return sorted(parsed, key=lambda p: (p["grid_effective"], p["number"]))


def normalize_qualifying(rows):
    out = []
    for r in rows:
        q1 = (r.get("Q1") or "").strip()
        q2 = (r.get("Q2") or "").strip()
        q3 = (r.get("Q3") or "").strip()
        out.append({
            "driver_id": r["Driver"]["driverId"],
            "constructor_id": r["Constructor"]["constructorId"],
            "position": _to_int(r.get("position")),
            "q1": q1 or None,
            "q2": q2 or None,
            "q3": q3 or None,
            "reached_q2": bool(q2),
            "reached_q3": bool(q3),
            "no_time": not q1,
        })
    return sorted(out, key=lambda p: (p["position"] is None, p["position"]))


def repair_missing_qualifying_times(rows):
    """If nobody has any lap time the data is missing, it is not a session where every driver
    failed to set a time. Fall back to the official positions and estimate who reached Q2 / Q3
    from the knockout format (10 reach Q3, 16 reach Q2 with 22 cars, 15 with 20 cars).
    Returns (rows, repaired)."""
    if not rows or not all(r["no_time"] for r in rows) or any(r["position"] is None for r in rows):
        return rows, False
    q2_cut = len(rows) - (6 if len(rows) >= 22 else 5)
    for r in rows:
        r["no_time"] = False
        r["reached_q2"] = r["position"] <= q2_cut
        r["reached_q3"] = r["position"] <= 10
        r["estimated"] = True
    return rows, True


def add_missing_qualifiers(qualifying, race_rows):
    """A driver who is in the race results but has no qualifying row set no time in Q1.
    The game gives -5 for that (no time set), and no position points. Returns (rows, driver_ids)."""
    seen = {q["driver_id"] for q in qualifying}
    added = []
    for p in race_rows:
        if p["driver_id"] not in seen:
            qualifying.append({
                "driver_id": p["driver_id"], "constructor_id": p["constructor_id"],
                "position": None, "q1": None, "q2": None, "q3": None,
                "reached_q2": False, "reached_q3": False, "no_time": True, "added": True,
            })
            seen.add(p["driver_id"])
            added.append(p["driver_id"])
    return qualifying, added


def normalize_pit_stops(rows, driver_to_constructor):
    out = []
    for r in rows:
        did = r.get("driverId")
        out.append({
            "driver_id": did,
            "constructor_id": driver_to_constructor.get(did),
            "stop": _to_int(r.get("stop")),
            "lap": _to_int(r.get("lap")),
            "lane_duration_seconds": parse_seconds(r.get("duration")),
            "stop_duration_seconds": None,  # stationary time, filled from OpenF1 later
        })
    return out


# ------------------------------------------------------------------------ rebuild

def rebuild_race(season, rnd, schedule_entry, raw_dir):
    base = f"{season}/{rnd}"
    notes = []

    _, race_rows = fetch_all(f"{base}/results", lambda race: race.get("Results", []), raw_dir)
    if not race_rows:
        return None
    race = normalize_classification(race_rows)

    _, quali_rows = fetch_all(f"{base}/qualifying", lambda race: race.get("QualifyingResults", []), raw_dir)
    qualifying = normalize_qualifying(quali_rows) if quali_rows else None
    if qualifying is None:
        notes.append("qualifying_missing")
    else:
        qualifying, repaired = repair_missing_qualifying_times(qualifying)
        if repaired:
            notes.append("qualifying_times_missing_positions_used_q2_q3_estimated")
        qualifying, added = add_missing_qualifiers(qualifying, race)
        if added:
            notes.append("no_qualifying_row_treated_as_no_time: " + ",".join(added))

    has_sprint = "Sprint" in schedule_entry
    sprint = None
    if has_sprint:
        _, sprint_rows = fetch_all(f"{base}/sprint", lambda race: race.get("SprintResults", []), raw_dir)
        if sprint_rows:
            sprint = normalize_classification(sprint_rows)
        else:
            notes.append("sprint_results_missing")

    driver_to_constructor = {p["driver_id"]: p["constructor_id"] for p in race}
    _, pit_rows = fetch_all(f"{base}/pitstops", lambda race: race.get("PitStops", []), raw_dir)
    pit_stops = normalize_pit_stops(pit_rows, driver_to_constructor)
    if not pit_stops:
        notes.append("pit_stops_missing")

    return {
        "season": int(season),
        "round": int(rnd),
        "race_id": f"{season}-{int(rnd):02d}",
        "race_name": schedule_entry.get("raceName"),
        "date": schedule_entry.get("date"),
        "has_sprint": has_sprint,
        "qualifying": qualifying,
        "sprint": sprint,
        "race": race,
        "pit_stops": pit_stops,
        "overtakes": None,           # {"race": {driver_id: n}, "sprint": {...}} once estimated
        "driver_of_the_day": None,   # driver_id once collected
        "sources": {"results": "jolpica-f1", "pit_stops": "jolpica-f1 (pit lane time only)"},
        "notes": notes,
    }


def rebuild_season(season, out_dir, raw_dir, only_rounds=None, force=False):
    data = fetch_json(str(season), None, raw_dir)
    if not data:
        print(f"[{season}] schedule not found", file=sys.stderr)
        return 0
    races = data["MRData"]["RaceTable"]["Races"]
    today = dt.date.today().isoformat()
    season_dir = os.path.join(out_dir, str(season))
    os.makedirs(season_dir, exist_ok=True)

    written = 0
    for entry in races:
        rnd = int(entry["round"])
        if only_rounds and rnd not in only_rounds:
            continue
        if entry.get("date", "9999") > today:
            continue  # not run yet
        target = os.path.join(season_dir, f"R{rnd:02d}.json")
        if os.path.exists(target) and not force:
            continue
        result = rebuild_race(season, rnd, entry, raw_dir)
        if result is None:
            print(f"[{season} R{rnd}] no results yet, skipped", file=sys.stderr)
            continue
        with open(target, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        written += 1
        print(f"[{season} R{rnd:02d}] {entry.get('raceName')} written")
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seasons", nargs="+", type=int, required=True)
    ap.add_argument("--out", default="data/history")
    ap.add_argument("--raw", default="data/raw", help="cache of raw API responses")
    ap.add_argument("--rounds", nargs="*", type=int, help="only these rounds")
    ap.add_argument("--force", action="store_true", help="rewrite races that already exist")
    args = ap.parse_args(argv)

    total = 0
    for season in args.seasons:
        total += rebuild_season(season, args.out, args.raw, args.rounds, args.force)
    print(f"done, {total} race files written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
