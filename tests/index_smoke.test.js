// Smoke test of index.html (the simulator) against a fake DOM. Run with: node --test tests/index_smoke.test.js
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const root = path.join(__dirname, "..");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8").replace(/\r\n/g, "\n");
const scripts = [...html.matchAll(/<script(?![^>]*src=)[^>]*>([\s\S]*?)<\/script>/g)].map(m => m[1]);
const epLogic = scripts.find(s => s.includes("EpLogic = {"));
const mainScript = scripts.find(s => s.includes("FIREBASE_CONFIG"));
const sample = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "web_predictions_sample.json"), "utf8"));

// ---- fake DOM
const registry = {};
function stubEl(id) {
  const t = { id, value: "", children: [], innerHTML: "", textContent: "", checked: false, className: "", disabled: false,
              style: {}, dataset: {}, handlers: {}, nodeType: 1, selected: false };
  const classes = new Set();
  t.classList = { add: c => classes.add(c), remove: c => classes.delete(c), toggle: (c, on) => { if (on === undefined ? !classes.has(c) : on) classes.add(c); else classes.delete(c); }, contains: c => classes.has(c) };
  return new Proxy(t, {
    get(o, k) {
      if (k in o) return o[k];
      if (k === "appendChild" || k === "append") return c => { o.children.push(c); return c; };
      if (k === "addEventListener") return (ev, fn) => { o.handlers[ev] = fn; };
      if (k === "focus" || k === "remove") return () => {};
      return undefined;
    },
    set(o, k, v) { o[k] = v; return true; },
  });
}
const defaults = { budgetInput: "133.7", maxSwapsSelect: "3", freeTransfersSelect: "2" };
global.document = {
  getElementById(id) { if (!registry[id]) { registry[id] = stubEl(id); if (defaults[id] !== undefined) registry[id].value = defaults[id]; } return registry[id]; },
  createElement: tag => stubEl(tag),
  querySelectorAll: () => [],
};
const windowHandlers = {};
global.window = global;
global.addEventListener = (ev, fn) => { windowHandlers[ev] = fn; };
const store = {};
global.localStorage = { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; } };
global.alert = () => {}; global.confirm = () => true; global.prompt = () => null;

// ---- fake network: the f1_fantasy_data.json of the page and the prediction file
const baselineNames = sample.players;
const gameJson = {
  constructors: baselineNames.filter(p => p.type === "constructor").map(p => ({ name: p.name, current_cost: p.price, points_per_million: 1.0 })),
  drivers: baselineNames.filter(p => p.type === "driver").map(p => ({ name: p.name, current_cost: p.price, points_per_million: 0.5 })),
};
const calls = [];
let predictionsOk = true;
global.fetch = async url => {
  calls.push(url);
  const ok = body => ({ ok: true, status: 200, json: async () => body });
  if (url.includes("web_predictions.json")) return predictionsOk ? ok(sample) : { ok: false, status: 404, json: async () => ({}) };
  if (url.includes("f1_fantasy_data.json")) return ok(gameJson);
  return { ok: false, status: 404, json: async () => ({}) };
};

(0, eval)(epLogic);
// run the page script, then expose its internals for the test (let variables are private to the script)
(0, eval)(mainScript + `
globalThis.__t = {
  get db() { return db; }, get epById() { return epById; }, get epPayload() { return epPayload; },
  get selC() { return selectedConstructors; }, set selC(v) { selectedConstructors = v; },
  get selD() { return selectedDrivers; }, set selD(v) { selectedDrivers = v; },
  get store() { return profileStore; },
  updateUI, runOptimizer, openSwapModal, applyCombo, applySwap, undoSwap, get swapUndo() { return swapUndo; }, lineupLocked, confirmLineup, restoreLastLineup, hasUnsyncedChanges, lineupKeyOf, swapBase, saveCurrentProfile, applyProfile, fetchPredictions, fetchRemoteJson,
  openPicker, closePicker, pickItem, removeFromPicker, setPickerSort, comparePick, renderPicker, setAdviceTab,
  get pickerTarget() { return pickerTarget; }, toggleSelect, teamStyle, teamOf, teamCardStyle,
  findItemById, setBoost, currentBoost, currentSecond, modelActualFor, setFinalFix, finalFixHtml, getJsonUrl, runChips, usedChips, epBadge, refreshEpMap,
  cloudPayload, mergeStores, hasUnsyncedChanges, get pushRequests() { return pushRequests; }, setPendingChip, renderEpInfo, restoreLastLineup, expectedPair, setRaceActual, computedActual, revertChipLineup, get chipUndo() { return chipUndo; }, get lastChipScratch() { return lastChipScratch; }, runChips, confirmLineup, plannedFree, transferStatus, renderFreeInfo, previousEntry, renderConfirmButton, raceEntry, swapPairs, unmarkChip, openChipModal, closeChipModal, applyChipLineup, useChip, coloredName, renderChipButtons, currentSeason, chipEntry,
  get chipLog() { return chipLog; }, set chipLog(v) { chipLog = v; }, get chipModalChip() { return chipModalChip; }, get lastChipRes() { return lastChipRes; }, get pendingChip() { return pendingChip; }, get raceLog() { return raceLog; }, set raceLog(v) { raceLog = v; },
};`);
const T = globalThis.__t;
const $ = id => document.getElementById(id);
const idByName = name => [...T.db.constructors, ...T.db.drivers].find(x => x.name === name).id;

// the swap advice opens in a window with two columns (mean gain on the left, worst case on the right)
function swapOut() {
  return $("optimizerResults").innerHTML + $("swapModalBody").innerHTML;
}

test("the page still starts: profile, lineup, and a second load keeps working", async () => {
  await windowHandlers.DOMContentLoaded();
  assert.ok(T.db.drivers.length >= 20);
  assert.ok(Object.keys(T.store.profiles).length >= 1, "first profile created");
  assert.ok(calls.some(u => u.includes("web_predictions.json")), "predictions are requested on start");
});

test("the prices come from the game json", async () => {
  await T.fetchRemoteJson(false);
  assert.ok(T.db.drivers.length >= 20 && T.db.constructors.length >= 10);
});

test("predictions are mapped to the page's players and shown", async () => {
  await T.fetchPredictions(false);
  assert.ok(T.epPayload && T.epPayload.players.length === 33);
  T.selC = []; T.selD = [];
  T.updateUI();
  const verstappen = idByName("Max Verstappen");
  assert.ok(T.epById[verstappen], "Verstappen has a prediction");
  T.openPicker("driver", 0);
  assert.ok($("pickerList").innerHTML.includes("EP "), "EP shown in the picker");
  assert.ok(/預期價格/.test($("pickerList").innerHTML), "the expected price change is in the tooltip of the EP badge");
  assert.ok(/預期 [+-]\d\.\d\dM/.test($("pickerList").innerHTML), "and written next to the price");
  T.closePicker();
  assert.ok($("epInfo").innerHTML.includes("預測更新於"));
  assert.ok(store["f1_pred_v1"], "predictions are cached for offline use");
});

test("the picker sorts by expected points, players without a prediction last, or by price", () => {
  T.setPickerSort("ep");
  const order = T.db.drivers.slice().sort(T.comparePick).map(x => x.name);
  assert.strictEqual(order[0], "Max Verstappen");
  assert.strictEqual(order[1], "Kimi Antonelli");
  assert.ok($("pickerSortEp").className.includes("bg-indigo-600"));
  assert.ok(!$("pickerSortPrice").className.includes("bg-indigo-600"));
  T.setPickerSort("price");
  const byPrice = T.db.drivers.slice().sort(T.comparePick).map(x => T.db.drivers.find(d => d.name === x.name).price);
  assert.deepStrictEqual(byPrice, byPrice.slice().sort((x, y) => y - x));
  assert.ok($("pickerSortPrice").className.includes("bg-indigo-600"));
  T.setPickerSort("ep");
});

test("expected points optimizer gives the same best transfer as the Python tool", () => {
  $("budgetInput").value = "134.4"; $("freeTransfersSelect").value = "2"; $("maxSwapsSelect").value = "3";
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  assert.notStrictEqual($("statEp").textContent, "-");
  T.runOptimizer();
  const out = swapOut();
  assert.ok(out.includes("24389"), "same number of combinations as Python");
  assert.ok(out.includes("Carlos Sainz") && out.includes("Ferrari"), "best option swaps Alonso/Red Bull for Sainz/Ferrari");
  assert.ok(out.includes("+5.4"), "same mean gain as Python");
  assert.ok(out.includes("保守 +1.4"), "a cautious figure next to the gain (5.4 x 0.25)");
  assert.ok(out.includes("實際多 4.5 分"), "the track record is in the tooltip of the cautious figure");
  assert.ok(!out.includes("提醒：這些增益是從上萬種組合"), "the long warning text is gone");
  assert.ok(!out.includes("要在遊戲裡實際換人才算數"), "the closing note is gone");
  const win = $("swapModalBody").innerHTML;
  assert.ok(win.includes("平均增益最高") && win.includes("最差增益最高"), "two columns in the window");
  assert.ok(win.indexOf("平均增益最高") < win.indexOf("最差增益最高"), "mean gain on the left");
  assert.ok(win.includes("檢查了") && win.includes("單站結果有多不確定"), "the explanation is inside the window");
  assert.ok(!$("optimizerResults").innerHTML.includes("檢查了"), "the page itself no longer carries the explanation");
  assert.ok(!$("swapModal").classList.contains("hidden"), "the window opens by itself");
  assert.strictEqual((win.match(/>套用</g) || []).length, 4, "two options per column");
  assert.ok(win.includes("text-base font-bold") && win.includes("→"), "the swap is written large with an arrow");
  assert.ok(out.includes("贏過目前陣容"), "win probability shown for each option");
  assert.ok(out.includes("單站結果有多不確定"), "spread of the current lineup shown");
  assert.ok(out.includes("價格預期變動"), "expected price change of the lineup shown");
  const p = /贏過目前陣容 <b[^>]*>(\d+)%/.exec(out);
  assert.ok(p && +p[1] >= 50 && +p[1] <= 65, "best option wins about 57% of the time, got " + (p && p[1]));
});

test("after applying a swap suggestion the next calculation starts from the lineup before it", () => {
  $("budgetInput").value = "134.4"; $("freeTransfersSelect").value = "2"; $("maxSwapsSelect").value = "3";
  const orig = { C: ["Mercedes", "Red Bull Racing"].map(idByName), D: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  T.selC = [...orig.C]; T.selD = [...orig.D];
  T.updateUI(); T.runOptimizer();
  const first = swapOut();
  const m = /applySwap\((\[[^)]*?\]), (\[[^)]*?\])\)/.exec($("swapModalBody").innerHTML.replace(/&quot;/g, '"'));
  assert.ok(m, "the window has apply buttons that go through applySwap");
  T.applySwap(JSON.parse(m[1]), JSON.parse(m[2]));
  assert.notDeepStrictEqual([...T.selD].sort(), [...orig.D].sort(), "the lineup did change");
  T.runOptimizer();
  const again = swapOut();
  assert.ok(again.includes("套用建議之前的陣容計算"), "the page says it starts from the earlier lineup");
  assert.ok(again.includes("24389"), "same number of combinations as from the original lineup");
  assert.ok(again.includes("+5.4"), "same best gain as the first time, not a smaller one from the changed lineup");
  // a hand edit forgets the old lineup
  const d = [...T.selD]; d[0] = idByName("Max Verstappen"); T.selD = d;
  T.runOptimizer();
  assert.ok(!swapOut().includes("套用建議之前的陣容計算"), "after a hand edit the current lineup is the base");
  // going back
  T.selC = [...orig.C]; T.selD = [...orig.D]; T.updateUI(); T.runOptimizer();
  T.applySwap(JSON.parse(m[1]), JSON.parse(m[2]));
  T.undoSwap();
  assert.deepStrictEqual([...T.selD].sort(), [...orig.D].sort(), "undo puts the original drivers back");
  assert.strictEqual(T.swapUndo, null);
});

test("the applied option is greyed out, and the other kind of advice also starts from the original lineup", () => {
  $("budgetInput").value = "134.4"; $("freeTransfersSelect").value = "2"; $("maxSwapsSelect").value = "3";
  const orig = { C: ["Mercedes", "Red Bull Racing"].map(idByName), D: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  T.selC = [...orig.C]; T.selD = [...orig.D]; T.updateUI(); T.runOptimizer();
  const m = /applySwap\((\[[^)]*?\]), (\[[^)]*?\])\)/.exec($("swapModalBody").innerHTML.replace(/&quot;/g, '"'));
  T.applySwap(JSON.parse(m[1]), JSON.parse(m[2]));
  T.runOptimizer();
  const win = $("swapModalBody").innerHTML;
  assert.ok(win.includes("已套用") && /disabled[^>]*>已套用/.test(win), "the option that is the current lineup is greyed out");
  const greyed = (win.match(/>已套用</g) || []).length, open = (win.match(/>套用</g) || []).length;
  assert.strictEqual(greyed + open, 4, "still two options per column; the same option can sit in both columns");
  assert.ok(greyed >= 1 && open >= 1, "only the applied one is greyed, the others stay clickable");
  // the chip advice starts from the lineup before the swap too
  const b = T.swapBase();
  assert.ok(b.fromUndo && T.lineupKeyOf(b.constructors, b.drivers) === T.lineupKeyOf(orig.C, orig.D), "the shared origin is the lineup before the swap");
  T.runChips();
  assert.ok(T.lastChipRes && T.lastChipRes.lineups, "chip advice was computed");
  T.selC = [...orig.C]; T.selD = [...orig.D]; T.updateUI();
});

test("after the lineup is confirmed the teams and drivers cannot change until the confirmation is undone; trial lineups never sync", () => {
  $("budgetInput").value = "134.4";
  const C = ["Mercedes", "Red Bull Racing"].map(idByName);
  const D = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.selC = [...C]; T.selD = [...D]; T.updateUI();
  const before = T.pushRequests;
  // trial changes: the lineup moves, nothing goes to the account
  T.toggleSelect("driver", D[0]); T.updateUI();
  T.selD = [...D]; T.updateUI(); T.saveCurrentProfile();
  assert.strictEqual(T.pushRequests, before, "trial lineups do not sync");
  assert.strictEqual(T.hasUnsyncedChanges(), true);
  assert.ok(!$("selectedDriversGrid").innerHTML.includes("✓"), "nothing is locked before the confirmation");
  // confirm: one sync, then locked
  assert.strictEqual(T.confirmLineup(), true);
  const afterConfirm = T.pushRequests;
  assert.ok(afterConfirm > before, "the confirmation syncs");
  assert.strictEqual(T.lineupLocked(), true);
  const alerts = []; const oldAlert = global.alert; global.alert = m => alerts.push(m);
  try {
    T.toggleSelect("driver", D[0]); T.openPicker("driver", 0); T.applySwap([...C], [...D]);
    T.restoreLastLineup();
    assert.deepStrictEqual([...T.selD].sort(), [...D].sort(), "the drivers did not move");
    assert.deepStrictEqual([...T.selC].sort(), [...C].sort());
    assert.ok(alerts.length >= 3, "the person is told why");
    assert.strictEqual(T.pickerTarget, null, "the picker did not open");
    assert.ok($("selectedDriversGrid").innerHTML.includes("✓") && !$("selectedDriversGrid").innerHTML.includes("移出陣容"), "slots show the confirmation and have no remove button");
    // the swap window can still be read but its apply buttons are off
    T.runOptimizer();
    const win = $("swapModalBody").innerHTML;
    assert.ok(win.includes("已鎖定") && !win.includes("onclick=\"applySwap"), "apply buttons are switched off");
    // undo the confirmation: free again
    T.confirmLineup();
    assert.strictEqual(T.lineupLocked(), false);
    T.toggleSelect("driver", D[0]);
    assert.strictEqual(T.selD.length, 4, "the driver can be removed again");
  } finally {
    global.alert = oldAlert;
    T.raceLog = []; T.chipLog = []; T.selC = [...C]; T.selD = [...D]; T.updateUI();
  }
});

test("windows: the sheet height follows the visible screen, the swap window has a close button at the bottom, the page behind stays still", () => {
  assert.strictEqual((html.match(/max-height:min\(88vh,88dvh\)/g) || []).length, 3, "the three sheets use the dynamic viewport height");
  const m = /id="swapModal"[\s\S]*?<\/div>\s*<\/div>\s*<\/div>/.exec(html);
  assert.ok(m && /onclick="closeSwapModal\(\)"[^>]*>關閉</.test(m[0]), "bottom close button");
  assert.ok(html.includes("function watchModalScroll") && html.includes("document.body.style.overflow"));
});

test("when the game moves on to the next race, the confirmed lineup unlocks by itself and the team carries over", () => {
  $("budgetInput").value = "134.4";
  const C = ["Mercedes", "Red Bull Racing"].map(idByName);
  const D = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.selC = [...C]; T.selD = [...D]; T.updateUI();
  const season = T.epPayload.season, was = season.current;
  try {
    assert.strictEqual(T.confirmLineup(), true);
    assert.strictEqual(T.lineupLocked(), true);
    season.current = was + 1;                      // the next prediction file says the next gameday is the current one
    T.updateUI();
    assert.strictEqual(T.lineupLocked(), false, "the new race has no confirmation yet");
    assert.deepStrictEqual([...T.selD].sort(), [...D].sort(), "the team that was held carries over");
    assert.ok($("confirmLineupBtn").textContent.includes("確認陣容") && !$("confirmLineupBtn").textContent.includes("✓"), "the button asks for a new confirmation");
    T.toggleSelect("driver", D[0]);
    assert.strictEqual(T.selD.length, 4, "changes are possible again");
  } finally {
    season.current = was; T.raceLog = []; T.chipLog = []; T.selC = [...C]; T.selD = [...D]; T.updateUI();
  }
});

test("the season is named by season.year, not by the date the prediction file was generated", () => {
  const season = T.epPayload.season, was = season.year, gen = T.epPayload.generated_at;
  try {
    season.year = 2026; T.epPayload.generated_at = "2027-01-05T00:00:00Z";
    assert.strictEqual(T.currentSeason(), 2026);
    delete season.year;
    assert.strictEqual(T.currentSeason(), 2027, "without season.year it falls back to the generated date");
  } finally { if (was === undefined) delete season.year; else season.year = was; T.epPayload.generated_at = gen; }
});

test("a trial lineup is not kept on this device: a reload brings back the last confirmed lineup", () => {
  $("budgetInput").value = "134.4";
  const C = ["Mercedes", "Red Bull Racing"].map(idByName);
  const D = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  const trial = idByName("Lance Stroll");
  const season = T.epPayload.season, was = season.current;
  const stored = () => JSON.parse(JSON.stringify(T.store.profiles[T.store.active]));
  try {
    T.selC = [...C]; T.selD = [...D]; T.updateUI();
    T.confirmLineup();
    season.current = was + 1; T.updateUI();                       // next race, nothing confirmed yet
    T.selD = [trial, ...D.slice(1)]; T.updateUI(); T.saveCurrentProfile();
    assert.deepStrictEqual([...stored().drivers].sort(), [...D].sort(), "the trial lineup is only on the screen");
    T.confirmLineup();
    assert.deepStrictEqual([...stored().drivers].sort(), [trial, ...D.slice(1)].sort(), "confirming keeps it");
  } finally {
    season.current = was; T.raceLog = []; T.chipLog = []; T.selC = [...C]; T.selD = [...D]; T.updateUI(); T.saveCurrentProfile();
  }
});

test("Wildcard and Limitless say that no free change is carried to the next race", () => {
  const c0 = [...T.selC], d0 = [...T.selD];
  try {
    T.openChipModal("wildcard");
    assert.ok($("chipModalBody").innerHTML.includes("不會留下免費換人額度"));
    T.closeChipModal();
    T.openChipModal("x3_boost");
    assert.ok(!$("chipModalBody").innerHTML.includes("不會留下免費換人額度"));
    T.closeChipModal();
  } finally { T.selC = c0; T.selD = d0; T.updateUI(); }
});

test("without error data the page still works and just leaves the probabilities out", async () => {
  const saved = JSON.parse(JSON.stringify(T.epPayload));
  delete T.epPayload.risk;
  T.updateUI(); T.runOptimizer();
  const out = swapOut();
  assert.ok(out.includes("Carlos Sainz") && !out.includes("贏過目前陣容"));
  Object.assign(T.epPayload, { risk: saved.risk });
  T.updateUI();
});

test("applying an option fills the lineup", () => {
  const cIds = ["Mercedes", "Ferrari"].map(idByName);
  const dIds = ["Kimi Antonelli", "Oscar Piastri", "Sergio Perez", "Gabriel Bortoleto", "Carlos Sainz"].map(idByName);
  T.applyCombo(cIds, dIds);
  assert.deepStrictEqual(T.selC, cIds);
  assert.deepStrictEqual(T.selD, dIds);
});

test("per-user settings are saved with the profile and restored", () => {
  $("freeTransfersSelect").value = "3"; $("maxSwapsSelect").value = "2";
  T.saveCurrentProfile();
  const p = T.store.profiles[T.store.active];
  assert.strictEqual(p.freeTransfers, "3"); assert.strictEqual(p.maxSwaps, "2");
  assert.ok(!("optMode" in p), "the PPM mode is gone from the profile");
  $("freeTransfersSelect").value = "2"; $("maxSwapsSelect").value = "3";
  T.applyProfile(T.store.active);
  assert.strictEqual($("freeTransfersSelect").value, "3"); assert.strictEqual($("maxSwapsSelect").value, "2");
  $("freeTransfersSelect").value = "2"; $("maxSwapsSelect").value = "3"; T.saveCurrentProfile();
});

test("an incomplete lineup gives whole-lineup suggestions, not an error", () => {
  T.selC = []; T.selD = [];
  T.runOptimizer();
  assert.ok(swapOut().includes("從零開始選"));
});

test("a new season: last season's records stay out, the chips are free again, an empty lineup still gets advice", async () => {
  const next = JSON.parse(JSON.stringify(sample));
  const old = { ...T.epPayload.season };
  next.season = { ...next.season, year: 2027, gamedays: 24, current: 1, remaining: 24, sprint_gamedays: [2, 6, 8, 11, 13, 15, 17, 19, 21, 23],
    sprint_flags: Array.from({ length: 24 }, (_, i) => [2, 6, 8, 11, 13, 15, 17, 19, 21, 23].includes(i + 1)) };
  const realFetch = global.fetch;
  const C = ["Mercedes", "Red Bull Racing"].map(idByName);
  const D = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  try {
    T.selC = [...C]; T.selD = [...D]; T.updateUI(); T.confirmLineup();         // a 2026 record of this lineup
    global.fetch = async url => url.includes("web_predictions.json") ? { ok: true, status: 200, json: async () => next } : realFetch(url);
    await T.fetchPredictions(false);
    T.updateUI();
    assert.strictEqual(T.currentSeason(), 2027);
    assert.strictEqual(T.raceEntry(), null, "the 2026 record is not this season's");
    assert.strictEqual(T.lineupLocked(), false);
    assert.ok(T.chipEntry("wildcard") === null, "chips of last season are free again");
    T.selC = []; T.selD = [];
    T.updateUI(); T.runOptimizer();
    assert.ok(swapOut().includes("從零開始選"), "an empty lineup still gets whole-lineup advice");
  } finally {
    global.fetch = realFetch;
    T.epPayload.season = old;
    await T.fetchPredictions(false);
    T.raceLog = []; T.chipLog = []; T.selC = [...C]; T.selD = [...D]; T.updateUI();
  }
});

test("when the prediction file cannot be loaded the cached copy is kept", async () => {
  predictionsOk = false;
  const ok = await T.fetchPredictions(false);
  assert.strictEqual(ok, false);
  assert.ok(T.epPayload, "cached predictions stay");
  assert.ok($("epInfo").innerHTML.includes("載入失敗"));
  predictionsOk = true;
});

test("html escaping of adjustment reasons", async () => {
  const bad = JSON.parse(JSON.stringify(sample));
  bad.adjustments = [{ name: "Ferrari", delta: -4.8, reason: "<img src=x onerror=alert(1)>" }];
  const realFetch = global.fetch;
  global.fetch = async url => url.includes("web_predictions.json") ? { ok: true, status: 200, json: async () => bad } : realFetch(url);
  await T.fetchPredictions(false);
  global.fetch = realFetch;
  assert.ok(!$("epInfo").innerHTML.includes("<img"), "reason text is escaped");
  assert.ok($("epInfo").innerHTML.includes("&lt;img"));
});

test("chip panel: values, plan and advice for the lineup", () => {
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  $("budgetInput").value = "134.4"; $("freeTransfersSelect").value = "2";
  T.updateUI();
  T.runChips();
  const out = $("chipResults").innerHTML;
  for (const name of ["x3 Boost", "Autopilot", "No Negative", "Wildcard", "Limitless", "Final Fix"]) assert.ok(out.includes(name), name);
  assert.ok(out.includes("第 23 站（共 23 站），還剩 1 站"), "season line");
  assert.ok(out.includes("建議這站用"), "the final race: the best chip is to be used now");
  assert.ok(out.includes("90%"), "ranges for the simulated chips");
  assert.ok(out.includes("逐站排程"), "race by race schedule shown");
  assert.ok(out.includes("Abu Dhabi") && out.includes("Limitless"), "the race name from the calendar and the chip planned for it");
  assert.ok(out.includes("實際得分 vs 模型預期"), "the actual-vs-expected table replaces the explanation text");
});

test("chip panel: a used chip is greyed out and cannot be clicked, it is excluded from the advice and saved with the profile", () => {
  T.chipLog = []; T.raceLog = [];
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")];
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  T.setAdviceTab("chips");
  let btn = $("chipButtons").innerHTML;
  assert.strictEqual((btn.match(/onclick="openChipModal/g) || []).length, 6, "six chips can be clicked at first");
  assert.ok(!btn.includes("disabled"));
  T.setPendingChip("limitless");
  assert.strictEqual(T.pendingChip, "limitless");
  assert.ok($("confirmLineupBtn").textContent.includes("Limitless"), "the button at the top right says which chip comes with the lineup");
  assert.ok(T.usedChips().length === 0, "choosing a chip does not use it yet");
  const thisRace = T.epPayload.season.current;
  T.epPayload.season.current = thisRace - 1;          // Limitless in the race before, x3 Boost in this one (one chip per race)
  T.confirmLineup();
  T.epPayload.season.current = thisRace;
  T.setPendingChip("x3_boost"); T.confirmLineup();
  btn = $("chipButtons").innerHTML;
  assert.strictEqual((btn.match(/onclick="openChipModal/g) || []).length, 4, "two chips are no longer clickable");
  assert.strictEqual((btn.match(/disabled/g) || []).length, 2, "and are disabled");
  assert.ok(btn.includes("chip-used") && btn.includes("已使用 · 第 23 站"));
  T.openChipModal("limitless");
  assert.strictEqual(T.chipModalChip, null, "a used chip does not open the window");
  T.runChips();
  assert.ok(($("chipResults").innerHTML.match(/已用過/g) || []).length === 2, "the advice treats them as used");
  T.saveCurrentProfile();
  const p = T.store.profiles[T.store.active];
  assert.deepStrictEqual(p.chipsUsed.slice().sort(), ["limitless", "x3_boost"]);
  assert.strictEqual(p.chipLog.length, 2);
  T.chipLog = [];
  T.applyProfile(T.store.active);
  assert.deepStrictEqual(T.usedChips().sort(), ["limitless", "x3_boost"], "restored from the saved profile");
  T.unmarkChip("limitless"); T.unmarkChip("x3_boost");
  assert.deepStrictEqual(T.usedChips(), []);
  T.raceLog = [];
  T.saveCurrentProfile();
});

test("chip panel: clicking a chip opens a window with the lineup for that chip, and the use can be recorded with the lineup", () => {
  T.chipLog = [];
  const lineupC = [idByName("Mercedes"), idByName("Red Bull Racing")];
  const lineupD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.selC = lineupC; T.selD = lineupD; T.updateUI();
  T.openChipModal("wildcard");
  assert.strictEqual(T.chipModalChip, "wildcard");
  assert.ok(!$("chipModal").classList.contains("hidden"), "the window is open");
  assert.strictEqual($("chipModalTitle").textContent, "Wildcard");
  const body = $("chipModalBody").innerHTML;
  assert.ok(body.includes("換人") && body.includes("→"), "swaps are shown");
  assert.ok(body.includes("換完的陣容") && body.includes("車手") && body.includes("車隊") && body.includes("加倍"), "and the whole lineup");
  const foot = $("chipModalFooter").innerHTML;
  assert.ok(foot.includes("useChip()") && foot.includes("套用陣容，這站用Wildcard"), "one button applies the lineup and records the chip");
  assert.ok(!foot.includes("applyChipLineup()") && !foot.includes("setPendingChip("), "the two old buttons are gone");
  // apply the lineup: the selection becomes the recommended lineup
  T.applyChipLineup();
  assert.ok($("chipModal").classList.contains("hidden"));
  assert.notDeepStrictEqual(T.selD.slice().sort(), lineupD.slice().sort(), "the lineup changed");
  assert.strictEqual(T.selD.length, 5); assert.strictEqual(T.selC.length, 2);
  // choose the chip, then confirm the lineup: the race, the lineup held at that moment and the chip are recorded together
  const held = { c: T.selC.slice(), d: T.selD.slice() };
  T.openChipModal("autopilot");
  T.setPendingChip("autopilot");
  assert.ok($("chipModal").classList.contains("hidden"));
  assert.strictEqual(T.chipEntry("autopilot"), null, "not recorded before the lineup is confirmed");
  assert.ok($("chipButtons").innerHTML.includes("這站要用"));
  T.setPendingChip("autopilot");
  assert.strictEqual(T.pendingChip, null, "choosing it again cancels");
  T.setPendingChip("autopilot");
  const held2 = { c: T.selC.slice(), d: T.selD.slice() };      // cancelling put the lineup from before the advice back
  assert.ok(T.confirmLineup());
  const e = T.chipEntry("autopilot");
  assert.ok(e && e.race === 23 && e.season === 2026);
  assert.deepStrictEqual(e.drivers, held2.d); assert.deepStrictEqual(e.constructors, held2.c);
  assert.ok(e.names.drivers.length === 5 && typeof e.names.drivers[0] === "string");
  const r = T.raceEntry();
  assert.ok(r && r.chip === "autopilot" && r.race === 23);
  assert.ok($("confirmLineupBtn").textContent.includes("已確認"), "the button shows that the race is confirmed");
  assert.ok($("chipLogBox").innerHTML.includes("Autopilot") && $("chipLogBox").innerHTML.includes("第 23 站"), "the record is listed");
  // changing the lineup afterwards asks for a new confirmation, which replaces the record of the race
  const swapIn = ["Lewis Hamilton", "Lando Norris", "Charles Leclerc"].map(idByName).find(id => !T.selD.includes(id));
  $("budgetInput").value = "400";      // the old lineup plus an expensive driver may be over the 134.4 budget
  T.selD = [...T.selD.slice(0, 4), swapIn]; T.updateUI();
  assert.ok($("confirmLineupBtn").textContent.includes("重新確認"));
  T.confirmLineup();
  assert.strictEqual(T.raceLog.length, 1, "one record per race");
  assert.ok(T.raceEntry().drivers.includes(swapIn));
  assert.strictEqual(T.chipLog.length, 1, "the chip stays recorded once");
  // an incomplete lineup cannot be confirmed
  T.selD = T.selD.slice(0, 3); T.updateUI();
  assert.strictEqual(T.confirmLineup(), false);
  T.selC = lineupC; T.selD = lineupD; T.updateUI(); T.runChips();
  // Final Fix has no lineup of its own but still opens
  T.openChipModal("final_fix");
  assert.ok($("chipModalBody").innerHTML.includes("沒有專屬的陣容建議"));
  T.closeChipModal();
  T.chipLog = []; T.raceLog = [];
});

test("chip window: a change is written as the old name, an arrow and the new name, in large type", () => {
  const out = ["Oscar Piastri", "Gabriel Bortoleto", "Red Bull Racing"].map(idByName);
  const inn = ["Oliver Bearman", "Max Verstappen", "Ferrari"].map(idByName);
  const pairs = T.swapPairs(out, inn);
  assert.strictEqual(pairs.length, 3);
  const name = id => T.findItemById(id).name;
  const map = Object.fromEntries(pairs.map(([a, b]) => [name(a), name(b)]));
  assert.strictEqual(map["Red Bull Racing"], "Ferrari", "constructors are swapped for constructors");
  assert.strictEqual(map["Oscar Piastri"], "Max Verstappen", "the more expensive driver is replaced by the more expensive one");
  assert.strictEqual(map["Gabriel Bortoleto"], "Oliver Bearman");
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")];
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI(); T.runChips();
  T.openChipModal("wildcard");
  const body = $("chipModalBody").innerHTML;
  assert.ok(body.includes("→") && body.includes("text-base font-bold"), "name, arrow, name in larger type");
  assert.ok(!body.includes("換出") && !body.includes("換入"), "no separate lists of players out and in");
  T.closeChipModal();
});

test("Limitless: no budget check, advice for other chips from the lineup before it, restore after the race time, confirm toggles", () => {
  const base = { c: [idByName("Mercedes"), idByName("Red Bull Racing")],
                 d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const reset = () => { T.chipLog = []; T.raceLog = []; T.selC = base.c.slice(); T.selD = base.d.slice(); $("budgetInput").value = "134.4"; T.updateUI(); };
  const lock = T.epPayload.season.lock;
  reset(); T.runChips();
  // x3 Boost: the window says who gets x3 and who gets x2
  T.openChipModal("x3_boost");
  assert.ok(/（x3）、.*（x2）/.test($("chipModalBody").innerHTML.replace(/<[^>]*>/g, "")), "x3 and x2 are both named");
  T.closeChipModal();
  // Limitless: its lineup is far above the budget, which is fine for this race
  T.openChipModal("limitless");
  T.applyChipLineup();
  assert.strictEqual(T.pendingChip, "limitless");
  const cost = () => [...T.selC, ...T.selD].reduce((s, id) => s + T.findItemById(id).price, 0);
  assert.ok(cost() > 134.4 + 10, "the lineup costs much more than the budget");
  assert.ok($("budgetWarning").classList.contains("hidden"), "no red warning");
  assert.ok(!$("budgetLimitlessNote").classList.contains("hidden"), "a note says that the budget does not count");
  // advice for another chip is computed from the lineup before Limitless: no over-budget suggestion
  T.openChipModal("x3_boost");
  const x3 = T.epPayload && $("chipModalBody").innerHTML;
  assert.ok(!x3.includes("請先選滿"), "the advice does not fail");
  const baseCost = [...base.c, ...base.d].reduce((s, id) => s + T.findItemById(id).price, 0);
  assert.ok(Math.abs(T.lastChipRes.lineups.current.cost - baseCost) < 1e-6, "the advice is computed from the lineup before Limitless");
  assert.ok(Object.values(T.lastChipRes.lineups.chips).every(l => l.cost <= 134.4 + 1e-6 || l === T.lastChipRes.lineups.chips.limitless), "no other chip suggests more than the budget");
  T.closeChipModal();
  // confirming records the Limitless lineup and keeps it until the race time has passed
  const limitlessLineup = T.selD.slice();
  assert.strictEqual(T.confirmLineup(), true);
  assert.ok(T.chipEntry("limitless") && T.raceEntry().chip === "limitless");
  assert.deepStrictEqual(T.chipEntry("limitless").drivers, limitlessLineup);
  assert.deepStrictEqual(T.selD, limitlessLineup, "the lineup stays as it is before the race is over");
  assert.ok($("budgetWarning").classList.contains("hidden"), "still no budget warning");
  assert.ok($("confirmLineupBtn").textContent.includes("已確認"));
  assert.strictEqual(T.pendingChip, null);
  // advice for another chip still uses the lineup before Limitless
  T.openChipModal("autopilot");
  assert.ok(!$("chipModalBody").innerHTML.includes("請先選滿"));
  assert.ok(Math.abs(T.lastChipRes.lineups.current.cost - baseCost) < 1e-6, "also after confirming");
  T.closeChipModal();
  // a second press on the confirm button undoes the confirmation: Limitless is chosen again, nothing recorded
  assert.strictEqual(T.confirmLineup(), "undone");
  assert.strictEqual(T.raceEntry(), null);
  assert.strictEqual(T.chipEntry("limitless"), null);
  assert.strictEqual(T.pendingChip, "limitless");
  assert.deepStrictEqual(T.selD, limitlessLineup, "the lineup is as before confirming");
  assert.ok($("confirmLineupBtn").textContent.includes("確認陣容"));
  // confirm again, then the race time passes (lock more than three days ago): the lineup goes back
  assert.strictEqual(T.confirmLineup(), true);
  T.epPayload.season.lock = new Date(Date.now() - 4 * 86400000).toISOString();
  T.updateUI();
  assert.deepStrictEqual(T.selD, base.d, "restored after the race time");
  assert.deepStrictEqual(T.selC, base.c);
  assert.ok($("confirmLineupBtn").textContent.includes("已確認"), "the race still counts as confirmed");
  assert.ok($("budgetLimitlessNote").classList.contains("hidden"), "the note is gone");
  assert.strictEqual(T.raceEntry().restored, true);
  T.epPayload.season.lock = lock;
  // choosing Limitless and then another chip: the lineup goes back, the other chip is chosen
  reset();
  T.runChips(); T.openChipModal("limitless"); T.applyChipLineup();
  assert.strictEqual(T.pendingChip, "limitless");
  T.setPendingChip("wildcard");
  assert.strictEqual(T.pendingChip, "wildcard");
  assert.deepStrictEqual(T.selD, base.d, "the lineup before Limitless is back");
  // a confirmed Limitless race followed by another chip: the confirmation is undone first, one chip per race
  reset();
  T.runChips(); T.openChipModal("limitless"); T.applyChipLineup(); T.confirmLineup();
  assert.ok(T.chipEntry("limitless"));
  T.setPendingChip("autopilot");
  assert.strictEqual(T.chipEntry("limitless"), null, "Limitless is not used any more");
  assert.strictEqual(T.pendingChip, "autopilot");
  assert.deepStrictEqual(T.selD, base.d);
  // the lineup can be confirmed again without choosing a chip: the chip of the race stays
  T.confirmLineup();
  assert.strictEqual(T.raceEntry().chip, "autopilot");
  T.selD = [...base.d.slice(0, 4), idByName("Lewis Hamilton")]; T.updateUI();
  assert.ok($("confirmLineupBtn").textContent.includes("重新確認"));
  T.confirmLineup();
  assert.strictEqual(T.raceEntry().chip, "autopilot", "re-confirming keeps the chip of the race");
  assert.strictEqual(T.chipLog.length, 1);
  // without Limitless an over-budget lineup is refused
  reset();
  T.selC = [idByName("Mercedes"), idByName("Ferrari")]; T.selD = ["Max Verstappen", "Lewis Hamilton", "Lando Norris", "Charles Leclerc", "Kimi Antonelli"].map(idByName);
  T.updateUI();
  assert.ok(!$("budgetWarning").classList.contains("hidden"), "the red warning is back");
  assert.strictEqual(T.confirmLineup(), false);
  reset();
});

test("transfer slots: a free change left over from the last race is recorded and the third change is charged", () => {
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const cur = T.epPayload.season.current;
  const select = $("freeTransfersSelect");
  $("budgetInput").value = "400";                       // the budget is not what is tested here
  const fresh = () => { T.chipLog = []; T.raceLog = []; T.updateUI(); };
  const at = (race, c, d, free) => { T.epPayload.season.current = race; select.value = String(free); T.selC = c.slice(); T.selD = d.slice(); T.updateUI(); };
  // race 21: first lineup, no earlier record, so nothing can be counted yet
  fresh();
  at(cur - 2, A.c, A.d, 2);
  assert.ok($("freeInfo").innerHTML.includes("沒有上一站的確認紀錄"));
  T.confirmLineup();
  assert.strictEqual(T.raceEntry().changes, null);
  assert.strictEqual(T.raceEntry().carry, null, "unknown without an earlier lineup");
  // race 22: one change of two free ones used, so one is left over for race 23
  const B = { c: A.c, d: [...A.d.slice(0, 4), idByName("Lewis Hamilton")] };
  at(cur - 1, B.c, B.d, 2);
  assert.ok($("freeInfo").innerHTML.includes("比上一站換了") && $("freeInfo").innerHTML.includes(">1<") && $("freeInfo").innerHTML.includes("不扣分"));
  T.confirmLineup();
  let e = T.raceEntry();
  assert.deepStrictEqual([e.free, e.changes, e.penalty, e.carry], [2, 1, 0, true], "one change used, one slot left");
  assert.ok($("freeInfo").innerHTML.includes("下一站會多 1 次免費換人"), "the page says that the next race has an extra slot");
  // race 23: three free changes, taken from the record of race 22
  T.epPayload.season.current = cur; T.updateUI();
  assert.deepStrictEqual(T.plannedFree(), { free: 3, extra: true });
  assert.strictEqual(select.value, "3", "the setting follows the record");
  assert.ok($("freeInfo").innerHTML.includes("含前一站留下的 1 次"));
  // three changes against race 22 are free now, a fourth costs 10
  const three = { c: [idByName("Ferrari"), idByName("McLaren")], d: [...B.d.slice(0, 4), idByName("Max Verstappen")] };
  T.selC = three.c; T.selD = three.d; T.updateUI();
  assert.strictEqual(T.transferStatus().changes, 3);
  assert.strictEqual(T.transferStatus().penalty, 0, "three changes with three free ones");
  T.selD = ["Max Verstappen", "Lando Norris", "Charles Leclerc", "Kimi Antonelli", "Gabriel Bortoleto"].map(idByName); T.updateUI();
  assert.ok(T.transferStatus().changes >= 4, "four or more changes");
  assert.strictEqual(T.transferStatus().penalty, 10 * Math.max(0, T.transferStatus().changes - 3));
  // a Wildcard or Limitless race leaves no extra slot: the next race has two free changes again
  for (const chip of ["wildcard", "limitless"]) {
    fresh();
    at(cur - 2, A.c, A.d, 2); T.confirmLineup();
    at(cur - 1, B.c, B.d, 2); T.setPendingChip(chip); T.confirmLineup();
    assert.strictEqual(T.raceEntry().carry, false, chip);
    T.epPayload.season.current = cur; T.updateUI();
    assert.deepStrictEqual(T.plannedFree(), { free: 2, extra: false }, chip);
  }
  // race 22 again but two changes used: no slot is left over and the third change costs 10
  fresh();
  at(cur - 2, A.c, A.d, 2); T.confirmLineup();
  const C = { c: [idByName("Ferrari"), A.c[1]], d: [...A.d.slice(0, 4), idByName("Lewis Hamilton")] };
  at(cur - 1, C.c, C.d, 2); T.confirmLineup();
  assert.deepStrictEqual([T.raceEntry().changes, T.raceEntry().carry], [2, false], "both free changes used");
  T.epPayload.season.current = cur; T.updateUI();
  assert.deepStrictEqual(T.plannedFree(), { free: 2, extra: false });
  assert.strictEqual(select.value, "2");
  const D = { c: [idByName("McLaren"), idByName("Mercedes")], d: [...C.d.slice(0, 3), idByName("Max Verstappen"), idByName("Lando Norris")] };
  T.selC = D.c; T.selD = D.d; T.updateUI();
  const st = T.transferStatus();
  assert.ok(st.changes >= 3 && st.penalty === 10 * (st.changes - 2), "from the third change on every change costs 10");
  assert.ok($("freeInfo").innerHTML.includes("扣"), "and the page says so");
  // Wildcard and Limitless: no limit, no penalty
  T.setPendingChip("wildcard");
  assert.strictEqual(T.transferStatus().unlimited, true);
  assert.strictEqual(T.transferStatus().penalty, 0);
  assert.ok($("freeInfo").innerHTML.includes("不限次數"));
  T.setPendingChip("wildcard");
  fresh();
  T.epPayload.season.current = cur; select.value = "2"; T.updateUI();
});

test("after switching from Limitless to another chip the change rule still applies: the third change costs", () => {
  const base = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  T.chipLog = []; T.raceLog = []; T.selC = base.c.slice(); T.selD = base.d.slice(); $("budgetInput").value = "134.4"; T.updateUI();
  T.runChips(); T.openChipModal("limitless"); T.applyChipLineup();
  assert.strictEqual(T.pendingChip, "limitless");
  for (const free of ["0", "1", "2"]) {
    $("freeTransfersSelect").value = free;
    T.setPendingChip("x3_boost");                       // drops Limitless, back to the lineup before it
    assert.deepStrictEqual(T.selD, base.d);
    T.runChips();
    const L = T.lastChipRes.lineups.chips;
    for (const k of ["x3_boost", "autopilot", "no_negative"]) {
      assert.strictEqual(L[k].penalty, 10 * Math.max(0, L[k].transfers - Number(free)), `${k} with ${free} free changes`);
      assert.ok(L[k].cost <= 134.4 + 1e-6, `${k} stays inside the budget`);
    }
    T.setPendingChip("x3_boost");                       // cancel
    T.openChipModal("limitless"); T.applyChipLineup();
  }
  T.setPendingChip("limitless");
  T.chipLog = []; T.raceLog = []; $("freeTransfersSelect").value = "2"; T.updateUI();
});

test("an empty lineup (first race of the season) still gets chip advice with a whole lineup", () => {
  $("budgetInput").value = "100";
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  T.selC = []; T.selD = []; T.updateUI();
  T.runChips();
  assert.ok(T.lastChipRes, "advice exists although nothing is picked");
  assert.ok(!$("chipResults").innerHTML.includes("請先選滿"), "no demand to pick first");
  for (const chip of ["x3_boost", "autopilot", "no_negative"]) {
    T.openChipModal(chip);
    const body = $("chipModalBody").innerHTML;
    assert.ok(body.includes("換完的陣容") && body.includes("陣容還是空的") && body.includes("不扣分"), chip);
    assert.ok(!body.includes("→"), "no swaps from an empty lineup");
    T.applyChipLineup();
    assert.strictEqual(T.selD.length, 5); assert.strictEqual(T.selC.length, 2);
    const cost = [...T.selC, ...T.selD].reduce((s, id) => s + T.findItemById(id).price, 0);
    assert.ok(cost <= 100 + 1e-9, "inside the budget");
    T.revertChipLineup(); T.openChipModal(chip); T.applyChipLineup(); T.setPendingChip(chip); T.setPendingChip(chip);
    assert.strictEqual(T.selD.length, 0, "cancelling the chip empties the lineup again");
    T.closeChipModal();
  }
  $("budgetInput").value = "400";
});

test("an empty lineup also gets whole-lineup suggestions in the transfer tab", () => {
  $("budgetInput").value = "100";
  T.selC = []; T.selD = []; T.updateUI();
  T.runOptimizer();
  const h = swapOut();
  assert.ok(!h.includes("請先選滿") && h.includes("從零開始選") && h.includes("預期得分最高") && h.includes("最穩"));
  assert.ok((h.match(/>套用</g) || []).length >= 3, "apply buttons");
  assert.ok(!h.includes("換出"), "no swaps");
  T.selD = ["Kimi Antonelli", "Oscar Piastri"].map(idByName); T.updateUI();     // a half-filled lineup is treated the same
  T.runOptimizer();
  assert.ok(swapOut().includes("從零開始選"));
  $("budgetInput").value = "400";
});

test("chip details: explanation text is gone, actual points are compared with the model's expected points race by race and in total", () => {
  $("budgetInput").value = "134.4";
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  const cur = T.epPayload.season.current;
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI(); T.runChips();
  let h = $("chipResults").innerHTML;
  for (const gone of ["增益 = 用這個晶片", "排程：一站只能用", "估計值有誤差", "Final Fix：今年資料", "的價值主要來自"]) assert.ok(!h.includes(gone), gone);
  assert.ok(h.includes("實際得分 vs 模型預期") && h.includes("還沒有確認過的陣容"));
  // confirming records the expected points of the lineup and of the model's best lineup
  T.confirmLineup();
  const e = T.raceEntry();
  assert.ok(e.exp && e.exp.own > 0 && e.exp.best >= e.exp.own - 0.05, "the model's best is not below the lineup");
  // the real points of every player and race come with the prediction file: the page works the actual points out by itself
  const ids = [...A.c, ...A.d];
  const pts1 = { [A.d[0]]: 40, [A.d[1]]: 25, [A.d[2]]: 10, [A.d[3]]: 5, [A.d[4]]: 15, [A.c[0]]: 30, [A.c[1]]: 20 };
  const pts2 = { [A.d[0]]: 20, [A.d[1]]: 12, [A.d[2]]: 8, [A.d[3]]: -2, [A.d[4]]: 3, [A.c[0]]: 10, [A.c[1]]: 15 };
  // the page rebuilds its table from the file each time, so the points are put into the file itself
  const entryOf = id => T.epPayload.players.find(p => p.ep === T.epById[id].ep);
  const setAct = (id, o) => { if (o) entryOf(id).actual = o; else delete entryOf(id).actual; T.refreshEpMap(); };
  ids.forEach(id => setAct(id, { [cur - 1]: pts1[id], [cur]: pts2[id] }));
  T.raceLog = []; T.chipLog = [];
  const put = (race, c, d) => { T.epPayload.season.current = race; T.selC = c.slice(); T.selD = d.slice(); T.updateUI(); T.confirmLineup(); };
  put(cur - 1, A.c, A.d);
  put(cur, A.c, A.d);
  T.runChips();
  h = $("chipResults").innerHTML;
  const r1 = T.raceLog.find(x => x.race === cur - 1), r2 = T.raceLog.find(x => x.race === cur);
  const boostPts = (r, pts) => pts[r.boost];
  const sum = o => Object.values(o).reduce((s, v) => s + v, 0);
  const want1 = sum(pts1) + boostPts(r1, pts1) - (r1.penalty || 0), want2 = sum(pts2) + boostPts(r2, pts2) - (r2.penalty || 0);
  assert.ok(A.d.includes(r1.boost), "the boost is on one of the drivers");
  assert.ok(h.includes("累積（2 站）") && h.includes("自動"), "worked out by the page");
  assert.ok(h.includes((want1 + want2).toFixed(0)), "the actual points add up, boost and penalty included");
  assert.ok(r1.exp.model && r1.exp.model.drivers.length === 5 && typeof r1.exp.after === 'number', "the model's recommended lineup is recorded");
  const best = T.modelActualFor(r1) + T.modelActualFor(r2);      // the actual points of the lineup the model recommended
  assert.ok(h.includes(((want1 + want2 - best) >= 0 ? "+" : "") + (want1 + want2 - best).toFixed(0)), "the cumulative gap to the model");
  // a race without data in the file is left out of the total; a value typed in wins over the worked-out one and clearing it goes back
  T.epPayload.season.current = cur;
  ids.forEach(id => setAct(id, { [cur - 1]: pts1[id] }));
  T.runChips();
  assert.ok($("chipResults").innerHTML.includes("累積（1 站）"), "only the race with data counts");
  T.setRaceActual(cur, "70");
  assert.ok($("chipResults").innerHTML.includes("手填") && $("chipResults").innerHTML.includes("累積（1 站）"), "typed value shown; the gap needs the model lineup's points too, which this race has not got");
  T.setRaceActual(cur, "");
  assert.strictEqual(T.raceEntry().actual, undefined);
  assert.ok($("chipResults").innerHTML.includes("累積（1 站）"));
  // x3 Boost: the best one gets x3 and the second x2; Autopilot: the boost goes to the player who scored most
  ids.forEach(id => setAct(id, { [cur - 1]: pts1[id], [cur]: pts2[id] }));
  const e2 = T.raceLog.find(x => x.race === cur);
  e2.chip = "x3_boost";
  assert.strictEqual(T.computedActual(e2), Math.round((sum(pts2) + 2 * pts2[e2.boost] + pts2[e2.second] - (e2.penalty || 0)) * 10) / 10);
  e2.chip = "autopilot";
  assert.strictEqual(T.computedActual(e2), Math.round((sum(pts2) + Math.max(...A.d.map(id => pts2[id])) - (e2.penalty || 0)) * 10) / 10);
  ids.forEach(id => setAct(id, null));
  T.chipLog = []; T.raceLog = [];
  T.selC = []; T.selD = []; T.updateUI();
  $("budgetInput").value = "400";
});

test("chips: the rank of this race's gain is shown next to the season-plan advice, in the table and on the buttons", () => {
  $("budgetInput").value = "134.4";
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")];
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI(); T.runChips();
  const res = T.lastChipRes;
  const usable = Object.keys(res.chips).filter(c => !["used", "not_yet"].includes(res.chips[c].action)).sort((a, b) => res.chips[b].mean - res.chips[a].mean);
  const table = $("chipResults").innerHTML;
  assert.ok(table.includes("這站增益排名") && table.includes("整季排程建議"));
  assert.strictEqual((table.match(/>第 \d</g) || []).length, usable.length, "one rank for every usable chip");
  const btns = $("chipButtons").innerHTML;
  usable.forEach((c, i) => assert.ok(btns.includes(`增益第 ${i + 1}`), c));
  const unusable = Object.keys(res.chips).filter(c => ["used", "not_yet"].includes(res.chips[c].action)).length;
  assert.strictEqual((btns.match(/增益第 \d/g) || []).length, usable.length, `${unusable} unusable chips carry no rank`);
});

test("the top-right expected points are the estimated game score: boost, x3, chip gains and transfer penalty included", () => {
  $("budgetInput").value = "400";
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI();
  const m = id => T.epById[id] ? (T.epById[id].ep.form + T.epById[id].ep.season_mean + T.epById[id].ep.last5 + T.epById[id].ep.blend) / 4 : 0;
  const top = A.d.map(m).sort((a, b) => b - a);
  const base = [...A.c, ...A.d].reduce((s, id) => s + m(id), 0) + top[0];
  const shown = () => parseFloat($("statEp").textContent);
  assert.strictEqual(shown(), Math.round(base), "plain: players plus the 2x boost");
  assert.strictEqual($("statEpLabel").textContent, "預期得分");
  // x3 Boost chosen: 3x on the best driver, 2x on the second
  T.setPendingChip("x3_boost");
  assert.strictEqual($("statEpLabel").textContent, "預期得分（x3 Boost）");
  assert.strictEqual(shown(), Math.round(base + top[0] + top[1]));
  assert.ok($("statEpCard").title.includes("x3 加倍"));
  T.setPendingChip("x3_boost");
  assert.strictEqual(shown(), Math.round(base));
  // applying the advised lineup of x3 Boost counts as well, going back to the old lineup does not
  T.runChips(); T.openChipModal("x3_boost"); T.applyChipLineup();
  assert.strictEqual($("statEpLabel").textContent, "預期得分（x3 Boost）");
  T.revertChipLineup();
  assert.strictEqual($("statEpLabel").textContent, "預期得分");
  // Autopilot / No Negative add their expected gain
  for (const chip of ["autopilot", "no_negative"]) {
    T.setPendingChip(chip);
    const gain = T.lastChipRes.chips[chip].mean;
    assert.strictEqual(shown(), Math.round(base + gain), chip);
    assert.ok($("statEpCard").title.includes("预期增益") || $("statEpCard").title.includes("預期增益"));
    T.setPendingChip(chip);
  }
  // two changes more than the free ones cost 10 each
  T.chipLog = []; T.raceLog = [];
  $("freeTransfersSelect").value = "2";
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.epPayload.season.current = T.epPayload.season.current;
  T.confirmLineup();                                                         // last race's record
  T.epPayload.season.current += 1; T.updateUI();
  const c0 = T.epPayload.season.current;
  const swapped = [idByName("Lewis Hamilton"), idByName("Max Verstappen"), idByName("Charles Leclerc"), A.d[3], A.d[4]];
  T.selD = swapped; T.updateUI();
  const st = T.transferStatus();
  assert.ok(st.penalty > 0 || st.changes === null, "penalty applies when the record of the last race exists");
  if (st.penalty > 0) assert.ok($("statEpCard").title.includes(`換人扣分 −${st.penalty}`));
  T.epPayload.season.current = c0 - 1; T.chipLog = []; T.raceLog = [];
  T.selC = []; T.selD = []; T.updateUI();
  assert.strictEqual($("statEp").textContent, "-");
});

test("the restore button puts the lineup of the last confirmed race back", () => {
  $("budgetInput").value = "400";
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const key = (c, d) => JSON.stringify([c.slice().sort(), d.slice().sort()]);
  const cur0 = T.epPayload.season.current;
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI();
  assert.strictEqual($("restoreLineupBtn").disabled, true, "nothing to restore yet");
  T.confirmLineup();                                           // this race's record
  T.epPayload.season.current = cur0 + 1; T.selD = [...A.d.slice(0, 4), idByName("Lewis Hamilton")]; T.updateUI();
  assert.strictEqual($("restoreLineupBtn").disabled, false);
  T.restoreLastLineup();
  assert.strictEqual(key(T.selC, T.selD), key(A.c, A.d));
  assert.strictEqual($("restoreLineupBtn").disabled, true, "already the same lineup");
  // after a Limitless race the lineup from before the Limitless comes back
  T.setPendingChip("limitless");
  T.epPayload.season.current = cur0 + 2;
  T.restoreLastLineup();
  assert.strictEqual(key(T.selC, T.selD), key(A.c, A.d));
  T.epPayload.season.current = cur0; T.chipLog = []; T.raceLog = [];
  T.selC = []; T.selD = []; T.updateUI();
});

test("the budget is recorded for every race and carried into the next one with the price changes of the lineup", () => {
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const cur0 = T.epPayload.season.current;
  const price = id => T.findItemById(id).price;
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  $("budgetInput").value = "134.4";
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI(); T.confirmLineup();
  const e = T.raceEntry();
  assert.strictEqual(e.budget, 134.4);
  assert.strictEqual(e.prices[A.d[0]], price(A.d[0]));
  // next race: the prices of the lineup move, the budget follows; a player outside the lineup does not count
  const outside = T.db.drivers.find(d => !A.d.includes(d.id));
  const p0 = [price(A.d[0]), price(A.d[1]), price(outside.id)];
  T.findItemById(A.d[0]).price = Math.round((p0[0] + 0.3) * 10) / 10;
  T.findItemById(A.d[1]).price = Math.round((p0[1] - 0.1) * 10) / 10;
  outside.price = p0[2] + 5;
  T.epPayload.season.current = cur0 + 1; T.updateUI();
  assert.strictEqual($("budgetInput").value, "134.6", "134.4 + 0.3 - 0.1");
  assert.ok($("freeInfo").innerHTML.includes("預算帶入") && $("freeInfo").innerHTML.includes("134.6M"));
  // a price change that arrives later is taken in too, until the budget is edited by hand
  T.findItemById(A.d[2]).price += 0.2; T.updateUI();
  assert.strictEqual($("budgetInput").value, "134.8");
  $("budgetInput").value = "140.0"; $("budgetInput").handlers.input();
  T.findItemById(A.d[2]).price += 0.2; T.updateUI();
  assert.strictEqual($("budgetInput").value, "140.0", "typed in by hand: not overwritten");
  // after a Limitless race the budget follows the team that comes back, not the Limitless team
  T.findItemById(A.d[0]).price = p0[0]; T.findItemById(A.d[1]).price = p0[1]; T.findItemById(A.d[2]).price -= 0.4; outside.price = p0[2];
  T.chipLog = []; T.raceLog = []; T.epPayload.season.current = cur0 + 2;
  $("budgetInput").value = "134.4";
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI();
  T.setPendingChip("limitless"); T.selD = T.db.drivers.slice(0, 5).map(d => d.id); T.updateUI(); T.confirmLineup();
  assert.ok(T.raceEntry().prices[A.d[0]] !== undefined && T.raceEntry().returnTo, "prices of the returning team are recorded");
  T.findItemById(A.d[0]).price += 0.5;
  T.epPayload.season.current = cur0 + 3; T.updateUI();
  assert.strictEqual($("budgetInput").value, "134.9");
  T.findItemById(A.d[0]).price -= 0.5;
  T.epPayload.season.current = cur0; T.chipLog = []; T.raceLog = [];
  $("budgetInput").value = "400"; T.selC = []; T.selD = []; T.updateUI();
});

test("sprint weekend: the expected points of the page include the sprint session, the chip gains are not counted twice", () => {
  $("budgetInput").value = "400";
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const season = T.epPayload.season, flags0 = season.sprint_flags.slice(), ratio = T.epPayload.chips.sprint_ratio;
  assert.ok(ratio > 0);
  const run = flag => {
    season.sprint_flags = [flag, ...flags0.slice(1)];
    T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI(); T.runChips(); T.renderEpInfo();
    return { shown: parseFloat($("statEp").textContent), pair: T.expectedPair(A.c, A.d, 400, null), res: T.lastChipRes, info: $("epInfo").innerHTML };
  };
  const plain = run(false), sprint = run(true);
  assert.ok(Math.abs(sprint.pair.own - plain.pair.own * (1 + ratio)) < 0.15, "expected points of the lineup x (1 + ratio)");
  assert.ok(Math.abs(sprint.shown - plain.shown * (1 + ratio)) < 1.01);
  assert.ok(sprint.info.includes("衝刺賽週末") && !plain.info.includes("衝刺賽週末"));
  assert.ok(sprint.pair.best > plain.pair.best, "the model's best lineup is scaled too");
  // the chips were already scaled for the sprint (multNow): the same numbers as before, not scaled twice
  for (const c of ["x3_boost", "autopilot", "no_negative"]) {
    const a = plain.res.chips[c].mean, b = sprint.res.chips[c].mean;
    assert.ok(Math.abs(b / a - (1 + ratio)) < 0.02, `${c}: ${b} vs ${a} x ${1 + ratio}`);
  }
  season.sprint_flags = flags0;
  T.selC = []; T.selD = []; T.updateUI();
});

test("deciding not to use a chip puts the lineup from before the advice back", () => {
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const key = (c, d) => JSON.stringify([c.slice().sort(), d.slice().sort()]);
  const orig = key(A.c, A.d);
  const setup = () => { T.chipLog = []; T.raceLog = []; T.setPendingChip(T.pendingChip); T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI(); T.runChips(); };
  T.chipLog = []; T.raceLog = []; if (T.pendingChip) T.setPendingChip(T.pendingChip);
  // apply the advice, choose the chip, then cancel it: back to the old lineup
  setup();
  T.openChipModal("wildcard"); T.applyChipLineup();
  assert.notStrictEqual(key(T.selC, T.selD), orig, "the advice changed the lineup");
  T.openChipModal("wildcard"); T.setPendingChip("wildcard");
  assert.strictEqual(T.pendingChip, "wildcard");
  T.setPendingChip("wildcard");
  assert.strictEqual(T.pendingChip, null);
  assert.strictEqual(key(T.selC, T.selD), orig, "cancelled: the old lineup is back");
  assert.strictEqual(T.chipUndo, null);
  // a second advice on top keeps the very first lineup as the one to go back to
  setup();
  T.openChipModal("wildcard"); T.applyChipLineup(); T.setPendingChip("wildcard");
  T.openChipModal("x3_boost"); T.applyChipLineup();
  T.setPendingChip("x3_boost");                          // switching: the wildcard lineup goes back first
  T.setPendingChip("x3_boost");                          // and cancelling goes back to the original
  assert.strictEqual(T.pendingChip, null);
  assert.strictEqual(key(T.selC, T.selD), orig);
  // edited by hand after applying: do not touch the lineup
  setup();
  T.openChipModal("wildcard"); T.applyChipLineup(); T.setPendingChip("wildcard");
  const hand = T.selD.slice(0, 4).concat([T.selD.includes(idByName("Lewis Hamilton")) ? idByName("Max Verstappen") : idByName("Lewis Hamilton")]);
  T.selD = hand; T.updateUI();
  T.setPendingChip("wildcard");
  assert.deepStrictEqual(T.selD, hand, "a lineup changed by hand stays");
  // the one button: apply the lineup and choose the chip; once chosen it cancels and puts the old lineup back
  setup();
  T.openChipModal("wildcard"); T.useChip();
  assert.strictEqual(T.pendingChip, "wildcard");
  assert.notStrictEqual(key(T.selC, T.selD), orig, "the advice was applied");
  T.openChipModal("wildcard");
  assert.ok($("chipModalFooter").innerHTML.includes("取消這站使用"));
  T.useChip();
  assert.strictEqual(T.pendingChip, null);
  assert.strictEqual(key(T.selC, T.selD), orig, "cancelled: the old lineup is back");
  assert.strictEqual(T.chipUndo, null);
  // switching to another chip: its advice is worked out from the original lineup, not from the first chip's
  setup();
  const adviceFromOriginal = (() => { T.runChips(); T.openChipModal("x3_boost"); const o = T.lastChipRes.lineups.chips.x3_boost; T.closeChipModal(); return o; })();
  setup();
  T.openChipModal("wildcard"); T.useChip();
  const wildLineup = key(T.selC, T.selD);
  assert.notStrictEqual(wildLineup, orig);
  T.openChipModal("x3_boost");
  const x3 = T.lastChipRes.lineups.chips.x3_boost;
  assert.deepStrictEqual([x3.out, x3.in], [adviceFromOriginal.out, adviceFromOriginal.in], "same swaps as from the original lineup");
  T.useChip();
  assert.strictEqual(T.pendingChip, "x3_boost");
  assert.strictEqual(key(T.selC, T.selD), key(x3.constructors, x3.drivers), "the new chip's lineup is in place");
  T.openChipModal("x3_boost"); T.useChip();
  assert.strictEqual(key(T.selC, T.selD), orig, "cancelling goes back to the very first lineup");
  T.closeChipModal();
  // confirming keeps the chosen lineup
  setup();
  T.openChipModal("wildcard"); T.applyChipLineup(); T.setPendingChip("wildcard");
  const kept = key(T.selC, T.selD); T.confirmLineup();
  assert.strictEqual(key(T.selC, T.selD), kept); assert.strictEqual(T.chipUndo, null);
  T.confirmLineup(); T.chipLog = []; T.raceLog = []; T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI();
});

test("account sync: only the lineup confirmed with the confirm button goes to the account", () => {
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  $("budgetInput").value = "400"; T.chipLog = []; T.raceLog = [];
  T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI();
  T.confirmLineup();                                   // the confirmed version
  const confirmed = JSON.parse(JSON.stringify(T.cloudPayload().profiles[T.store.active]));
  assert.deepStrictEqual(confirmed.drivers, A.d);
  assert.strictEqual(confirmed.raceLog.length, 1);
  // ordinary edits are saved on this device only: no request to sync, and the account version does not change
  const before = T.pushRequests;
  const B = [...A.d.slice(0, 4), idByName("Lewis Hamilton")];
  T.selD = B; T.updateUI(); T.saveCurrentProfile();
  T.setPendingChip("x3_boost"); T.saveCurrentProfile();
  assert.strictEqual(T.pushRequests, before, "editing the lineup or choosing a chip does not sync");
  assert.deepStrictEqual(T.store.profiles[T.store.active].drivers, B, "the edit is kept on this device");
  assert.deepStrictEqual(T.cloudPayload().profiles[T.store.active].drivers, A.d, "the account still has the confirmed lineup");
  assert.strictEqual(T.hasUnsyncedChanges(), true);
  // confirming sends the new version
  T.confirmLineup();
  assert.ok(T.pushRequests > before, "confirming asks for a sync");
  assert.deepStrictEqual(T.cloudPayload().profiles[T.store.active].drivers, B);
  assert.strictEqual(T.cloudPayload().profiles[T.store.active].chipLog.length, 1);
  assert.strictEqual(T.hasUnsyncedChanges(), false);
  // undoing the confirmation does not sync: the account keeps what was last confirmed
  const n = T.pushRequests;
  assert.strictEqual(T.confirmLineup(), "undone");
  assert.strictEqual(T.pushRequests, n, "undoing a confirmation does not sync");
  assert.strictEqual(T.cloudPayload().profiles[T.store.active].raceLog.length, 1, "the account still holds the confirmed race");
  assert.strictEqual(T.hasUnsyncedChanges(), true);
  T.chipLog = []; T.raceLog = []; T.selC = A.c.slice(); T.selD = A.d.slice(); T.setPendingChip("x3_boost"); T.updateUI(); T.saveCurrentProfile();
});

test("account sync: a newer version from the account replaces the device version, an unchanged one keeps the unsynced edits", () => {
  const snap = (drivers, savedAt) => ({ constructors: [], drivers, budget: 100, maxSwaps: "3", freeTransfers: "2", chipsUsed: [], chipLog: [], raceLog: [], savedAt });
  const local = { profiles: { me: { ...snap(["local-edit"], 500), cloud: snap(["synced"], 100) } }, deleted: {} };
  // the account still has the version this device synced: keep the unsynced edit
  let m = T.mergeStores(local, { profiles: { me: snap(["synced"], 100) }, deleted: {} });
  assert.deepStrictEqual(m.profiles.me.drivers, ["local-edit"]);
  // another device confirmed a newer version: take it
  m = T.mergeStores(local, { profiles: { me: snap(["other-device"], 300) }, deleted: {} });
  assert.deepStrictEqual(m.profiles.me.drivers, ["other-device"]);
  assert.strictEqual(m.profiles.me.cloud.savedAt, 300, "and that is now the synced version");
  // a profile only the account has is taken, a profile only this device has stays
  m = T.mergeStores({ profiles: { mine: { ...snap(["x"], 50) } }, deleted: {} }, { profiles: { theirs: snap(["y"], 60) }, deleted: {} });
  assert.deepStrictEqual(Object.keys(m.profiles).sort(), ["mine", "theirs"]);
  assert.deepStrictEqual(m.profiles.theirs.cloud.drivers, ["y"]);
});

test("the confirm button replaces the preset button at the top right", () => {
  assert.ok(html.includes('id="confirmLineupBtn"'));
  assert.ok(!html.includes('onclick="loadPresetRoster()"'), "the preset roster button is gone");
});

test("chip panel: a new season starts with every chip available, and an old profile with a list of used chips is converted", () => {
  const saved = JSON.parse(JSON.stringify(T.epPayload));
  T.chipLog = [{ chip: "wildcard", season: 2026, race: 7, constructors: [], drivers: [], names: null }];
  assert.deepStrictEqual(T.usedChips(), ["wildcard"]);
  T.epPayload.season.year = 2027;
  assert.strictEqual(T.currentSeason(), 2027);
  assert.deepStrictEqual(T.usedChips(), [], "last season's record does not count");
  T.epPayload.season.year = 2026;
  // an older profile only has the names of the used chips
  const p = T.store.profiles[T.store.active];
  p.chipLog = undefined; p.chipsUsed = ["limitless"];
  T.applyProfile(T.store.active);
  assert.deepStrictEqual(T.usedChips(), ["limitless"]);
  assert.strictEqual(T.chipLog[0].race, null, "no race and no lineup were recorded back then");
  assert.ok($("chipButtons").innerHTML.includes("已使用"));
  p.chipsUsed = []; T.chipLog = [];
  T.applyProfile(T.store.active);
  Object.assign(T.epPayload, saved);
});

test("chip panel: clear message for a file without chip data", () => {
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  const saved = T.epPayload.chips; delete T.epPayload.chips;
  T.runChips();
  assert.ok($("chipResults").innerHTML.includes("晶片需要的資料"));
  T.epPayload.chips = saved;
});

test("price growth value: shown in the ranking when races are left, switchable, saved with the profile", () => {
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  $("budgetInput").value = "134.4"; $("freeTransfersSelect").value = "2";
  const saved = JSON.parse(JSON.stringify(T.epPayload.season));
  T.epPayload.season = Object.assign({}, saved, { current: 14, remaining: 10, sprint_flags: new Array(10).fill(false) });
  $("includePriceValue").checked = true;
  T.updateUI(); T.runOptimizer();
  let out = swapOut();
  assert.ok(out.includes("預算增值已算進排名"), "the value of one million is shown");
  assert.ok(/本站得分 [+-][\d.]+｜預算增值 [+-][\d.]+/.test(out), "points part and growth part are shown for every option");
  const m = /在剩下 9 站裡約值 ([\d.]+) 分/.exec(out);
  assert.ok(m && +m[1] > 2 && +m[1] < 15, "half of the value of a million over the nine later races: " + (m && m[1]));
  assert.ok(out.includes("權重 0.5") && out.includes("證據偏弱"), "the weight and the weak evidence are stated");
  // switched off: back to the points only ranking
  $("includePriceValue").checked = false;
  T.runOptimizer();
  out = swapOut();
  assert.ok(!out.includes("預算增值") && out.includes("+5.4"), "points only: the same best swap as before");
  // saved with the profile and restored
  T.saveCurrentProfile();
  assert.strictEqual(T.store.profiles[T.store.active].includePriceValue, false);
  $("includePriceValue").checked = true;
  T.applyProfile(T.store.active);
  assert.strictEqual($("includePriceValue").checked, false);
  $("includePriceValue").checked = true; T.saveCurrentProfile();
  T.epPayload.season = saved;
});

test("price growth value: not used in the last race of the season", () => {
  T.updateUI(); T.runOptimizer();
  assert.ok(!swapOut().includes("預算增值已算進排名"), "no later race to benefit");
});

test("chip plan in the middle of a season uses the profile and shows races from the calendar", () => {
  const saved = JSON.parse(JSON.stringify(T.epPayload.season));
  T.epPayload.season = { gamedays: 24, current: 2, remaining: 6, sprint_gamedays: [3, 6], sprint_flags: [false, true, false, false, true, false],
    lock: saved.lock, meeting: "Test GP", calendar: [2, 3, 4, 5, 6, 7].map(g => ({ gameday: g, meeting: "GP " + g + " Grand Prix", sprint: g === 3 || g === 6 })) };
  T.runChips();
  const out = $("chipResults").innerHTML;
  assert.ok(out.includes("逐站排程"), "schedule shown");
  assert.ok(/第 3 站 GP 3/.test(out) || /第 6 站 GP 6/.test(out), "race names from the calendar");
  assert.ok(out.includes("衝刺賽"), "sprint weekends marked");
  T.epPayload.season = saved;
});

test("early season: with only three races played there are still candidates, transfer options and chip values", () => {
  const saved = JSON.parse(JSON.stringify(T.epPayload));
  T.epPayload.players.forEach(p => { p.races = 3; });
  T.epPayload.season = Object.assign({}, saved.season, { current: 4, remaining: 20, sprint_flags: new Array(20).fill(false) });
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  $("budgetInput").value = "134.4"; $("includePriceValue").checked = true;
  T.updateUI(); T.runOptimizer();
  const out = swapOut();
  assert.ok(out.includes("檢查了") && !out.includes("檢查了 1 種組合"), "many combinations are checked: " + /檢查了 \d+ 種組合/.exec(out));
  assert.ok(out.includes("預算增值已算進排名"), "growth value with 19 later races");
  T.runChips();
  assert.ok($("chipResults").innerHTML.includes("逐站排程"), "chip schedule from the best lineup of each race's budget");
  T.epPayload = saved;
  T.updateUI();
});

test("the badge says when the expected points rest on last season", () => {
  const id = idByName("Kimi Antonelli");
  const original = T.epPayload.players.find(p => p.name === "Kimi Antonelli").source;
  T.epPayload.players.find(p => p.name === "Kimi Antonelli").source = "prior";
  T.refreshEpMap();
  assert.ok(T.epBadge(id).includes("只有上一季的資料"), "prior only");
  T.epPayload.players.find(p => p.name === "Kimi Antonelli").source = "prior+season";
  T.refreshEpMap();
  assert.ok(T.epBadge(id).includes("已混合上一季的資料"), "blended");
  T.epPayload.players.find(p => p.name === "Kimi Antonelli").source = original;
  T.refreshEpMap();
  assert.ok(!T.epBadge(id).includes("上一季"), "ordinary season data says nothing");
});

test("roster warnings: inactive players and names that exist twice", () => {
  const roster = T.epPayload.roster;
  assert.ok(roster && roster.inactive.length > 0 && roster.duplicates.length > 0, "the prediction file has the roster notes");
  const w = EpLogic.rosterWarnings(["Esteban Ocon", "Liam Lawson", "Kimi Antonelli"], roster);
  assert.strictEqual(w.length, 2);
  assert.ok(w[0].includes("Esteban Ocon") && w[0].includes("inactive") && w[0].includes("15 分"));
  assert.ok(w[1].includes("Liam Lawson") && w[1].includes("兩個帳號") && w[1].includes("Racing Bulls，active") && w[1].includes("Red Bull Racing，inactive"));
  assert.deepStrictEqual(EpLogic.rosterWarnings(["Kimi Antonelli", "Mercedes"], roster), []);
  assert.deepStrictEqual(EpLogic.rosterWarnings(["Esteban Ocon"], null), [], "no roster in the file: no warning, no failure");
  assert.strictEqual(EpLogic.rosterWarnings(["esteban ocon"], roster).length, 1, "case does not matter");
});

test("roster warnings are shown above the transfer and chip advice", () => {
  const ids = names => names.map(idByName);
  T.selC = ids(["Mercedes", "Red Bull Racing"]);
  T.selD = ids(["Kimi Antonelli", "Oscar Piastri", "Liam Lawson", "Sergio Perez", "Gabriel Bortoleto"]);
  $("budgetInput").value = "134.4";
  T.updateUI(); T.runOptimizer();
  let out = swapOut();
  assert.ok(out.includes("Liam Lawson") && out.includes("兩個帳號"), "the doubled name is flagged in the transfer advice");
  assert.ok(out.indexOf("兩個帳號") < out.indexOf("檢查了"), "the warning comes first");
  T.runChips();
  assert.ok($("chipResults").innerHTML.includes("兩個帳號"), "and in the chip advice");
  // an inactive player has no forecast: the advice stops with the reason and the warning
  T.selD = ids(["Kimi Antonelli", "Oscar Piastri", "Esteban Ocon", "Sergio Perez", "Gabriel Bortoleto"]);
  T.updateUI(); T.runOptimizer();
  out = swapOut();
  assert.ok(out.includes("inactive") && out.includes("15 分"), "inactive player named");
  assert.ok(out.includes("沒有預測資料"), "and the reason the advice stops");
  // a clean lineup has no warning box
  T.selD = ids(["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"]);
  T.updateUI(); T.runOptimizer();
  assert.ok(!swapOut().includes("⚠"));
});

test("picker: an empty slot opens a list of the right kind and picking fills the slot", () => {
  T.selC = []; T.selD = [];
  $("budgetInput").value = "134.4";
  T.updateUI();
  assert.ok($("selectedDriversGrid").innerHTML.includes("選擇車手") && $("selectedConstructorsGrid").innerHTML.includes("選擇車隊"), "empty slots invite a pick");
  T.openPicker("constructor", 0);
  assert.ok(!$("pickerModal").classList.contains("hidden"), "the dialog is open");
  assert.strictEqual($("pickerTitle").textContent, "選擇車隊");
  assert.ok($("pickerList").innerHTML.includes("Mercedes") && !$("pickerList").innerHTML.includes("Kimi Antonelli"), "only constructors in the constructor list");
  T.pickItem(idByName("Mercedes"));
  assert.deepStrictEqual(T.selC, [idByName("Mercedes")]);
  assert.ok($("pickerModal").classList.contains("hidden"), "the dialog closes after a pick");
  assert.strictEqual(T.pickerTarget, null);
  T.openPicker("driver", 0);
  assert.strictEqual($("pickerTitle").textContent, "選擇車手");
  assert.ok($("pickerList").innerHTML.includes("Kimi Antonelli") && !$("pickerList").innerHTML.includes(">Mercedes<"), "only drivers in the driver list");
  T.pickItem(idByName("Kimi Antonelli"));
  assert.deepStrictEqual(T.selD, [idByName("Kimi Antonelli")]);
  assert.ok($("selectedDriversGrid").innerHTML.includes("Kimi Antonelli") && $("selectedDriversGrid").innerHTML.includes("更換車手"));
});

test("picker: a player already in the lineup and a player over the budget cannot be picked", () => {
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  $("budgetInput").value = "134.4";                       // the lineup costs 133.3: 1.1M left
  T.updateUI();
  T.openPicker("driver", 2);                              // replacing Alonso (3.6M): 4.7M available
  assert.ok($("pickerSub").textContent.includes("目前：Fernando Alonso") && $("pickerSub").textContent.includes("$4.7M"), $("pickerSub").textContent);
  const html = $("pickerList").innerHTML;
  assert.ok(html.includes("已在陣容"), "Antonelli is already in the lineup");
  assert.ok(html.includes("超預算"), "Verstappen is too expensive");
  assert.ok(html.includes("目前"), "Alonso is marked as the current player of the slot");
  const before = [...T.selD];
  T.pickItem(idByName("Max Verstappen"));                 // too expensive: nothing happens
  T.pickItem(idByName("Kimi Antonelli"));                 // already in the lineup: nothing happens
  assert.deepStrictEqual(T.selD, before);
  assert.ok(!$("pickerModal").classList.contains("hidden"), "the dialog stays open after a refused pick");
  T.pickItem(idByName("Lance Stroll"));                  // 3.0M: cheap enough
  assert.strictEqual(T.selD[2], idByName("Lance Stroll"), "the slot of Alonso now holds the new player");
  T.closePicker();
});

test("picker: replacing a player, removing leaves an empty slot, Escape closes", () => {
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  $("budgetInput").value = "134.4"; T.updateUI();
  T.openPicker("driver", 2);
  assert.ok(!$("pickerFooter").classList.contains("hidden"), "a filled slot offers to remove the player");
  T.pickItem(idByName("Lance Stroll"));
  assert.strictEqual(T.selD[2], idByName("Lance Stroll"));
  T.openPicker("driver", 2);
  T.removeFromPicker();
  assert.strictEqual(T.selD.length, 4);
  assert.ok($("pickerModal").classList.contains("hidden"));
  T.openPicker("driver", 4);
  assert.ok($("pickerFooter").classList.contains("hidden"), "an empty slot has nothing to remove");
  windowHandlers.keydown({ key: "Escape" });
  assert.ok($("pickerModal").classList.contains("hidden") && T.pickerTarget === null, "Escape closes the dialog");
});

test("picker: there is no search field, every driver or constructor is listed", () => {
  T.openPicker("driver", 4);
  assert.ok(!html.includes('id="pickerSearch"'));
  const list = $("pickerList").innerHTML;
  assert.ok(list.includes("Max Verstappen") && list.includes("Kimi Antonelli"));
  T.closePicker();
});

test("advice tabs switch between the transfer and the chip panel", () => {
  T.setAdviceTab("chips");
  assert.ok($("panelTransfer").classList.contains("hidden") && !$("panelChips").classList.contains("hidden"));
  assert.ok($("tabChips").className.includes("bg-indigo-600") && !$("tabTransfer").className.includes("bg-indigo-600"));
  T.setAdviceTab("transfer");
  assert.ok(!$("panelTransfer").classList.contains("hidden") && $("panelChips").classList.contains("hidden"));
});

test("the page no longer has the PPM mode, the pool lists or the lock", () => {
  assert.ok(!html.includes("optModeSelect") && !html.includes("PPM") && !html.includes("driverPoolList") && !html.includes("statPoints"));
  assert.ok(!html.includes("toggleLock") && !html.includes("lockedIds") && !html.includes("🔒") && !html.includes("🔓"));
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  assert.ok(!$("selectedDriversGrid").innerHTML.includes("鎖定"), "no lock button on a slot");
  assert.ok(!("locked" in T.store.profiles[T.store.active]), "no lock in the saved profile");
});

test("team colours: the usual colour and a three letter code for every team, neutral for an unknown one", () => {
  const colours = {};
  for (const [team, color, code] of [["Mercedes", "#27F4D2", "MER"], ["Ferrari", "#E8002D", "FER"], ["McLaren", "#FF8000", "MCL"],
    ["Red Bull Racing", "#3671C6", "RBR"], ["Racing Bulls", "#8B9DFF", "RB"], ["Aston Martin", "#229971", "AMR"], ["Alpine", "#FF87BC", "ALP"],
    ["Williams", "#64C4FF", "WIL"], ["Haas F1 Team", "#9CA3AF", "HAA"], ["Audi", "#E5E7EB", "AUD"], ["Cadillac", "#D4AF37", "CAD"]]) {
    const s = T.teamStyle(team);
    assert.strictEqual(s.color, color, team); assert.strictEqual(s.code, code, team);
    colours[color] = true;
  }
  assert.strictEqual(Object.keys(colours).length, 11, "eleven different colours");
  assert.strictEqual(T.teamStyle("Red Bull").code, "RBR", "a shorter name still matches");
  assert.strictEqual(T.teamStyle("Visa Cash App Racing Bulls").code, "RB", "Racing Bulls is not mistaken for Red Bull");
  assert.strictEqual(T.teamStyle("TGR Haas F1 Team").code, "HAA");
  assert.strictEqual(T.teamStyle("Some New Team").code, "");
  assert.strictEqual(T.teamStyle("").color, "#64748b");
});

test("team colours: slots and the picker show the colour and the code, the team comes from the prediction file or the fallback", () => {
  T.selC = ["Mercedes", "Red Bull Racing"].map(idByName);
  T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  const grid = $("selectedDriversGrid").innerHTML, cgrid = $("selectedConstructorsGrid").innerHTML;
  assert.ok(grid.includes("border-left: 4px solid #27F4D2") && grid.includes("MER"), "Antonelli: Mercedes");
  assert.ok(grid.includes("#FF8000") && grid.includes("MCL"), "Piastri: McLaren");
  assert.ok(grid.includes("#229971") && grid.includes("AMR"), "Alonso: Aston Martin");
  assert.ok(grid.includes("#D4AF37") && grid.includes("CAD"), "Perez: Cadillac");
  assert.ok(grid.includes("#E5E7EB") && grid.includes("AUD"), "Bortoleto: Audi");
  assert.ok(cgrid.includes("#27F4D2") && cgrid.includes("#3671C6"), "the constructors have their colours");
  assert.strictEqual(T.teamOf(T.findItemById(idByName("Sergio Perez")), "driver"), "Cadillac");
  // the team in the prediction file wins over the built in list
  const p = T.epPayload.players.find(x => x.name === "Sergio Perez"); const was = p.team;
  p.team = "Williams"; T.updateUI();
  assert.strictEqual(T.teamOf(T.findItemById(idByName("Sergio Perez")), "driver"), "Williams");
  assert.ok($("selectedDriversGrid").innerHTML.includes("#64C4FF"));
  p.team = was; T.updateUI();
  // the picker rows are coloured too, and the code is written next to the price
  T.openPicker("driver", 4);
  const rows = $("pickerList").innerHTML;
  assert.ok(rows.includes("#E8002D") && rows.includes("FER") && rows.includes("#3671C6"), "Ferrari and Red Bull drivers in their colours");
  T.closePicker();
});

test("drivers with a grid penalty this race are shown in the prediction note and next to their EP", () => {
  const saved = T.epPayload.adjustments;
  const name = "Max Verstappen";
  const id = idByName(name);
  T.epPayload.adjustments = [
    { name, delta: 9.9, reason: "grid penalty 30: front_mid (average finish 3.8), 30 places, counted 12", source: "manual" },
    { name: "Red Bull Racing", delta: 10, reason: "grid penalty of Max Verstappen: constructor part", source: "manual" },
    { name: "Lando Norris", delta: 1, reason: "slow long runs in practice", source: "manual" }];
  try {
    T.renderEpInfo();
    const info = $("epInfo").innerHTML;
    assert.ok(info.includes("本站發車位罰退") && info.includes("Max Verstappen（30 格）"), "listed in the note");
    assert.ok(!info.includes("Red Bull Racing（") && !info.includes("Lando Norris（"), "the constructor part and other adjustments are not penalties");
    assert.ok(T.epBadge(id).includes("罰退 30 格"), "badge next to the EP");
    assert.ok(!T.epBadge(idByName("Lando Norris")).includes("罰退"));
    T.epPayload.adjustments = [{ name, delta: 9.9, reason: "grid penalty 12 (pit lane start): front_mid (average finish 3.8), 12 places, counted 12" }];
    T.renderEpInfo();
    assert.ok($("epInfo").innerHTML.includes("Max Verstappen（維修道起跑）"), "a pit lane start is named as such");
    assert.ok(T.epBadge(id).includes("維修道起跑") && !T.epBadge(id).includes("罰退"));
    T.epPayload.adjustments = [];
    T.renderEpInfo();
    assert.ok(!$("epInfo").innerHTML.includes("本站發車位罰退"), "nothing when nobody has a penalty");
  } finally { T.epPayload.adjustments = saved; T.renderEpInfo(); }
});


test("driver names in the swap and chip windows are in the colour of their team", () => {
  const ver = idByName("Max Verstappen"), merc = idByName("Mercedes");
  T.refreshEpMap();
  const html = T.coloredName(ver);
  assert.ok(html.includes("color:#3671C6") && html.includes("Max Verstappen"), "Red Bull blue");
  assert.ok(T.coloredName(merc).includes("color:#27F4D2") && T.coloredName(merc).includes("Mercedes"), "a constructor has its own colour");
  assert.ok(T.coloredName(idByName("Lewis Hamilton")).includes("color:#E8002D"), "Ferrari red");
  // in the windows
  T.openChipModal("x3_boost");
  assert.ok(/style="color:#[0-9A-Fa-f]{6}"/.test($("chipModalBody").innerHTML), "chip window");
  T.closeChipModal();
  T.runOptimizer();
  assert.ok(/style="color:#[0-9A-Fa-f]{6}"/.test($("swapModalBody").innerHTML), "swap window");
});


test("the picker list does not write the three letter code under a constructor, drivers keep it", () => {
  T.openPicker("constructor", 0);
  assert.ok(!/>MER<|>RBR<|>FER</.test($("pickerList").innerHTML), "no team code for constructors");
  assert.ok($("pickerList").innerHTML.includes("Mercedes"));
  T.closePicker();
  T.openPicker("driver", 4);
  assert.ok(/>(MER|FER|RBR|MCL)</.test($("pickerList").innerHTML), "drivers still show their team code");
  T.closePicker();
});

test("transfer slots: race 1 is free choice, race 2 is always two, the confirm popup lists who is replaced by whom", () => {
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const cur = T.epPayload.season.current;
  const select = $("freeTransfersSelect");
  $("budgetInput").value = "400";
  T.chipLog = []; T.raceLog = []; T.pendingChip = null;
  const at = (race, c, d) => { T.epPayload.season.current = race; T.selC = c.slice(); T.selD = d.slice(); T.updateUI(); };
  const texts = []; const oldConfirm = global.confirm; global.confirm = m => { texts.push(m); return true; };
  try {
    at(1, A.c, A.d);
    assert.deepStrictEqual(T.plannedFree(), { free: 99, extra: false, first: true });
    assert.strictEqual(select.value, "99");
    assert.ok($("freeInfo").innerHTML.includes("完全自由"));
    T.confirmLineup();
    assert.ok(texts[0].includes("完全自由選取"));
    assert.strictEqual(T.raceEntry().carry, false);
    assert.strictEqual(T.raceEntry().penalty, 0);
    // race 2: two free changes whatever race 1 did
    const B = { c: A.c, d: [...A.d.slice(0, 3), idByName("Lewis Hamilton"), idByName("Lando Norris")] };
    at(2, B.c, B.d);
    assert.deepStrictEqual(T.plannedFree(), { free: 2, extra: false, second: true });
    assert.strictEqual(select.value, "2");
    T.confirmLineup();
    const t2 = texts[1];
    assert.ok(t2.includes("換了 2 人") && t2.includes("免費 2 次") && t2.includes("不扣分") && t2.includes("→"), t2);
    assert.ok(t2.includes("Sergio Perez") && t2.includes("Lewis Hamilton"));
    assert.strictEqual(T.raceEntry().changes, 2);
    assert.strictEqual(T.raceEntry().carry, false);
    // race 3 follows the record of race 2: no extra slot, so a third change costs 10
    const C = { c: [idByName("Ferrari"), A.c[1]], d: [...B.d.slice(0, 2), idByName("Charles Leclerc"), idByName("Max Verstappen"), idByName("Oliver Bearman")] };
    at(3, C.c, C.d);
    assert.deepStrictEqual(T.plannedFree(), { free: 2, extra: false });
    T.confirmLineup();
    assert.ok(texts[2].includes("換了 4 人") && texts[2].includes("扣 20 分"), texts[2]);
    // a cancelled popup records nothing
    global.confirm = () => false;
    const n = T.raceLog.length;
    at(4, C.c, C.d);
    assert.strictEqual(T.confirmLineup(), false);
    assert.strictEqual(T.raceLog.length, n);
  } finally { global.confirm = oldConfirm; T.epPayload.season.current = cur; T.chipLog = []; T.raceLog = []; T.updateUI(); }
});

test("transfer slots: after Limitless the changes are counted against the lineup before it, after Wildcard against the Wildcard lineup", () => {
  const cur = T.epPayload.season.current;
  $("budgetInput").value = "400";
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const W = { c: [idByName("Ferrari"), idByName("McLaren")], d: ["Max Verstappen", "Lando Norris", "Charles Leclerc", "Lewis Hamilton", "Oliver Bearman"].map(idByName) };
  const at = (race, c, d) => { T.epPayload.season.current = race; T.selC = c.slice(); T.selD = d.slice(); T.updateUI(); };
  const texts = []; const oldConfirm = global.confirm; global.confirm = m => { texts.push(m); return true; };
  try {
    for (const chip of ["limitless", "wildcard"]) {
      T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.limitlessReturn = null;
      at(cur - 2, A.c, A.d); T.confirmLineup();
      at(cur - 1, A.c, A.d); T.setPendingChip(chip);            // the chip is chosen while the old lineup is still on screen
      at(cur - 1, W.c, W.d); T.confirmLineup();
      const t = texts[texts.length - 1];
      assert.ok(t.includes("不限次數") && t.includes("→"), t);
      assert.ok(t.includes(chip === "limitless" ? "之前的陣容" : "Wildcard 的陣容會保留"), t);
      // next race: back to A (Limitless) means no change; Wildcard keeps W so A is five changes
      T.epPayload.season.current = cur; T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI();
      const st = T.transferStatus();
      if (chip === "limitless") assert.strictEqual(st.changes, 0, "Limitless: compared with the lineup before it");
      else assert.ok(st.changes >= 5, "Wildcard: compared with the Wildcard lineup");
    }
  } finally { global.confirm = oldConfirm; T.epPayload.season.current = cur; T.chipLog = []; T.raceLog = []; T.updateUI(); }
});

test("Limitless: a lineup picked by hand in the picker is not stopped by the budget", () => {
  const cur = T.epPayload.season.current;
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.limitlessReturn = null;
  $("budgetInput").value = "60";            // lower than any lineup costs
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")]; T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  const price = id => T.findItemById(id).price;
  const pick = (type, i, id) => { T.openPicker(type, i); T.pickItem(id); };
  const slotBefore = T.selD[0];
  pick("driver", 0, idByName("Max Verstappen"));
  assert.strictEqual(T.selD[0], slotBefore, "without a chip the budget stops an expensive pick");
  T.closePicker();
  T.setPendingChip("limitless");
  for (const [i, name] of ["Max Verstappen", "Lando Norris", "Oscar Piastri", "Charles Leclerc", "Kimi Antonelli"].entries()) pick("driver", i, idByName(name));
  pick("constructor", 0, idByName("Mercedes")); pick("constructor", 1, idByName("McLaren"));
  assert.strictEqual(T.selD[0], idByName("Max Verstappen"));
  assert.strictEqual(T.selC[1], idByName("McLaren"));
  assert.ok(T.selD.concat(T.selC).reduce((x, id) => x + price(id), 0) > 60, "the lineup costs more than the budget and was accepted");
  T.setPendingChip("limitless");     // cancel
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.limitlessReturn = null; T.epPayload.season.current = cur; T.updateUI();
});

test("2X: goes to the highest expected driver by default, can be moved by hand, and counts in the estimate and the confirmed entry", () => {
  const cur = T.epPayload.season.current;
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.limitlessReturn = null;
  $("budgetInput").value = "400"; T.epPayload.season.current = cur;
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")]; T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  const m = id => EpLogic.meanEp(T.epById, id);
  const auto = T.currentBoost();
  assert.strictEqual(auto, [...T.selD].sort((a, b) => m(b) - m(a))[0], "default: highest expected points");
  const html0 = $("selectedDriversGrid").innerHTML;
  assert.strictEqual((html0.match(/>2X</g) || []).length, 5, "every driver shows a 2X");
  assert.strictEqual((html0.match(/border:2px solid #ef4444/g) || []).length, 1, "only one is red");
  const other = T.selD.find(id => id !== auto);
  const scoreAuto = T.expectedPair(T.selC, T.selD, 400, null, auto).own;
  T.setBoost(other);
  assert.strictEqual(T.currentBoost(), other);
  assert.strictEqual((($("selectedDriversGrid").innerHTML).match(/border:2px solid #ef4444/g) || []).length, 1, "the old one is no longer red");
  const scoreOther = T.expectedPair(T.selC, T.selD, 400, null, other).own;
  assert.ok(Math.abs((scoreAuto - scoreOther) - (m(auto) - m(other))) < 0.11, "the estimate follows the chosen driver");
  T.confirmLineup();
  assert.strictEqual(T.raceEntry().boost, other, "the confirmed entry records the chosen driver");
  assert.strictEqual(T.currentBoost(), other, "a confirmed race keeps it");
  T.setBoost(auto);                                   // locked: ignored
  assert.strictEqual(T.currentBoost(), other);
  T.chipLog = []; T.raceLog = []; T.updateUI();
});

test("2X: applying a chip's advised lineup sets the advised 2X driver, not the one clicked by hand before", () => {
  const cur = T.epPayload.season.current;
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.limitlessReturn = null; T.chipUndo = null;
  $("budgetInput").value = "400"; T.epPayload.season.current = cur;
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")]; T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  T.setBoost(T.selD[4]);                                    // hand-picked 2X
  T.runChips();
  T.openChipModal("x3_boost");
  const adv = T.lastChipRes.lineups.chips.x3_boost;
  T.applyChipLineup();
  assert.ok(adv.drivers.includes(adv.boost));
  assert.strictEqual(T.currentBoost(), adv.boost, "the advised x3 driver holds the multiplier");
  // and a hand change afterwards is still possible
  const other = T.selD.find(id => id !== adv.boost);
  T.setBoost(other);
  assert.strictEqual(T.currentBoost(), other);
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.chipUndo = null; T.updateUI();
});

test("x3 Boost: the 3X and the 2X driver can both be chosen by hand and swap roles", () => {
  const cur = T.epPayload.season.current;
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.limitlessReturn = null; T.chipUndo = null;
  $("budgetInput").value = "400"; T.epPayload.season.current = cur;
  T.selC = [idByName("Mercedes"), idByName("Red Bull Racing")]; T.selD = ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName);
  T.updateUI();
  const m = id => EpLogic.meanEp(T.epById, id);
  T.setPendingChip("x3_boost");
  const b0 = T.currentBoost(), s0 = T.currentSecond();
  assert.notStrictEqual(b0, s0);
  const html = $("selectedDriversGrid").innerHTML;
  assert.strictEqual((html.match(/>3X</g) || []).length, 5, "every driver shows a 3X and a 2X");
  assert.strictEqual((html.match(/>2X</g) || []).length, 5);
  assert.strictEqual((html.match(/border:2px solid #22c55e/g) || []).length, 1, "the 3X driver has a green circle");
  assert.strictEqual((html.match(/border:2px solid #ef4444/g) || []).length, 1, "the 2X driver has a red circle");
  const free = T.selD.find(id => id !== b0 && id !== s0);
  T.setBoost(free, "second");                                // new 2X driver
  assert.strictEqual(T.currentSecond(), free); assert.strictEqual(T.currentBoost(), b0);
  T.setBoost(free);                                          // the 2X driver is made the 3X driver: they swap
  assert.strictEqual(T.currentBoost(), free); assert.strictEqual(T.currentSecond(), b0);
  T.setBoost(free, "second");                                // the 3X driver is made the 2X driver: they swap
  assert.strictEqual(T.currentSecond(), free); assert.strictEqual(T.currentBoost(), b0);
  const pair = T.expectedPair(T.selC, T.selD, 400, "x3_boost", T.currentBoost(), T.currentSecond()).own;
  const base = T.selC.concat(T.selD).reduce((x, id) => x + m(id), 0);
  assert.ok(Math.abs(pair - (base + m(b0) * 2 + m(free))) < 0.11, "3x on the first, 2x on the second");
  T.confirmLineup();
  assert.deepStrictEqual([T.raceEntry().boost, T.raceEntry().second], [b0, free]);
  T.chipLog = []; T.raceLog = []; T.pendingChip = null; T.updateUI();
});

test("race gap chart: a line chart below the table with actual, own expected and model best per race", () => {
  const cur = T.epPayload.season.current;
  $("budgetInput").value = "400"; T.chipLog = []; T.raceLog = []; T.pendingChip = null;
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  T.epPayload.season.current = cur - 1; T.selC = A.c.slice(); T.selD = A.d.slice(); T.updateUI(); T.confirmLineup();
  T.epPayload.season.current = cur; T.updateUI(); T.confirmLineup();
  T.raceLog.forEach((e, i) => { e.actual = 200 + 30 * i; });
  // the recommended lineup's actual points come from the players' points in the file
  T.raceLog.forEach(e => [...e.exp.model.constructors, ...e.exp.model.drivers].forEach((id, k) => {
    const pl = T.epPayload.players.find(p => p.ep === T.epById[id].ep); pl.actual = Object.assign(pl.actual || {}, { [e.race]: 10 + k });
  }));
  T.refreshEpMap();
  T.runChips();
  const h = $("chipResults").innerHTML;
  assert.ok(h.includes("<svg") && h.includes("逐站實際選擇與上一站換人後最高預期折線圖"), "the chart is there");
  assert.ok(h.includes("實際選擇") && h.includes("上一站換人後最高預期"), "legend");
  assert.ok(!h.includes("你的陣容預期</text>") && !h.includes("模型最高預期</text>"), "only two series in the chart");
  assert.strictEqual((h.match(/<path d="M/g) || []).length, 2, "two lines");
  assert.ok(h.indexOf("<svg") > h.indexOf("</table>"), "below the table");
  T.chipLog = []; T.raceLog = []; T.epPayload.season.current = cur; T.updateUI();
});

test("actual points follow the chip rules: No Negative counts only the positive items, Autopilot, x3, Final Fix", () => {
  const cur = T.epPayload.season.current;
  $("budgetInput").value = "400"; T.chipLog = []; T.raceLog = []; T.pendingChip = null;
  const A = { c: [idByName("Mercedes"), idByName("Red Bull Racing")], d: ["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"].map(idByName) };
  const ids = [...A.c, ...A.d], inId = idByName("Max Verstappen");
  const entryOf = id => T.epPayload.players.find(p => p.ep === T.epById[id].ep);
  const tot = [30, 25, 10, 5, 15, 20, 12], pos = [34, 25, 14, 9, 15, 20, 12], race = [24, 20, 8, 4, 12, 16, 10];
  ids.forEach((id, i) => { const pl = entryOf(id); pl.actual = { [cur]: tot[i] }; pl.actual_pos = { [cur]: pos[i] }; pl.actual_race = { [cur]: race[i] }; });
  const vp = entryOf(inId); vp.actual = { [cur]: 50 }; vp.actual_pos = { [cur]: 52 }; vp.actual_race = { [cur]: 41 };
  T.refreshEpMap();
  const base = { race: cur, constructors: A.c, drivers: A.d, boost: A.d[0], second: A.d[1], penalty: 10 };
  const sumOf = a => a.reduce((x, y) => x + y, 0);
  const dTot = tot.slice(2), dPos = pos.slice(2);
  // normal: all points, the boost driver twice
  assert.strictEqual(T.computedActual({ ...base }), sumOf(tot) + tot[2] - 10);
  // No Negative: positive items only, the boost driver twice
  assert.strictEqual(T.computedActual({ ...base, chip: "no_negative" }), sumOf(pos) + pos[2] - 10);
  // Autopilot: the boost goes to the driver who really scored most
  assert.strictEqual(T.computedActual({ ...base, chip: "autopilot" }), sumOf(tot) + Math.max(...dTot) - 10);
  // x3 Boost: 3x on the boost driver, 2x on the second
  assert.strictEqual(T.computedActual({ ...base, chip: "x3_boost" }), sumOf(tot) + 2 * tot[2] + tot[3] - 10);
  // Final Fix: the driver who goes out scores nothing (only the inactive penalty), the one who comes in scores the race only
  const ffOut = A.d[2];                                           // not the boost driver
  const ff = T.computedActual({ ...base, boost: A.d[0], chip: "final_fix", finalFix: { out: ffOut, in: inId, inactive: -3 } });
  assert.strictEqual(ff, sumOf(tot) - tot[4] + 41 - 3 + tot[2] - 10);
  // without the swap recorded the page cannot know and says nothing
  assert.strictEqual(T.computedActual({ ...base, chip: "final_fix" }), sumOf(tot) + tot[2] - 10);
  ids.concat(inId).forEach(id => { const pl = entryOf(id); delete pl.actual; delete pl.actual_pos; delete pl.actual_race; });
  T.refreshEpMap(); T.chipLog = []; T.raceLog = []; T.updateUI();
});
