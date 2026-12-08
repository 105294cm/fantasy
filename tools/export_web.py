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

MIN_WEEKENDS_FOR_RISK = 5

sys.path.insert(0, os.path.dirname(__file__))
from lineup_optimizer import MODELS, build_estimates, load_adjustments, load_baseline  # noqa: E402


def export(baseline_rows, adjustments=None, note="", risk=None, chips=None, season=None, budget=None, roster=None):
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
            "source": meta[name].get("source", "season"),
            "team": meta[name].get("team", ""),          # the page colours the players by team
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
    if chips:
        payload["chips"] = chips
    if season:
        payload["season"] = season
    if budget:
        payload["budget"] = budget
    if roster:
        payload["roster"] = roster
    return payload


def season_info(schedule_path):
    """What the page needs to plan chips: how many gamedays, the next one, the sprint weekends, the lock time."""
    with open(schedule_path, encoding="utf-8") as f:
        fixtures = json.load(f)["Data"]["fixtures"]
    by_g = {}
    for fx in fixtures:
        by_g.setdefault(int(fx["GamedayId"]), []).append(fx)
    gamedays = sorted(by_g)
    unfinished = [g for g in gamedays if any(int(x.get("GDStatus", 0)) != 4 for x in by_g[g])]
    current = unfinished[0] if unfinished else gamedays[-1]
    sprint = [g for g in gamedays if any(x["SessionType"] == "Sprint Qualifying" for x in by_g[g])]
    remaining = [g for g in gamedays if g >= current]
    first = min(by_g[current], key=lambda x: x["SessionStartDateISO8601"])
    calendar = []
    for g in remaining:
        opening = min(by_g[g], key=lambda x: x["SessionStartDateISO8601"])
        calendar.append({"gameday": g, "meeting": opening.get("MeetingName", ""), "sprint": g in sprint,
                         "lock": opening["SessionStartDateISO8601"]})
    # The season is named after the year its first session starts, so it does not change when the calendar year does
    # (the last race is in December, and the page keeps using this schedule until the next one is published).
    year = int(min(x["SessionStartDateISO8601"] for x in fixtures)[:4])
    return {"year": year, "gamedays": len(gamedays), "current": current, "remaining": len(remaining),
            "sprint_gamedays": sprint, "sprint_flags": [g in sprint for g in remaining],
            "lock": first["SessionStartDateISO8601"], "meeting": first.get("MeetingName", ""),
            "calendar": calendar}


def price_block(baseline_rows, payload_players, events_csv, h=None, sprint_ratio=0.0, sprint_next=False):
    """{name: {"expected_change", "p_up"}}: what the game's price rule is expected to do to each player's price after
    the next race, from his last two races and the spread of his own past errors."""
    import price_model
    totals = price_model.gameday_totals(events_csv)
    last_g = max((g for by in totals.values() for g in by), default=0)
    pid = {r["name"]: r["player_id"] for r in baseline_rows}
    scale = 1.0 + (sprint_ratio if sprint_next else 0.0)
    out = {}
    for pl in payload_players:
        p = pid.get(pl["name"])
        if p is None:
            continue
        ep = pl["ep"]["blend"]
        outcomes = [ep]
        if h is not None and p in h.w_by_player:
            ws = h.w_by_player[p]
            outcomes = [ep + h.sd[p] * (w - h.wmean[p]) for w in ws]
        outcomes = [x * scale for x in outcomes]
        last = [totals.get(p, {}).get(g) for g in (last_g - 1, last_g)]
        last = [x for x in last if x is not None]
        change, p_up = price_model.expected_next_change(pl["price"], last, outcomes)
        out[pl["name"]] = {"expected_change": round(change, 2), "p_up": round(p_up, 2)}
    return out


def actual_block(rows, payload_players, events_csv):
    """{name: {"gameday": points}}: what every player really scored in each race of the season (sprint included), so the page
    can work out the real points of the lineups the user confirmed."""
    import price_model
    totals = price_model.gameday_totals(events_csv)
    pid = {r["name"]: r["player_id"] for r in rows}
    out = {}
    for pl in payload_players:
        by = totals.get(pid.get(pl["name"]), {})
        if by:
            out[pl["name"]] = {str(g): round(v, 1) for g, v in sorted(by.items())}
    return out


def actual_parts_block(rows, payload_players, events_csv):
    """{name: {"positive": {gameday: points}, "race": {gameday: points}}}: the points without any deduction (No Negative) and the
    points of the race session alone (Final Fix: the player who comes in scores the race only), so the page can follow the chip rules."""
    import my_season
    _, positive, race = my_season.item_tables(events_csv)
    pid = {r["name"]: r["player_id"] for r in rows}
    out = {}
    for pl in payload_players:
        key = pid.get(pl["name"])
        pos = {str(g): round(v, 1) for (k, g), v in sorted(positive.items()) if k == key}
        rc = {str(g): round(v, 1) for (k, g), v in sorted(race.items()) if k == key}
        if pos or rc:
            out[pl["name"]] = {"positive": pos, "race": rc}
    return out


def budget_block(events_csv, players_json, prices_csv):
    """How the budget grows for a well managed team that holds the best expected-points lineup through the price
    changes, by race number (used as the growth path at the start of a season)."""
    import budget_model
    if not prices_csv or not os.path.exists(prices_csv):
        return None
    profile = budget_model.policy_profile(events_csv, players_json, prices_csv)
    return {"start": 100.0, "profile": {str(g): v for g, v in sorted(profile.items())}} if profile else None


def chips_block(events_csv, players_json, budget=120.0, prices_csv=None, neg_scale=1.0):
    """The gains the chips would have had in the weekends already played, for the typical lineup."""
    import chips
    import backtest
    prices = backtest.load_prices(prices_csv) if prices_csv and os.path.exists(prices_csv) else None
    history, h = chips.history_gains(events_csv, players_json, budget=budget, prices=prices, neg_scale=neg_scale)
    curve = chips.limitless_curve(events_csv, players_json, prices=prices)
    pts = sorted((b, g) for b, g in curve.items() if g is not None)
    return {
        "budget": budget, "sprint_ratio": round(h.sprint_ratio, 3),
        "history": {c: [round(x, 2) for x in v] for c, v in history.items()},
        "base": {c: round(sum(v) / len(v), 2) if v else 0.0 for c, v in history.items()},
        "limitless_curve": {"budgets": [b for b, _ in pts], "gains": [round(g, 2) for _, g in pts]},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", default="data/predictions/baseline_latest.csv")
    ap.add_argument("--adjustments", action="append")
    ap.add_argument("--out", default="data/predictions/web_predictions.json")
    ap.add_argument("--events", help="player_events.csv, adds the error data for the browser Monte Carlo")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--schedule", help="game schedule feed (data/game/raw/schedule.json), adds the season information")
    ap.add_argument("--prices", help="player_prices.csv, makes the chip history use the real prices")
    ap.add_argument("--history-config", default="config/history_sources.json",
                    help="earlier seasons: their deductions set the deduction scale (see montecarlo.deduction_scale)")
    ap.add_argument("--chip-budget", type=float, default=120.0, help="budget of the typical lineup in the chip history")
    ap.add_argument("--note", default="Prediction for the next race. Expected points have a typical error of about 10 points per driver weekend.")
    args = ap.parse_args(argv)
    rows = load_baseline(args.baseline)
    previous = {}
    if os.path.exists(args.out):
        try:
            with open(args.out, encoding="utf-8") as f:
                previous = json.load(f)
        except (OSError, ValueError):
            previous = {}
    risk = chips = h = None
    if args.events and os.path.exists(args.events):
        import montecarlo
        h = montecarlo.build_history(args.events, args.players)
        races_played = len({g for by in __import__("baseline_form").weekend_points(args.events).values() for g in by})
        spread_factor = montecarlo.early_spread_factor(races_played)
        import history_events
        priors = [montecarlo.deduction_levels(p) for p in history_events.load_sources(args.history_config)["deduction_history"]
                  if os.path.exists(p)]
        neg_scale = montecarlo.deduction_scale(montecarlo.deduction_levels(args.events), priors, races_played)
        # at the start of a season there are too few weekends to measure the errors: keep the last good ones
        if len(h.weekends) >= MIN_WEEKENDS_FOR_RISK:
            risk = montecarlo.export_risk(h, rows, spread_factor=spread_factor, neg_scale=neg_scale)
            chips = chips_block(args.events, args.players, args.chip_budget, args.prices, neg_scale)
            if not any(chips["history"].values()):
                chips = None
        if risk is None and previous.get("risk"):
            risk = dict(previous["risk"], carried_over=True, spread_factor=round(spread_factor, 4))
        if chips is None and previous.get("chips"):
            chips = dict(previous["chips"], carried_over=True)
    season = season_info(args.schedule) if args.schedule and os.path.exists(args.schedule) else None
    budget = None
    if args.events and os.path.exists(args.events):
        budget = budget_block(args.events, args.players, args.prices) or previous.get("budget")
    roster = None
    if args.players and os.path.exists(args.players):
        import baseline_form
        roster = baseline_form.roster_notes(args.players)
    payload = export(rows, load_adjustments(args.adjustments), args.note, risk, chips, season, budget, roster)
    if args.events and os.path.exists(args.events):
        sprint_next = bool(season and season["sprint_flags"] and season["sprint_flags"][0])
        ratio = (chips or {}).get("sprint_ratio", 0.0)
        for name, pn in price_block(rows, payload["players"], args.events, h, ratio, sprint_next).items():
            for pl in payload["players"]:
                if pl["name"] == name:
                    pl["price_next"] = pn
        for name, by in actual_block(rows, payload["players"], args.events).items():
            for pl in payload["players"]:
                if pl["name"] == name:
                    pl["actual"] = by
        for name, parts in actual_parts_block(rows, payload["players"], args.events).items():
            for pl in payload["players"]:
                if pl["name"] == name:
                    pl["actual_pos"] = parts["positive"]
                    pl["actual_race"] = parts["race"]
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"{len(payload['players'])} players, {len(payload['adjustments'])} adjustments"
          + (f", error data of {len(risk['weekends'])} weekends" if risk else "")
          + (", chip history" if chips else "") + (f", season info (gameday {season['current']} of {season['gamedays']})" if season else "")
          + f" written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
