#!/usr/bin/env python3
"""Sanity report over rebuilt race files.

Usage: python tools/check_history.py data/history/2026

Prints one line per race and the warnings that need a look. It never fails the run, the
point is to find races whose source data is missing or odd before they distort the totals.
"""
import json
import os
import sys


def check_race(race):
    warnings = list(race.get("notes") or [])
    quali = race.get("qualifying") or []
    result = race.get("race") or []

    if not quali:
        warnings.append("qualifying missing")
    else:
        no_time = sum(1 for r in quali if r.get("no_time"))
        q3 = sum(1 for r in quali if r.get("reached_q3"))
        if no_time >= 4:
            warnings.append(f"{no_time} of {len(quali)} drivers have no qualifying time")
        if not 8 <= q3 <= 11:
            warnings.append(f"{q3} drivers reached Q3 (expected about 10)")

    if not result:
        warnings.append("race results missing")
    else:
        classified = sorted(r["finish_position"] for r in result if r["classified"])
        if not classified:
            warnings.append("nobody classified")
        elif classified != list(range(1, len(classified) + 1)):
            warnings.append("classified finish positions are not 1..n without gaps")
        if sum(1 for r in result if r.get("fastest_lap")) > 1:
            warnings.append("more than one fastest lap")
        if quali and abs(len(quali) - len(result)) > 2:
            warnings.append(f"{len(quali)} qualifying rows but {len(result)} race rows")

    if race.get("has_sprint") and not race.get("sprint"):
        warnings.append("sprint weekend without sprint results")
    if not race.get("pit_stops"):
        warnings.append("no pit stop rows")

    summary = {
        "race_id": race.get("race_id"),
        "name": race.get("race_name"),
        "quali_rows": len(quali),
        "race_rows": len(result),
        "classified": sum(1 for r in result if r.get("classified")),
        "pit_lane_starts": sum(1 for r in result if r.get("pit_lane_start")),
        "sprint": bool(race.get("sprint")),
        "pit_stops": len(race.get("pit_stops") or []),
    }
    return summary, warnings


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    directory = argv[0]
    names = sorted(n for n in os.listdir(directory) if n.startswith("R") and n.endswith(".json"))
    flagged = 0
    for name in names:
        with open(os.path.join(directory, name), encoding="utf-8") as f:
            race = json.load(f)
        s, warnings = check_race(race)
        print(f"{s['race_id']} {str(s['name'])[:28]:28s} quali {s['quali_rows']:2d} race {s['race_rows']:2d} "
              f"classified {s['classified']:2d} pitlane {s['pit_lane_starts']} sprint {'Y' if s['sprint'] else '-'} "
              f"stops {s['pit_stops']:3d}")
        for w in warnings:
            print(f"    WARNING: {w}")
        flagged += bool(warnings)
    print(f"\n{len(names)} races, {flagged} with warnings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
