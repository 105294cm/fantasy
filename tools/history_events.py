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
    """The same key for the same player in the history (ids like max_verstappen, red_bull) and in the game
    (names like Max Verstappen, Red Bull Racing): drivers by last name, constructors by a team key where the renamed teams
    (AlphaTauri, RB, Racing Bulls; Alfa Romeo, Sauber, Audi) share one."""
    import re
    import unicodedata
    text = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    if int(skill) == 1:
        tokens = [t for t in re.split(r"[^a-z]+", text) if t]
        return tokens[-1] if tokens else text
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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--history", help="folder with R*.json of one season")
    ap.add_argument("--like-history", help="the game's player_events.csv, written without the items the history lacks")
    ap.add_argument("--canonical", help="events table to rewrite with canonical player keys (so seasons can be matched)")
    ap.add_argument("--players", help="the game's players feed, for the numeric ids of --canonical")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.canonical:
        print(f"{canonicalize(args.canonical, args.out, args.players)} rows written to {args.out}")
    elif args.like_history:
        print(f"{like_history(args.like_history, args.out)} item rows written to {args.out}")
    else:
        races, rows = build(args.history, args.out)
        print(f"{races} races, {rows} rows written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
