#!/usr/bin/env python3
"""Look for grid penalties in the FIA's official documents, once, two hours before qualifying.

  python tools/fia_penalties.py --schedule data/game/raw/schedule.json --players data/game/raw/players.json \
      --out data/predictions/penalties_fia.json --state data/predictions/fia_state.json [--force]

What it does
  1. Reads the lock time (qualifying start) of the current gameday from the game schedule. It only runs when
     the time is inside [lock - hours_before, lock) and this gameday was not checked yet (--force skips both).
  2. Reads the FIA documents page, keeps the documents of this event whose file name hints at a penalty
     (penalty, grid, pit lane, decision, ...), downloads them and reads the text (pypdf).
  3. Looks for "N place grid penalty" / "pit lane start" and the driver, and writes the confident ones as
     "Driver Name=places" or "Driver Name=pit" (the format of config/penalties.json).
  4. Everything it saw (and everything it could not read) goes to the report, so a person can check it.

It never fails the workflow: whatever goes wrong, it writes an empty result and says why. A penalty that is
found but cannot be tied to one driver is listed in the report only, it is never applied.

The patterns are written without a real sample of a penalty document in hand: check the first real run.
Standard library plus pypdf (only needed for the PDF text).
"""
import argparse
import json
import os
import re
import sys
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))

DOC_PAGE = "https://www.fia.com/documents/championships/fia-formula-one-world-championship-14"
SITE = "https://www.fia.com"
USER_AGENT = "Mozilla/5.0 (compatible; f1-fantasy-helper)"
HOURS_BEFORE = 2.0
# words in the file name of a document that may announce a penalty
HINTS = ("penalt", "grid", "pit_lane", "pitlane", "decision", "summons", "infringement", "offence", "starting", "pu_element")
# documents that are never about a penalty
SKIP = ("power_unit_information", "timetable", "competition_visa", "pirelli", "car_display", "circuit_map", "competition_notes")


def fetch(url, binary=False, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    return data if binary else data.decode("utf-8", "replace")


def plain(text):
    """Lower case without accents: 'São Paulo' -> 'sao paulo', 'Hülkenberg' -> 'hulkenberg'."""
    return unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode("ascii").lower()


def slug(text):
    return re.sub(r"[^a-z0-9]+", "_", plain(text)).strip("_")


def event_prefix(meeting, year):
    """'Abu Dhabi Grand Prix', 2026 -> '2026_abu_dhabi_grand_prix'."""
    return f"{year}_{slug(meeting)}"


def find_documents(html, prefix):
    """[(url, file name)] of the decision documents of this event, in page order, no duplicates."""
    out, seen = [], set()
    for m in re.finditer(r'href="([^"]*?/system/files/decision-document/([^"/]+?\.pdf))"', html, re.I):
        href, name = m.group(1), m.group(2)
        if not name.lower().startswith(prefix):
            continue
        url = href if href.startswith("http") else SITE + (href if href.startswith("/") else "/" + href)
        if url not in seen:
            seen.add(url)
            out.append((url, name))
    return out


def candidates(docs):
    keep, skipped = [], []
    for url, name in docs:
        low = name.lower()
        if any(s in low for s in SKIP):
            skipped.append(name)
        elif any(h in low for h in HINTS):
            keep.append((url, name))
        else:
            skipped.append(name)
    return keep, skipped


def pdf_text(data):
    try:
        import io
        from pypdf import PdfReader
    except ImportError:
        return None, "pypdf is not installed"
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages), None
    except Exception as e:  # a broken pdf must not stop the run
        return None, f"cannot read the pdf: {e}"


def driver_names(players_json):
    """{lower case name: game name} for full names and unique last names of the active drivers."""
    with open(players_json, encoding="utf-8") as f:
        rows = json.load(f)["Data"]["Value"]
    full, last = {}, {}
    for r in rows:
        if r.get("PositionName") != "DRIVER":
            continue
        name = r.get("FUllName") or r.get("DisplayName")
        if not name:
            continue
        full[plain(name)] = name
        ln = plain(r.get("LastName") or name.split()[-1])
        last.setdefault(ln, set()).add(name)
    unique = {k: next(iter(v)) for k, v in last.items() if len(v) == 1}
    return full, unique


# The Stewards' decision documents have fixed fields ("No / Driver 3 - Max Verstappen", "Decision Drop of 30 grid positions ...").
DRIVER_FIELD = re.compile(r"No\s*/\s*Driver\s+(\d+)\s*-\s*([^\n]+)")
DECISION_FIELD = re.compile(r"Decision\s+(.*?)(?=\n\s*(?:Reason|Subject|Competitors? are|Fact|Infringement)\b|\Z)", re.S)
DROP = re.compile(r"drop\s+of\s+(\d+)\s+grid\s+(?:positions?|places?)", re.I)


def parse_stewards(text, full, last):
    """The fields of a Stewards' decision document: [(driver or None, 'N' or 'pit', sentence)], or None when the text has no such fields."""
    m = DRIVER_FIELD.search(text)
    d = DECISION_FIELD.search(text)
    if not (m and d):
        return None
    decision = " ".join(d.group(1).split())
    value = None
    g = DROP.search(decision)
    if g:
        value = g.group(1)
    elif PIT.search(decision):
        value = "pit"
    if value is None:
        return []
    shown = " ".join(m.group(2).split())
    low = plain(shown)
    driver = next((n for k, n in full.items() if k in low), None)
    if driver is None:
        cands = {n for k, n in last.items() if re.search(r"\b" + re.escape(k) + r"\b", low)}
        driver = next(iter(cands)) if len(cands) == 1 else None
    return [(driver, value, f"No/Driver {m.group(1)} - {shown}: {decision}"[:240])]


PLACES = re.compile(r"(\d+)\s*[- ]?\s*(?:grid\s+)?place[s]?\s+(?:grid\s+)?(?:penalty|drop)|"
                    r"(?:penalty|drop)\s+of\s+(\d+)\s+(?:grid\s+)?place|"
                    r"(\d+)\s*[- ]?\s*grid\s+(?:place\s+)?(?:penalty|drop)|"
                    r"drop\s+(\d+)\s+(?:grid\s+)?places?", re.I)
PIT = re.compile(r"(?:start\w*\s+(?:the\s+race\s+)?from\s+the\s+pit\s*lane|pit\s*lane\s+start)", re.I)


def parse_text(text, full, last):
    """[(driver or None, 'N' or 'pit', the sentence)] one entry per sentence that announces a penalty."""
    structured = parse_stewards(text, full, last)
    if structured is not None:
        return structured
    found = []
    # one block per paragraph / sentence, so that a driver in the next paragraph is not tied to this penalty
    blocks = [b.strip() for b in re.split(r"\n\s*\n|(?<=[.;])\s+", text) if b.strip()]
    for block in blocks:
        flat = " ".join(block.split())
        low = plain(flat)
        value = None
        m = PLACES.search(flat)
        if m:
            value = next(g for g in m.groups() if g)
        elif PIT.search(flat):
            value = "pit"
        if value is None:
            continue
        names = {n for k, n in full.items() if k in low}
        if not names:
            names = {n for k, n in last.items() if re.search(r"\b" + re.escape(k) + r"\b", low)}
        found.append((next(iter(names)) if len(names) == 1 else None, value, flat[:240]))
    return found


def check_gate(lock_iso, state, hours_before, now, force):
    """(run?, reason)"""
    if force:
        return True, "forced"
    lock = datetime.fromisoformat(lock_iso)
    if now >= lock:
        return False, "qualifying has started"
    if now < lock - timedelta(hours=hours_before):
        return False, f"more than {hours_before:g} hours before qualifying"
    if state.get("checked") == lock_iso:
        return False, "already checked for this qualifying"
    return True, "inside the window"


def run(args, now=None):
    now = now or datetime.now(timezone.utc)
    import export_web
    season = export_web.season_info(args.schedule)
    lock = season["lock"]
    state = {}
    if args.state and os.path.exists(args.state):
        try:
            with open(args.state, encoding="utf-8") as f:
                state = json.load(f)
        except ValueError:
            state = {}
    ok, reason = check_gate(lock, state, args.hours_before, now, args.force)
    report = {"lock": lock, "meeting": season["meeting"], "gate": reason, "applied": [], "unclear": [], "documents": [], "problems": []}
    if not ok:
        print("FIA check skipped:", reason)
        return report, False
    year = datetime.fromisoformat(lock).year
    prefix = event_prefix(season["meeting"], year)
    try:
        html = fetch(args.page)
    except Exception as e:
        report["problems"].append(f"cannot read the FIA page: {e}")
        return report, True
    docs = find_documents(html, prefix)
    keep, skipped = candidates(docs)
    report["documents"] = [n for _, n in docs]
    if not docs:
        report["problems"].append(f"no document of '{prefix}' on the page")
    full, last = driver_names(args.players)
    applied = {}
    for url, name in keep:
        try:
            text, err = pdf_text(fetch(url, binary=True))
        except Exception as e:
            report["problems"].append(f"{name}: cannot download ({e})")
            continue
        if err:
            report["problems"].append(f"{name}: {err}")
            continue
        for driver, value, sentence in parse_text(text, full, last):
            if driver:
                applied[driver] = value
            else:
                report["unclear"].append({"document": name, "value": value, "text": sentence})
    report["applied"] = [f"{d}={v}" for d, v in applied.items()]
    return report, True


def write_report(report, md_path):
    lines = ["## FIA 文件檢查（排位賽前）", "", f"- 站別：{report['meeting']}；鎖定時間：{report['lock']}；{report['gate']}"]
    lines.append(f"- 看到 {len(report['documents'])} 份這一站的文件")
    lines.append("- 自動套用的處罰：" + ("、".join(report["applied"]) if report["applied"] else "沒有"))
    for u in report["unclear"]:
        lines.append(f"- ⚠ 找到處罰但無法確定是哪位車手（不會套用，請手動確認）：{u['document']}：{u['text']}")
    for p in report["problems"]:
        lines.append(f"- ⚠ {p}")
    if report["documents"]:
        lines += ["", "文件：" + "、".join(report["documents"])]
    os.makedirs(os.path.dirname(md_path) or ".", exist_ok=True)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--schedule", default="data/game/raw/schedule.json")
    ap.add_argument("--players", default="data/game/raw/players.json")
    ap.add_argument("--out", default="data/predictions/penalties_fia.json")
    ap.add_argument("--md", default="data/predictions/fia_report.md")
    ap.add_argument("--state", default="data/predictions/fia_state.json")
    ap.add_argument("--page", default=DOC_PAGE)
    ap.add_argument("--hours-before", type=float, default=HOURS_BEFORE)
    ap.add_argument("--force", action="store_true", help="run now, whatever the time")
    args = ap.parse_args(argv)
    try:
        report, ran = run(args)
    except Exception as e:  # never fail the workflow
        print("FIA check failed:", e)
        return 0
    if not ran:
        return 0
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(report["applied"], f, ensure_ascii=False, indent=1)
    write_report(report, args.md)
    if not report["problems"] and args.state:
        with open(args.state, "w", encoding="utf-8") as f:
            json.dump({"checked": report["lock"]}, f)
    print(open(args.md, encoding="utf-8").read())
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"ran=true\napplied={len(report['applied'])}\n")
    if args.md and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(open(args.md, encoding="utf-8").read())
    return 0


if __name__ == "__main__":
    sys.exit(main())
