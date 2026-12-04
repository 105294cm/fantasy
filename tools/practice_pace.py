#!/usr/bin/env python3
"""Practice pace from the OpenF1 API (free historical data, available once a session has ended).

  python tools/practice_pace.py --year 2026 --meeting "Abu Dhabi" --list
  python tools/practice_pace.py --year 2026 --meeting "Abu Dhabi" \
        --baseline data/predictions/baseline_gameday23.csv --out data/practice

What it computes per driver and session, then combines the sessions:
  single lap : fastest clean lap, gap to the session's fastest driver in percent
  long run   : median of the laps in the driver's longest clean stint (at least 5 laps, out laps,
               in laps and slow outliers removed), gap to the best long run in percent
Teams are the mean of their drivers. Practice pace is noisy (fuel, engine modes, tyre choice,
test programmes), so treat it as a small adjustment signal, not as a forecast.

Standard library only.
"""
import argparse
import csv
import json
import os
import statistics
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

BASE = "https://api.openf1.org/v1"
USER_AGENT = "f1-fantasy-helper/0.1 (practice pace)"
MIN_STINT_LAPS = 5
OUTLIER_FACTOR = 1.07            # laps slower than 107% of the stint median are traffic or errors
SESSION_WEIGHTS = {1: 0.5, 2: 1.0, 3: 1.0}


# --------------------------------------------------------------------------- http

class LiveLocked(Exception):
    """OpenF1 answers 401 to anonymous requests while a session is live (data opens up after the session ends)."""


def get(path, params=None, retries=5, pause=0.4):
    """GET a list of records. OpenF1 answers 404 or a {"detail": ...} object when there is no data."""
    url = f"{BASE}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    delay = 2.0
    for _ in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            time.sleep(pause)
            return data if isinstance(data, list) else []
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return []
            if e.code in (401, 403):
                raise LiveLocked(f"HTTP {e.code} from {url}") from e
            if e.code in (429, 500, 502, 503, 504):
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"giving up on {url}")


# ----------------------------------------------------------------------- sessions

def _parse_time(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def practice_number(session_name):
    """'Practice 2' -> 2, anything else -> None."""
    name = str(session_name or "").strip().lower()
    if name.startswith("practice"):
        tail = name.replace("practice", "").strip()
        return int(tail) if tail.isdigit() else 0
    return None


# OpenF1 stores the place, the country and the circuit, not the grand prix name
MEETING_ALIASES = {
    "abu dhabi": ["yas", "united arab emirates"],
    "yas marina": ["yas"],
    "uae": ["united arab emirates"],
    "usa": ["united states"],
    "united states grand prix": ["austin"],
    "great britain": ["united kingdom"],
    "britain": ["united kingdom"],
    "mexico": ["mexico"],
    "brazil": ["interlagos", "brazil"],
}


def pick_sessions(sessions, meeting_text=None, meeting_key=None, only_finished=True, now=None):
    now = now or datetime.now(timezone.utc)
    picked = []
    needle = (meeting_text or "").strip().lower()
    needles = [needle] + MEETING_ALIASES.get(needle, []) if needle else []
    for s in sessions:
        if practice_number(s.get("session_name")) is None:
            continue
        if meeting_key is not None and int(s.get("meeting_key", -1)) != int(meeting_key):
            continue
        if needles:
            hay = " ".join(str(s.get(k, "")) for k in ("location", "country_name", "circuit_short_name")).lower()
            if not any(n in hay for n in needles):
                continue
        end = _parse_time(s.get("date_end"))
        if only_finished and end is not None and end > now:
            continue
        picked.append(s)
    return sorted(picked, key=lambda s: str(s.get("date_start")))


# ---------------------------------------------------------------------- pure maths

def valid_lap(lap):
    d = lap.get("lap_duration")
    return d is not None and 0 < d < 300 and not lap.get("is_pit_out_lap")


def best_laps(laps):
    """{driver_number: fastest clean lap in seconds}"""
    best = {}
    for lap in laps:
        if valid_lap(lap):
            n = lap["driver_number"]
            best[n] = min(best.get(n, lap["lap_duration"]), lap["lap_duration"])
    return best


def long_runs(laps, stints, min_laps=MIN_STINT_LAPS):
    """{driver_number: {"median": s, "laps": n, "compound": c}} from the driver's longest clean stint."""
    by_driver_lap = {}
    for lap in laps:
        by_driver_lap[(lap["driver_number"], lap["lap_number"])] = lap
    out = {}
    for st in stints:
        n = st["driver_number"]
        start, end = st.get("lap_start"), st.get("lap_end")
        if start is None or end is None:
            continue
        times = []
        for lap_no in range(int(start), int(end)):          # the last lap of a stint is the in lap
            lap = by_driver_lap.get((n, lap_no))
            if lap and valid_lap(lap):
                times.append(lap["lap_duration"])
        if len(times) < min_laps:
            continue
        median = statistics.median(times)
        clean = [t for t in times if t <= median * OUTLIER_FACTOR]
        if len(clean) < min_laps:
            continue
        cand = {"median": statistics.median(clean), "laps": len(clean), "compound": st.get("compound")}
        cur = out.get(n)
        if cur is None or (cand["laps"], -cand["median"]) > (cur["laps"], -cur["median"]):
            out[n] = cand
    return out


def gap_percent(values):
    """{key: seconds} -> {key: percent slower than the fastest}"""
    if not values:
        return {}
    fastest = min(values.values())
    return {k: (v / fastest - 1.0) * 100.0 for k, v in values.items()}


def session_pace(laps, stints):
    best = best_laps(laps)
    runs = long_runs(laps, stints)
    best_gap = gap_percent(best)
    run_gap = gap_percent({n: r["median"] for n, r in runs.items()})
    out = {}
    for n in set(best) | set(runs):
        out[n] = {
            "best_lap": best.get(n), "best_gap_pct": best_gap.get(n),
            "long_run_median": runs[n]["median"] if n in runs else None,
            "long_run_gap_pct": run_gap.get(n),
            "long_run_laps": runs[n]["laps"] if n in runs else 0,
            "compound": runs[n]["compound"] if n in runs else None,
        }
    return out


def combine_sessions(per_session, weights=None):
    """per_session: {practice_number: {driver: pace}} -> {driver: combined gaps} (session weighted mean)."""
    weights = weights or SESSION_WEIGHTS
    acc = {}
    for number, drivers in per_session.items():
        w = weights.get(number, 1.0)
        for n, p in drivers.items():
            a = acc.setdefault(n, {"best": [], "run": [], "sessions": []})
            a["sessions"].append(number)
            if p["best_gap_pct"] is not None:
                a["best"].append((w, p["best_gap_pct"]))
            if p["long_run_gap_pct"] is not None:
                a["run"].append((w, p["long_run_gap_pct"]))

    def wmean(items):
        return sum(w * x for w, x in items) / sum(w for w, _ in items) if items else None

    return {n: {"best_gap_pct": wmean(a["best"]), "long_run_gap_pct": wmean(a["run"]),
                "sessions": sorted(a["sessions"])} for n, a in acc.items()}


# -------------------------------------------------------------------------- teams

def _plain(text):
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return text.lower().strip()


def team_key(name):
    """Normalise team names between OpenF1 and the game."""
    n = _plain(name)
    if "racing bulls" in n or n in ("rb", "rb f1 team") or "visa cash app" in n:
        return "racing_bulls"
    for key, words in (("red_bull", ("red bull",)), ("mercedes", ("mercedes",)), ("ferrari", ("ferrari",)),
                       ("mclaren", ("mclaren",)), ("haas", ("haas",)), ("alpine", ("alpine",)),
                       ("williams", ("williams",)), ("aston_martin", ("aston",)),
                       ("audi", ("audi", "sauber")), ("cadillac", ("cadillac",))):
        if any(w in n for w in words):
            return key
    return n.replace(" ", "_")


def team_table(driver_rows):
    """driver_rows: dicts with team, best_gap_pct, long_run_gap_pct -> sorted team rows with ranks."""
    teams = {}
    for r in driver_rows:
        t = teams.setdefault(team_key(r["team"]), {"team": r["team"], "best": [], "run": []})
        if r["best_gap_pct"] is not None:
            t["best"].append(r["best_gap_pct"])
        if r["long_run_gap_pct"] is not None:
            t["run"].append(r["long_run_gap_pct"])
    rows = []
    for key, t in teams.items():
        rows.append({
            "team_key": key, "team": t["team"],
            "best_gap_pct": statistics.mean(t["best"]) if t["best"] else None,
            "long_run_gap_pct": statistics.mean(t["run"]) if t["run"] else None,
        })
    for field, rank in (("best_gap_pct", "best_rank"), ("long_run_gap_pct", "long_run_rank")):
        ranked = sorted((r for r in rows if r[field] is not None), key=lambda r: r[field])
        for i, r in enumerate(ranked, start=1):
            r[rank] = i
    return sorted(rows, key=lambda r: (r.get("long_run_rank") or 99, r.get("best_rank") or 99))


def filter_to_roster(driver_rows, baseline_rows):
    """Drop drivers who are not on the game's roster (for example a rookie who only drove practice 1),
    because they would distort the team averages. Returns (kept rows, dropped names)."""
    roster = {_plain(r["name"]) for r in baseline_rows if r["type"] == "driver"}
    kept, dropped = [], []
    for r in driver_rows:
        (kept if _plain(r["name"]) in roster else dropped).append(r)
    return kept, [str(r["name"]) for r in dropped]


def compare_with_baseline(team_rows, baseline_rows):
    """Add the rank of the season form (baseline constructors) next to the practice ranks."""
    cons = [r for r in baseline_rows if r["type"] == "constructor"]
    ranked = sorted(cons, key=lambda r: -float(r["form"]))
    form_rank = {team_key(r["name"]): i for i, r in enumerate(ranked, start=1)}
    out = []
    for r in team_rows:
        row = dict(r)
        row["form_rank"] = form_rank.get(r["team_key"])
        practice = [x for x in (r.get("best_rank"), r.get("long_run_rank")) if x]
        row["practice_rank_avg"] = round(sum(practice) / len(practice), 1) if practice else None
        row["rank_shift"] = (None if row["form_rank"] is None or row["practice_rank_avg"] is None
                             else round(row["form_rank"] - row["practice_rank_avg"], 1))
        out.append(row)
    return out


# ---------------------------------------------------------------------------- main

def safe_get(path, params):
    """Returns (records, error text). One failing endpoint must not hide what the others returned."""
    try:
        return get(path, params), None
    except Exception as e:  # network or HTTP problem
        return [], f"{type(e).__name__}: {e}"


def collect(year, meeting_text, meeting_key, only_finished=True):
    sessions = pick_sessions(get("sessions", {"year": year}), meeting_text, meeting_key, only_finished)
    per_session, drivers, diag = {}, {}, {}
    for s in sessions:
        key = s["session_key"]
        number = practice_number(s["session_name"]) or len(per_session) + 1
        drv, e1 = safe_get("drivers", {"session_key": key})
        laps, e2 = safe_get("laps", {"session_key": key})
        stints, e3 = safe_get("stints", {"session_key": key})
        for d in drv:
            drivers[d["driver_number"]] = {"name": d.get("full_name") or d.get("broadcast_name"),
                                           "team": d.get("team_name"), "acronym": d.get("name_acronym")}
        per_session[number] = session_pace(laps, stints)
        diag[f"{s['session_name']} ({key})"] = {
            "drivers": len(drv), "laps": len(laps), "clean_laps": sum(1 for x in laps if valid_lap(x)),
            "stints": len(stints), "drivers_with_pace": len(per_session[number]),
            "errors": [e for e in (e1, e2, e3) if e],
        }
    return sessions, per_session, drivers, diag


def build_rows(per_session, drivers):
    combined = combine_sessions(per_session)
    rows = []
    for n, c in combined.items():
        d = drivers.get(n, {})
        rows.append({"driver_number": n, "name": d.get("name"), "acronym": d.get("acronym"), "team": d.get("team"),
                     "sessions": "+".join(str(x) for x in c["sessions"]),
                     "best_gap_pct": None if c["best_gap_pct"] is None else round(c["best_gap_pct"], 3),
                     "long_run_gap_pct": None if c["long_run_gap_pct"] is None else round(c["long_run_gap_pct"], 3)})
    rows.sort(key=lambda r: (r["long_run_gap_pct"] is None, r["long_run_gap_pct"] or 0))
    return rows


def write_csv(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def auto_meeting_key(sessions, now=None, margin_days=1):
    """The race weekend that is on right now: the meeting whose sessions span `now`, give or take a day."""
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    spans = {}
    for s in sessions:
        start, end = _parse_time(s.get("date_start")), _parse_time(s.get("date_end"))
        if start is None or end is None or s.get("meeting_key") is None:
            continue
        lo, hi = spans.get(s["meeting_key"], (start, end))
        spans[s["meeting_key"]] = (min(lo, start), max(hi, end))
    margin = timedelta(days=margin_days)
    inside = [(abs((lo - now).total_seconds()), key) for key, (lo, hi) in spans.items()
              if lo - margin <= now <= hi + margin]
    return int(min(inside)[1]) if inside else None


def load_state(path):
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(path, state):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def main(argv=None):
    try:
        return _main(argv)
    except LiveLocked as e:
        # a live session locks the API for anonymous users: not an error, the next scheduled run tries again
        print(f"OpenF1 is locked while a session is live ({e}); trying again at the next run")
        return 3


def _main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, default=datetime.now(timezone.utc).year)
    ap.add_argument("--meeting", default="Abu Dhabi", help="text matched against location, country and circuit")
    ap.add_argument("--meeting-key", type=int)
    ap.add_argument("--baseline", help="baseline CSV from baseline_form.py, adds the form rank next to the practice rank")
    ap.add_argument("--out", default="data/practice")
    ap.add_argument("--list", action="store_true", help="only list the matching practice sessions")
    ap.add_argument("--include-unfinished", action="store_true")
    ap.add_argument("--auto-meeting", action="store_true", help="pick the race weekend that is on now")
    ap.add_argument("--only-new", action="store_true",
                    help="exit with code 3 (nothing to do) unless a practice session has ended since the last run")
    ap.add_argument("--state", default="data/practice/state.json", help="remembers which sessions were processed")
    args = ap.parse_args(argv)

    if args.list:
        for s in pick_sessions(get("sessions", {"year": args.year}), args.meeting, args.meeting_key, False):
            print(s["session_key"], s["session_name"], s.get("date_start"), s.get("date_end"), s.get("location"))
        return 0

    state, state_key = None, None
    if args.auto_meeting or args.only_new:
        all_sessions = get("sessions", {"year": args.year})
        if args.auto_meeting:
            key = auto_meeting_key(all_sessions)
            if key is None:
                print("no race weekend in progress, nothing to do")
                return 3
            args.meeting_key, args.meeting = key, ""
            print(f"race weekend in progress: meeting_key {key}")
        if args.only_new:
            state = load_state(args.state)
            state_key = str(args.meeting_key) if args.meeting_key else f"text:{args.meeting}"
            finished = pick_sessions(all_sessions, args.meeting, args.meeting_key, True)
            done = set(state.get("processed", {}).get(state_key, []))
            fresh = [x for x in finished if x["session_key"] not in done]
            if not fresh:
                print("no new finished practice session since the last run")
                return 3
            print("new finished sessions:", ", ".join(f"{x['session_name']} ({x['session_key']})" for x in fresh))

    sessions, per_session, drivers, diag = collect(args.year, args.meeting, args.meeting_key,
                                                   not args.include_unfinished)
    if not sessions:
        # leave a status file so a failed run is still visible in the repo
        year_sessions = get("sessions", {"year": args.year})
        places = sorted({(str(x.get("location")), str(x.get("country_name")), str(x.get("circuit_short_name")))
                         for x in year_sessions})
        matched = pick_sessions(year_sessions, args.meeting, args.meeting_key, only_finished=False)
        if matched:
            result = f"{len(matched)} practice sessions match but none has ended yet"
        else:
            result = "no practice session matches the meeting text"
        status = {
            "result": result,
            "matched_sessions": [f"{x['session_key']} {x['session_name']} {x.get('date_start')} to {x.get('date_end')}"
                                 for x in matched],
            "year": args.year, "meeting_text": args.meeting, "meeting_key": args.meeting_key,
            "sessions_returned_for_year": len(year_sessions),
            "available_places": [" / ".join(p) for p in places],
            "hint": "check the meeting text against available_places, or run again after the session has ended",
        }
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "status.json"), "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=1)
        print(json.dumps(status, ensure_ascii=False, indent=1))
        return 1
    rows = build_rows(per_session, drivers)
    baseline_rows, dropped = None, []
    if args.baseline:
        with open(args.baseline, encoding="utf-8") as f:
            baseline_rows = list(csv.DictReader(f))
        rows, dropped = filter_to_roster(rows, baseline_rows)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "run_summary.json"), "w", encoding="utf-8") as f:
        json.dump({"sessions": [f"{x['session_name']} ({x['session_key']})" for x in sessions],
                   "per_session_counts": diag, "driver_rows": len(rows),
                   "dropped_not_on_roster": dropped}, f, ensure_ascii=False, indent=1)
    if dropped:
        print("left out (not on the game's roster):", ", ".join(dropped))
    if not rows:
        print("practice sessions were found but no usable lap data came back:")
        print(json.dumps(diag, ensure_ascii=False, indent=1))
        return 3 if args.only_new else 1     # in the automatic mode the data may just not be published yet
    teams = team_table(rows)
    if baseline_rows is not None:
        teams = compare_with_baseline(teams, baseline_rows)
    write_csv(os.path.join(args.out, "driver_pace.csv"), rows)
    write_csv(os.path.join(args.out, "team_pace.csv"), teams)
    if args.only_new:
        state.setdefault("processed", {})[state_key] = sorted({x["session_key"] for x in sessions})
        save_state(args.state, state)

    print("sessions used:", ", ".join(f"{s['session_name']} ({s['session_key']})" for s in sessions))
    print("\nTEAMS (gap in percent to the best team, rank 1 = fastest)")
    for t in teams:
        print(f"  {t['team']:18s} best-lap {t.get('best_gap_pct') or 0:6.2f}% (#{t.get('best_rank')})  "
              f"long-run {t.get('long_run_gap_pct') or 0:6.2f}% (#{t.get('long_run_rank')})"
              + (f"  season-form rank #{t['form_rank']}  shift {t['rank_shift']:+}" if t.get("rank_shift") is not None else ""))
    print("\nDRIVERS")
    for r in rows:
        print(f"  {str(r['name'])[:22]:22s} {str(r['team'])[:16]:16s} best-lap {r['best_gap_pct']}  long-run {r['long_run_gap_pct']}  sessions {r['sessions']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
