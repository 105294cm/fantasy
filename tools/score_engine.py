#!/usr/bin/env python3
"""Scoring engine: race events -> fantasy points per category, driven by scoring_rules.json.

Usage:
  python tools/score_engine.py race   data/history/2024/R05.json
  python tools/score_engine.py season data/history/2024

Every score item keeps its own key, e.g. "race.positions_lost", and every item is
sign-pure (either only >= 0 or only <= 0). That is what makes the No Negative variant
exact: total_no_negative = sum of the positive items, i.e. all deduction items are
cancelled and everything else counts as normal.

Items the history cannot supply yet are scored as 0 and reported in "flags":
  overtakes_missing, driver_of_the_day_missing, pitstop_missing, sprint_fastest_lap_missing
"""
import json
import os
import sys

DEFAULT_RULES = os.path.join(os.path.dirname(__file__), "..", "config", "scoring_rules.json")


def load_rules(path=DEFAULT_RULES):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _table_points(cfg, position):
    return cfg["points_by_position"].get(str(position), cfg.get("default", 0))


# ------------------------------------------------------------------------- drivers

def score_qualifying_driver(row, cfg):
    pos_cfg = cfg["position"]
    if row["no_time"] or row["position"] is None:
        return {"position": 0, "no_time_nc_dsq": pos_cfg["no_time_nc_dsq"]}
    return {"position": _table_points(pos_cfg, row["position"]), "no_time_nc_dsq": 0}


def score_race_driver(row, cfg, overtakes=0, driver_of_the_day=False):
    """Used for both the sprint and the race, the config decides caps and bonuses."""
    items = {}
    not_classified = not row["classified"]  # includes disqualified

    result_cfg = cfg["result"]
    items["result"] = 0 if not_classified else _table_points(result_cfg, row["finish_position"])
    items["not_classified_dsq"] = result_cfg["not_classified_dsq"] if not_classified else 0

    if not_classified:
        gained = lost = 0  # NC drivers get no positions lost, only the NC penalty
    else:
        diff = row["grid_effective"] - row["finish_position"]
        gained, lost = max(diff, 0), max(-diff, 0)
    cap = cfg["positions_lost"].get("cap_units")
    if cap is not None:
        lost = min(lost, cap)
    items["positions_gained"] = gained * cfg["positions_gained"]["points"]
    items["positions_lost"] = lost * cfg["positions_lost"]["points"]

    items["overtakes"] = overtakes * cfg["overtakes"]["points"]
    items["fastest_lap"] = cfg["fastest_lap"]["points"] if row.get("fastest_lap") else 0
    if "driver_of_the_day" in cfg:
        items["driver_of_the_day"] = cfg["driver_of_the_day"]["points"] if driver_of_the_day else 0
    return items


# ---------------------------------------------------------------------- constructors

def qualifying_bonus(n_reached_q2, n_reached_q3, cfg):
    """Highest applicable tier only. Returns (item_key, points)."""
    b = cfg["q2_q3_bonus"]
    if n_reached_q3 >= 2:
        return "q2_q3_bonus", b["both_q3"]
    if n_reached_q3 == 1:
        return "q2_q3_bonus", b["one_q3"]
    if n_reached_q2 >= 2:
        return "q2_q3_bonus", b["both_q2"]
    if n_reached_q2 == 1:
        return "q2_q3_bonus", b["one_q2"]
    return "neither_q2", b["neither_q2"]


def pitstop_points(seconds, thresholds):
    for t in thresholds:
        if t["max_exclusive"] is None or seconds < t["max_exclusive"]:
            return t["points"]
    return 0


def score_pitstops(pit_stops, cfg):
    """Returns {constructor_id: {"pitstop": p, "fastest_pitstop": p, "world_record_bonus": p}}
    or None when no stationary stop times are available.

    cfg["scored_stops"]:
      "fastest_stop_only" (default, matches the game's data): the tier points are given once per
                          team and race, for the team's fastest stop
      "every_stop":       the tier points of every stop are added up"""
    timed = [s for s in pit_stops if s.get("stop_duration_seconds") is not None and s.get("constructor_id")]
    if not timed:
        return None
    mode = cfg.get("scored_stops", "fastest_stop_only")
    out = {}
    for s in timed:
        out.setdefault(s["constructor_id"], {"pitstop": 0, "fastest_pitstop": 0, "world_record_bonus": 0})
    if mode == "every_stop":
        for s in timed:
            out[s["constructor_id"]]["pitstop"] += pitstop_points(s["stop_duration_seconds"], cfg["thresholds_seconds"])
    else:
        best = {}
        for s in timed:
            cid = s["constructor_id"]
            best[cid] = min(best.get(cid, s["stop_duration_seconds"]), s["stop_duration_seconds"])
        for cid, seconds in best.items():
            out[cid]["pitstop"] = pitstop_points(seconds, cfg["thresholds_seconds"])
    fastest = min(timed, key=lambda s: s["stop_duration_seconds"])
    out[fastest["constructor_id"]]["fastest_pitstop"] = cfg["fastest_pitstop"]
    record = cfg.get("world_record_seconds")
    if record is not None:
        for s in timed:
            if s["stop_duration_seconds"] < record:
                out[s["constructor_id"]]["world_record_bonus"] = cfg["world_record_bonus"]
                break
    return out


# ------------------------------------------------------------------------ one race

def _finish(entity):
    items = entity["items"]
    entity["total"] = round(sum(items.values()), 4)
    entity["total_no_negative"] = round(sum(v for v in items.values() if v > 0), 4)
    return entity


def score_race_file(race, rules):
    sessions = rules["sessions"]
    flags = set()
    drivers = {}
    constructors = {}

    def add_driver(driver_id, constructor_id, session, items):
        d = drivers.setdefault(driver_id, {"constructor_id": constructor_id, "items": {}})
        for key, value in items.items():
            d["items"][f"{session}.{key}"] = value

    def add_constructor(constructor_id, key, value):
        c = constructors.setdefault(constructor_id, {"items": {}})
        c["items"][key] = c["items"].get(key, 0) + value

    overtakes = race.get("overtakes") or {}
    if race.get("overtakes") is None:
        flags.add("overtakes_missing")
    dotd = race.get("driver_of_the_day")
    if dotd is None:
        flags.add("driver_of_the_day_missing")

    # qualifying (drivers and constructor bonus)
    quali = race.get("qualifying") or []
    team_q2, team_q3 = {}, {}
    for row in quali:
        add_driver(row["driver_id"], row["constructor_id"], "qualifying",
                   score_qualifying_driver(row, sessions["qualifying"]["driver"]))
        team_q2[row["constructor_id"]] = team_q2.get(row["constructor_id"], 0) + int(row["reached_q2"])
        team_q3[row["constructor_id"]] = team_q3.get(row["constructor_id"], 0) + int(row["reached_q3"])
    for cid in team_q2:
        key, pts = qualifying_bonus(team_q2[cid], team_q3[cid], sessions["qualifying"]["constructor"])
        add_constructor(cid, f"qualifying.{key}", pts)

    # sprint and race
    for session in ("sprint", "race"):
        rows = race.get(session)
        if not rows:
            continue
        cfg_driver = sessions[session]["driver"]
        cfg_constructor = sessions[session]["constructor"]
        session_overtakes = (overtakes.get(session) or {}) if isinstance(overtakes, dict) else {}
        if session == "sprint" and all(r.get("fastest_lap") is None for r in rows):
            flags.add("sprint_fastest_lap_missing")
        dsq_count = {}
        for row in rows:
            items = score_race_driver(
                row, cfg_driver,
                overtakes=session_overtakes.get(row["driver_id"], 0),
                driver_of_the_day=(session == "race" and dotd == row["driver_id"]),
            )
            add_driver(row["driver_id"], row["constructor_id"], session, items)
            if row["dsq"]:
                dsq_count[row["constructor_id"]] = dsq_count.get(row["constructor_id"], 0) + 1
        for cid, n in dsq_count.items():
            add_constructor(cid, f"{session}.dsq_per_driver", n * cfg_constructor["dsq_per_driver"])

    # constructor = sum of its two drivers' items (race excludes driver of the day)
    for did, d in drivers.items():
        for key, value in d["items"].items():
            session, item = key.split(".", 1)
            if session == "race" and item == "driver_of_the_day":
                continue
            add_constructor(d["constructor_id"], f"{session}.drivers.{item}", value)

    # pit stops (race only)
    if race.get("race"):
        pit = score_pitstops(race.get("pit_stops") or [], sessions["race"]["constructor"]["pitstop"])
        if pit is None:
            flags.add("pitstop_missing")
        else:
            for cid, entry in pit.items():
                for key, value in entry.items():
                    add_constructor(cid, f"race.{key}", value)

    return {
        "race_id": race.get("race_id"),
        "drivers": {k: _finish(v) for k, v in drivers.items()},
        "constructors": {k: _finish(v) for k, v in constructors.items()},
        "flags": sorted(flags),
    }


# ----------------------------------------------------------------------- one season

def _race_files(directory):
    return sorted(
        os.path.join(directory, name) for name in os.listdir(directory)
        if name.startswith("R") and name.endswith(".json")
    )


def score_season(directory, rules):
    """Sum every race of a season. Used to compare against the cumulative totals of the game."""
    out = {"races": 0, "drivers": {}, "constructors": {}, "flags": {}}
    for path in _race_files(directory):
        with open(path, encoding="utf-8") as f:
            race = json.load(f)
        scored = score_race_file(race, rules)
        out["races"] += 1
        for flag in scored["flags"]:
            out["flags"][flag] = out["flags"].get(flag, 0) + 1
        for group in ("drivers", "constructors"):
            for eid, entity in scored[group].items():
                # A driver who changes team mid-season is a separate stint (key "driver@team"),
                # because the game scores them as separate players. Constructors are scored
                # with the team the driver had in each race, which the race data already gives.
                key_id = f"{eid}@{entity['constructor_id']}" if group == "drivers" else eid
                acc = out[group].setdefault(key_id, {"total": 0, "total_no_negative": 0, "items": {}})
                if group == "drivers":
                    acc["driver_id"] = eid
                    acc["constructor_id"] = entity["constructor_id"]
                acc["total"] = round(acc["total"] + entity["total"], 4)
                acc["total_no_negative"] = round(acc["total_no_negative"] + entity["total_no_negative"], 4)
                for key, value in entity["items"].items():
                    acc["items"][key] = round(acc["items"].get(key, 0) + value, 4)
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2 or argv[0] not in ("race", "season"):
        print(__doc__)
        return 2
    rules = load_rules(argv[2] if len(argv) > 2 else DEFAULT_RULES)
    if argv[0] == "race":
        with open(argv[1], encoding="utf-8") as f:
            result = score_race_file(json.load(f), rules)
    else:
        result = score_season(argv[1], rules)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
