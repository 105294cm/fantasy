#!/usr/bin/env python3
"""Write the file the public web page reads: expected points per player for the next race.

  python tools/export_web.py --baseline data/predictions/baseline_latest.csv \
      --adjustments config/adjustments.json \
      --adjustments data/predictions/adjustments_auto.json \
      --adjustments data/predictions/adjustments_penalties.json \
      --out data/predictions/web_predictions.json

Everything in the file is shared and public: the baseline form, the practice adjustments, the
grid penalty adjustments and the manual adjustments of the site owner. Personal things (a lineup,
a budget, free transfers) never go in here, every visitor keeps those in the page.

Each player has four estimates of the expected points of one race weekend (qualifying + race):
form (recency weighted), season_mean, last5 and blend. The page ranks transfers by how they do under
all of them, see lineup_optimizer.py for the same logic.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from lineup_optimizer import MODELS, build_estimates, load_adjustments, load_baseline  # noqa: E402


def export(baseline_rows, adjustments=None, note="", risk=None):
    estimates, meta = build_estimates(baseline_rows, adjustments)
    totals = {}
    for a in adjustments or []:
        totals[a["name"]] = totals.get(a["name"], 0.0) + float(a["delta"])
    players = []
    for name, ep in estimates.items():
        players.append({
            "name": name,
            "type": meta[name]["type"],
            "price": meta[name]["price"],
            "races": meta[name]["races"],
            "ep": {m: round(ep[m], 2) for m in MODELS},
            "adjustment": round(totals.get(name, 0.0), 2),
        })
    players.sort(key=lambda p: (p["type"], -p["ep"]["blend"]))
    payload = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "models": list(MODELS),
        "note": note,
        "players": players,
        "adjustments": [{"name": a["name"], "delta": a["delta"], "reason": a.get("reason", ""),
                         "source": a.get("source", "manual")} for a in adjustments or []],
    }
    if risk:
        payload["risk"] = risk
    return payload


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", default="data/predictions/baseline_latest.csv")
    ap.add_argument("--adjustments", action="append")
    ap.add_argument("--out", default="data/predictions/web_predictions.json")
    ap.add_argument("--events", help="player_events.csv, adds the error data for the browser Monte Carlo")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--note", default="Prediction for the next race. Expected points have a typical error of about 10 points per driver weekend.")
    args = ap.parse_args(argv)
    rows = load_baseline(args.baseline)
    risk = None
    if args.events and os.path.exists(args.events):
        import montecarlo
        risk = montecarlo.export_risk(montecarlo.build_history(args.events, args.players), rows)
    payload = export(rows, load_adjustments(args.adjustments), args.note, risk)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"{len(payload['players'])} players, {len(payload['adjustments'])} adjustments"
          + (f", error data of {len(risk['weekends'])} weekends" if risk else "") + f" written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
