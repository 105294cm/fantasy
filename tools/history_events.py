#!/usr/bin/env python3
"""Turn the rebuilt history of a season (data/history/<year>/R*.json) into the table layout of the game's
player_events.csv, so the baseline, error, chip and simulation tools can run on earlier seasons unchanged.

  python tools/history_events.py --history data/history/2024 --out data/history/events_2024.csv
  python tools/history_events.py --like-history data/game/tidy/player_events.csv --out events_2026_like.csv

Columns: player_id, skill (1 driver, 2 constructor), gameday_id (the round), session_type (Qualifying, Race and
"Sprint Qualifying", which is how the game's table names the sprint session), event, value; every session of every
player has a "Total" row, the other rows are the score items.

What the rebuilt history does NOT have (the sources do not supply it): overtake points, driver of the day, and the
constructors' pit stop points (jolpica only gives the time in the pit lane, not the stationary time). Earlier seasons are
therefore lower than the game would have scored them, and a little less noisy. --like-history takes the game's own
2026 table and removes the same items, so that seasons can be compared like for like.
Standard library only.
"""
import argparse
import csv
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import score_engine as se  # noqa: E402

SESSION_NAMES = {"qualifying": "Qualifying", "sprint": "Sprint Qualifying", "race": "Race"}
FIELDS = ["player_id", "skill", "gameday_id", "session_type", "event", "value"]

# events of the game's own table that the rebuilt history cannot produce
MISSING_IN_HISTORY = {"Driver Of Day", "race overtake bonus", "Sprint overtake bonus", "Fastest Pitstop", "2nd Fastest Pitstop"}


def rows_for_race(race, rules):
    scored = se.score_race_file(race, rules)
    rnd = int(race["round"])
    rows = []
    for kind, skill in (("drivers", 1), ("constructors", 2)):
        for pid, entry in scored[kind].items():
            by_session = {}
            for key, value in entry["items"].items():
                session, item = key.split(".", 1)
                if session in SESSION_NAMES:
                    by_session.setdefault(session, []).append((item, value))
            for session, items in by_session.items():
                name = SESSION_NAMES[session]
                for item, value in items:
                    if value:
                        rows.append([pid, skill, rnd, name, item, value])
                rows.append([pid, skill, rnd, name, "Total", round(sum(v for _, v in items), 4)])
    return rows


def build(history_dir, out_csv, rules_path=None):
    rules = se.load_rules(rules_path) if rules_path else se.load_rules()
    files = sorted(glob.glob(os.path.join(history_dir, "R*.json")))
    if not files:
        raise SystemExit(f"no R*.json files in {history_dir}")
    n = 0
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for path in files:
            with open(path, encoding="utf-8") as g:
                race = json.load(g)
            for row in rows_for_race(race, rules):
                w.writerow(row)
                n += 1
    return len(files), n


def like_history(events_csv, out_csv):
    """The game's own table without the items the history cannot produce, Totals recomputed."""
    keep, totals = [], {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            key = (r["player_id"], r["skill"], r["gameday_id"], r["session_type"])
            if r["event"] == "Total":
                totals.setdefault(key, 0.0)
                continue
            if r["event"] in MISSING_IN_HISTORY:
                continue
            keep.append(r)
            totals[key] = totals.get(key, 0.0) + float(r["value"])
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        for r in keep:
            w.writerow([r["player_id"], r["skill"], r["gameday_id"], r["session_type"], r["event"], r["value"]])
        for (pid, skill, g, sess), total in totals.items():
            w.writerow([pid, skill, g, sess, "Total", round(total, 4)])
    return len(keep)


TEAM_ALIASES = {"rb": "bulls", "alphatauri": "bulls", "racingbulls": "bulls", "bulls": "bulls",
                "sauber": "audi", "alfaromeo": "audi", "alfa": "audi", "kicksauber": "audi", "audi": "audi",
                "redbullracing": "redbull", "redbull": "redbull"}


def canonical_key(skill, name):
    """The same key for the same player in the history (ids like max_verstappen, red_bull), in the game (names like Max
    Verstappen, Red Bull Racing) and in OpenF1 (names like Max VERSTAPPEN, ZHOU Guanyu): drivers by last name, constructors
    by a team key where the renamed teams (AlphaTauri, RB, Racing Bulls; Alfa Romeo, Sauber, Audi) share one.
    OpenF1 writes the family name in capitals, and for some drivers it comes first (ZHOU Guanyu), so when a name has capitalised
    words the last of them is the family name."""
    import re
    import unicodedata
    plain = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode()
    if int(skill) == 1:
        tokens = [t for t in re.split(r"[^A-Za-z]+", plain) if t]
        capitals = [t for t in tokens if len(t) > 1 and t.isupper()]
        pick = capitals or tokens
        return pick[-1].lower() if pick else plain.lower()
    text = plain.lower()
    letters = re.sub(r"[^a-z]", "", re.sub(r"\b(racing|f1|team)\b", "", text.replace("_", " ")))
    return TEAM_ALIASES.get(letters, letters)


def canonicalize(events_csv, out_csv, players_json=None):
    """Rewrite a table with canonical player keys. Numeric ids (the game) are looked up in the game's players feed."""
    names = {}
    if players_json:
        with open(players_json, encoding="utf-8") as f:
            for e in json.load(f)["Data"]["Value"]:
                names[str(e["PlayerId"])] = e["FUllName"]
    n = 0
    with open(events_csv, encoding="utf-8") as f, open(out_csv, "w", newline="", encoding="utf-8") as g:
        w = csv.writer(g)
        w.writerow(FIELDS)
        for r in csv.DictReader(f):
            pid = r["player_id"]
            name = names.get(pid, pid) if pid.isdigit() else pid
            w.writerow([canonical_key(r["skill"], name), r["skill"], r["gameday_id"], r["session_type"], r["event"], r["value"]])
            n += 1
    return n


DEFAULT_SOURCES = {"prior_events": None, "deduction_history": []}


def load_sources(path):
    """config/history_sources.json: where the earlier seasons are. prior_events is the previous season's table (for the
    start of a season prior), deduction_history lists the tables of all earlier seasons (for the deduction scale).
    A missing file or a missing key means nothing is available."""
    out = dict(DEFAULT_SOURCES, deduction_history=[])
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        out["prior_events"] = data.get("prior_events") or None
        out["deduction_history"] = list(data.get("deduction_history") or [])
    return out


def archive_season(year, events_csv, players_json, config_path, out_dir):
    """At the end of a season: keep the game's own table of the season, with canonical player keys, as the prior of the
    next season and as one more earlier season for the deduction scale. Updates the sources config."""
    os.makedirs(out_dir, exist_ok=True)
    target = os.path.join(out_dir, f"game_events_{year}.csv")
    rows = canonicalize(events_csv, target, players_json)
    config = load_sources(config_path)
    config["prior_events"] = target.replace(os.sep, "/")
    if config["prior_events"] not in config["deduction_history"]:
        config["deduction_history"].append(config["prior_events"])
    os.makedirs(os.path.dirname(config_path) or ".", exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return rows, config


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--history", help="folder with R*.json of one season")
    ap.add_argument("--like-history", help="the game's player_events.csv, written without the items the history lacks")
    ap.add_argument("--canonical", help="events table to rewrite with canonical player keys (so seasons can be matched)")
    ap.add_argument("--players", help="the game's players feed, for the numeric ids of --canonical and --archive-year")
    ap.add_argument("--archive-year", type=int, help="end of a season: keep the game's table (--canonical) as the prior of the next season")
    ap.add_argument("--config", default="config/history_sources.json")
    ap.add_argument("--out", required=True, help="output file (a folder for --archive-year)")
    args = ap.parse_args(argv)
    if args.archive_year:
        if not args.canonical:
            raise SystemExit("--archive-year needs --canonical <the season's player_events.csv>")
        rows, config = archive_season(args.archive_year, args.canonical, args.players, args.config, args.out)
        print(f"{rows} rows archived, prior_events is now {config['prior_events']}, {len(config['deduction_history'])} earlier seasons listed")
    elif args.canonical:
        print(f"{canonicalize(args.canonical, args.out, args.players)} rows written to {args.out}")
    elif args.like_history:
        print(f"{like_history(args.like_history, args.out)} item rows written to {args.out}")
    else:
        races, rows = build(args.history, args.out)
        print(f"{races} races, {rows} rows written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
