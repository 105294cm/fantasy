import json
import os
import re
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright

DRIVER_URL = "https://fantasy.formula1.com/en/statistics/details?tab=driver&filter=fPoints"
CONSTRUCTOR_URL = "https://fantasy.formula1.com/en/statistics/details?tab=constructor&filter=fPoints"

EXTRACT_JS = """
() => {
  const candidates = Array.from(
    document.querySelectorAll('table tbody tr, [role="row"], [class*="row"], [class*="Row"], [class*="item"], [class*="Item"], li')
  );

  const ignoreWords = /^(game stats|driver|constructor|team|current cost|points per million|value for money|total fantasy points scored|average fantasy points scored|rank|pts|ppm|budget|price)$/i;

  const items = [];
  for (const el of candidates) {
    const txt = (el.innerText || '').trim();
    if (!txt || txt.length > 400 || !txt.includes('$')) continue;

    // 依換行或連續空白拆出所有文字片段
    const rawTokens = txt
      .split(/\\n+/)
      .flatMap(line => line.split(/\\s{2,}/))
      .map(s => s.trim())
      .filter(Boolean);

    const costToken = rawTokens.find(t => /^\\$?\\d+(\\.\\d+)?\\s*M?$/i.test(t) && t.includes('$'));
    const numTokens = rawTokens.filter(t => /^-?\\d+(\\.\\d+)?$/.test(t));
    if (!costToken || numTokens.length === 0) continue;

    // 過濾出候選姓名片段（排除價格、純數字與介面字眼）
    const nameTokens = rawTokens.filter(t =>
      !t.includes('$') &&
      !/^-?\\d+(\\.\\d+)?$/.test(t) &&
      !ignoreWords.test(t) &&
      t.length >= 2 &&
      t.length <= 35
    );

    let fullName = null;
    if (nameTokens.length >= 2) {
      // 優先檢查是否有連續兩個單字組成「名 + 姓」（例如 "Kimi", "Antonelli" -> "Kimi Antonelli"）
      for (let i = 0; i < nameTokens.length - 1; i++) {
        const a = nameTokens[i];
        const b = nameTokens[i + 1];
        if (!a.includes(' ') && !b.includes(' ') && /^[A-Za-zÀ-ÿ.'-]+$/.test(a) && /^[A-Za-zÀ-ÿ.'-]+$/.test(b)) {
          fullName = `${a} ${b}`;
          break;
        }
      }
      if (!fullName) {
        fullName = nameTokens.find(p => p.includes(' ')) || nameTokens[0];
      }
    } else if (nameTokens.length === 1) {
      fullName = nameTokens[0];
    }

    if (fullName) {
      items.push({
        name: fullName,
        current_cost: parseFloat(costToken.replace(/[^0-9.]/g, '')),
        points_per_million: parseFloat(numTokens[numTokens.length - 1])
      });
    }
  }

  const dedup = {};
  for (const it of items) {
    if (!isNaN(it.current_cost) && !isNaN(it.points_per_million)) {
      // 若同一個名字出現多次，保留較完整的名稱（字數較長者）
      if (!dedup[it.name] || it.name.length > dedup[it.name].name.length) {
        dedup[it.name] = it;
      }
    }
  }
  return Object.values(dedup);
}
"""

# ---------------------------------------------------------------------------
# JSON capture (opt-in). Set CAPTURE_JSON=1 to save every JSON response the page
# loads, into data/fantasy_raw/<UTC timestamp>/. It runs AFTER the normal extraction,
# and any failure here is swallowed, so f1_fantasy_data.json is produced exactly as before.
# ---------------------------------------------------------------------------
CAPTURE_ENABLED = os.environ.get("CAPTURE_JSON", "0") == "1"
CAPTURE_DIR = os.environ.get("CAPTURE_DIR", "data/fantasy_raw")
SNAPSHOT_DIR = os.environ.get("SNAPSHOT_DIR", "data/snapshots")
MAX_CAPTURE_BYTES = 5 * 1024 * 1024
MAX_EXPLORE_CLICKS = 12
SKIP_URL_PARTS = (
    "googletagmanager", "google-analytics", "doubleclick", "facebook", "onetrust",
    "cookielaw", "adobedtm", "newrelic", "nr-data", "sentry", "hotjar", "clarity.ms",
)
EXPLORE_LABELS = [
    "Race Stats", "Game Stats", "Total Fantasy Points Scored",
    "Average Fantasy Points Scored", "Value For Money",
]
EXPLORE_KEYWORDS = re.compile(r"points|value|average|race|dotd|driver of the day|fastest|stats", re.I)


def utc_stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class JsonCapture:
    def __init__(self, base_dir):
        self.dir = os.path.join(base_dir, utc_stamp())
        os.makedirs(self.dir, exist_ok=True)
        self.phase = "init"
        self.counter = 0
        self.index = []
        self.discovered = {}
        self.clicked = []
        self.errors = []

    def handler(self, response):
        try:
            url = response.url
            if any(part in url for part in SKIP_URL_PARTS):
                return
            ctype = (response.headers.get("content-type") or "").lower()
            if "json" not in ctype and not url.split("?")[0].endswith(".json"):
                return
            body = response.body()
            entry = {
                "phase": self.phase,
                "url": url,
                "method": response.request.method,
                "status": response.status,
                "bytes": len(body),
                "post_data": response.request.post_data,
            }
            if len(body) > MAX_CAPTURE_BYTES:
                entry["file"] = None
                entry["skipped"] = "too large"
            else:
                self.counter += 1
                slug = re.sub(r"[^A-Za-z0-9]+", "_", url.split("://", 1)[-1])[:90]
                name = f"{self.counter:03d}_{slug}.json"
                with open(os.path.join(self.dir, name), "wb") as f:
                    f.write(body)
                entry["file"] = name
            self.index.append(entry)
        except Exception as e:  # never let capture break the scraper
            self.errors.append(f"{self.phase}: {e}")

    def save_index(self):
        with open(os.path.join(self.dir, "_index.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "responses": self.index,
                    "discovered_labels": self.discovered,
                    "clicks": self.clicked,
                    "errors": self.errors,
                },
                f, ensure_ascii=False, indent=2,
            )


def dismiss_consent(page, first_wait_ms=1200):
    """The cookie dialog appears late and covers the page, which makes every click miss.
    Consent managers often render the dialog inside an iframe, so look in every frame.
    Prefer rejecting non-essential cookies, otherwise accept. Returns True if clicked."""
    names = ("Reject Non-Essential Cookies", "Accept All")
    waited = 0
    while waited <= first_wait_ms:
        for frame in page.frames:
            for name in names:
                try:
                    btn = frame.get_by_role("button", name=name).first
                    if btn.is_visible():
                        btn.click(timeout=3000)
                        page.wait_for_timeout(800)
                        return True
                except Exception:
                    continue
        page.wait_for_timeout(400)
        waited += 400
    return False


def click_text(page, text):
    loc = page.get_by_text(text, exact=True)
    for i in range(min(loc.count(), 6)):
        item = loc.nth(i)
        try:
            if item.is_visible():
                item.scroll_into_view_if_needed(timeout=2000)
                item.click(timeout=3000)
                return True
        except Exception:
            continue
    return False


def click_player_image(page, index=0):
    """Click the index-th driver or constructor image found in a table or list row.
    The per-race points popup of the game opens from these images. Returns True if clicked."""
    box = page.evaluate(r"""
      (index) => {
        const hits = [];
        for (const img of document.querySelectorAll('img')) {
          if (img.closest('header, footer, nav')) continue;
          const r = img.getBoundingClientRect();
          if (r.width < 20 || r.width > 140 || r.height < 20) continue;
          if (!img.closest('tr, li, [role="row"], [class*="row"], [class*="Row"], [class*="item"], [class*="Item"]')) continue;
          hits.push(img);
        }
        const img = hits[index];
        if (!img) return null;
        img.scrollIntoView({block: 'center'});
        const r = img.getBoundingClientRect();
        return {x: r.left + r.width / 2, y: r.top + r.height / 2};
      }
    """, index)
    if not box:
        return False
    page.mouse.click(box["x"], box["y"])
    return True


def explore_page(page, cap, tab, url):
    """Click through the stat filters so the page loads their data (captured by cap)."""
    consent_ok = dismiss_consent(page, 8000)
    cap.clicked.append({"tab": tab, "label": "cookie_dialog", "clicked": consent_ok})
    try:
        cap.discovered["frames_" + tab] = [f.url for f in page.frames]
    except Exception:
        pass
    labels = page.evaluate(r"""
      () => Array.from(document.querySelectorAll('li'))
        .filter(li => { const r = li.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
        .map(li => (li.innerText || '').trim().split('\n')[0].trim())
        .filter(t => t && t.length < 60)
    """)
    cap.discovered[tab] = sorted(set(labels))
    candidates = list(EXPLORE_LABELS) + [
        t for t in cap.discovered[tab] if EXPLORE_KEYWORDS.search(t) and t not in EXPLORE_LABELS
    ]
    clicks = 0
    for text in candidates:
        if clicks >= MAX_EXPLORE_CLICKS:
            break
        cap.phase = f"{tab}:click:{text[:40]}"
        try:
            dismiss_consent(page, 1200)
            ok = click_text(page, text)
        except Exception:
            ok = False
        cap.clicked.append({"tab": tab, "label": text, "clicked": ok})
        if ok:
            clicks += 1
            page.wait_for_timeout(2500)
            if "/statistics" not in page.url:  # a click navigated away, go back
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)

    # per-race points popup: opened by clicking a driver or constructor image
    for index in (0, 1):
        cap.phase = f"{tab}:player_click:{index}"
        try:
            dismiss_consent(page, 1200)
            ok = click_player_image(page, index)
        except Exception:
            ok = False
        cap.clicked.append({"tab": tab, "label": f"player_image_{index}", "clicked": ok, "url_after": page.url})
        if ok:
            page.wait_for_timeout(3500)
            try:  # evidence of what the click opened (the click produced no new JSON request last time)
                page.screenshot(path=os.path.join(cap.dir, f"popup_{tab}_{index}.png"))
                text = page.evaluate("() => document.body.innerText") or ""
                with open(os.path.join(cap.dir, f"popup_{tab}_{index}.txt"), "w", encoding="utf-8") as f:
                    f.write(text[:30000])
            except Exception as e:
                cap.errors.append(f"{tab}:popup_dump_{index}: {e}")
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            page.wait_for_timeout(800)
            if "/statistics" not in page.url:
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)


def switch_to_vfm(page, label):
    for btn_text in ["Accept All", "Accept", "Agree", "Reject All"]:
        try:
            btn = page.get_by_role("button", name=btn_text, exact=False)
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click(timeout=3000)
                page.wait_for_timeout(800)
                break
        except Exception:
            pass

    clicked = False
    li_locator = page.locator("li").filter(has_text="Value For Money")
    for i in range(li_locator.count()):
        item = li_locator.nth(i)
        try:
            if item.is_visible():
                item.scroll_into_view_if_needed()
                item.click(timeout=5000)
                clicked = True
                break
        except Exception:
            continue

    if not clicked:
        page.evaluate("""
          () => {
            const lis = Array.from(document.querySelectorAll('li')).filter(
              li => (li.innerText || '').trim().toLowerCase().includes('value for money')
            );
            for (const li of lis) {
              const rect = li.getBoundingClientRect();
              if (rect.width > 0 && rect.height > 0) {
                li.click();
                const span = li.querySelector('span');
                if (span) span.click();
                return true;
              }
            }
            return false;
          }
        """)

    page.wait_for_timeout(3000)

def scrape_tab(page, url, cap=None, tab="page"):
    if cap:
        cap.phase = f"{tab}:load"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    if cap:
        cap.phase = f"{tab}:value_for_money"
    switch_to_vfm(page, url)
    data = page.evaluate(EXTRACT_JS)  # original extraction, unchanged
    if cap:
        try:
            explore_page(page, cap, tab, url)
        except Exception as e:
            cap.errors.append(f"{tab}:explore: {e}")
    return data

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        cap = None
        if CAPTURE_ENABLED:
            try:
                cap = JsonCapture(CAPTURE_DIR)
                page.on("response", cap.handler)
            except Exception as e:
                print(f"JSON capture disabled: {e}")
                cap = None

        drivers = scrape_tab(page, DRIVER_URL, cap, "driver")
        constructors = scrape_tab(page, CONSTRUCTOR_URL, cap, "constructor")

        if cap:
            try:
                cap.save_index()
                print(f"Captured {len(cap.index)} JSON responses into {cap.dir}")
            except Exception as e:
                print(f"Could not write capture index: {e}")
        browser.close()

    output = {
        "constructors": constructors,
        "drivers": drivers
    }
    with open("f1_fantasy_data.json", "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    # dated copy so price history starts accumulating (small file, always written)
    try:
        os.makedirs(SNAPSHOT_DIR, exist_ok=True)
        stamp = utc_stamp()
        with open(os.path.join(SNAPSHOT_DIR, f"f1_fantasy_data_{stamp}.json"), "w", encoding="utf-8") as f:
            json.dump({"captured_at": stamp, **output}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"Snapshot not written: {e}")

    print(f"Saved {len(constructors)} constructors and {len(drivers)} drivers.")

if __name__ == "__main__":
    main()
