// Chip values and the season plan in the browser against the Python tool. Run: node --test tests/chips_js.test.js
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8").replace(/\r\n/g, "\n");
(0, eval)([...html.matchAll(/<script id="ep-logic">([\s\S]*?)<\/script>/g)][0][1]);
const E = globalThis.EpLogic;

const payload = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "web_predictions_sample.json"), "utf8"));
const expected = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "chips_expected.json"), "utf8"));
const lineupCfg = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "config", "my_lineup.json"), "utf8"));

const db = { constructors: [], drivers: [] };
payload.players.forEach(p => (p.type === "constructor" ? db.constructors : db.drivers).push({ id: p.name, name: p.name, price: p.price }));
const find = (list, name) => list.find(x => x.name.toLowerCase() === name.toLowerCase()) || null;
const byId = E.mapPredictions(payload, db, find);
const riskMap = E.mapRisk(payload.risk, db, find);

function run(caseName, n = 120000) {
  const c = expected[caseName].case;
  return E.chipReport({
    db, byId, riskMap, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: lineupCfg.budget,
    freeTransfers: lineupCfg.free_transfers, used: c.used, n, seed: 21, growth: c.growth, tableN: 40000,
  });
}

test("the season information and the chip history are in the prediction file", () => {
  assert.ok(payload.season && payload.season.current === 23 && payload.season.sprint_gamedays.length === 6);
  assert.deepStrictEqual(Object.keys(payload.chips.base).sort(), [...E.CHIPS].sort());
  assert.ok(payload.chips.limitless_curve.gains[0] > payload.chips.limitless_curve.gains.at(-1), "Limitless is worth more with a small budget");
});

test("chip values and the plan agree with Python in every case", () => {
  for (const name of Object.keys(expected)) {
    const py = expected[name].report, js = run(name);
    assert.ok(!js.error, name);
    assert.ok(Math.abs(js.planTotal - py.plan_total) < 3.5, `${name} plan total ${js.planTotal} vs ${py.plan_total}`);
    for (const chip of E.CHIPS) {
      const a = js.chips[chip], b = py.chips[chip];
      const tol = chip === "x3_boost" ? 1.5 : chip === "no_negative" ? 1.2 : 0.6;
      assert.ok(Math.abs(a.mean - b.mean) < tol, `${name} ${chip} gain ${a.mean} vs ${b.mean}`);
      if (b.p5 !== undefined) {
        assert.ok(Math.abs(a.p5 - b.p5) < 3.5 && Math.abs(a.p95 - b.p95) < 3.5, `${name} ${chip} range ${a.p5}..${a.p95} vs ${b.p5}..${b.p95}`);
      }
      assert.strictEqual(a.action, b.action, `${name} ${chip} action`);
      // equally good sprint weekends can be swapped between chips, so only "now", "later" and "never" must agree
      assert.strictEqual(a.plannedRace === null, b.planned_race === null, `${name} ${chip} planned or not`);
      assert.strictEqual(a.plannedRace === 0, b.planned_race === 0, `${name} ${chip} planned for the current race`);
      if (a.plannedRace !== null && b.planned_race !== null) {
        assert.strictEqual(js.schedule[a.plannedRace].sprint, py.schedule[b.planned_race].sprint, `${name} ${chip} sprint or not`);
      }
    }
    // the race by race schedule: same length, same races, same chips overall, same chip in the current race
    assert.strictEqual(js.schedule.length, py.schedule.length, `${name} schedule length`);
    py.schedule.forEach((row, i) => {
      assert.strictEqual(js.schedule[i].race, row.race, `${name} schedule race ${i}`);
      assert.strictEqual(js.schedule[i].sprint, row.sprint, `${name} schedule sprint ${i}`);
    });
    assert.strictEqual(js.schedule[0].chip, py.schedule[0].chip, `${name} chip for the current race`);
    assert.deepStrictEqual(js.schedule.map(r => r.chip).filter(Boolean).sort(), py.schedule.map(r => r.chip).filter(Boolean).sort(), `${name} chips used`);
    // and the players the value comes from
    assert.deepStrictEqual(js.drivers.x3_boost, py.drivers.x3_boost, `${name} x3 players`);
    assert.deepStrictEqual(js.drivers.autopilot, py.drivers.autopilot, `${name} autopilot player`);
    assert.deepStrictEqual(js.drivers.no_negative.slice().sort(), py.drivers.no_negative.slice().sort(), `${name} deductions`);
  }
});

test("the plan follows the lineup: a different lineup gives a different x3 Boost and No Negative value and plan", () => {
  const c = expected.mid_season.case;
  const base = { db, byId, riskMap, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    budget: lineupCfg.budget, freeTransfers: 2, used: [], n: 20000, seed: 9, growth: c.growth };
  const mine = E.chipReport(Object.assign({ constructors: lineupCfg.constructors, drivers: lineupCfg.drivers }, base));
  const stars = E.chipReport(Object.assign({ constructors: ["Mercedes", "Ferrari"], drivers: ["Kimi Antonelli", "Max Verstappen", "Lewis Hamilton", "Lando Norris", "Charles Leclerc"] }, base, { budget: 400 }));
  assert.ok(stars.chips.x3_boost.mean > mine.chips.x3_boost.mean + 5, `${stars.chips.x3_boost.mean} vs ${mine.chips.x3_boost.mean}`);
  assert.ok(stars.schedule.some(r => r.chip) && mine.schedule.some(r => r.chip), "both have a schedule");
  assert.deepStrictEqual(stars.drivers.x3_boost, ["Kimi Antonelli", "Max Verstappen"]);
});

test("Limitless goes into the current race when the budget grows fast and later races would give it less", () => {
  const only = ["x3_boost", "autopilot", "no_negative", "wildcard", "final_fix"];
  const run2 = growth => E.chipReport({ db, byId, riskMap, chips: payload.chips, season: { current: 8, sprint_flags: [false, false, false, false, false, false] },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: 134.4, freeTransfers: 2, used: only, n: 2000, seed: 1, growth });
  const fast = run2(6);
  assert.strictEqual(fast.schedule[0].chip, "limitless", "with a fast growing budget use it now");
  // the value in a later race with a bigger budget is smaller than the value now
  const later = E.bestScoreUnderBudget(Object.fromEntries(payload.players.filter(p => p.type === "driver" && p.races >= 8).map(p => [p.name, { price: p.price, ep: p.ep.blend }])),
    Object.fromEntries(payload.players.filter(p => p.type === "constructor").map(p => [p.name, { price: p.price, ep: p.ep.blend }])), 134.4 + 6);
  const nowBudget = E.bestScoreUnderBudget(Object.fromEntries(payload.players.filter(p => p.type === "driver" && p.races >= 8).map(p => [p.name, { price: p.price, ep: p.ep.blend }])),
    Object.fromEntries(payload.players.filter(p => p.type === "constructor").map(p => [p.name, { price: p.price, ep: p.ep.blend }])), 134.4);
  assert.ok(later > nowBudget, "a bigger budget buys a better lineup, so the gap to the unlimited lineup shrinks");
  assert.ok(run2(0).schedule.some(r => r.chip === "limitless"));
});

test("plan: one chip per race, matches a brute force search, respects unavailable races", () => {
  const rng = (() => { let s = 7; return () => (s = (s * 16807) % 2147483647) / 2147483647; })();
  for (let trial = 0; trial < 6; trial++) {
    const races = 1 + Math.floor(rng() * 4), chips = ["a", "b", "c"];
    const table = {};
    chips.forEach(c => { for (let i = 0; i < races; i++) table[c + i] = rng() < 0.2 ? -Infinity : rng() * 40 - 3; });
    const gain = (c, i) => table[c + i];
    const { total, plan } = E.planChips(gain, chips, races);
    let best = -Infinity;
    const assign = (idx, usedRaces, sum) => {
      if (idx === chips.length) { best = Math.max(best, sum); return; }
      assign(idx + 1, usedRaces, sum);
      for (let i = 0; i < races; i++) if (!usedRaces.has(i) && gain(chips[idx], i) !== -Infinity) assign(idx + 1, new Set([...usedRaces, i]), sum + gain(chips[idx], i));
    };
    assign(0, new Set(), 0);
    assert.ok(Math.abs(total - best) < 1e-9, `trial ${trial}: ${total} vs ${best}`);
    assert.strictEqual(new Set(Object.values(plan)).size, Object.keys(plan).length);
  }
});

test("budget dynamic programme equals a brute force on a small instance", () => {
  const drivers = {}, cons = {};
  [[5, 10], [8, 22], [12, 18], [20, 35], [3, 1], [15, 27], [9, 9]].forEach(([p, e], i) => { drivers["d" + i] = { price: p, ep: e }; });
  [[10, 20], [25, 60], [18, 40], [6, 5]].forEach(([p, e], i) => { cons["c" + i] = { price: p, ep: e }; });
  const dIds = Object.keys(drivers), cIds = Object.keys(cons);
  for (const budget of [70, 90, 140]) {
    let brute = null;
    for (const d of E.combinations(dIds, 5)) for (const c of E.combinations(cIds, 2)) {
      const cost = d.reduce((s, x) => s + drivers[x].price, 0) + c.reduce((s, x) => s + cons[x].price, 0);
      if (cost > budget + 1e-9) continue;
      const sc = d.reduce((s, x) => s + drivers[x].ep, 0) + c.reduce((s, x) => s + cons[x].ep, 0) + Math.max(...d.map(x => drivers[x].ep));
      if (brute === null || sc > brute) brute = sc;
    }
    const dp = E.bestScoreUnderBudget(drivers, cons, budget);
    assert.ok((brute === null && dp === null) || Math.abs(dp - brute) < 1e-9, `budget ${budget}: ${dp} vs ${brute}`);
  }
});

test("a lineup with a player that has no prediction is refused", () => {
  const res = E.chipReport({ db, byId: {}, riskMap, chips: payload.chips, season: { current: 5, sprint_flags: [false] },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: 134.4, used: [], n: 100 });
  assert.strictEqual(res.error, "missing");
});

test("sprint weekends raise three chips by the sprint ratio, autopilot stays small, used chips are marked", () => {
  const plain = run("mid_season_used", 20000);
  const mk = flag => E.chipReport({ db, byId, riskMap, chips: payload.chips, season: { current: 8, sprint_flags: [flag] },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: 134.4, used: [], n: 20000, seed: 3 });
  const sprintOn = mk(true), sprintOff = mk(false);
  for (const chip of ["x3_boost", "autopilot", "no_negative"]) {
    assert.ok(Math.abs(sprintOn.chips[chip].mean / sprintOff.chips[chip].mean - (1 + payload.chips.sprint_ratio)) < 1e-9);
  }
  assert.strictEqual(sprintOn.chips.limitless.mean, sprintOff.chips.limitless.mean);
  assert.ok(sprintOff.chips.autopilot.mean < sprintOff.chips.x3_boost.mean / 5);
  assert.ok(plain.chips.x3_boost.action === "used");
});

test("the deduction scale and the early spread factor reach the chip simulation", () => {
  const c = expected.mid_season.case;
  const args = r => ({ db, byId, riskMap: r, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: lineupCfg.budget, freeTransfers: 2, used: [], n: 30000, seed: 4, growth: c.growth, tableN: 2000 });
  const base = E.chipReport(args(riskMap));
  const halfDeductions = E.chipReport(args(Object.assign({}, riskMap, { negScale: riskMap.negScale * 0.5 })));
  assert.ok(Math.abs(halfDeductions.chips.no_negative.mean / base.chips.no_negative.mean - 0.5) < 1e-9, "No Negative is worth half");
  assert.strictEqual(halfDeductions.chips.x3_boost.mean, base.chips.x3_boost.mean, "the other chips do not change");
  const wide = E.chipReport(args(Object.assign({}, riskMap, { spreadFactor: 1.6 })));
  const range = r => r.chips.x3_boost.p95 - r.chips.x3_boost.p5;
  assert.ok(range(wide) > 1.3 * range(base), `${range(wide)} vs ${range(base)}`);
  assert.ok(Math.abs(wide.chips.x3_boost.mean - base.chips.x3_boost.mean) < 2, "the mean stays");
});

test("the two settings are read from the prediction file, with 1 as the default", () => {
  assert.strictEqual(riskMap.spreadFactor, payload.risk.spread_factor);
  assert.strictEqual(riskMap.negScale, payload.risk.neg_scale);
  assert.ok(payload.risk.neg_scale < 1, "2026 deductions were heavier than earlier seasons, so the scale is below 1");
  const bare = JSON.parse(JSON.stringify(payload.risk)); delete bare.spread_factor; delete bare.neg_scale;
  const m = E.mapRisk(bare, db, find);
  assert.strictEqual(m.spreadFactor, 1);
  assert.strictEqual(m.negScale, 1);
});

test("each chip gets a lineup of its own, built from what the chip rewards", () => {
  const c = expected[Object.keys(expected)[0]].case;
  const res = E.chipReport({
    db, byId, riskMap, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: lineupCfg.budget,
    freeTransfers: lineupCfg.free_transfers, used: [], n: 4000, seed: 3, growth: c.growth, tableN: 2000, withLineups: true,
  });
  const L = res.lineups;
  assert.ok(L && L.chips.wildcard && L.chips.limitless && L.chips.x3_boost && L.chips.autopilot && L.chips.no_negative);
  assert.strictEqual(res.lineups.chips.final_fix, undefined, "Final Fix has no lineup of its own");
  for (const x of Object.values(L.chips)) {
    assert.strictEqual(x.drivers.length, 5);
    assert.strictEqual(x.constructors.length, 2);
    assert.strictEqual(new Set(x.drivers).size, 5);
  }
  // Wildcard stays inside the budget, Limitless does not have to and is the best by expected points
  assert.ok(L.chips.wildcard.cost <= lineupCfg.budget + 1e-6);
  assert.ok(L.chips.limitless.ep >= L.chips.wildcard.ep - 1e-9);
  assert.ok(L.chips.wildcard.ep >= L.current.ep - 1e-9);
  // the lineup of a simulated chip is never worse than keeping the lineup (it is one of the candidates)
  for (const k of ["x3_boost", "autopilot", "no_negative"]) {
    assert.ok(L.chips[k].extra_over_keep >= -1e-9, k);
    assert.ok(L.chips[k].cost <= lineupCfg.budget + 1e-6, k);
    assert.strictEqual(L.chips[k].penalty, 10 * Math.max(0, L.chips[k].transfers - lineupCfg.free_transfers));
  }
  // without the switch nothing is computed (the other tests stay fast)
  const plain = E.chipReport({ db, byId, riskMap, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: lineupCfg.budget, freeTransfers: 2, used: [], n: 500, seed: 1, growth: c.growth, tableN: 500 });
  assert.strictEqual(plain.lineups, null);
});

test("a chip that is already used gets no lineup", () => {
  const c = expected[Object.keys(expected)[0]].case;
  const res = E.chipReport({
    db, byId, riskMap, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: lineupCfg.budget,
    freeTransfers: 2, used: ["wildcard", "x3_boost"], n: 500, seed: 1, growth: c.growth, tableN: 500, withLineups: true,
  });
  assert.strictEqual(res.lineups.chips.wildcard, undefined);
  assert.strictEqual(res.lineups.chips.x3_boost, undefined);
  assert.ok(res.lineups.chips.limitless);
});

test("the boost of a chip lineup follows the same expected points as the picker, and x3 Boost names the driver that gets 2x", () => {
  const c = expected[Object.keys(expected)[0]].case;
  const res = E.chipReport({
    db, byId, riskMap, chips: payload.chips, season: { current: c.race_number, sprint_flags: c.sprint_flags },
    constructors: lineupCfg.constructors, drivers: lineupCfg.drivers, budget: lineupCfg.budget,
    freeTransfers: lineupCfg.free_transfers, used: [], n: 3000, seed: 3, growth: c.growth, tableN: 1500, withLineups: true,
  });
  for (const [chip, x] of Object.entries(res.lineups.chips)) {
    assert.strictEqual(x.boost, E.bestBoost(x.drivers, byId), `${chip}: boost = highest mean of the models, like the rest of the page`);
    const ranked = x.drivers.slice().sort((a, b) => E.meanEp(byId, b) - E.meanEp(byId, a));
    assert.strictEqual(x.second, ranked[1], `${chip}: the second driver is the next one`);
    assert.notStrictEqual(x.second, x.boost);
  }
});

test("sprint weekend: expected points carry the sprint session, the chip numbers do not change", () => {
  const sprintPayload = k => JSON.parse(JSON.stringify(Object.assign({}, payload, { season: Object.assign({}, payload.season || {}, { sprint_flags: [k] }) })));
  const plain = E.mapPredictions(sprintPayload(false), db, find), sprint = E.mapPredictions(sprintPayload(true), db, find);
  const ratio = payload.chips.sprint_ratio;
  assert.ok(ratio > 0);
  assert.strictEqual(E.sprintScale(sprintPayload(false)), 1);
  assert.ok(Math.abs(E.sprintScale(sprintPayload(true)) - (1 + ratio)) < 1e-12);
  const id = Object.keys(plain)[0];
  E.MODELS.forEach(m => assert.ok(Math.abs(sprint[id].ep[m] - plain[id].ep[m] * (1 + ratio)) < 1e-9, m));
  assert.ok(Math.abs(E.meanEp(sprint, id) - E.meanEp(plain, id) * (1 + ratio)) < 1e-9);
  assert.strictEqual(plain[id].scale, 1);
  // the lineup ranking does not change, only the level
  const ids = Object.keys(plain).slice(0, 8);
  const order = m => ids.slice().sort((a, b) => E.meanEp(m, b) - E.meanEp(m, a));
  assert.deepStrictEqual(order(sprint), order(plain));
});
