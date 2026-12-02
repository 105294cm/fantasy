#!/usr/bin/env python3
"""The game's price rule, recovered from the real price history (638 price changes of 2026).

  python tools/price_model.py verify --events data/game/tidy/player_events.csv --prices data/game/tidy/player_prices.csv

Rule: after every race the price moves according to ppm = (average points of the last three races) / price
  class by the price before the change:  18.5M or more = big player, below = small player
  ppm below 0.6        big -0.3   small -0.6
  ppm 0.6 up to 0.9    big -0.1   small -0.2
  ppm 0.9 up to 1.2    big +0.1   small +0.2
  ppm 1.2 or more      big +0.3   small +0.6
  the price stays between 3.0 and 34.0 (a step that would cross a limit is cut, which is where the changes of
  +-0.2 and 0.0 among the big players come from).
On this season it reproduces 635 of 638 prices exactly (99.5%). With fewer than three races played the same rule
fits less well (83 of 100), the game probably does something else there. The boundaries 0.6, 0.9 and 1.2 and the
class limit 18.5 were found by a search, a few edge cases sit exactly on them.

expected_next_change(): what a player's price is expected to do after the next race, from his last two races
and the distribution of his next result. Team value is the sum of the prices (selling has no fee), so the sum over a
lineup is how much the budget grows. Standard library only.
"""
import argparse
import csv
import statistics
import sys

FLOOR, CAP, BOUNDARY = 3.0, 34.0, 18.5
THRESHOLDS = (0.6, 0.9, 1.2)
STEPS_BIG = (-0.3, -0.1, 0.1, 0.3)
STEPS_SMALL = (-0.6, -0.2, 0.2, 0.6)


def price_after(price, avg3):
    """New price after a race, for the average points of the last three races."""
    ppm = avg3 / price
    i = sum(1 for t in THRESHOLDS if ppm >= t)
    step = (STEPS_BIG if price >= BOUNDARY else STEPS_SMALL)[i]
    return min(CAP, max(FLOOR, round(price + step, 1)))


def gameday_totals(events_csv):
    """{player_id: {gameday: points of all sessions of that gameday, sprint included}}"""
    out = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["event"] == "Total":
                d = out.setdefault(r["player_id"], {})
                g = int(r["gameday_id"])
                d[g] = d.get(g, 0.0) + float(r["value"])
    return out


def verify(events_csv, prices_csv, min_races=3):
    """How many real price changes the rule reproduces exactly."""
    totals = gameday_totals(events_csv)
    n = exact = 0
    misses = []
    with open(prices_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                g, old, new = int(r["gameday_id"]), float(r["old_value"]), float(r["value"])
            except (KeyError, ValueError):
                continue
            last = [totals.get(r["player_id"], {}).get(k) for k in range(g - 3, g)]
            last = [x for x in last if x is not None]
            if len(last) < min_races:
                continue
            n += 1
            predicted = price_after(old, statistics.mean(last))
            if abs(predicted - new) < 1e-6:
                exact += 1
            else:
                misses.append({"player_id": r["player_id"], "gameday": g, "old": old, "real": new, "predicted": predicted})
    return {"records": n, "exact": exact, "share": exact / n if n else 0.0, "misses": misses}


def expected_next_change(price, last_points, outcomes):
    """Expected price change after the next race and the chance that the price goes up.
    last_points: points of the last two races (fewer if the player has played fewer),
    outcomes: possible points of the next race."""
    changes = []
    for x in outcomes:
        pts = list(last_points) + [x]
        changes.append(price_after(price, statistics.mean(pts)) - price)
    return statistics.mean(changes), sum(1 for c in changes if c > 1e-9) / len(changes)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--events", default="data/game/tidy/player_events.csv")
    v.add_argument("--prices", default="data/game/tidy/player_prices.csv")
    args = ap.parse_args(argv)
    res = verify(args.events, args.prices)
    print(f"{res['exact']} of {res['records']} price changes reproduced exactly ({res['share']:.1%})")
    for m in res["misses"][:10]:
        print(f"  player {m['player_id']} gameday {m['gameday']}: {m['old']} -> real {m['real']}, rule {m['predicted']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
