#!/usr/bin/env python3
"""Does pre-season testing pace say anything about the first races of the season? And for how many races?

  python tools/preseason_testing.py fetch   --years 2023,2024,2025,2026
  python tools/preseason_testing.py analyse --events 2023=data/history/events_2023.csv ... --events 2026=data/history/events_2026_like.csv

Not run yet: the owner decided to test it only if the practice pace of 2027 differs a lot from 2026 (the rules do not change in
2027, so the teams' order should look like last season's). This is the tool for that day.

fetch    gets the pre-season test sessions from OpenF1 (meetings whose name has "test"; every day of them: best lap and long
         run pace of every driver) into data/practice/testing/<year>.json. Needs the network, so it runs in GitHub Actions
         (workflow preseason-testing.yml). A year with no test data in OpenF1 is noted and tried again 3 times at most.
analyse  works offline. For every constructor and race it takes the forecast error of the production rule (last season's
         mean as the prior, weight 1, 3, 4 after one, two, three or more races, then the season mean: baseline_form
         prior_weight_for) and asks whether the testing order explains it:
            signal = (rank by last season - rank in testing) x points per rank, both ranks among the teams that have both
         (the same signal as the practice nudge, practice_calibration). Slope of the error on the signal, race 1 / 2 / 3 / 4-6 /
         7-10 / 11 on, with the practice signal of the same race beside it (does testing add anything to practice?).
         Several testing variants: all days, last day, long run only, best lap only.
Read the result with care: with three seasons (2024-2026, the first has no earlier season in the history) there are about 30
team seasons, so race 1 has 30 samples and 3 independent weekends. The standard errors say so (a "clear" mark needs 10 or more
weekends in the bucket). The answer is a direction, not a proof.
Standard library only.
"""
import argparse
import glob
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402
import history_events as he  # noqa: E402
import practice_calibration as pc  # noqa: E402
import practice_pace as pp  # noqa: E402

CACHE = "data/practice/testing"
MAX_ATTEMPTS = 3
MIN_PRIOR_RACES = 8
BUCKETS = (("race 1", 1, 1), ("race 2", 2, 2), ("race 3", 3, 3), ("races 4-6", 4, 6), ("races 7-10", 7, 10), ("races 11+", 11, 99))
VARIANTS = ("all", "last", "run", "best")
LAMS = (0.0, 0.25, 0.5, 1.0)
MIN_CLEAR_WEEKENDS = 10


# --------------------------------------------------------------------------------------------- fetch

def is_test(meeting):
    text = " ".join(str(meeting.get(k, "")) for k in ("meeting_name", "meeting_official_name")).lower()
    return "test" in text


def fetch_year(year, log=print):
    """One year of testing sessions: {"year", "sessions": [{"name", "date", "rows"}], "errors": [...]}."""
    out = {"year": year, "meetings": [], "sessions": [], "errors": []}
    try:
        meetings = [m for m in pp.get("meetings", {"year": year}) if is_test(m)]
    except Exception as e:
        out["errors"].append(f"meetings: {type(e).__name__}: {e}")
        return out
    for m in meetings:
        out["meetings"].append({"key": m.get("meeting_key"), "name": m.get("meeting_name")})
        sessions, err = pp.safe_get("sessions", {"meeting_key": m["meeting_key"]})
        if err:
            out["errors"].append(f"sessions {m['meeting_key']}: {err}")
        for s in sorted(sessions, key=lambda x: x.get("date_start") or ""):
            key = s["session_key"]
            drv, e1 = pp.safe_get("drivers", {"session_key": key})
            laps, e2 = pp.safe_get("laps", {"session_key": key})
            stints, e3 = pp.safe_get("stints", {"session_key": key})
            for e in (e1, e2, e3):
                if e:
                    out["errors"].append(f"session {key}: {e}")
            pace = pp.session_pace(laps, stints)
            info = {d["driver_number"]: d for d in drv}
            rows = []
            for n, p in pace.items():
                d = info.get(n, {})
                rows.append({"driver_number": n, "name": d.get("full_name") or d.get("broadcast_name"), "team": d.get("team_name"),
                             "best_gap_pct": None if p["best_gap_pct"] is None else round(p["best_gap_pct"], 3),
                             "long_run_gap_pct": None if p["long_run_gap_pct"] is None else round(p["long_run_gap_pct"], 3),
                             "long_run_laps": p["long_run_laps"]})
            out["sessions"].append({"name": s.get("session_name"), "date": s.get("date_start"), "key": key, "meeting": m.get("meeting_name"), "rows": rows})
            log(f"{year} {m.get('meeting_name')} {s.get('session_name')}: {len(rows)} drivers with pace")
    return out


def fetch(years, cache_dir, log=print):
    os.makedirs(cache_dir, exist_ok=True)
    done = 0
    for year in years:
        path = os.path.join(cache_dir, f"{year}.json")
        attempts = 0
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                old = json.load(f)
            attempts = old.get("attempts", 1)
            if old.get("sessions") and not old.get("errors"):
                continue
            if attempts >= MAX_ATTEMPTS:
                log(f"{year}: given up after {attempts} attempts")
                continue
        result = fetch_year(year, log)
        result["attempts"] = attempts + 1
        if not result["sessions"]:
            log(f"{year}: no test sessions found in OpenF1 (attempt {result['attempts']})")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False)
        done += 1
    return done


# --------------------------------------------------------------------------------------------- analysis

def team_ranks(rows, how):
    """{team key: mean rank} of one session; how: 'both' (best lap and long run), 'run' or 'best'."""
    out = {}
    for t in pp.team_table(rows):
        if how == "run":
            ranks = [t.get("long_run_rank")]
        elif how == "best":
            ranks = [t.get("best_rank")]
        else:
            ranks = [t.get("best_rank"), t.get("long_run_rank")]
        ranks = [x for x in ranks if x]
        if ranks:
            out[he.canonical_key(2, t["team"])] = sum(ranks) / len(ranks)
    return out


def testing_scores(data):
    """{variant: {team key: score (lower = faster)}} from the test sessions of a year."""
    sessions = [s for s in data.get("sessions", []) if s.get("rows")]
    if not sessions:
        return {}
    out = {}
    for variant, how, which in (("all", "both", sessions), ("last", "both", sessions[-1:]), ("run", "run", sessions), ("best", "best", sessions)):
        per = [team_ranks(s["rows"], how) for s in which]
        teams = {t for p in per for t in p}
        score = {}
        for t in teams:
            vals = [p[t] for p in per if t in p]
            if vals:
                score[t] = sum(vals) / len(vals)
        out[variant] = score
    return out


def rerank(values):
    """{key: value (lower = better)} -> {key: rank 1..n}"""
    order = sorted(values, key=lambda k: values[k])
    return {k: i + 1 for i, k in enumerate(order)}


def prior_means(pts, skill):
    """{constructor key: mean points over the season} for the constructors with enough races."""
    out = {}
    for key, by_g in pts.items():
        if skill.get(key) == 2 and len(by_g) >= MIN_PRIOR_RACES:
            out[key] = sum(by_g.values()) / len(by_g)
    return out


def estimate(prior, by_g, g):
    earlier = [v for k, v in sorted(by_g.items()) if k < g]
    n = len(earlier)
    if n == 0:
        return prior
    w = bf.prior_weight_for(n)
    return (w * prior + sum(earlier)) / (w + n)


def signal(prior_by_team, other_score, teams, key):
    """(rank by last season - rank in the other order) x points per rank, among `teams`."""
    pr = rerank({t: -prior_by_team[t] for t in teams})
    orr = rerank({t: other_score[t] for t in teams})
    ordered = sorted(teams, key=lambda t: -prior_by_team[t])
    per_rank = (prior_by_team[ordered[0]] - prior_by_team[ordered[-1]]) / (len(teams) - 1)
    return (pr[key] - orr[key]) * per_rank


def samples_for_year(year, pts, skill, prev_pts, prev_skill, testing, practice_dir):
    """One sample per constructor and race: error of the production forecast, the testing signals, the practice signal."""
    prior = prior_means(prev_pts, prev_skill)
    if len(prior) < 5 or not testing:
        return []
    out = []
    games = sorted({g for by_g in pts.values() for g in by_g})
    for g in games:
        practice = None
        path = os.path.join(practice_dir or "", f"{year}_R{g:02d}.json")
        if practice_dir and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                rows = json.load(f).get("rows") or []
            if rows:
                practice = pc.team_practice_rank(rows)
        for key, by_g in pts.items():
            if skill.get(key) != 2 or g not in by_g or key not in prior:
                continue
            sample = {"weekend": f"{year}-{g}", "race": g, "team": key, "residual": by_g[g] - estimate(prior[key], by_g, g)}
            for variant, score in testing.items():
                teams = [t for t in prior if t in score]
                if key in teams and len(teams) >= 5:
                    sample["sig_" + variant] = signal(prior, score, teams, key)
                    if practice:
                        both = [t for t in teams if t in practice]
                        if key in both and len(both) >= 5 and variant == "all":
                            sample["sig_practice"] = signal(prior, practice, both, key)
            if "sig_all" in sample:
                out.append(sample)
    return out


def slope(samples, column):
    rows = [s for s in samples if column in s]
    sxx = sum(s[column] ** 2 for s in rows)
    if sxx <= 0 or len(rows) < 5:
        return {"slope": float("nan"), "se": float("nan"), "n": len(rows), "weekends": 0}
    b = sum(s[column] * s["residual"] for s in rows) / sxx
    clusters = {}
    for s in rows:
        clusters[s["weekend"]] = clusters.get(s["weekend"], 0.0) + s[column] * (s["residual"] - b * s[column])
    se = math.sqrt(sum(v * v for v in clusters.values())) / sxx
    return {"slope": b, "se": se, "n": len(rows), "weekends": len(clusters)}


def mae_by_lambda(samples, column):
    rows = [s for s in samples if column in s]
    return {lam: (statistics.mean(abs(s["residual"] - lam * s[column]) for s in rows) if rows else float("nan")) for lam in LAMS}


def analyse(events_by_year, cache_dir, practice_dir=None):
    loaded = {}
    for year, path in sorted(events_by_year.items()):
        if os.path.exists(path):
            loaded[year] = pc.load_events(path)
        else:
            print(f"{year}: {path} is not in the repo, this season is left out")
    samples, used = [], []
    for year in sorted(loaded):
        if year - 1 not in loaded:
            continue
        cache = os.path.join(cache_dir, f"{year}.json")
        if not os.path.exists(cache):
            print(f"{year}: no testing file ({cache})")
            continue
        with open(cache, encoding="utf-8") as f:
            testing = testing_scores(json.load(f))
        got = samples_for_year(year, *loaded[year], *loaded[year - 1], testing, practice_dir)
        if got:
            samples += got
            used.append(year)
    buckets = {}
    for label, lo, hi in BUCKETS:
        part = [s for s in samples if lo <= s["race"] <= hi]
        entry = {"samples": len(part), "weekends": len({s["weekend"] for s in part})}
        for variant in VARIANTS:
            entry["slope_" + variant] = slope(part, "sig_" + variant)
        entry["slope_practice"] = slope(part, "sig_practice")
        entry["mae_all"] = mae_by_lambda(part, "sig_all")
        entry["mae_practice"] = mae_by_lambda(part, "sig_practice")
        buckets[label] = entry
    by_year = {}
    for year in used:
        mine = [s for s in samples if s["weekend"].startswith(f"{year}-")]
        row = {}
        for label, lo, hi in (("races 1-3", 1, 3), ("races 4+", 4, 99)):
            part = [s for s in mine if lo <= s["race"] <= hi]
            row[label] = {"samples": len(part), "weekends": len({s["weekend"] for s in part}),
                          "slope_all": slope(part, "sig_all"), "slope_practice": slope(part, "sig_practice"),
                          "mae_all": mae_by_lambda(part, "sig_all")}
        by_year[str(year)] = row
    return {"years": used, "samples": len(samples), "buckets": buckets, "by_year": by_year}


def verdict(res):
    if res["se"] != res["se"] or res["weekends"] < MIN_CLEAR_WEEKENDS:
        return "too few weekends to judge"
    t = res["slope"] / res["se"] if res["se"] > 1e-9 else 0.0
    return "<- clear" if abs(t) >= 2 else ""


def fmt(res):
    if res["se"] != res["se"]:
        return "      n/a"
    return f"{res['slope']:+.2f} +-{res['se']:.2f}"


def format_report(rep):
    lines = [f"seasons used: {', '.join(str(y) for y in rep['years']) or 'none'}; {rep['samples']} constructor races",
             "slope of the forecast error (points) on the testing signal (1.0 = the signal should be added in full); +-1 standard error,",
             "every weekend one cluster; 'clear' needs 2 standard errors and 10 weekends:", ""]
    lines.append(f"{'':12s} {'samples':>7s} {'weekends':>8s} | " + " ".join(f"{v:>11s}" for v in VARIANTS) + " | practice (same race)")
    for label, e in rep["buckets"].items():
        lines.append(f"{label:12s} {e['samples']:7d} {e['weekends']:8d} | " + " ".join(f"{fmt(e['slope_' + v]):>11s}" for v in VARIANTS)
                     + f" | {fmt(e['slope_practice'])}  {verdict(e['slope_all'])}")
    lines += ["", "mean absolute error of the forecast with testing added at strength lambda (all days):",
              f"{'':12s} " + " ".join(f"lam {lam:<5}" for lam in LAMS)]
    for label, e in rep["buckets"].items():
        lines.append(f"{label:12s} " + " ".join(f"{e['mae_all'][lam]:9.2f}" for lam in LAMS))
    if rep.get("by_year"):
        lines += ["", "the same by season (all days; 2026 was the year of the new rules, 2024 and 2025 were not), races 1-3 against 4 on:",
                  f"{'':6s} {'races':9s} {'weekends':>8s} | {'testing slope':>14s} | {'practice slope':>14s} | MAE lam 0 / 0.25 / 0.5"]
        for year, row in rep["by_year"].items():
            for label, e in row.items():
                m = e["mae_all"]
                lines.append(f"{year:6s} {label:9s} {e['weekends']:8d} | {fmt(e['slope_all']):>14s} | {fmt(e['slope_practice']):>14s} | "
                             f"{m[0.0]:.2f} / {m[0.25]:.2f} / {m[0.5]:.2f}")
    lines += ["", "how to read it: a slope near 0 in race 1 means testing says nothing the team's last season did not; a slope above 0",
              "that falls to 0 by race 3-4 means testing matters for the first races only. With 3 seasons, race 1 is 3 weekends: a",
              "direction, not a proof. If practice (right column) takes over from testing by race 2, the testing signal is not needed."]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--years", default="2023,2024,2025,2026")
    f.add_argument("--cache", default=CACHE)
    a = sub.add_parser("analyse")
    a.add_argument("--events", action="append", required=True, help="YEAR=events.csv (canonical keys)")
    a.add_argument("--cache", default=CACHE)
    a.add_argument("--practice", default="data/practice/calibration")
    a.add_argument("--out", default="data/practice/testing_report")
    args = ap.parse_args(argv)
    if args.cmd == "fetch":
        years = [int(y) for y in args.years.split(",") if y]
        print(f"{fetch(years, args.cache)} years fetched")
        return 0
    events = {int(k): v for k, v in (item.split("=", 1) for item in args.events)}
    rep = analyse(events, args.cache, args.practice)
    text = format_report(rep)
    print(text)
    with open(args.out + ".json", "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1)
    with open(args.out + ".txt", "w", encoding="utf-8") as f:
        f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
