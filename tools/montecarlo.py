#!/usr/bin/env python3
"""Monte Carlo on the real prediction errors of this season.

  python tools/montecarlo.py options --baseline data/predictions/baseline_latest.csv \
      --lineup config/my_lineup.json --events data/game/tidy/player_events.csv \
      --players data/game/raw/players.json [--adjustments ...] [--n 20000] [--out data/predictions/risk.json]

Question it answers: for a transfer option, how often does it beat the current lineup, and by how
much, once the luck of a race weekend is included? The expected points alone cannot say that.

Method (all errors come from the weekends already played, nothing is assumed to be normal):
  1. For every weekend from `start` on, predict each player with the blend estimate using only the
     earlier weekends, residual = actual - prediction.
  2. Residuals are divided by the player's own spread (a Verstappen weekend is far more volatile than an
     Ocon weekend), shrunk towards the spread of the same type of player. These are the z values.
  3. The z values of a weekend are split into a field-wide part c (the mean z of all players that weekend:
     a chaotic race lifts or sinks everybody) and a rest w. One simulated weekend draws one historical c for
     the whole field, scaled by `lam`, and for every team (two drivers and the constructor) a historical
     weekend whose w values are taken for all three together, so teammate and constructor dependence is kept
     exactly as it happened. Teams draw independently of each other, so there are far more possible
     weekends than the ones that were played. `lam` is calibrated so that the spread of the field total
     matches the real weekends.
  4. outcome = expected points + spread * z (z centred so the simulated mean equals the expected points).
  5. The 2x boost doubles the outcome of the boost driver of that lineup. All lineups are scored on the
     same draws, so the comparison between two lineups is paired.

Limits: only the weekends of one season (the error pattern of 15 to 22 weekends), no weather or track
information, and a player who was missing in a drawn weekend gets a random draw from his own history.
Standard library only.
"""
import argparse
import csv
import json
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402
from practice_pace import team_key  # noqa: E402

SHRINK_K = 8          # a player's spread counts like this many weekends of the type's average spread
MIN_HISTORY = 3
LAM_GRID = (0.0, 0.25, 0.4, 0.5, 0.6, 0.7, 0.85, 1.0)


class History:
    def __init__(self):
        self.skill = {}          # player_id -> 1 driver, 2 constructor
        self.resid = {}          # (player_id, gameday) -> actual - prediction
        self.sd = {}             # player_id -> spread of the residuals
        self.z = {}              # (player_id, gameday) -> standardized residual
        self.z_by_player = {}
        self.z_pool = []
        self.weekends = []
        self.zbar = 0.0
        self.zmean = {}          # player_id -> mean z, removed so the simulated mean equals the expected points
        self.c = {}              # gameday -> field-wide part (mean z of all players that weekend)
        self.w = {}              # (player_id, gameday) -> z minus the field-wide part
        self.w_by_player = {}
        self.w_pool = []
        self.wmean = {}          # player_id -> mean of w, removed so the simulated mean is exactly the expected points
        self.neg = {}            # (player_id, gameday) -> sum of the deduction items of that weekend (qualifying + race), <= 0
        self.race = {}           # player_id -> {gameday: race session points}
        self.sprint_ratio = 0.0  # sprint session points as a share of the expected qualifying + race points (sprint_uplift)
        self.spread_factor = 1.0  # widening of every spread early in a season (early_spread_factor)
        self.neg_scale = 1.0      # scale of the deduction items, see deduction_scale


RELEVANT_EXPECTED_POINTS = 12.0


def sprint_uplift(series, skill):
    """How much the sprint session adds, as a share of the expected qualifying + race points, for the drivers a team
    really holds (expected 12 points or more, expectation from the earlier weekends only, as everywhere else).
    The sprint session is extra points on top of the weekend, that part is measured. In 2026 the qualifying and
    race points of the sprint weekends were also lower than expected (by -3.9 +- 3.0 points for these drivers,
    not significant, and three of the six sprint weekends are among the first five races, when the strong teams
    were still below their later level), that part is NOT included, so this is the optimistic end: if the dip is
    real the net uplift is nearer 0.1."""
    sprint_weekends = {g for by_g in series["Sprint Qualifying"].values() for g in by_g}
    num = den = 0.0
    for pid, race in series["Race"].items():
        if skill.get(pid) != 1:
            continue
        qr = {g: v + series["Qualifying"].get(pid, {}).get(g, 0.0) for g, v in race.items()}
        for g in sprint_weekends:
            if g not in qr:
                continue
            earlier = {k: v for k, v in qr.items() if k < g}
            if len(earlier) < MIN_HISTORY:
                continue
            st_ = bf.form_stats(earlier)
            expected = (st_["form"] + st_["season_mean"]) / 2
            if expected < RELEVANT_EXPECTED_POINTS:
                continue
            num += series["Sprint Qualifying"].get(pid, {}).get(g, 0.0)
            den += expected
    return num / den if den else 0.0


def read_sessions(events_csv):
    """Per session totals, the deduction items of qualifying and race, and the sprint uplift."""
    series = {"Qualifying": {}, "Race": {}, "Sprint Qualifying": {}}
    neg, skill = {}, {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            pid, g, sess, ev = r["player_id"], int(r["gameday_id"]), r["session_type"], r["event"]
            skill[pid] = int(r["skill"])
            if sess not in series:
                continue
            v = float(r["value"])
            if ev == "Total":
                series[sess].setdefault(pid, {})[g] = v
            elif v < 0 and sess in ("Qualifying", "Race"):
                neg[(pid, g)] = neg.get((pid, g), 0.0) + v
    return series, neg, sprint_uplift(series, skill)


def build_history(events_csv, players_json=None, start=8):
    pts = bf.weekend_points(events_csv)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    h = History()
    h.skill = skill
    for pid, by_g in pts.items():
        for g in sorted(by_g):
            if g < start:
                continue
            earlier = {k: v for k, v in by_g.items() if k < g}
            if len(earlier) < MIN_HISTORY:
                continue
            s = bf.form_stats(earlier)
            h.resid[(pid, g)] = by_g[g] - (s["form"] + s["season_mean"]) / 2
    by_player = {}
    for (pid, g), v in h.resid.items():
        by_player.setdefault(pid, []).append(v)
    type_var = {}
    for kind in (1, 2):
        vals = [v for pid, vs in by_player.items() if skill.get(pid) == kind for v in vs]
        type_var[kind] = statistics.pvariance(vals) if len(vals) > 1 else 1.0
    for pid, vs in by_player.items():
        n = len(vs)
        own = statistics.pvariance(vs) if n > 1 else type_var[skill.get(pid, 1)]
        var = (n * own + SHRINK_K * type_var[skill.get(pid, 1)]) / (n + SHRINK_K)
        h.sd[pid] = math.sqrt(max(var, 1e-6))
    for (pid, g), v in h.resid.items():
        z = v / h.sd[pid]
        h.z[(pid, g)] = z
        h.z_by_player.setdefault(pid, []).append(z)
        h.z_pool.append(z)
    h.weekends = sorted({g for _, g in h.resid})
    h.zbar = statistics.mean(h.z_pool) if h.z_pool else 0.0
    h.zmean = {pid: statistics.mean(zs) for pid, zs in h.z_by_player.items()}
    by_g = {}
    for (pid, g), z in h.z.items():
        by_g.setdefault(g, []).append(z)
    c_raw = {g: (statistics.mean(zs) if len(zs) >= 5 else 0.0) for g, zs in by_g.items()}
    c_bar = statistics.mean(c_raw.values()) if c_raw else 0.0
    h.c = {g: v - c_bar for g, v in c_raw.items()}                 # field-wide shock, mean zero
    for (pid, g), z in h.z.items():
        w = z - c_raw[g]
        h.w[(pid, g)] = w
        h.w_by_player.setdefault(pid, []).append(w)
        h.w_pool.append(w)
    h.wmean = {pid: statistics.mean(ws) for pid, ws in h.w_by_player.items()}
    h.type_sd = {k: math.sqrt(v) for k, v in type_var.items()}
    series, h.neg, h.sprint_ratio = read_sessions(events_csv)
    h.race = series["Race"]
    return h


def sd_of(h, pid):
    """Spread of a player, falls back to the average of his type for players without history."""
    if pid in h.sd:
        return h.sd[pid] * h.spread_factor
    return h.type_sd.get(h.skill.get(pid, 1), 10.0) * h.spread_factor


def teams_from_baseline(baseline_rows):
    """[[constructor_pid, driver_pid, driver_pid], ...] grouped by team name."""
    cons = {team_key(r["name"]): r["player_id"] for r in baseline_rows if r["type"] == "constructor"}
    groups = {k: [v] for k, v in cons.items()}
    loose = []
    for r in baseline_rows:
        if r["type"] != "driver":
            continue
        k = team_key(r["team"])
        if k in groups:
            groups[k].append(r["player_id"])
        else:
            loose.append([r["player_id"]])
    return list(groups.values()) + loose


def simulate(h, ep, teams, lineups, n=20000, lam=1.0, seed=1):
    """ep: {player_id: expected points}. lineups: {name: {"players": [ids], "boost": id}}.
    Returns {name: [total per simulation]}."""
    rng = random.Random(seed)
    weekends = h.weekends
    totals = {name: [0.0] * n for name in lineups}
    members = [p for team in teams for p in team]
    spread = {p: sd_of(h, p) for p in members}
    for i in range(n):
        common = lam * h.c[rng.choice(weekends)]
        outcome = {}
        for team in teams:
            g = rng.choice(weekends)
            for p in team:
                w = h.w.get((p, g))
                if w is None:
                    pool = h.w_by_player.get(p)
                    w = rng.choice(pool) if pool else rng.choice(h.w_pool)
                # a player's own average error is treated as noise (recent form has no predictive power
                # in the backtest), so the simulated mean is exactly the expected points
                outcome[p] = ep[p] + spread[p] * (common + w - h.wmean.get(p, 0.0))
        for name, lu in lineups.items():
            t = sum(outcome[p] for p in lu["players"])
            if lu.get("boost") is not None:
                t += outcome[lu["boost"]]
            totals[name][i] = t
    return totals


def field_ratio(h, driver_teams, lam, n=3000, seed=3):
    """Spread of the field total divided by the spread if every driver were independent.
    driver_teams: [[driver ids of one team], ...]"""
    drivers = [p for team in driver_teams for p in team]
    ep = {p: 0.0 for p in drivers}
    totals = simulate(h, ep, driver_teams, {"all": {"players": drivers}}, n=n, lam=lam, seed=seed)["all"]
    independent = math.sqrt(sum(sd_of(h, p) ** 2 for p in drivers))
    return statistics.pstdev(totals) / independent


def observed_ratio(h, driver_ids):
    """The same ratio on the real weekends (only players that raced that weekend)."""
    by_g = {}
    for (pid, g), v in h.resid.items():
        if pid in driver_ids:
            by_g.setdefault(g, []).append((pid, v))
    totals = [sum(v for _, v in xs) for xs in by_g.values() if len(xs) >= 10]
    indep = [math.sqrt(sum(sd_of(h, p) ** 2 for p, _ in xs)) for xs in by_g.values() if len(xs) >= 10]
    if len(totals) < 5:
        return 1.0
    return statistics.pstdev(totals) / statistics.mean(indep)


def calibrate_lam(h, driver_teams, n=3000):
    """The shock scale whose simulated field spread is closest to the real one. Returns (lam, observed, table)."""
    drivers = {p for team in driver_teams for p in team}
    target = observed_ratio(h, drivers)
    table = {lam: field_ratio(h, driver_teams, lam, n=n) for lam in LAM_GRID}
    best = min(LAM_GRID, key=lambda lam: abs(table[lam] - target))
    return best, target, table


def summarize(totals):
    xs = sorted(totals)
    n = len(xs)
    pct = lambda p: xs[min(n - 1, int(p * n))]
    return {"mean": round(statistics.mean(xs), 1), "sd": round(statistics.pstdev(xs), 1),
            "p5": round(pct(0.05), 1), "p50": round(pct(0.5), 1), "p95": round(pct(0.95), 1)}


def compare(base_totals, other_totals):
    d = sorted(o - b for o, b in zip(other_totals, base_totals))
    n = len(d)
    return {
        "mean_diff": round(statistics.mean(d), 2),
        "p_better": round(sum(1 for x in d if x > 0) / n, 3),
        "p_better_by_5": round(sum(1 for x in d if x > 5) / n, 3),
        "p_worse_by_5": round(sum(1 for x in d if x < -5) / n, 3),
        "diff_p5": round(d[int(0.05 * n)], 1), "diff_p95": round(d[min(n - 1, int(0.95 * n))], 1),
    }


def run(baseline_rows, lineup, events_csv, players_json, adjustments, n=20000, top=3, start=8):
    import lineup_optimizer as lo
    estimates, _ = lo.build_estimates(baseline_rows, adjustments)
    pid = {r["name"]: r["player_id"] for r in baseline_rows}
    ep = {pid[name]: e["blend"] for name, e in estimates.items()}
    constructor_names = {r["name"] for r in baseline_rows if r["type"] == "constructor"}
    options = lo.optimize(baseline_rows, lineup, adjustments)["options"]

    picks = {"no change": next(o for o in options if o["transfers"] == 0)}
    for label, key in (("mean", lambda o: (o["mean_gain"], o["min_gain"])), ("safe", lambda o: (o["min_gain"], o["mean_gain"]))):
        ranked = [o for o in sorted(options, key=key, reverse=True) if o["transfers"] > 0][:top]
        for i, o in enumerate(ranked, start=1):
            picks[f"{label} #{i}"] = o

    h = build_history(events_csv, players_json, start=start)
    teams = teams_from_baseline(baseline_rows)
    driver_teams = [[p for p in team[1:] if p in h.sd] for team in teams if len(team) > 1]
    driver_teams = [t for t in driver_teams if t]
    lam, target, table = calibrate_lam(h, driver_teams)

    lineups = {}
    for label, opt in picks.items():
        out = set(opt["out"])
        cons = [x for x in lineup["constructors"] if x not in out] + [x for x in opt["in"] if x in constructor_names]
        drvs = [x for x in lineup["drivers"] if x not in out] + [x for x in opt["in"] if x not in constructor_names]
        lineups[label] = {"players": [pid[x] for x in cons + drvs], "boost": pid[opt["boost"]]}
    totals = simulate(h, ep, teams, lineups, n=n, lam=lam)

    report = {"simulations": n, "lam": lam, "field_ratio_observed": round(target, 3),
              "field_ratio_by_lam": {str(k): round(v, 3) for k, v in table.items()},
              "weekends_used": len(h.weekends), "lineups": {}}
    for label, opt in picks.items():
        row = {"names": {"in": opt["in"], "out": opt["out"], "boost": opt["boost"], "transfers": opt["transfers"],
                         "mean_gain": opt["mean_gain"], "min_gain": opt["min_gain"]},
               "totals": summarize(totals[label])}
        if label != "no change":
            row["vs_current"] = compare(totals["no change"], totals[label])
        report["lineups"][label] = row
    return report


def early_spread_factor(races_played, widen=0.15, over=8):
    """Widen every spread a little at the start of a season, back to 1 after `over` races. Checked on 2023-2025 and 2026:
    forecast errors early in a season were not larger on average (ratio to the late season 0.64, 0.93, 1.10, 1.44),
    only the first year of new regulations was clearly harder, so this is a small insurance, not a correction."""
    return 1.0 + widen * max(0.0, (over - races_played) / over)


def deduction_levels(events_csv):
    """Mean deduction items (negative points of qualifying and race) per player and weekend: {1: drivers, 2: constructors}."""
    series, neg, _ = read_sessions(events_csv)
    skill = {}
    with open(events_csv, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    acc = {1: [0.0, 0], 2: [0.0, 0]}
    for pid, by_g in series["Race"].items():
        kind = skill.get(pid)
        if kind not in acc:
            continue
        for g in by_g:
            acc[kind][0] += neg.get((pid, g), 0.0)
            acc[kind][1] += 1
    return {k: (v[0] / v[1] if v[1] else 0.0) for k, v in acc.items()}


def deduction_scale(current, priors, races_played, prior_weight=22.0, slots=(6, 2)):
    """How much to scale this season's deduction items so that earlier seasons count too. The deductions of 2026 were
    25-30% heavier than in 2023-2025 (new regulations, more retirements), the No Negative chip would be overvalued if a
    season like that were assumed to repeat. current / priors are deduction_levels; the earlier seasons count like one
    season of `prior_weight` races. slots: the 6 driver slots (5 drivers and the boost) and 2 constructors of a lineup.
    Returns 1.0 when there is nothing to compare with."""
    if not priors or races_played <= 0 or not (current.get(1) and current.get(2)):
        return 1.0
    prior = {k: statistics.mean(p[k] for p in priors) for k in (1, 2)}
    blended = {k: (races_played * current[k] + prior_weight * prior[k]) / (races_played + prior_weight) for k in (1, 2)}
    den = slots[0] * current[1] + slots[1] * current[2]
    return (slots[0] * blended[1] + slots[1] * blended[2]) / den if den else 1.0


def export_risk(h, baseline_rows, n_calibrate=3000, spread_factor=1.0, neg_scale=1.0):
    """The error data the web page needs to run the same simulation in the browser.
    Small (a few hundred numbers) and public: it contains no lineup or any personal data."""
    teams = teams_from_baseline(baseline_rows)
    driver_teams = [t for t in ([p for p in team[1:] if p in h.sd] for team in teams if len(team) > 1) if t]
    lam, target, _ = calibrate_lam(h, driver_teams, n=n_calibrate)
    by_pid = {r["player_id"]: r for r in baseline_rows}
    players = {}
    for pid, r in by_pid.items():
        if pid not in h.w_by_player:
            continue
        entry = {
            "type": r["type"], "sd": round(h.sd[pid], 4), "wmean": round(h.wmean[pid], 4),
            "w": [round(h.w[(pid, g)], 4) if (pid, g) in h.w else None for g in h.weekends],
            "neg": [round(h.neg.get((pid, g), 0.0), 2) if (pid, g) in h.w else None for g in h.weekends],
        }
        race = h.race.get(pid)
        if race:
            st_ = bf.form_stats(race)
            entry["ep_race"] = round((st_["form"] + st_["season_mean"]) / 2, 2)
        players[r["name"]] = entry
    names = lambda team: [[by_pid[p]["name"], by_pid[p]["type"]] for p in team if p in by_pid]
    return {
        "lam": lam, "field_ratio_observed": round(target, 3), "weekends": h.weekends,
        "c": [round(h.c[g], 4) for g in h.weekends], "players": players,
        "teams": [names(t) for t in teams if len(names(t)) > 0],
        "type_sd": {"driver": round(h.type_sd.get(1, 10.0), 4), "constructor": round(h.type_sd.get(2, 15.0), 4)},
        "sprint_ratio": round(h.sprint_ratio, 3),
        "spread_factor": round(spread_factor, 4), "neg_scale": round(neg_scale, 4),
    }


def markdown(report):
    """A short readable table for the run summary page."""
    lines = ["## 風險評估（蒙地卡羅）", "",
             f"用今年 {report['weekends_used']} 站的真實預測誤差模擬 {report['simulations']} 次；"
             "每個方案和目前陣容用同一組隨機結果比較。", "",
             "| 方案 | 換出 → 換入 | 平均差 | 贏過目前陣容 | 贏 5 分以上 | 輸 5 分以上 | 差距 5%~95% |",
             "|---|---|---|---|---|---|---|"]
    for label, row in report["lineups"].items():
        if "vs_current" not in row:
            continue
        v, n = row["vs_current"], row["names"]
        lines.append(f"| {label} | {', '.join(n['out'])} → {', '.join(n['in'])} | {v['mean_diff']:+.1f} | {v['p_better']:.0%} | "
                     f"{v['p_better_by_5']:.0%} | {v['p_worse_by_5']:.0%} | {v['diff_p5']:+.0f} ~ {v['diff_p95']:+.0f} |")
    cur = report["lineups"]["no change"]["totals"]
    lines += ["", f"目前陣容單站總分：平均 {cur['mean']}，標準差 {cur['sd']}，90% 區間 {cur['p5']} ~ {cur['p95']}。",
              "平均差是期望值；「贏過」只有五成多代表換人只是小優勢，賽季累積才有意義。"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("options")
    o.add_argument("--baseline", default="data/predictions/baseline_latest.csv")
    o.add_argument("--lineup", default="config/my_lineup.json")
    o.add_argument("--events", default="data/game/tidy/player_events.csv")
    o.add_argument("--players", default="data/game/raw/players.json")
    o.add_argument("--adjustments", action="append")
    o.add_argument("--n", type=int, default=20000)
    o.add_argument("--top", type=int, default=3)
    o.add_argument("--out", default="data/predictions/risk.json")
    o.add_argument("--md", help="also write a readable markdown summary to this path")
    args = ap.parse_args(argv)

    import lineup_optimizer as lo
    with open(args.lineup, encoding="utf-8") as f:
        lineup = json.load(f)
    report = run(lo.load_baseline(args.baseline), lineup, args.events, args.players,
                 lo.load_adjustments(args.adjustments), n=args.n, top=args.top)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    if args.md:
        os.makedirs(os.path.dirname(args.md) or ".", exist_ok=True)
        with open(args.md, "w", encoding="utf-8") as f:
            f.write(markdown(report))
    print(f"{report['simulations']} simulations, {report['weekends_used']} weekends of errors, common shock scale lam={report['lam']}")
    for label, row in report["lineups"].items():
        t = row["totals"]
        line = f"  {label:10s} total mean {t['mean']:6.1f} sd {t['sd']:5.1f} (5%..95%: {t['p5']}..{t['p95']})"
        if "vs_current" in row:
            v = row["vs_current"]
            line += f" | vs current: {v['mean_diff']:+.1f}, better {v['p_better']:.0%}, better by 5+ {v['p_better_by_5']:.0%}, worse by 5+ {v['p_worse_by_5']:.0%}"
        print(line)
        if row["names"]["transfers"]:
            print(f"             out {row['names']['out']} in {row['names']['in']} boost {row['names']['boost']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
