#!/usr/bin/env python3
"""Lineup optimizer for one race.

  python tools/lineup_optimizer.py --baseline data/predictions/baseline_gameday23.csv \
      --lineup config/my_lineup.json [--adjustments config/adjustments.json] [--top 6]

Looks at every legal lineup that changes at most `max_transfers` players, scores it with several
expected-point estimates and ranks the options by their average gain and by their worst-case gain.
One estimate alone is too noisy (a driver's weekend has a typical error of about 10 points), so a
transfer is only worth trusting when it gains under all of them.

lineup.json:
  {"drivers": [5 names], "constructors": [2 names], "budget": 134.4,
   "free_transfers": 2, "transfer_penalty": 10, "max_transfers": 3,
   "min_races": 8, "exclude": ["Name", ...]}

adjustments.json (optional, manual knowledge on top of the data: penalties, practice pace, news):
  [{"name": "Ferrari", "delta": -8, "reason": "slow long runs in practice"}, ...]
  The delta is added to every estimate of that player.

Boost: the 2x multiplier goes to the driver with the highest average estimate, changing it is free.
Standard library only.
"""
import argparse
import csv
import itertools
import json
import os
import statistics
import sys

MODELS = ("form", "season_mean", "last5", "blend")


def load_baseline(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_estimates(rows, adjustments=None):
    """{name: {model: expected points}} plus {name: (type, price, races)}."""
    adj = {}
    for a in adjustments or []:
        adj[a["name"]] = adj.get(a["name"], 0.0) + float(a["delta"])
    estimates, meta = {}, {}
    for r in rows:
        form, season, last5 = float(r["form"]), float(r["season_mean"]), float(r["last5"])
        d = adj.get(r["name"], 0.0)
        estimates[r["name"]] = {"form": form + d, "season_mean": season + d, "last5": last5 + d,
                                "blend": (form + season) / 2 + d}
        meta[r["name"]] = {"type": r["type"], "price": float(r["price"]), "races": int(r["races"]),
                           "source": r.get("source") or "season",
                           "team": (r.get("team") or "") if r["type"] == "driver" else r["name"]}
    return estimates, meta


def lineup_scores(drivers, constructors, estimates, boost):
    """Expected points of a lineup under every model, boost doubling one driver."""
    out = {}
    for m in MODELS:
        out[m] = (sum(estimates[x][m] for x in drivers) + estimates[boost][m]
                  + sum(estimates[x][m] for x in constructors))
    return out


# The gains are picked as the best of thousands of lineups and are overstated: on the user's 12 comparable races of 2026 the model's
# lineups were expected to score 30.3 points more than the user's and scored 4.5 (+-10.7) more; in 130 simulated transfers the
# expected and the real gain were unrelated (slope 0.28 +-0.81). Taken together about 0.2, very uncertain, 0.25 is shown as a cautious figure.
TRACK_RECORD_FACTOR = 0.25


class LineupError(ValueError):
    """The lineup holds a player that has no forecast: inactive, unknown, or a name that does not exist."""


def lineup_warnings(lineup, known_names, roster=None):
    """Plain sentences about the players of the lineup that cannot be trusted. roster: baseline_form.roster_notes."""
    names = list(lineup["drivers"]) + list(lineup["constructors"])
    inactive = {n["name"] for n in (roster or {}).get("inactive", [])}
    doubled = {n["name"]: n["entries"] for n in (roster or {}).get("duplicates", [])}
    out = []
    for n in names:
        if n in inactive:
            out.append(f"{n} is not active: he scores nothing and the game takes 15 points off a lineup that keeps him, replace him")
        elif n not in known_names:
            out.append(f"{n} has no forecast (a wrong name, or a player that is not on the active roster)")
        if n in doubled and n not in inactive:
            entries = ", ".join(f"{e['team']} ({'active' if e['active'] else 'inactive'})" for e in doubled[n])
            out.append(f"{n} exists twice in the game ({entries}): make sure the team holds the active one")
    return out


def default_min_races(meta):
    """Races a player must have played to be a candidate: 8 normally, but at the start of a season nobody has played 8,
    so it is the number of races of the player who has played the most."""
    return min(8, max((m["races"] for m in meta.values()), default=0))


def optimize(rows, lineup, adjustments=None, price_change=None, growth_value=0.0, roster=None):
    estimates, meta = build_estimates(rows, adjustments)
    warnings = lineup_warnings(lineup, set(meta), roster)
    cannot = [w for w in warnings if "not active" in w or "no forecast" in w]
    if cannot:
        raise LineupError("; ".join(cannot))
    cur_d, cur_c = list(lineup["drivers"]), list(lineup["constructors"])
    budget = float(lineup["budget"])
    free = int(lineup.get("free_transfers", 2))
    penalty = float(lineup.get("transfer_penalty", 10))
    max_t = int(lineup.get("max_transfers", 3))
    min_races = int(lineup.get("min_races", default_min_races(meta)))
    excluded = set(lineup.get("exclude", []))

    def eligible(name, kind):
        m = meta[name]
        return m["type"] == kind and name not in excluded and (m["races"] >= min_races or name in cur_d + cur_c)

    pool_d = [n for n in meta if eligible(n, "driver")]
    pool_c = [n for n in meta if eligible(n, "constructor")]
    mean_est = {n: statistics.mean(estimates[n][m] for m in MODELS) for n in estimates}

    def evaluate(d, c):
        boost = max(d, key=lambda x: mean_est[x])
        return lineup_scores(d, c, estimates, boost), boost

    base, base_boost = evaluate(cur_d, cur_c)
    cur_all = cur_d + cur_c
    # budget growth: a price that rises after the race stays in the budget, so the expected price change of the
    # players you hold is worth (growth_value points per million) in the races after this one
    price_change = price_change or {}

    def growth_gain(players):
        return (sum(price_change.get(x, 0.0) for x in players) - sum(price_change.get(x, 0.0) for x in cur_all)) * growth_value

    options = []
    for k in range(0, max_t + 1):
        for removed in itertools.combinations(cur_all, k):
            rd = [x for x in removed if x in cur_d]
            rc = [x for x in removed if x in cur_c]
            keep_d = [x for x in cur_d if x not in rd]
            keep_c = [x for x in cur_c if x not in rc]
            for add_d in itertools.combinations([x for x in pool_d if x not in cur_d], len(rd)):
                for add_c in itertools.combinations([x for x in pool_c if x not in cur_c], len(rc)):
                    d, c = keep_d + list(add_d), keep_c + list(add_c)
                    cost = sum(meta[x]["price"] for x in d + c)
                    if cost > budget + 1e-9:
                        continue
                    scores, boost = evaluate(d, c)
                    pen = penalty * max(0, k - free)
                    gains = {m: scores[m] - base[m] - pen for m in MODELS}
                    vals = list(gains.values())
                    extra = growth_gain(d + c)
                    options.append({
                        "transfers": k, "out": list(removed), "in": list(add_d) + list(add_c),
                        "cost": round(cost, 1), "cash_left": round(budget - cost, 1), "boost": boost,
                        "gain_by_model": {m: round(g, 1) for m, g in gains.items()},
                        "ep_mean_gain": round(statistics.mean(vals), 2), "ep_min_gain": round(min(vals), 2),
                        "growth_gain": round(extra, 2),
                        "mean_gain": round(statistics.mean(vals) + extra, 2), "min_gain": round(min(vals) + extra, 2),
                    })
    current_cost = sum(meta[x]["price"] for x in cur_all)
    return {
        "current": {"cost": round(current_cost, 1), "cash_left": round(budget - current_cost, 1),
                    "boost": base_boost, "expected_by_model": {m: round(v, 1) for m, v in base.items()}},
        "options": options,
        "warnings": warnings,
    }


def trim_options(options, top=25):
    """The full list has tens of thousands of lines. Keep the no-change option and the best ones."""
    keep = {}
    for key in (lambda o: (o["mean_gain"], o["min_gain"]), lambda o: (o["min_gain"], o["mean_gain"])):
        for o in sorted(options, key=key, reverse=True)[:top]:
            keep[(tuple(o["out"]), tuple(o["in"]))] = o
    for o in options:
        if o["transfers"] == 0:
            keep[(tuple(o["out"]), tuple(o["in"]))] = o
    return sorted(keep.values(), key=lambda o: (o["mean_gain"], o["min_gain"]), reverse=True)


def load_adjustments(paths):
    """Entries from every existing file, in order. Missing files are skipped."""
    entries = []
    for path in paths or []:
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                entries.extend(json.load(f))
    return entries


def write_summary(path, result, adjustments, lineup, top=5):
    cur = result["current"]
    opts = result["options"]
    lines = ["# 換人建議", ""]
    lines.append(f"目前陣容：車手 {', '.join(lineup['drivers'])}；車隊 {', '.join(lineup['constructors'])}")
    lines.append(f"總價 {cur['cost']}M，預算 {lineup['budget']}M，剩餘現金 {cur['cash_left']}M，"
                 f"免費換人 {lineup.get('free_transfers', 2)} 次，加倍給 **{cur['boost']}**")
    lines.append("")
    for title, key in (("平均增益最高", lambda o: (o["mean_gain"], o["min_gain"])),
                       ("最差情況增益最高（最穩）", lambda o: (o["min_gain"], o["mean_gain"]))):
        lines += [f"## {title}", "", "| 平均增益 | 最差增益 | 換人數 | 換出 | 換入 | 總價 | 加倍 |", "|---|---|---|---|---|---|---|"]
        for o in sorted(opts, key=key, reverse=True)[:top]:
            lines.append(f"| {o['mean_gain']:+.1f} | {o['min_gain']:+.1f} | {o['transfers']} | "
                         f"{', '.join(o['out']) or '-'} | {', '.join(o['in']) or '-'} | {o['cost']} | {o['boost']} |")
        lines.append("")
    lines.append("## 套用的調整")
    if adjustments:
        lines += [f"- {a['name']}: {a['delta']:+.1f}（{a.get('reason', '')}）" for a in adjustments]
    else:
        lines.append("- 沒有")
    for w in result.get("warnings", []):
        lines.insert(0, f"**警告：{w}**")
    lines += ["", "增益是相對於目前陣容、依四種預期得分估法計算。它是從上萬種組合裡挑出「預期最高」的，會被高估："
              f"在使用者的 12 站，模型預期多 30 分、實際只多 4.5 分（誤差 ±10.7）；保守可乘上 {TRACK_RECORD_FACTOR}（很不確定），小的增益分不出和運氣的差別。"]
    if result.get("growth_value"):
        lines.append(f"增益已包含預算增值（權重 0.5，證據偏弱）：預期價格變動 × 每 1M 團隊總值約值 {result['growth_value']:.1f} 分。整季模擬顯示它會穩定增加預算，但得分改善在誤差範圍內。")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def sprint_scale(price_json):
    """1 + the sprint ratio when the coming race is a sprint weekend, else 1 (the page does the same: its expected points
    include the sprint session; the baseline is for a normal weekend). Needs the last exported prediction file."""
    if not price_json or not os.path.exists(price_json):
        return 1.0
    with open(price_json, encoding="utf-8") as f:
        data = json.load(f)
    flags = (data.get("season") or {}).get("sprint_flags") or []
    ratio = (data.get("chips") or {}).get("sprint_ratio") or 0.0
    return 1.0 + float(ratio) if flags and flags[0] else 1.0


def apply_sprint_scale(rows, adjustments, scale):
    """Multiply the expected points (and the manual adjustments) by `scale`; returns new lists."""
    if scale == 1.0:
        return rows, adjustments
    out = []
    for r in rows:
        r = dict(r)
        for k in ("form", "season_mean", "last5"):
            r[k] = str(float(r[k]) * scale)
        out.append(r)
    return out, [dict(a, delta=float(a["delta"]) * scale) for a in adjustments]


def growth_inputs(price_json, rows, adjustments, lineup):
    """(expected price change by player name, points one extra million of team value is worth now), from the last
    exported prediction file (it has the expected price changes and the season information). Without them: no
    growth value."""
    if not price_json or not os.path.exists(price_json):
        return {}, 0.0
    with open(price_json, encoding="utf-8") as f:
        data = json.load(f)
    change = {p["name"]: p["price_next"]["expected_change"] for p in data.get("players", []) if p.get("price_next")}
    season = data.get("season")
    if not change or not season:
        return {}, 0.0
    import budget_model as bm
    est, meta = build_estimates(rows, adjustments)
    min_races = default_min_races(meta)
    drivers = {n: (meta[n]["price"], est[n]["blend"]) for n in meta if meta[n]["type"] == "driver" and meta[n]["races"] >= min_races}
    cons = {n: (meta[n]["price"], est[n]["blend"]) for n in meta if meta[n]["type"] == "constructor"}
    curve = bm.value_curve(drivers, cons)
    profile = {int(k): v for k, v in (data.get("budget") or {}).get("profile", {}).items()}
    budget = float(lineup["budget"])
    path = bm.growth_path(profile, season["current"], season["remaining"], budget)
    return change, bm.DEFAULT_WEIGHT * bm.growth_multiplier(curve, budget, season["remaining"], path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", default="data/predictions/baseline_gameday23.csv")
    ap.add_argument("--lineup", default="config/my_lineup.json")
    ap.add_argument("--adjustments", action="append",
                    help="adjustments file, can be given several times (manual, practice, penalties)")
    ap.add_argument("--summary", help="also write a readable markdown summary to this path")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--price-json", help="last web_predictions.json: adds the value of the expected price changes")
    ap.add_argument("--players", default="data/game/raw/players.json", help="the game's roster: warns about inactive and doubled players")
    ap.add_argument("--out", default="data/predictions/lineup_options.json")
    args = ap.parse_args(argv)

    with open(args.lineup, encoding="utf-8") as f:
        lineup = json.load(f)
    adjustments = load_adjustments(args.adjustments)
    rows = load_baseline(args.baseline)
    scale = sprint_scale(args.price_json)
    if scale != 1.0:
        print(f"sprint weekend: expected points x {scale:.3f}")
    rows, adjustments = apply_sprint_scale(rows, adjustments, scale)
    price_change, growth_value = growth_inputs(args.price_json, rows, adjustments, lineup)
    roster = None
    if args.players and os.path.exists(args.players):
        import baseline_form
        roster = baseline_form.roster_notes(args.players)
    try:
        result = optimize(rows, lineup, adjustments, price_change, growth_value, roster)
    except LineupError as e:
        print(f"LINEUP PROBLEM: {e}")
        return 2
    for w in result["warnings"]:
        print("WARNING:", w)
    result["growth_value"] = round(growth_value, 2)
    if args.summary:
        write_summary(args.summary, result, adjustments, lineup, args.top)
    full_options = result["options"]
    result = dict(result, options=trim_options(full_options), options_checked=len(full_options),
                  lineup=lineup, adjustments_applied=adjustments)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)

    cur = result["current"]
    print(f"current lineup: cost {cur['cost']}, cash left {cur['cash_left']}, boost {cur['boost']}, "
          f"expected {cur['expected_by_model']}")
    opts = result["options"]
    for title, key in (("BEST AVERAGE GAIN", lambda o: (o["mean_gain"], o["min_gain"])),
                       ("BEST WORST-CASE GAIN", lambda o: (o["min_gain"], o["mean_gain"]))):
        print(f"\n{title}")
        for o in sorted(opts, key=key, reverse=True)[:args.top]:
            print(f"  mean {o['mean_gain']:+5.1f} min {o['min_gain']:+5.1f} transfers {o['transfers']} "
                  f"cost {o['cost']:5.1f} out {o['out']} in {o['in']} boost {o['boost']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
