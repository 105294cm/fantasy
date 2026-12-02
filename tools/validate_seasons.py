#!/usr/bin/env python3
"""Check the model's methods on more than one season.

  python tools/validate_seasons.py --season 2023=events_2023.csv --season 2024=events_2024.csv \
      --season 2025=events_2025.csv --season 2026=events_2026_like.csv

Every table is built by tools/history_events.py (earlier seasons, or the game's own 2026 table without the items the
history cannot produce), so the seasons are comparable. What it shows:

  estimators   mean absolute error of the expected points of a weekend for several estimators and half-lives, from the
               weekends before it only
  calibration  forecasts are centre = expected points, spread = the player's own earlier errors shrunk to the type's:
               the standardised errors should have standard deviation 1 and the stated coverage
  sprint       how much the sprint session adds relative to the expected points, and whether qualifying + race of sprint
               weekends are lower than expected
  deductions   size of the deduction items per weekend (what the No Negative chip returns)
  start        the first races of a season: last season's average as a prior against the in-season estimate
Standard library only.
"""
import argparse
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402
import montecarlo as mc  # noqa: E402

HALF_LIVES = (3, 4, 6, 8, 12)
MIN_HISTORY = 3


def load(path):
    pts = bf.weekend_points(path)
    series, neg, uplift = mc.read_sessions(path)
    skill = {}
    import csv
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            skill[r["player_id"]] = int(r["skill"])
    return {"pts": pts, "skill": skill, "series": series, "neg": neg, "uplift": uplift,
            "sprint": {g for by in series["Sprint Qualifying"].values() for g in by}}


def estimate(by_g, g, kind="blend", half_life=6.0):
    earlier = {k: v for k, v in by_g.items() if k < g}
    if len(earlier) < MIN_HISTORY:
        return None
    s = bf.form_stats(earlier, half_life)
    if kind == "blend":
        return (s["form"] + s["season_mean"]) / 2
    return s[kind]


def estimators(world, start=8):
    out = {}
    for skill, label in ((1, "drivers"), (2, "constructors")):
        rows = {}
        names = [("blend half-life %d" % hl, "blend", hl) for hl in HALF_LIVES]
        names += [("form only, half-life 6", "form", 6.0), ("season mean", "season_mean", 6.0), ("last five", "last5", 6.0)]
        for name, kind, hl in names:
            errs = []
            for pid, by_g in world["pts"].items():
                if world["skill"].get(pid) != skill:
                    continue
                for g, v in by_g.items():
                    if g < start:
                        continue
                    e = estimate(by_g, g, kind, hl)
                    if e is not None:
                        errs.append(abs(v - e))
            rows[name] = (statistics.mean(errs), len(errs)) if errs else (float("nan"), 0)
        out[label] = rows
    return out


def residuals(world):
    """{(player, weekend): actual - blend expected} for every weekend with three earlier ones."""
    res = {}
    for pid, by_g in world["pts"].items():
        for g in by_g:
            e = estimate(by_g, g)
            if e is not None:
                res[(pid, g)] = by_g[g] - e
    return res


def calibration(world, start=8, shrink_k=8, min_own=4):
    """Standardised errors with the spread known only from the weekends before."""
    res = residuals(world)
    zs = {1: [], 2: []}
    for (pid, g), r in res.items():
        if g < start:
            continue
        kind = world["skill"].get(pid)
        own = [v for (p, gg), v in res.items() if p == pid and gg < g]
        pool = [v for (p, gg), v in res.items() if gg < g and world["skill"].get(p) == kind]
        if len(own) < min_own or len(pool) < 20:
            continue
        type_var = statistics.pvariance(pool)
        var = (len(own) * statistics.pvariance(own) + shrink_k * type_var) / (len(own) + shrink_k)
        zs[kind].append(r / math.sqrt(max(var, 1e-6)))
    return zs


def sprint_numbers(world, relevant=12.0, start=4):
    """Sprint session share of the expected points, and qualifying + race of sprint weekends against the expectation."""
    sprint = world["sprint"]
    res_s, res_n, extra, exp = [], [], [], []
    for pid, by_g in world["pts"].items():
        if world["skill"].get(pid) != 1:
            continue
        for g in by_g:
            if g < start:
                continue
            e = estimate(by_g, g)
            if e is None or e < relevant:
                continue
            r = by_g[g] - e
            if g in sprint:
                res_s.append(r)
                extra.append(world["series"]["Sprint Qualifying"].get(pid, {}).get(g, 0.0))
                exp.append(e)
            else:
                res_n.append(r)
    return {"uplift": sum(extra) / sum(exp) if exp else float("nan"), "n_sprint": len(res_s), "n_normal": len(res_n),
            "dip_sprint": statistics.mean(res_s) if res_s else float("nan"),
            "dip_normal": statistics.mean(res_n) if res_n else float("nan"),
            "dip_se": (statistics.pstdev(res_s) / math.sqrt(len(res_s))) if len(res_s) > 1 else float("nan")}


def deductions(world, relevant=12.0):
    """Mean deduction items per weekend: drivers expected at least `relevant`, all drivers, constructors."""
    out = {"relevant drivers": [], "all drivers": [], "constructors": []}
    for pid, by_g in world["pts"].items():
        kind = world["skill"].get(pid)
        for g in by_g:
            n = world["neg"].get((pid, g), 0.0)
            if kind == 2:
                out["constructors"].append(n)
            else:
                out["all drivers"].append(n)
                e = estimate(by_g, g)
                if e is not None and e >= relevant:
                    out["relevant drivers"].append(n)
    return {k: (statistics.mean(v), len(v)) if v else (float("nan"), 0) for k, v in out.items()}


def start_of_season(prev, cur, ks=(2, 4, 8, 16), rounds=range(1, 8)):
    """Last season as a prior for the first races. Drivers (and constructors) present in both seasons."""
    rows = {}
    common = [p for p in cur["pts"] if p in prev["pts"] and cur["skill"].get(p) == prev["skill"].get(p)]
    names = ["prior only (last season)"] + ["blend prior weight %d" % k for k in ks] + ["in-season only (from race 4)"]
    errs = {n: {"1-3": [], "4-7": []} for n in names}
    for pid in common:
        prior = bf.form_stats(prev["pts"][pid])
        if prior is None or prior["races"] < 6:
            continue
        p0 = (prior["form"] + prior["season_mean"]) / 2
        by_g = cur["pts"][pid]
        for g in rounds:
            if g not in by_g:
                continue
            group = "1-3" if g <= 3 else "4-7"
            n = len([k for k in by_g if k < g])
            inseason = estimate(by_g, g)
            errs["prior only (last season)"][group].append(abs(by_g[g] - p0))
            for k in ks:
                e = p0 if inseason is None else (k * p0 + n * inseason) / (k + n)
                errs["blend prior weight %d" % k][group].append(abs(by_g[g] - e))
            if inseason is not None:
                errs["in-season only (from race 4)"][group].append(abs(by_g[g] - inseason))
    for n in names:
        rows[n] = {grp: (statistics.mean(v), len(v)) if v else (float("nan"), 0) for grp, v in errs[n].items()}
    return rows, len(common)


def early_weights(prev, cur, ks=(0.5, 1, 2, 3, 4, 6, 8), rounds=range(2, 8)):
    """After one, after two and after three to six races of the new season: the error of (k * last season + races * this
    season) / (k + races) for several k, of last season alone and of this season alone. {label: {group: [errors]}}"""
    groups = (1, 2, "3-6")
    out = {"prior alone": {g: [] for g in groups}, "in-season alone": {g: [] for g in groups}}
    for k in ks:
        out[f"k = {k}"] = {g: [] for g in groups}
    common = [p for p in cur["pts"] if p in prev["pts"] and cur["skill"].get(p) == prev["skill"].get(p)]
    for pid in common:
        prior = bf.form_stats(prev["pts"][pid])
        if prior is None or prior["races"] < 6:
            continue
        p0 = (prior["form"] + prior["season_mean"]) / 2
        by_g = cur["pts"][pid]
        for g in rounds:
            earlier = {k: v for k, v in by_g.items() if k < g}
            if g not in by_g or not earlier:
                continue
            n = len(earlier)
            group = n if n in (1, 2) else "3-6"
            s_ = bf.form_stats(earlier)
            own = (s_["form"] + s_["season_mean"]) / 2
            out["prior alone"][group].append(abs(by_g[g] - p0))
            out["in-season alone"][group].append(abs(by_g[g] - own))
            for k in ks:
                out[f"k = {k}"][group].append(abs(by_g[g] - (k * p0 + n * own) / (k + n)))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--season", action="append", required=True, help="name=events.csv, in the order of the seasons")
    args = ap.parse_args(argv)
    worlds = {}
    for item in args.season:
        name, path = item.split("=", 1)
        worlds[name] = load(path)
    names = list(worlds)

    print("== estimators: mean absolute error of the expected points of a driver weekend (weekends 8 and later)")
    est = {n: estimators(worlds[n]) for n in names}
    for label in ("drivers", "constructors"):
        print(f"  {label}")
        print("    " + f"{'estimator':26s}" + "".join(f"{n:>9s}" for n in names) + f"{'average':>9s}")
        for key in est[names[0]][label]:
            vals = [est[n][label][key][0] for n in names]
            print("    " + f"{key:26s}" + "".join(f"{v:9.2f}" for v in vals) + f"{statistics.mean(vals):9.2f}")

    print("\n== calibration: standardised errors z = (actual - expected) / predicted spread, spread known from earlier weekends only")
    print(f"  {'season':8s}{'type':14s}{'n':>5s}{'mean z':>8s}{'sd z':>7s}{'within 1.28':>12s}{'within 1.64':>12s}")
    for n in names:
        zs = calibration(worlds[n])
        for kind, label in ((1, "drivers"), (2, "constructors")):
            z = zs[kind]
            if not z:
                continue
            print(f"  {n:8s}{label:14s}{len(z):5d}{statistics.mean(z):8.2f}{statistics.pstdev(z):7.2f}"
                  f"{sum(1 for x in z if abs(x) <= 1.28) / len(z):12.0%}{sum(1 for x in z if abs(x) <= 1.64) / len(z):12.0%}")
    print("  (a calibrated spread has sd z = 1, 80% within 1.28 and 90% within 1.64)")

    print("\n== sprint weekends, drivers expected 12 points or more")
    print(f"  {'season':8s}{'sprint weekends':>16s}{'sprint session / expected':>27s}{'q+r vs expected on sprint weekends':>38s}{'on normal weekends':>20s}")
    tot = {"extra": 0.0, "n": 0}
    for n in names:
        s = sprint_numbers(worlds[n])
        print(f"  {n:8s}{len(worlds[n]['sprint']):16d}{s['uplift']:27.3f}{s['dip_sprint']:+31.2f} (+-{s['dip_se']:.1f}, n={s['n_sprint']}){s['dip_normal']:+14.2f}")

    print("\n== deduction items per weekend (negative points, what No Negative returns)")
    print(f"  {'season':8s}" + "".join(f"{k:>20s}" for k in ("relevant drivers", "all drivers", "constructors")))
    for n in names:
        d = deductions(worlds[n])
        print(f"  {n:8s}" + "".join(f"{d[k][0]:20.2f}" for k in ("relevant drivers", "all drivers", "constructors")))

    if len(names) > 1:
        print("\n== start of a season: last season as a prior (mean absolute error of the points of a weekend)")
        for a, b in zip(names, names[1:]):
            rows, k = start_of_season(worlds[a], worlds[b])
            print(f"  {a} -> {b}, {k} players in both seasons")
            print(f"    {'estimator':32s}{'races 1-3':>14s}{'races 4-7':>14s}")
            for key, r in rows.items():
                print(f"    {key:32s}{r['1-3'][0]:9.2f} (n={r['1-3'][1]:3d}){r['4-7'][0]:9.2f} (n={r['4-7'][1]:3d})")
    if len(names) > 1:
        print("\n== weights of last season after one, two and three to six races of the new season (mean absolute error)")
        pooled = {}
        for a, b in zip(names, names[1:]):
            tab = early_weights(worlds[a], worlds[b])
            print(f"  {a} -> {b}")
            print(f"    {'':18s}{'1 race':>9s}{'2 races':>9s}{'3-6 races':>11s}")
            for label, groups in tab.items():
                print(f"    {label:18s}" + "".join(f"{statistics.mean(groups[g]) if groups[g] else float('nan'):{w}.2f}" for g, w in ((1, 9), (2, 9), ('3-6', 11))))
                for g, v in groups.items():
                    pooled.setdefault(label, {}).setdefault(g, []).extend(v)
        print("  all transitions together")
        print(f"    {'':18s}{'1 race':>9s}{'2 races':>9s}{'3-6 races':>11s}")
        for label, groups in pooled.items():
            print(f"    {label:18s}" + "".join(f"{statistics.mean(groups[g]) if groups[g] else float('nan'):{w}.2f}" for g, w in ((1, 9), (2, 9), ('3-6', 11))))
        print("  the baseline uses the prior alone before the first race, then weight 1, 3, 4, 4... (baseline_form.prior_weight_for);")
        print("  the weight after one race rests on three weekends only")
    return 0


if __name__ == "__main__":
    sys.exit(main())
