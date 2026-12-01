#!/usr/bin/env python3
"""Download the F1 Fantasy game's public JSON feeds and turn them into tidy tables.

  python tools/game_feeds.py fetch [--out data/game]
  python tools/game_feeds.py parse [--out data/game]

fetch: mixapi (version numbers) -> schedule -> statistics -> player list -> one popup feed per player
       written minified to <out>/raw/ (overwritten every run, the feeds always hold the whole season).
parse: <out>/raw/ -> <out>/tidy/player_events.csv   one row per player, session and scoring event
                     <out>/tidy/player_prices.csv   one row per player and gameday (price before/after, team, picks)

player_events is the per-race ground truth: it has the overtake counts and Driver of the Day that
cannot be rebuilt from race data, and the constructor pit stop and Q3 items.

Standard library only.
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = "https://fantasy.formula1.com/feeds"
USER_AGENT = "Mozilla/5.0 (compatible; f1-fantasy-helper/0.1)"


# --------------------------------------------------------------------------- http

def http_get_json(url, retries=5, pause=0.35):
    """Returns parsed JSON, or None on 404."""
    delay = 2.0
    for _ in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.load(resp)
            time.sleep(pause)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (403, 429, 500, 502, 503, 504):
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"giving up on {url}")


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


# -------------------------------------------------------------------------- fetch

def pick_gameday(fixtures):
    """The gameday the player list feed is published for: the first one that is not finished
    (GDStatus 4 means finished), or the last one when the season is over."""
    by_gameday = {}
    for f in fixtures:
        by_gameday.setdefault(int(f["GamedayId"]), set()).add(int(f.get("GDStatus", 0)))
    if not by_gameday:
        raise ValueError("no fixtures")
    for g in sorted(by_gameday):
        if by_gameday[g] != {4}:
            return g
    return max(by_gameday)


def fetch_all(out_dir):
    raw = os.path.join(out_dir, "raw")
    report = {"failed": []}

    mix = http_get_json(f"{BASE}/live/mixapi.json?buster={int(time.time() * 1000)}")
    if not mix:
        raise RuntimeError("mixapi not available")
    ov = mix["Value"]["ov"]
    busters = mix["Value"]["feedBuster"]
    save_json(os.path.join(raw, "mixapi.json"), mix)

    schedule = http_get_json(f"{BASE}/v2/schedule/raceday_en.json?buster={ov}")
    if not schedule:
        raise RuntimeError("schedule not available")
    save_json(os.path.join(raw, "schedule.json"), schedule)
    fixtures = schedule["Data"]["fixtures"]
    tour = int(fixtures[0]["TourId"])
    gameday = pick_gameday(fixtures)

    stats = http_get_json(f"{BASE}/v2/statistics/driverconstructors_{tour}.json?buster={busters['statistics']}")
    if not stats:
        raise RuntimeError("statistics feed not available")
    save_json(os.path.join(raw, "statistics.json"), stats)

    players = None
    for g in [gameday] + [x for x in range(gameday - 1, 0, -1)]:
        players = http_get_json(f"{BASE}/drivers/{g}_en.json?buster={ov}")
        if players:
            report["players_feed_gameday"] = g
            break
    if not players:
        raise RuntimeError("player list feed not available")
    save_json(os.path.join(raw, "players.json"), players)

    ids = sorted({int(p["PlayerId"]) for p in players["Data"]["Value"]})
    for pid in ids:
        data = http_get_json(f"{BASE}/popup/playerstats_{pid}.json?buster={ov}")
        if data is None:
            report["failed"].append(pid)
            continue
        save_json(os.path.join(raw, "playerstats", f"{pid}.json"), data)

    report.update({"ov": ov, "tour": tour, "gameday": gameday, "players": len(ids)})
    save_json(os.path.join(out_dir, "fetch_report.json"), report)
    print(f"fetched {len(ids) - len(report['failed'])} of {len(ids)} players, gameday {gameday}, failed {report['failed']}")
    return report


# -------------------------------------------------------------------------- parse

def _count(frequency):
    """'13' -> 13, '6th' or '-' -> None (not a count)."""
    text = str(frequency).strip()
    return int(text) if text.isdigit() else None


def parse_player(feed):
    """One popup feed -> (event rows, price rows)."""
    v = feed["Value"]
    pid, skill = int(v["PlayerId"]), int(v["PlayerSkill"])

    fixture_by_raceday = {}
    first_session = {}
    for g in v.get("FixtureWiseStats", []):
        for s in g["RaceDayWise"]:
            fixture_by_raceday[s["RaceDayId"]] = s
            first_session.setdefault(g["GamedayId"], s)

    events = []
    for g in v.get("MatchWiseStats", []):
        for s in g["RaceDayWise"]:
            fx = fixture_by_raceday.get(s["RaceDayId"], {})
            for e in s.get("StatsWise") or []:
                events.append({
                    "player_id": pid, "skill": skill, "gameday_id": g["GamedayId"],
                    "meeting_number": s.get("MeetingNumber"), "meeting_name": s.get("MeetingName"),
                    "session_type": s.get("SessionType"), "race_day_id": s.get("RaceDayId"),
                    "team_id": fx.get("TeamId"), "played": s.get("IsPlayed"),
                    "event": str(e["Event"]).strip(), "frequency": e.get("Frequency"),
                    "count": _count(e.get("Frequency")), "value": e["Value"],
                })

    prices = []
    for g in v.get("GamedayWiseStats", []):
        fx = first_session.get(g["GamedayId"], {})
        prices.append({
            "player_id": pid, "skill": skill, "gameday_id": g["GamedayId"],
            "old_value": g.get("OldPlayerValue"), "value": g.get("PlayerValue"),
            "played": g.get("IsPlayed"), "active": g.get("IsActive"),
            "team_id": fx.get("TeamId"),
            "selected_pct": fx.get("SelectedPercentage"), "cap_selected_pct": fx.get("CapSelectedPercentage"),
        })
    return events, prices


EVENT_FIELDS = ["player_id", "skill", "gameday_id", "meeting_number", "meeting_name", "session_type",
                "race_day_id", "team_id", "played", "event", "frequency", "count", "value"]
PRICE_FIELDS = ["player_id", "skill", "gameday_id", "old_value", "value", "played", "active",
                "team_id", "selected_pct", "cap_selected_pct"]


def _write_csv(path, fields, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def parse_all(out_dir):
    raw_dir = os.path.join(out_dir, "raw", "playerstats")
    events, prices = [], []
    names = sorted(n for n in os.listdir(raw_dir) if n.endswith(".json"))
    for name in names:
        with open(os.path.join(raw_dir, name), encoding="utf-8") as f:
            e, p = parse_player(json.load(f))
        events.extend(e)
        prices.extend(p)
    events.sort(key=lambda r: (r["player_id"], r["gameday_id"], str(r["session_type"])))
    prices.sort(key=lambda r: (r["player_id"], r["gameday_id"]))
    _write_csv(os.path.join(out_dir, "tidy", "player_events.csv"), EVENT_FIELDS, events)
    _write_csv(os.path.join(out_dir, "tidy", "player_prices.csv"), PRICE_FIELDS, prices)
    print(f"parsed {len(names)} players, {len(events)} event rows, {len(prices)} price rows")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["fetch", "parse"])
    ap.add_argument("--out", default="data/game")
    args = ap.parse_args(argv)
    if args.command == "fetch":
        fetch_all(args.out)
    else:
        parse_all(args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
