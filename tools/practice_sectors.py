#!/usr/bin/env python3
"""Sector times and speed traps of practice and qualifying: does the detail behind the lap time say more than the lap time?

  python tools/practice_sectors.py fetch   --years 2023,2024,2025,2026 --history-dir data/history \
      --schedule 2026=data/game/raw/schedule.json --max-new 40
  python tools/practice_sectors.py analyse --events 2023=data/history/events_2023.csv ... --events 2026=data/history/events_2026_like.csv
  python tools/practice_sectors.py show    --year 2026 --round 23

The question behind it: a team that is slow on the straights in practice (a power unit or energy deployment test, an
engine mode kept back) looks slower than it is. If its usual strength is the straights, its practice lap time is then
a poor guide and the practice nudge (practice_adjust.py) should trust it less. The tool measures this instead of assuming it.

fetch    gets laps (three sector times, three speed traps) of every practice session and of qualifying of each race weekend
         from OpenF1 and keeps one small file per weekend in data/practice/sectors. Weekends already there are skipped; a
         weekend with a failing session is tried again in later runs (3 times at most). Needs the network, so it runs in
         GitHub Actions. A failing request never stops the run, the other weekends go on.
analyse  works offline on those files and the events tables. For every team and weekend it ranks the teams by lap time,
         ideal lap (best three sectors added), straight speed (top speed traps) and corner speed (the slowest sector
         excluded from nothing: sector 2 time), compares the straight speed rank with the team's own usual rank (mean of its
         last 6 weekends) and tests which of these explain the forecast error of the game points beyond what
         practice_calibration.py already uses. It also gives the slope of every single session (practice 1, 2, 3) so the
         session weights (practice_pace.SESSION_WEIGHTS, a judgment: 0.5, 1, 1) can be set from data.
show     prints, for one weekend, the team table of every session with the straight speed rank against the team's usual
         rank, to look at a single case such as a team that was slow on the straights in practice.
Standard library only.
"""
import argparse
import glob
import json
import math
import os
import statistics
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
import baseline_form as bf  # noqa: E402
import history_events as he  # noqa: E402
import practice_calibration as pc  # noqa: E402
import practice_pace as pp  # noqa: E402

CACHE = "data/practice/sectors"
TOP_N = 3               # speed of a driver = mean of his N highest speed trap readings (one tow or one DRS lap would be luck)
NORM_WEEKENDS = 6       # a team's usual straight speed rank = mean over its last weekends
MIN_NORM = 3
MAX_ATTEMPTS = 3
LABELS = {1: "P1", 2: "P2", 3: "P3"}
# session weights to compare (practice 1, 2, 3); "now" is practice_pace.SESSION_WEIGHTS
WEIGHT_SETS = {
    "now": ("now 0.5 / 1 / 1", (0.5, 1.0, 1.0)),
    "equal": ("equal 1 / 1 / 1", (1.0, 1.0, 1.0)),
    "slopes": ("by the slopes 0.65 / 0.75 / 1", (0.65, 0.75, 1.0)),
    "p1off": ("practice 1 off 0 / 1 / 1", (0.0, 1.0, 1.0)),
    "late": ("late sessions 0.25 / 0.6 / 1", (0.25, 0.6, 1.0)),
}


# ------------------------------------------------------------------------------ pure maths

def top_mean(values, n=TOP_N):
    vals = sorted((v for v in values if v), reverse=True)[:n]
    return sum(vals) / len(vals) if vals else None


def driver_metrics(laps):
    """{driver_number: metrics} from the laps of one session. Clean laps only (no pit out lap, a real lap time)."""
    by = {}
    for lap in laps:
        if not pp.valid_lap(lap):
            continue
        by.setdefault(lap["driver_number"], []).append(lap)
    out = {}
    for n, rows in by.items():
        sec = []
        for k in (1, 2, 3):
            vals = [r.get(f"duration_sector_{k}") for r in rows if r.get(f"duration_sector_{k}")]
            sec.append(min(vals) if vals else None)
        out[n] = {
            "clean_laps": len(rows),
            "best_lap": min(r["lap_duration"] for r in rows),
            "best_s1": sec[0], "best_s2": sec[1], "best_s3": sec[2],
            "ideal": sum(sec) if all(sec) else None,
            "v_i1": top_mean([r.get("i1_speed") for r in rows]),
            "v_i2": top_mean([r.get("i2_speed") for r in rows]),
            "v_st": top_mean([r.get("st_speed") for r in rows]),
        }
    return out


def team_metrics(rows):
    """rows: driver rows of one session ({team, ...metrics}) -> {team key: best of its drivers}."""
    out = {}
    low = ("best_lap", "best_s1", "best_s2", "best_s3", "ideal")
    high = ("v_i1", "v_i2", "v_st")
    for r in rows:
        if not r.get("team"):
            continue
        t = out.setdefault(he.canonical_key(2, r["team"]), {})
        for k in low:
            if r.get(k):
                t[k] = min(t.get(k, r[k]), r[k])
        for k in high:
            if r.get(k):
                t[k] = max(t.get(k, r[k]), r[k])
    for t in out.values():
        speeds = [t[k] for k in high if k in t]
        t["speed"] = sum(speeds) / len(speeds) if speeds else None
    return out


def ranks(values, higher_is_better=False):
    """{key: rank 1..n}, ties share the average rank."""
    items = [(k, v) for k, v in values.items() if v is not None]
    items.sort(key=lambda kv: -kv[1] if higher_is_better else kv[1])
    out, i = {}, 0
    while i < len(items):
        j = i
        while j + 1 < len(items) and items[j + 1][1] == items[i][1]:
            j += 1
        for k in range(i, j + 1):
            out[items[k][0]] = (i + j) / 2 + 1
        i = j + 1
    return out


def session_ranks(rows):
    """Team ranks of one session: lap time, ideal lap, straight speed, sector 2 (slow corners on most circuits)."""
    tm = team_metrics(rows)
    return {
        "lap": ranks({t: m.get("best_lap") for t, m in tm.items()}),
        "ideal": ranks({t: m.get("ideal") for t, m in tm.items()}),
        "straight": ranks({t: m.get("speed") for t, m in tm.items()}, higher_is_better=True),
        "s2": ranks({t: m.get("best_s2") for t, m in tm.items()}),
    }


def norm_rank(history, team, kind, n=NORM_WEEKENDS):
    """A team's usual rank: mean over its last weekends (history: list of {team: rank}), None if too few."""
    vals = [h[team] for h in history if team in h][-n:]
    return sum(vals) / len(vals) if len(vals) >= MIN_NORM else None


# ------------------------------------------------------------------------------ fetch

def label_of(session):
    name = str(session.get("session_name") or "").strip()
    num = pp.practice_number(name)
    if num:
        return LABELS.get(num, f"P{num}")
    return "Q" if name.lower() == "qualifying" else None


def fetch_weekend(year, entry, sessions_year, log=print):
    key = pc.meeting_key_for_date(sessions_year, entry["date"])
    result = {"year": year, "round": entry["round"], "race_name": entry["race_name"], "meeting_key": key,
              "attempts": 1, "errors": [], "sessions": {}}
    if key is None:
        log(f"{year} round {entry['round']} {entry['race_name']}: no OpenF1 meeting on {entry['date']}")
        result["attempts"] = MAX_ATTEMPTS
        return result
    now = datetime.now(timezone.utc)
    for s in sessions_year:
        if int(s.get("meeting_key", -1)) != int(key):
            continue
        label = label_of(s)
        end = pp._parse_time(s.get("date_end"))
        if label is None or (end is not None and end > now):
            continue
        sk = s["session_key"]
        drivers, e1 = pp.safe_get("drivers", {"session_key": sk})
        laps, e2 = pp.safe_get("laps", {"session_key": sk})
        team = {d["driver_number"]: d.get("team_name") for d in drivers}
        name = {d["driver_number"]: d.get("name_acronym") for d in drivers}
        rows = []
        for n, m in driver_metrics(laps).items():
            rows.append(dict(m, driver_number=n, acronym=name.get(n), team=team.get(n)))
        errs = [e for e in (e1, e2) if e]
        if rows and not any(r.get("v_st") for r in rows):
            errs.append("laps came without speed trap values (field names changed?)")
        if rows and not any(r.get("ideal") for r in rows):
            errs.append("laps came without sector times (field names changed?)")
        if errs:
            result["errors"] += [f"{label}: {e}" for e in errs]
        result["sessions"][label] = {"session_key": sk, "rows": rows}
    log(f"{year} round {entry['round']} {entry['race_name']}: sessions {sorted(result['sessions'])}"
        + (f", {len(result['errors'])} errors" if result["errors"] else ""))
    return result


def fetch(years, calendars, cache_dir, max_new=40, log=print):
    os.makedirs(cache_dir, exist_ok=True)
    done = 0
    for year in years:
        sessions = None
        for entry in calendars.get(year, []):
            path = pc.cache_path(cache_dir, year, entry["round"])
            old = None
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    old = json.load(f)
                if not old.get("errors") or old.get("attempts", 1) >= MAX_ATTEMPTS:
                    continue
            if done >= max_new:
                log(f"limit of {max_new} weekends reached, run again to continue")
                return done
            try:
                if sessions is None:
                    sessions = pp.get("sessions", {"year": year})
                w = fetch_weekend(year, entry, sessions, log)
            except pp.LiveLocked as e:
                log(f"OpenF1 is locked while a session is live ({e}); stopping, the next run goes on")
                return done
            except Exception as e:                      # one failing weekend must not stop the others
                log(f"{year} round {entry['round']}: {e}")
                w = {"year": year, "round": entry["round"], "race_name": entry["race_name"], "meeting_key": None,
                     "attempts": 1, "errors": [str(e)], "sessions": {}}
            if old:
                w["attempts"] = old.get("attempts", 1) + 1
            with open(path, "w", encoding="utf-8") as f:
                json.dump(w, f, ensure_ascii=False)
            done += 1
    return done


# ------------------------------------------------------------------------------ analysis (offline)

def load_weekends(cache_dir, year):
    out = {}
    for file in sorted(glob.glob(os.path.join(cache_dir, f"{year}_R*.json"))):
        with open(file, encoding="utf-8") as f:
            w = json.load(f)
        if w.get("sessions"):
            out[int(w["round"])] = w
    return out


def build_features(weekends):
    """{round: {session label: {kind: {team: rank}}}} plus each team's usual rank before the weekend."""
    feats, history = {}, {k: [] for k in ("lap", "ideal", "straight", "s2")}
    for rnd in sorted(weekends):
        w = weekends[rnd]
        per = {}
        for label, s in w["sessions"].items():
            if s.get("rows"):
                per[label] = session_ranks(s["rows"])
        feats[rnd] = {"ranks": per,
                      "usual": {k: {t: norm_rank(history[k], t, k) for t in {t for h in history[k] for t in h}} for k in history}}
        # the history of a kind is the mean rank over the practice sessions of the weekend
        for k in history:
            teams = {t for lab in per if lab != "Q" for t in per[lab][k]}
            avg = {}
            for t in teams:
                vals = [per[lab][k][t] for lab in per if lab != "Q" and t in per[lab][k]]
                if vals:
                    avg[t] = sum(vals) / len(vals)
            history[k].append(avg)
    return feats


def mean_rank(per, kind, labels=None):
    teams = {t for lab, r in per.items() if lab != "Q" and (labels is None or lab in labels) for t in r[kind]}
    out = {}
    for t in teams:
        vals = [per[lab][kind][t] for lab in per if lab != "Q" and (labels is None or lab in labels) and t in per[lab][kind]]
        if vals:
            out[t] = sum(vals) / len(vals)
    return out


def team_points_per_rank(pts, skill, g):
    forms = {}
    for key, by_g in pts.items():
        if skill.get(key) != 2:
            continue
        earlier = {k: v for k, v in by_g.items() if k < g}
        if len(earlier) >= pc.MIN_HISTORY:
            forms[key] = bf.form_stats(earlier)["form"]
    if len(forms) < 4:
        return None, None
    ranked = sorted(forms, key=lambda k: -forms[k])
    return {k: i for i, k in enumerate(ranked, start=1)}, (forms[ranked[0]] - forms[ranked[-1]]) / (len(forms) - 1)


def weekend_samples(pts, skill, g, feat, rows_all, wid):
    """One sample per constructor (the drivers share the team signal): residual and every candidate signal."""
    form_rank, per_rank = team_points_per_rank(pts, skill, g)
    if form_rank is None:
        return []
    per = feat["ranks"]
    base = mean_rank(per, "lap")
    ideal = mean_rank(per, "ideal")
    strt = mean_rank(per, "straight")
    s2 = mean_rank(per, "s2")
    usual = feat["usual"]["straight"]
    out = []
    for key, by_g in pts.items():
        if skill.get(key) != 2 or g not in by_g:
            continue
        e = pc.estimate(by_g, g)
        if e is None or key not in form_rank or key not in base:
            continue
        sample = {"weekend": wid, "residual": by_g[g] - e, "team": key,
                  "sig_lap": (form_rank[key] - base[key]) * per_rank,
                  "n_sessions": len([lab for lab in per if lab != "Q"])}
        if key in ideal:
            sample["sig_ideal"] = (form_rank[key] - ideal[key]) * per_rank
        if key in strt and usual.get(key) is not None:
            sample["anomaly"] = (strt[key] - usual[key]) * per_rank       # positive: slower on the straights than usual
        for label in ("P1", "P2", "P3"):
            if label in per and key in per[label]["lap"]:
                sample["sig_" + label] = (form_rank[key] - per[label]["lap"][key]) * per_rank
        avail = [lab for lab in ("P1", "P2", "P3") if lab in per and key in per[lab]["lap"]]
        for name, (_, w) in WEIGHT_SETS.items():
            ww = [w[int(lab[1]) - 1] for lab in avail]
            if avail and sum(ww) == 0:
                ww = [1.0] * len(avail)             # a weekend with only the session that has weight 0: use it anyway
            if avail:
                r = sum(x * per[lab]["lap"][key] for x, lab in zip(ww, avail)) / sum(ww)
                sample["w_" + name] = (form_rank[key] - r) * per_rank
        out.append(sample)
    return out


def regress(samples, columns):
    """Least squares through the origin of the residual on the columns, with standard errors that let every weekend
    be one cluster. Returns {"coef": [...], "se": [...], "n": n, "weekends": k}. Plain normal equations, 1 to 3 columns."""
    rows = [s for s in samples if all(c in s for c in columns)]
    k = len(columns)
    if len(rows) < 10 * k:
        return {"coef": [float("nan")] * k, "se": [float("nan")] * k, "n": len(rows), "weekends": 0}
    xtx = [[sum(r[a] * r[b] for r in rows) for b in columns] for a in columns]
    xty = [sum(r[a] * r["residual"] for r in rows) for a in columns]
    inv = invert(xtx)
    if inv is None:
        return {"coef": [float("nan")] * k, "se": [float("nan")] * k, "n": len(rows), "weekends": 0}
    coef = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    clusters = {}
    for r in rows:
        e = r["residual"] - sum(c * r[col] for c, col in zip(coef, columns))
        acc = clusters.setdefault(r["weekend"], [0.0] * k)
        for i, col in enumerate(columns):
            acc[i] += r[col] * e
    meat = [[sum(v[i] * v[j] for v in clusters.values()) for j in range(k)] for i in range(k)]
    cov = matmul(matmul(inv, meat), inv)
    se = [math.sqrt(max(cov[i][i], 0.0)) for i in range(k)]
    return {"coef": coef, "se": se, "n": len(rows), "weekends": len(clusters)}


def matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(len(b))) for j in range(len(b[0]))] for i in range(len(a))]


def invert(m):
    n = len(m)
    a = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-12:
            return None
        a[c], a[p] = a[p], a[c]
        d = a[c][c]
        a[c] = [x / d for x in a[c]]
        for r in range(n):
            if r != c:
                f = a[r][c]
                a[r] = [x - f * y for x, y in zip(a[r], a[c])]
    return [row[n:] for row in a]


def mae(samples, columns, coef):
    errs = [abs(s["residual"] - sum(c * s[col] for c, col in zip(coef, columns))) for s in samples if all(col in s for col in columns)]
    return statistics.mean(errs) if errs else float("nan")


def weight_table(samples):
    """For every weight set: the fitted slope, the mean absolute error and the difference to the weights now in production
    (negative = better) with a standard error that lets every weekend be one cluster."""
    cols = {name: "w_" + name for name in WEIGHT_SETS}
    rows = [s for s in samples if all(c in s for c in cols.values())]
    out = {}
    base_err = None
    for name, col in cols.items():
        r = regress(rows, [col])
        b = r["coef"][0]
        if b != b:
            continue
        errs = [abs(s["residual"] - b * s[col]) for s in rows]
        out[name] = {"label": WEIGHT_SETS[name][0], "slope": b, "mae": statistics.mean(errs), "errs": errs}
        if name == "now":
            base_err = errs
    for name, v in out.items():
        if base_err is None or name == "now":
            v["diff"], v["se"] = 0.0, 0.0
        else:
            clusters = {}
            for s, e, e0 in zip(rows, v["errs"], base_err):
                c = clusters.setdefault(s["weekend"], [0.0, 0])
                c[0] += e - e0
                c[1] += 1
            n = len(rows)
            v["diff"] = sum(c[0] for c in clusters.values()) / n
            v["se"] = math.sqrt(sum(c[0] ** 2 for c in clusters.values())) / n
        del v["errs"]
    return out


def verdict(res, i):
    c, se = res["coef"][i], res["se"][i]
    if c != c or se != se or se == 0:
        return "not enough data"
    z = c / se
    return f"{c:+.3f} +- {se:.3f} ({z:+.1f} standard errors)" + ("  <- clear" if abs(z) >= 2 else "  (within noise)")


def collect(events_by_year, cache_dir):
    samples, weekends = [], 0
    for year, path in events_by_year.items():
        if not os.path.exists(path):
            print(f"{year}: {path} is not in the repo, this season is left out of the analysis")
            continue
        wk = load_weekends(cache_dir, year)
        if not wk:
            print(f"{year}: no sector files in {cache_dir}, run fetch first")
            continue
        pts, skill = pc.load_events(path)
        feats = build_features(wk)
        for rnd, feat in feats.items():
            got = weekend_samples(pts, skill, rnd, feat, wk[rnd], f"{year}-{rnd}")
            if got:
                weekends += 1
                samples += got
    return samples, weekends


def report(samples, weekends):
    out = {"weekends": weekends, "samples": len(samples)}
    out["base"] = regress(samples, ["sig_lap"])
    out["base_plus_anomaly"] = regress(samples, ["sig_lap", "anomaly"])
    out["ideal_instead_of_lap"] = regress(samples, ["sig_ideal"])
    out["lap_and_ideal"] = regress(samples, ["sig_lap", "sig_ideal"])
    out["sessions"] = {lab: regress(samples, ["sig_" + lab]) for lab in ("P1", "P2", "P3")}
    cols = ["sig_lap", "anomaly"]
    sub = [s for s in samples if all(c in s for c in cols)]
    r0, r1 = out["base"], out["base_plus_anomaly"]
    out["mae"] = {"no_practice": mae(sub, ["sig_lap"], [0.0]),
                  "lap_only": mae(sub, ["sig_lap"], r0["coef"]),
                  "lap_plus_anomaly": mae(sub, cols, r1["coef"]) if r1["coef"][0] == r1["coef"][0] else float("nan")}
    out["weights"] = weight_table(samples)
    out["anomaly_matters"] = bool(r1["se"][1] == r1["se"][1] and abs(r1["coef"][1]) > 2 * r1["se"][1])
    return out


def format_report(rep):
    lines = [f"Sector and speed trap analysis: {rep['weekends']} weekends, {rep['samples']} constructor samples", ""]
    lines.append("Slope of the forecast error (points) on the signal, through the origin. A signal that works has a clearly positive slope.")
    lines.append(f"  lap time signal (the one in production)        {verdict(rep['base'], 0)}")
    lines.append(f"  ideal lap (best three sectors) instead of lap  {verdict(rep['ideal_instead_of_lap'], 0)}")
    r = rep["base_plus_anomaly"]
    lines.append(f"  with the straight speed anomaly added: lap     {verdict(r, 0)}")
    lines.append(f"                                         anomaly {verdict(r, 1)}")
    lines.append("  (anomaly = straight speed rank minus the team's own usual rank, in points; positive = slower than usual.")
    lines.append("   A positive slope would mean: slow on the straights for one weekend, then better than the practice lap said.)")
    lines.append("")
    lines.append("Every practice session alone (use for SESSION_WEIGHTS):")
    for lab in ("P1", "P2", "P3"):
        lines.append(f"  {lab}  n={rep['sessions'][lab]['n']:4d}  {verdict(rep['sessions'][lab], 0)}")
    lines.append("")
    if rep.get("weights"):
        lines.append("Session weights compared on the same samples (mean absolute error with the best slope for each; difference to the weights now in production, negative = better):")
        for name, v in rep["weights"].items():
            z = (v["diff"] / v["se"]) if v["se"] > 1e-9 else 0.0
            lines.append(f"  {v['label']:<34} slope {v['slope']:+.3f}  error {v['mae']:.3f}  difference {v['diff']:+.4f} +- {v['se']:.4f}"
                         + ("  <- clear" if abs(z) >= 2 else ""))
        lines.append("")
    m = rep["mae"]
    lines.append(f"Mean absolute error of the constructor forecast: no practice {m['no_practice']:.3f}, lap time {m['lap_only']:.3f}, "
                 f"lap time + anomaly {m['lap_plus_anomaly']:.3f}")
    lines.append("")
    lines.append("Conclusion: " + ("the straight speed anomaly adds something beyond the lap time (more than two standard errors)."
                                   if rep["anomaly_matters"] else
                                   "no clear evidence that the straight speed anomaly adds to the lap time; keep the production signal as it is."))
    return "\n".join(lines)


def show(year, rnd, cache_dir):
    wk = load_weekends(cache_dir, year)
    if rnd not in wk:
        path = pc.cache_path(cache_dir, year, rnd)
        if not os.path.exists(path):
            print(f"{year} round {rnd}: no sector file in {cache_dir}: the weekend was not fetched yet, run fetch again "
                  f"(one run fetches at most --max-new weekends)")
        else:
            with open(path, encoding="utf-8") as f:
                w = json.load(f)
            print(f"{year} round {rnd}: the file exists but has no sessions (meeting {w.get('meeting_key')}, "
                  f"attempt {w.get('attempts')}, errors: {w.get('errors') or 'none'}); "
                  "it is tried again by the next fetch until 3 attempts")
        return 1
    feats = build_features(wk)
    f = feats[rnd]
    print(f"{wk[rnd]['race_name']} {year}: team ranks per session (straight speed against the team's usual rank before this weekend)")
    for label in sorted(f["ranks"]):
        r = f["ranks"][label]
        tm = team_metrics(wk[rnd]["sessions"][label]["rows"])
        print(f"\n{label}")
        print(f"  {'team':<14}{'lap':>5}{'ideal':>7}{'straight':>9}{'usual':>7}{'speed km/h':>12}{'s2':>5}")
        for t in sorted(r["lap"], key=lambda k: r["lap"][k]):
            usual = f["usual"]["straight"].get(t)
            print(f"  {t:<14}{r['lap'].get(t, float('nan')):5.1f}{r['ideal'].get(t, float('nan')):7.1f}"
                  f"{r['straight'].get(t, float('nan')):9.1f}{('%7.1f' % usual) if usual is not None else '      -'}"
                  f"{(tm[t].get('speed') or float('nan')):12.1f}{r['s2'].get(t, float('nan')):5.1f}")
    return 0


# ------------------------------------------------------------------------------ command line

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--years", default="2023,2024,2025,2026")
    f.add_argument("--history-dir", default="data/history")
    f.add_argument("--schedule", action="append", default=[])
    f.add_argument("--cache", default=CACHE)
    f.add_argument("--max-new", type=int, default=40)
    a = sub.add_parser("analyse")
    a.add_argument("--events", action="append", required=True)
    a.add_argument("--cache", default=CACHE)
    a.add_argument("--out", default="data/practice/sectors_report.json")
    a.add_argument("--text", default="data/practice/sectors_report.txt")
    s = sub.add_parser("show")
    s.add_argument("--year", type=int, required=True)
    s.add_argument("--round", type=int, required=True)
    s.add_argument("--cache", default=CACHE)
    args = ap.parse_args(argv)

    if args.cmd == "fetch":
        schedules = dict(item.split("=", 1) for item in args.schedule)
        years = [int(y) for y in args.years.split(",") if y]
        calendars = {}
        for y in years:
            calendars[y] = pc.calendar_from_schedule(schedules[str(y)]) if str(y) in schedules else pc.calendar_from_history(args.history_dir, y)
            if not calendars[y]:
                print(f"{y}: no race calendar found")
        n = fetch(years, calendars, args.cache)
        print(f"{n} weekends fetched")
        return 0
    if args.cmd == "analyse":
        events = {}
        for item in args.events:
            y, p = item.split("=", 1)
            events[int(y)] = p
        samples, weekends = collect(events, args.cache)
        if not samples:
            print("no samples: fetch the sector files first")
            return 0
        rep = report(samples, weekends)
        text = format_report(rep)
        print(text)
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(rep, fh, indent=1, default=lambda x: None)
        with open(args.text, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        return 0
    return show(args.year, args.round, args.cache)


if __name__ == "__main__":
    sys.exit(main())
