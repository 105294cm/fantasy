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
const defaults = { budgetInput: "133.7", maxSwapsSelect: "3", freeTransfersSelect: "2", pickerSearch: "" };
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
  updateUI, runOptimizer, applyCombo, saveCurrentProfile, applyProfile, fetchPredictions, fetchRemoteJson,
  openPicker, closePicker, pickItem, removeFromPicker, setPickerSort, comparePick, renderPicker, setAdviceTab,
  get pickerTarget() { return pickerTarget; }, toggleSelect, teamStyle, teamOf, teamCardStyle,
  findItemById, getJsonUrl, runChips, usedChips, epBadge, refreshEpMap,
  setPendingChip, confirmLineup, renderConfirmButton, raceEntry, swapPairs, unmarkChip, openChipModal, closeChipModal, applyChipLineup, renderChipButtons, currentSeason, chipEntry,
  get chipLog() { return chipLog; }, set chipLog(v) { chipLog = v; }, get chipModalChip() { return chipModalChip; }, get pendingChip() { return pendingChip; }, get raceLog() { return raceLog; }, set raceLog(v) { raceLog = v; },
};`);
const T = globalThis.__t;
const $ = id => document.getElementById(id);
const idByName = name => [...T.db.constructors, ...T.db.drivers].find(x => x.name === name).id;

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
  const out = $("optimizerResults").innerHTML;
  assert.ok(out.includes("24389"), "same number of combinations as Python");
  assert.ok(out.includes("Carlos Sainz") && out.includes("Ferrari"), "best option swaps Alonso/Red Bull for Sainz/Ferrari");
  assert.ok(out.includes("+5.4"), "same mean gain as Python");
  assert.ok(out.includes("保守 +1.4"), "a cautious figure next to the gain (5.4 x 0.25)");
  assert.ok(out.includes("上萬種組合") && out.includes("實際只多 4.5 分"), "the track record is stated");
  assert.ok(out.includes("贏過目前陣容"), "win probability shown for each option");
  assert.ok(out.includes("單站結果有多不確定"), "spread of the current lineup shown");
  assert.ok(out.includes("價格預期變動"), "expected price change of the lineup shown");
  const p = /贏過目前陣容 <b[^>]*>(\d+)%/.exec(out);
  assert.ok(p && +p[1] >= 50 && +p[1] <= 65, "best option wins about 57% of the time, got " + (p && p[1]));
});

test("without error data the page still works and just leaves the probabilities out", async () => {
  const saved = JSON.parse(JSON.stringify(T.epPayload));
  delete T.epPayload.risk;
  T.updateUI(); T.runOptimizer();
  const out = $("optimizerResults").innerHTML;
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

test("an incomplete lineup or missing predictions gives a clear message, not an error", () => {
  T.selC = []; T.selD = [];
  T.runOptimizer();
  assert.ok($("optimizerResults").innerHTML.includes("請先選滿"));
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
  assert.ok(out.includes("價值主要來自 Kimi Antonelli、Oscar Piastri"), "the players behind the x3 Boost value");
});

test("chip panel: a used chip is greyed out and cannot be clicked, it is excluded from the advice and saved with the profile", () => {
  T.chipLog = [];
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
  T.confirmLineup();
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
  assert.ok($("chipModalFooter").innerHTML.includes("套用這組陣容") && $("chipModalFooter").innerHTML.includes("這站用這個晶片"));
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
  assert.ok(T.confirmLineup());
  const e = T.chipEntry("autopilot");
  assert.ok(e && e.race === 23 && e.season === 2026);
  assert.deepStrictEqual(e.drivers, held.d); assert.deepStrictEqual(e.constructors, held.c);
  assert.ok(e.names.drivers.length === 5 && typeof e.names.drivers[0] === "string");
  const r = T.raceEntry();
  assert.ok(r && r.chip === "autopilot" && r.race === 23);
  assert.ok($("confirmLineupBtn").textContent.includes("已確認"), "the button shows that the race is confirmed");
  assert.ok($("chipLogBox").innerHTML.includes("Autopilot") && $("chipLogBox").innerHTML.includes("第 23 站"), "the record is listed");
  // changing the lineup afterwards asks for a new confirmation, which replaces the record of the race
  const swapIn = ["Lewis Hamilton", "Lando Norris", "Charles Leclerc"].map(idByName).find(id => !T.selD.includes(id));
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

test("chip panel: clear messages for an incomplete lineup and for a file without chip data", () => {
  T.selC = []; T.selD = [];
  T.runChips();
  assert.ok($("chipResults").innerHTML.includes("請先選滿"));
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
  let out = $("optimizerResults").innerHTML;
  assert.ok(out.includes("預算增值已算進排名"), "the value of one million is shown");
  assert.ok(/本站得分 [+-][\d.]+｜預算增值 [+-][\d.]+/.test(out), "points part and growth part are shown for every option");
  const m = /在剩下 9 站裡約值 ([\d.]+) 分/.exec(out);
  assert.ok(m && +m[1] > 2 && +m[1] < 15, "half of the value of a million over the nine later races: " + (m && m[1]));
  assert.ok(out.includes("權重 0.5") && out.includes("證據偏弱"), "the weight and the weak evidence are stated");
  // switched off: back to the points only ranking
  $("includePriceValue").checked = false;
  T.runOptimizer();
  out = $("optimizerResults").innerHTML;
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
  assert.ok(!$("optimizerResults").innerHTML.includes("預算增值已算進排名"), "no later race to benefit");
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
  const out = $("optimizerResults").innerHTML;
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
  let out = $("optimizerResults").innerHTML;
  assert.ok(out.includes("Liam Lawson") && out.includes("兩個帳號"), "the doubled name is flagged in the transfer advice");
  assert.ok(out.indexOf("兩個帳號") < out.indexOf("檢查了"), "the warning comes first");
  T.runChips();
  assert.ok($("chipResults").innerHTML.includes("兩個帳號"), "and in the chip advice");
  // an inactive player has no forecast: the advice stops with the reason and the warning
  T.selD = ids(["Kimi Antonelli", "Oscar Piastri", "Esteban Ocon", "Sergio Perez", "Gabriel Bortoleto"]);
  T.updateUI(); T.runOptimizer();
  out = $("optimizerResults").innerHTML;
  assert.ok(out.includes("inactive") && out.includes("15 分"), "inactive player named");
  assert.ok(out.includes("沒有預測資料"), "and the reason the advice stops");
  // a clean lineup has no warning box
  T.selD = ids(["Kimi Antonelli", "Oscar Piastri", "Fernando Alonso", "Sergio Perez", "Gabriel Bortoleto"]);
  T.updateUI(); T.runOptimizer();
  assert.ok(!$("optimizerResults").innerHTML.includes("⚠"));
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

test("picker: the search narrows the list and says so when nothing matches", () => {
  T.openPicker("driver", 4);
  $("pickerSearch").value = "verst"; T.renderPicker();
  assert.ok($("pickerList").innerHTML.includes("Max Verstappen") && !$("pickerList").innerHTML.includes("Kimi Antonelli"));
  $("pickerSearch").value = "zzzz"; T.renderPicker();
  assert.ok($("pickerList").innerHTML.includes("找不到"));
  T.closePicker(); $("pickerSearch").value = "";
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
