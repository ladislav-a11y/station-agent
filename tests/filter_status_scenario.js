"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function element() {
  return {
    children: [],
    handlers: {},
    active: false,
    classList: { toggle(_, enabled) { this.owner.active = enabled; } },
    addEventListener(event, handler) { this.handlers[event] = handler; },
    append() {},
    appendChild(child) { this.children.push(child); },
    replaceChildren() { this.children = []; },
    querySelector() { return element(); },
    set innerHTML(markup) { this._markup = markup; this.replaceChildren(); },
    get innerHTML() { return this._markup; },
  };
}

const elements = new Map();
const document = {
  getElementById(id) {
    if (id === "app-header") return null;
    if (!elements.has(id)) {
      const node = element();
      node.classList.owner = node;
      if (id === "filter-preset") {
        node.options = [element()];
        node.appendChild = (option) => node.options.push(option);
      }
      elements.set(id, node);
    }
    return elements.get(id);
  },
  createElement: element,
};
const requests = [];
const context = vm.createContext({
  document,
  window: element(),
  StationAutotuneControls: { bind() {} },
  setInterval() {},
  console: { error() {} },
  fetch(path, options) {
    return new Promise((resolve, reject) => {
      requests.push({
        path,
        method: options?.method ?? "GET",
        payload: options?.body ? JSON.parse(options.body) : null,
        reply(status, body) {
          resolve({ ok: status === 200, status, json: async () => body });
        },
        reject,
      });
    });
  },
});
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), context);

function take(path, method = "GET") {
  const index = requests.findIndex((request) => request.path === path && request.method === method);
  assert.notEqual(index, -1, `Missing ${method} ${path}`);
  return requests.splice(index, 1)[0];
}

function status({ bands = ["20m"], modes = ["SSB"], worked = false, hold = false, presets } = {}) {
  return {
    bands, modes,
    presets: presets ?? [
      { key: "voice", label: "SSB", bands: ["20m"], modes: ["SSB"] },
      { key: "ft4", label: "FT4", bands: ["40m"], modes: ["FT4"] },
    ],
    sources: [{ status: "ok" }],
    log4om_verification: { configured: true, filter_enabled: worked },
    autotune: {
      enabled: !hold, hold, min_reliability: hold ? 83 : 42,
      min_hold_seconds: 30, min_reliability_delta: 5,
    },
  };
}

const initial = status();
initial.band_opening = {
  collecting_minutes: 7,
  bands: [
    { band: "20m", state: "slabé", current: 2, previous: 0.5, continents: { AS: 1, "?": 1 } },
    { band: "40m", state: "zavřené", current: 0, previous: 0, continents: {} },
    { band: "15m", state: "zavřené", current: 0, previous: 0, continents: {} },
  ],
};
const next = status({ bands: ["40m"], modes: ["FT4"] });
const nextWithWorked = status({ bands: ["40m"], modes: ["FT4"], worked: true });
const restarted = status({
  bands: [], modes: [], hold: true,
  presets: [{ key: "empty", label: "Prázdné", bands: [], modes: [] }],
});
const byId = (id) => document.getElementById(id);
const preset = byId("filter-preset");
const worked = byId("exclude-worked-qsos");
const refresh = () => vm.runInContext("refreshStatus()", context);
const flush = () => new Promise(setImmediate);
const selected = (id) => byId(id).children.map((label) => label.children[0].checked);
const displayed = () => byId("candidates-body").children.filter((row) => row.className === "candidate-row");

function candidate(callsign, mode, band) {
  return { callsign, mode, band, freq_hz: 7048400, age_seconds: 0, reliability_pct: 100 };
}

async function run() {
  take("/api/status").reply(200, initial);
  take("/api/candidates").reply(200, { candidates: [] });
  take("/api/qso/history").reply(200, { history: [] });
  await flush();
  assert.equal(preset.value, "voice");
  assert.equal(byId("at-enabled-control").active, true);
  const bands = byId("band-opening-body").innerHTML;
  assert.equal(bands.match(/<tr>/g).length, 2);
  assert.match(bands, /data-state="slabé"/);
  assert.match(bands, /sbírám data \(7 min\)/);
  assert.match(bands, /0,5/);
  assert.match(bands, /\? 1, AS 1/);
  assert.match(bands, /40m, 15m/);

  const paused = refresh();
  const pauseMessage = "Pracuješ v Log4OM2 – čtení je pozastavené";
  take("/api/status").reply(200, {
    ...initial, sources: [{ status: "paused", last_error: null }], autotune_block_reason: pauseMessage,
  });
  await paused;
  assert.equal(byId("sources-summary").textContent, pauseMessage);
  assert.equal(byId("sources-summary").className, "sources-worst-paused");
  assert.equal(byId("at-hold-control").active, false);

  const delayed = refresh();
  const delayedBeforePost = take("/api/status");
  preset.value = "ft4";
  preset.handlers.change({ currentTarget: preset });
  await flush();
  const filters = take("/api/filters", "POST");
  assert.deepEqual(filters.payload, { bands: ["40m"], modes: ["FT4"] });

  worked.checked = true;
  worked.handlers.change({ currentTarget: worked });
  const whilePosting = refresh();
  take("/api/status").reply(200, initial);
  await whilePosting;
  assert.equal(requests.some((request) => request.method === "POST"), false);
  assert.equal(preset.value, "ft4");
  assert.equal(worked.checked, true);
  assert.deepEqual(selected("mode-filters").slice(0, 3), [false, false, true]);
  assert.deepEqual(selected("band-filters").slice(0, 5), [false, false, false, true, false]);

  filters.reply(200, next);
  await flush();
  assert.equal(worked.checked, true);
  const switchPost = take("/api/filters", "POST");
  assert.deepEqual(switchPost.payload, { exclude_worked_qsos: true });
  switchPost.reply(200, nextWithWorked);
  await flush();
  delayedBeforePost.reply(200, initial);
  await delayed;
  assert.equal(preset.value, "ft4");
  assert.equal(worked.checked, true);
  take("/api/status").reply(200, nextWithWorked);
  take("/api/candidates").reply(200, { candidates: [
    candidate("MATCH", "FT4", "40m"),
    candidate("WRONGMODE", "SSB", "40m"),
    candidate("WRONGBAND", "FT4", "20m"),
  ] });
  await flush();
  assert.equal(displayed().length, 1);
  assert.match(displayed()[0].innerHTML, /Naladit MATCH/);

  for (const fail of [(request) => request.reply(500, {}), (request) => request.reject(new Error("Offline"))]) {
    worked.checked = false;
    worked.handlers.change({ currentTarget: worked });
    await flush();
    fail(take("/api/filters", "POST"));
    await flush();
    assert.equal(byId("filter-result").textContent, "Filtry se nepodařilo uložit.");
    take("/api/status").reply(200, nextWithWorked);
    take("/api/candidates").reply(200, { candidates: [] });
    await flush();
    assert.equal(worked.checked, true);
  }

  const old = refresh();
  const oldRequest = take("/api/status");
  const afterRestart = refresh();
  take("/api/status").reply(200, restarted);
  await afterRestart;
  oldRequest.reply(200, nextWithWorked);
  await old;
  assert.equal(preset.value, "empty");
  assert.equal(preset.options.length, 2);
  assert.equal(worked.checked, false);
  assert.equal(selected("mode-filters").some(Boolean), false);
  assert.equal(selected("band-filters").some(Boolean), false);
  assert.equal(byId("at-enabled-control").active, false);
  assert.equal(byId("at-hold-control").active, true);
  assert.equal(byId("at-min-reliability").value, 83);
}

run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
