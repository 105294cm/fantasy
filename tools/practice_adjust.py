#!/usr/bin/env python3
"""Turn practice pace into adjustments for the lineup optimizer.

  python tools/practice_adjust.py --team data/practice/team_pace.csv \
      --baseline data/predictions/baseline_latest.csv \
      [--drivers data/practice/driver_pace.csv] --out data/predictions/adjustments_auto.json

For every team the practice rank (mean of the single lap rank and the long run rank) is compared with
the rank of its season form. A team that looks better in practice than its season form gets points
added, a team that looks worse gets points taken away:

  constructor delta = lam * rank shift * points per rank, capped at +-cap_constructor
  each driver delta = driver_share * constructor delta, capped at +-cap_driver

lam is small on purpose. In the one weekend that was checked (Qatar 2026) practice pace predicted about
as well as the season form but blending the two did not improve it, so practice is treated as a nudge.
With only practice 1 available the effect is halved. lam should be re-estimated when more weekends have
been compared (practice_backtest).
"""
import argparse
import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from practice_pace import compare_with_baseline, team_key  # noqa: E402

LAM = 0.25
CAP_CONSTRUCTOR = 8.0
CAP_DRIVER = 4.0
DRIVER_SHARE = 0.4
MIN_DELTA = 0.5


def points_per_rank(baseline_rows):
    form = sorted((float(r["form"]) for r in baseline_rows if r["type"] == "constructor"), reverse=True)
    return (form[0] - form[-1]) / (len(form) - 1) if len(form) > 1 else 0.0


def _clip(x, cap):
    return max(-cap, min(cap, x))


def sessions_in(driver_rows):
    seen = set()
    for r in driver_rows or []:
        for part in str(r.get("sessions", "")).split("+"):
            if part.strip():
                seen.add(part.strip())
    return len(seen)


def adjustments(team_rows, baseline_rows, driver_rows=None, lam=LAM, cap_constructor=CAP_CONSTRUCTOR,
                cap_driver=CAP_DRIVER, driver_share=DRIVER_SHARE):
    if team_rows and "rank_shift" not in team_rows[0]:
        team_rows = compare_with_baseline(
            [dict(r, best_rank=_num(r.get("best_rank")), long_run_rank=_num(r.get("long_run_rank")))
             for r in team_rows], baseline_rows)
    n_sessions = sessions_in(driver_rows)
    lam_eff = lam * (0.5 if n_sessions == 1 else 1.0)
    per_rank = points_per_rank(baseline_rows)
    constructors = {team_key(r["name"]): r["name"] for r in baseline_rows if r["type"] == "constructor"}
    drivers_by_team = {}
    for r in baseline_rows:
        if r["type"] == "driver":
            drivers_by_team.setdefault(team_key(r["team"]), []).append(r["name"])

    out = []
    for t in team_rows:
        shift = _num(t.get("rank_shift"))
        if shift is None:
            continue
        key = t.get("team_key") or team_key(t["team"])
        delta_c = _clip(lam_eff * shift * per_rank, cap_constructor)
        reason = (f"practice pace: season-form rank {t.get('form_rank')}, practice rank {t.get('practice_rank_avg')} "
                  f"(shift {shift:+}, {n_sessions or '?'} sessions)")
        if key in constructors and abs(delta_c) >= MIN_DELTA:
            out.append({"name": constructors[key], "delta": round(delta_c, 1), "reason": reason, "source": "practice"})
        delta_d = _clip(driver_share * delta_c, cap_driver)
        if abs(delta_d) >= MIN_DELTA:
            for name in drivers_by_team.get(key, []):
                out.append({"name": name, "delta": round(delta_d, 1), "reason": reason, "source": "practice"})
    return out


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _read(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--team", default="data/practice/team_pace.csv")
    ap.add_argument("--drivers", default="data/practice/driver_pace.csv")
    ap.add_argument("--baseline", default="data/predictions/baseline_latest.csv")
    ap.add_argument("--out", default="data/predictions/adjustments_auto.json")
    ap.add_argument("--lam", type=float, default=LAM)
    args = ap.parse_args(argv)

    drivers = _read(args.drivers) if os.path.exists(args.drivers) else None
    entries = adjustments(_read(args.team), _read(args.baseline), drivers, lam=args.lam)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=1)
    for e in entries:
        print(f"  {e['delta']:+5.1f}  {e['name']}   ({e['reason']})")
    print(f"{len(entries)} practice adjustments written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
