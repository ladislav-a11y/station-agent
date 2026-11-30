"use strict";

const MODE_LABELS = {
  SSB: "SSB",
  FT8: "FT8",
  FT4: "FT4",
  FT2: "FT2",
  CW: "CW",
  RTTY: "RTTY",
  PSK31: "PSK31",
  PSK63: "PSK63",
  OTHER_DIGITAL: "Other Digital",
};
const MODE_ORDER = ["SSB", "FT8", "FT4", "FT2", "CW", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"];
const BAND_ORDER = ["160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"];

const state = {
  modes: new Set(MODE_ORDER),
  bands: new Set(BAND_ORDER),
  candidates: [],
  reliabilityAscending: false,
  rig: null,
  tunePending: false,
  qsoPending: false,
  presets: null,
};

function tunedCandidate() {
  const rig = state.rig;
  if (rig?.spot_status && rig.spot_status !== "visible") return null;
  return rig?.callsign && state.candidates.find((c) =>
    c.callsign === rig.callsign && c.freq_hz === rig.freq_hz && c.mode === rig.mode
    && state.modes.has(c.mode) && state.bands.has(c.band)
  );
}

function fmtFreqMhz(freqHz) {
  return `${(freqHz / 1e6).toFixed(6).replace(/(\.\d{3}\d*?)0+$/, "$1")} MHz`;
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function buildFilterCheckboxes(containerId, items, labels, activeSet, onChange) {
  const container = document.getElementById(containerId);
  container.innerHTML = "";
  for (const item of items) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = activeSet.has(item);
    input.addEventListener("change", () => {
      if (input.checked) activeSet.add(item);
      else activeSet.delete(item);
      onChange();
    });
    label.appendChild(input);
    label.append(" " + (labels ? labels[item] : item));
    container.appendChild(label);
  }
}

function reliabilityClass(percent) {
  if (percent == null) return "";
  if (percent >= 90) return "reliability-high";
  if (percent >= 60) return "reliability-mid";
  return "reliability-low";
}

function compareDisplayedCandidates(a, b) {
  if (a.reliability_pct == null && b.reliability_pct != null) return 1;
  if (b.reliability_pct == null && a.reliability_pct != null) return -1;
  const direction = state.reliabilityAscending ? 1 : -1;
  return direction * ((a.reliability_pct ?? 0) - (b.reliability_pct ?? 0))
    || b.last_seen - a.last_seen;
}

function fmtAge(seconds) {
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  const rem = Math.round(seconds % 60);
  return `${minutes} min ${rem} s`;
}

function fmtAgeDetailed(seconds) {
  if (seconds < 60) return `${Math.round(seconds)} sekund`;
  if (seconds < 3600) {
    const minutes = Math.floor(seconds / 60);
    return `${minutes} minut`;
  }
  const hours = Math.floor(seconds / 3600);
  return `${hours} hodin`;
}

function renderQsoAction() {
  const candidate = tunedCandidate();
  document.getElementById("qso-button").disabled = !candidate || state.tunePending || state.qsoPending;
  document.getElementById("qso-target").textContent = candidate
    ? `${candidate.callsign} · ${fmtFreqMhz(candidate.freq_hz)} · ${MODE_LABELS[candidate.mode] ?? candidate.mode}`
    : "Nalaď stanici z tabulky.";
}

// Souhrn nad rychlými filtry: kolik kandidátů je právě vidět a kolik
// pásem/módů je aktivních -- bez rozbalování pokročilých filtrů.
function renderFilterSummary(shownCount) {
  const el = document.getElementById("filter-summary");
  const bandsActive = BAND_ORDER.filter((b) => state.bands.has(b)).length;
  const modesActive = MODE_ORDER.filter((m) => state.modes.has(m)).length;
  el.textContent = `Zobrazeno ${shownCount} z ${state.candidates.length} kandidátů · pásma ${bandsActive}/${BAND_ORDER.length} · módy ${modesActive}/${MODE_ORDER.length}`;
}

function renderCandidates() {
  const tbody = document.getElementById("candidates-body");
  tbody.innerHTML = "";
  const filtered = state.candidates.filter(
    (c) => state.modes.has(c.mode) && state.bands.has(c.band)
  );

  renderFilterSummary(filtered.length);
  renderQsoAction();

  if (filtered.length === 0) {
    const tr = document.createElement("tr");
    tr.className = "empty-row";
    tr.innerHTML = `<td colspan="10">Žádní kandidáti pro aktuální filtry.</td>`;
    tbody.appendChild(tr);
    return;
  }

  for (const c of filtered.sort(compareDisplayedCandidates)) {
    const row = document.createElement("tr");
    row.className = "candidate-row";
    const reliability = c.reliability_pct == null ? "?" : `${c.reliability_pct}%`;
    const bearing = c.bearing_deg == null ? "–" : `${c.bearing_deg}°`;
    const rotatorBearing = c.rotator_bearing_deg == null ? "–" : `${c.rotator_bearing_deg}°`;
    const mode = escapeHtml(MODE_LABELS[c.mode] ?? c.mode);
    const modeContent = c.mode_corrected
      ? `<abbr class="corrected-mode" title="mód opraven podle frekvence">${mode}</abbr>`
      : mode;
    row.innerHTML = `
      <td><button type="button" class="row-tune" aria-label="Naladit ${escapeHtml(c.callsign)}">Naladit</button></td>
      <td><strong>${escapeHtml(c.callsign)}</strong></td>
      <td>${escapeHtml(c.country || "?")}</td>
      <td>${fmtFreqMhz(c.freq_hz)}</td>
      <td>${modeContent}</td>
      <td title="Spot je starý ${fmtAgeDetailed(c.age_seconds)}">${fmtAge(c.age_seconds)}</td>
      <td><span class="reliability-badge ${reliabilityClass(c.reliability_pct)}">${reliability}</span></td>
      <td>${bearing}</td>
      <td><strong>${rotatorBearing}</strong></td>
      <td>${escapeHtml(c.reporter || "–")}</td>
    `;
    const tuneButton = row.querySelector(".row-tune");
    tuneButton.disabled = state.tunePending;
    tuneButton.addEventListener("click", () => tuneCandidate(c));
    tbody.appendChild(row);
  }
}

let filterQueue = Promise.resolve();
let filterRevision = 0;
let pendingFilterRequests = 0;
let candidateRequest = 0;
let appliedCandidateRequest = 0;

function postFilters(payload) {
  const revision = ++filterRevision;
  pendingFilterRequests++;
  const result = document.getElementById("filter-result");
  result.textContent = "";
  filterQueue = filterQueue.then(async () => {
    try {
      const res = await fetch("/api/filters", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const status = await res.json();
      if (revision === filterRevision) renderFilterStatus(status);
    } catch (err) {
      result.textContent = "Filtry se nepodařilo uložit.";
      console.error("Uložení filtrů selhalo", err);
    } finally {
      pendingFilterRequests--;
      if (revision === filterRevision) {
        refreshStatus();
        refreshCandidates();
      }
    }
  });
  return filterQueue;
}

function sameSelection(selected, values) {
  const other = new Set(values);
  return selected.size === other.size && [...selected].every((item) => other.has(item));
}

function syncPreset() {
  const select = document.getElementById("filter-preset");
  select.value = state.presets.find((preset) =>
    sameSelection(state.bands, preset.bands) && sameSelection(state.modes, preset.modes)
  )?.key ?? "";
}

function renderFilterSelection(bands, modes, initialize = false) {
  const modesChanged = initialize || !sameSelection(state.modes, modes);
  const bandsChanged = initialize || !sameSelection(state.bands, bands);
  if (modesChanged) {
    state.modes = new Set(modes);
    buildFilterCheckboxes("mode-filters", MODE_ORDER, MODE_LABELS, state.modes, () => {
      syncPreset();
      renderCandidates();
      postFilters({ modes: [...state.modes] });
    });
  }
  if (bandsChanged) {
    state.bands = new Set(bands);
    buildFilterCheckboxes("band-filters", BAND_ORDER, null, state.bands, () => {
      syncPreset();
      renderCandidates();
      postFilters({ bands: [...state.bands] });
    });
  }
  syncPreset();
  if (modesChanged || bandsChanged) renderCandidates();
}

function renderFilterStatus(status) {
  const initialize = state.presets === null;
  const presets = status.presets;
  if (JSON.stringify(presets) !== JSON.stringify(state.presets)) {
    state.presets = presets;
    const select = document.getElementById("filter-preset");
    select.options.length = 1; // Vlastní
    for (const preset of presets) {
      const option = document.createElement("option");
      option.value = preset.key;
      option.textContent = preset.label;
      select.appendChild(option);
    }
  }
  const log4omFilter = document.getElementById("exclude-worked-qsos");
  log4omFilter.checked = Boolean(status.log4om_verification.filter_enabled);
  log4omFilter.disabled = !status.log4om_verification.configured;
  document.getElementById("log4om-filter-group").hidden = !status.log4om_verification.configured;
  renderLog4OMStatus(status);
  renderFilterSelection(status.bands, status.modes, initialize);
  renderBandOpening(status.band_opening);
}

function renderBandOpening(activity) {
  if (!activity) return;
  const collecting = activity.collecting_minutes == null ? ""
    : ` <small>sbírám data (${activity.collecting_minutes} min)</small>`;
  const renderRow = (band, state, current, previous, continents) => `<tr>
    <th scope="row">${escapeHtml(band)}</th>
    <td><span class="band-state" data-state="${escapeHtml(state)}">${escapeHtml(state)}</span>${collecting}</td>
    <td>${current}</td>
    <td>${previous.toLocaleString("cs-CZ")}</td>
    <td>${escapeHtml(continents)}</td>
  </tr>`;
  const inactive = [];
  const rows = [];
  for (const band of activity.bands) {
    if (band.current === 0 && band.previous === 0) {
      inactive.push(band.band);
      continue;
    }
    const continents = Object.entries(band.continents).sort()
      .map(([name, count]) => `${name} ${count}`).join(", ");
    rows.push(renderRow(band.band, band.state, band.current, band.previous, continents || "—"));
  }
  if (inactive.length) rows.push(renderRow(inactive.join(", "), "zavřené", 0, 0, "—"));
  document.getElementById("band-opening-body").innerHTML = rows.join("");
}

document.getElementById("filter-preset").addEventListener("change", (event) => {
  const preset = state.presets?.find((p) => p.key === event.currentTarget.value);
  if (!preset) return;
  renderFilterSelection(preset.bands, preset.modes);
  postFilters({ bands: preset.bands, modes: preset.modes });
});

async function refreshCandidates() {
  if (pendingFilterRequests) return;
  const request = ++candidateRequest;
  const revision = filterRevision;
  try {
    const res = await fetch("/api/candidates", { cache: "no-store" });
    const data = await res.json();
    if (request < appliedCandidateRequest || revision !== filterRevision) return;
    appliedCandidateRequest = request;
    state.candidates = data.candidates;
    renderCandidates();
  } catch (err) {
    console.error("refreshCandidates selhalo", err);
  }
}

function renderRigStatus(status) {
  const el = document.getElementById("rig-status");
  const rig = status.rig;
  state.rig = rig;
  renderQsoAction();
  const liveBadge = status.rig_mode === "live" ? `<span class="live-badge">LIVE</span>` : "";
  if (!rig) {
    el.innerHTML = `<span class="rig-primary">stav přijímače neověřen</span> ${liveBadge}`;
    return;
  }
  const freqMode = `${(rig.freq_hz / 1e6).toFixed(3)} MHz · ${rig.mode}`;
  const call = rig.callsign ? ` · ${escapeHtml(rig.callsign)}` : "";
  const spotLabels = {
    missing: "spot chybí nebo vypršel",
    unavailable: "spot nelze ověřit",
    hidden: "spot je skrytý v seznamu",
  };
  const spotLabel = spotLabels[rig.spot_status];
  const country = rig.callsign ? (rig.country || "?") : "";
  const path = rig.bearing_deg == null
    ? ""
    : ` · bearing ${rig.bearing_deg.toFixed(0)}°`
      + (rig.rotator_bearing_deg == null ? "" : ` · rotátor ${rig.rotator_bearing_deg.toFixed(0)}°`);
  const secondary = spotLabel || (rig.callsign ? `${escapeHtml(country)}${path}` : "");
  el.innerHTML = `<span class="rig-primary">${freqMode}${call}</span> ${liveBadge}`
    + (secondary ? `<span class="rig-secondary">${secondary}</span>` : "");
}

function fmtObservedAge(observedAt) {
  if (observedAt == null) return "čas měření neznámý";
  const ageSeconds = Math.max(0, Date.now() / 1000 - observedAt);
  return `měřeno před ${fmtAgeDetailed(ageSeconds)}`;
}

function renderPropagation(status) {
  const el = document.getElementById("propagation-status");
  const p = status.propagation || {};
  const wind = p.solar_wind_speed_km_s == null ? "?" : `${Math.round(p.solar_wind_speed_km_s)} km/s`;
  // Hlavička: krátký kontrolní indikátor se stavem a stářím ověření.
  if (!p.verified || p.kp == null) {
    el.textContent = "! Kp: neověřeno · vítr ?";
    el.title = p.error ? `Zdroj selhal: ${p.error}` : "Data NOAA nejsou dostupná.";
  } else {
    el.textContent = "● " + `Kp: ${p.kp.toFixed(1)}`
      + (p.solar_flux == null ? "" : ` · SFI ${p.solar_flux.toFixed(1)}`)
      + ` · vítr ${wind}`
      + ` · ${fmtObservedAge(p.observed_at)}`;
    el.title = `Zdroj: ${p.source || "neznámý"}`;
  }
}

function renderSourcesStatus(status) {
  const source = status.sources[0];
  const summary = document.getElementById("sources-summary");
  const detail = document.getElementById("sources-status");
  const labels = { ok: "● V pořádku", pending: "◌ Načítám tabulku", error: "! Tabulka nedostupná" };
  summary.className = "sources-worst-" + source.status;
  if (source.status === "paused") {
    summary.textContent = status.autotune_block_reason;
  } else {
    summary.textContent = source.last_error ? `! ${source.last_error}` : `Log4OM2 · ${labels[source.status]}`;
  }
  detail.textContent = "Log4OM2 · tabulka clusteru";
}

function renderLog4OMStatus(status) {
  const el = document.getElementById("log4om-status");
  const verification = status.log4om_verification || {};
  if (!verification.configured) {
    el.textContent = "";
    return;
  }
  if (!verification.filter_enabled) {
    el.textContent = "◌ Vypnuta (filtr nepracuje)";
    el.title = "Vypnuté filtrování znamená, že již hotové QSO nejsou skrývána v seznamu kandidátů";
    return;
  }
  if (verification.verified) {
    el.textContent = "● Zapnuta";
    el.title = `Připojení Log4OM2: ${verification.diagnostic}`;
    return;
  }
  el.textContent = `! Vyžaduje pozornost -- ${verification.diagnostic}`;
  el.title = "Filtrování již hotových QSO momentálně nefunguje. Ostatní funkce pokračují normálně.";
}

function renderDecision(status) {
  const el = document.getElementById("autotune-decision");
  let d = status.last_decision;
  if (status.autotune_block_reason) {
    d = { action: "NONE", reason: status.autotune_block_reason };
  } else if (d?.action === "NONE" && status.autotune_block_reason === null) {
    d = { action: "NONE", reason: "Čekám na další cyklus AUTO TUNE." };
  }
  if (!d) {
    el.textContent = "";
    return;
  }
  // Titulek podle výsledku (TuneDecision.action: "TUNE" | "NONE" | "ERROR"):
  // naladění vs. důvod, proč se právě neladí; chyba ladění se pojmenuje zvlášť.
  const action = String(d.action || "").toUpperCase();
  const title = action === "TUNE"
    ? "Poslední naladění"
    : action === "ERROR" ? "Naladění selhalo" : "Proč se nyní neladí";
  el.replaceChildren();
  el.className = "decision decision-" + action.toLowerCase();
  const titleEl = document.createElement("strong");
  titleEl.className = "decision-title";
  titleEl.textContent = title;
  const reasonEl = document.createElement("span");
  reasonEl.className = "decision-reason";
  reasonEl.textContent = d.reason;
  el.append(titleEl, reasonEl);
  el.title = `Zobrazeno ${new Date().toLocaleTimeString("cs-CZ")}`;
}

function fillAutotuneForm(status) {
  for (const [id, key] of Object.entries(autotuneFields)) {
    const input = document.getElementById(id);
    if (input !== document.activeElement) input.value = status.autotune[key];
  }
}

// AUTO TUNE a HOLD jsou vzájemně výlučné (backend to vynucuje taky, viz
// POST /api/autotune) -- ovládací prvky i odpočet AUTO TUNE se synchronizují se
// stavem backendu při každém refreshi statusu i hned po NALADIT/uložení
// formuláře, aby GUI nikdy neukazovalo stav, který neodpovídá backendu
// (viz BUG P4/P5 -- ruční NALADIT vypíná AUTO TUNE a zapíná HOLD).
let autotuneCountdownBase = null; // {remainingSeconds, capturedAtMs}
let autotuneModeState = { enabled: false, hold: false };

function renderAutotuneState(status) {
  autotuneModeState = {
    enabled: status.autotune.enabled,
    hold: status.autotune.hold,
  };
  document.getElementById("at-enabled-control").classList.toggle("active", autotuneModeState.enabled);
  document.getElementById("at-hold-control").classList.toggle("active", autotuneModeState.hold);
  document.getElementById("at-hold-ok").textContent = autotuneModeState.hold ? "Vypnout HOLD" : "Zapnout HOLD";
  if (status.autotune.enabled && status.autotune.autotune_remaining_seconds != null) {
    autotuneCountdownBase = { remainingSeconds: status.autotune.autotune_remaining_seconds, capturedAtMs: Date.now() };
  } else {
    autotuneCountdownBase = null;
  }
  renderHoldCountdown();
}

// Jeden dominantní stavový pruh v sekci AUTO TUNE + zrcadlo v hlavičce
// (karta AUTO TUNE), aby byl režim vidět i bez scrollování.
function renderHoldCountdown() {
  const el = document.getElementById("at-hold-countdown");
  const headerEl = document.getElementById("autotune-status");
  const setHeader = (icon, text, mode) => {
    headerEl.textContent = `${icon} ${text}`;
    headerEl.className = "autotune-status autotune-status-" + mode;
  };
  if (autotuneModeState.hold) {
    el.textContent = "HOLD aktivní — ruční ladění";
    el.className = "hold-countdown hold-countdown-hold";
    setHeader("◐", "HOLD · ruční ladění", "hold");
    return;
  }
  if (!autotuneModeState.enabled) {
    el.textContent = "AUTO TUNE vypnuto";
    el.className = "hold-countdown hold-countdown-off";
    setHeader("◌", "Vypnuto", "off");
    return;
  }
  el.className = "hold-countdown hold-countdown-on";
  if (!autotuneCountdownBase) {
    el.textContent = "AUTO TUNE aktivní";
    setHeader("●", "Aktivní", "on");
    return;
  }
  const elapsedSeconds = (Date.now() - autotuneCountdownBase.capturedAtMs) / 1000;
  const remaining = Math.max(0, autotuneCountdownBase.remainingSeconds - elapsedSeconds);
  el.textContent = `AUTO TUNE aktivní -- další vyhodnocení za ${fmtAge(remaining)}`;
  setHeader("●", `Aktivní · další za ${fmtAge(remaining)}`, "on");
}

// Připnuté záhlaví tabulky kandidátů musí sedět pod připnutou hlavičkou
// aplikace, jejíž výška závisí na šířce okna -- proměnnou drží JS.
function syncHeaderHeight() {
  const header = document.getElementById("app-header");
  if (!header) return; // po "Ukončit" je hlavička odstraněná
  document.documentElement.style.setProperty("--app-header-height", `${header.offsetHeight}px`);
}

let statusRequest = 0;
let appliedStatusRequest = 0;
let tuningQueue = Promise.resolve();
let tuningRevision = 0;
let pendingTuningRequests = 0;

function renderTuningStatus(status) {
  renderRigStatus(status);
  renderDecision(status);
  renderAutotuneState(status);
}

function postTuning(path, payload) {
  tuningRevision++;
  pendingTuningRequests++;
  const request = tuningQueue.then(async () => {
    const res = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const status = await res.json();
    if (status.autotune) renderTuningStatus(status);
    return { ok: res.ok, status };
  }).finally(() => pendingTuningRequests--);
  tuningQueue = request.catch(() => {});
  return request;
}

async function refreshStatus() {
  const request = ++statusRequest;
  const revision = tuningRevision;
  const tuningWasIdle = pendingTuningRequests === 0;
  const filters = filterRevision;
  const filtersWereIdle = pendingFilterRequests === 0;
  try {
    const res = await fetch("/api/status", { cache: "no-store" });
    const status = await res.json();
    if (request < appliedStatusRequest) return;
    appliedStatusRequest = request;
    if (tuningWasIdle && revision === tuningRevision) {
      renderTuningStatus(status);
      fillAutotuneForm(status);
    }
    renderSourcesStatus(status);
    renderPropagation(status);
    if (filtersWereIdle && filters === filterRevision) renderFilterStatus(status);
  } catch (err) {
    console.error("refreshStatus selhalo", err);
  }
}

function renderTuneResult(text, isError) {
  const el = document.getElementById("tune-result");
  el.textContent = text;
  el.className = "tune-result" + (isError ? " tune-error" : " tune-ok");
}

document.getElementById("reliability-sort").addEventListener("click", (event) => {
  const button = event.currentTarget;
  state.reliabilityAscending = !state.reliabilityAscending;
  button.parentElement.setAttribute("aria-sort", state.reliabilityAscending ? "ascending" : "descending");
  renderCandidates();
});

async function tuneCandidate({ callsign, freq_hz, mode }) {
  if (state.tunePending) return;
  state.tunePending = true;
  for (const button of document.querySelectorAll(".row-tune")) button.disabled = true;
  renderQsoAction();
  renderTuneResult(`Ladím na ${callsign}…`, false);
  try {
    const { ok, status } = await postTuning("/api/tune", { callsign, freq_hz, mode });
    const tuned = ok && status.last_decision?.action === "TUNE";
    renderTuneResult(tuned ? `Naladěno na ${callsign}.` : status.error || "Naladění selhalo.", !tuned);
  } catch (err) {
    console.error("Ruční naladění selhalo", err);
    renderTuneResult("Naladění selhalo. Server neodpověděl.", true);
  } finally {
    state.tunePending = false;
    for (const button of document.querySelectorAll(".row-tune")) button.disabled = false;
    renderQsoAction();
  }
}

document.getElementById("qso-button").addEventListener("click", async () => {
  const candidate = tunedCandidate();
  if (!candidate) return;
  const { callsign, freq_hz, mode, band } = candidate;
  const result = document.getElementById("qso-result");
  state.qsoPending = true;
  renderQsoAction();
  let saved = false;
  try {
    const res = await fetch("/api/qso/history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ callsign, freq_hz, mode, band }),
    });
    saved = res.ok;
    if (saved) refreshQsoHistory();
  } catch (err) {
    console.error("Zápis QSO selhal", err);
  } finally {
    result.textContent = saved ? `QSO ${callsign} bylo zapsáno do místní historie.` : "Zápis QSO selhal.";
    result.className = `tune-result ${saved ? "tune-ok" : "tune-error"}`;
    state.qsoPending = false;
    renderQsoAction();
  }
});

document.getElementById("exclude-worked-qsos").addEventListener("change", (event) => {
  postFilters({ exclude_worked_qsos: event.currentTarget.checked });
});

function formatTimestamp(ts) {
  return new Date(ts * 1000).toLocaleString("cs-CZ");
}

async function refreshQsoHistory() {
  try {
    const data = await (await fetch("/api/qso/history")).json();
    const el = document.getElementById("qso-history");
    el.replaceChildren();
    if (!data.history.length) {
      el.textContent = "Historie je prázdná.";
      return;
    }
    for (const qso of data.history) {
      const item = document.createElement("div");
      const bearing = qso.bearing_deg == null ? "bearing neznámý" : `bearing ${qso.bearing_deg.toFixed(1)}°`;
      item.textContent = `${formatTimestamp(qso.ts)} -- ${qso.callsign}, ${(qso.freq_hz / 1e6).toFixed(3)} MHz ${qso.mode}, ${qso.band}, ${bearing}`;
      el.appendChild(item);
    }
  } catch (err) { console.error("refreshQsoHistory selhalo", err); }
}

const autotuneFields = {
  "at-min-reliability": "min_reliability",
  "at-min-hold": "min_hold_seconds",
  "at-min-delta": "min_reliability_delta",
};

async function updateAutotune(payload) {
  try {
    const { ok } = await postTuning("/api/autotune", payload);
    if (ok) return;
  } catch (err) {
    console.error("Změna nastavení ladění selhala", err);
  }
  renderTuneResult("Změna nastavení ladění selhala.", true);
}

document.getElementById("autotune-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  await updateAutotune(Object.fromEntries(Object.entries(autotuneFields).map(([id, key]) =>
    [key, Number(document.getElementById(id).value)]
  )));
});

StationAutotuneControls.bind({ document, isHoldActive: () => autotuneModeState.hold, updateAutotune });
for (const [id, key] of Object.entries(autotuneFields)) {
  document.getElementById(id).addEventListener("change", (event) => {
    updateAutotune({ [key]: Number(event.currentTarget.value) });
  });
}

document.getElementById("shutdown-button").addEventListener("click", async () => {
  const confirmed = window.confirm(
    "Opravdu ukončit Station Agenta? Místní historie ladění a QSO se vymaže. Nastavení se zachová."
  );
  if (!confirmed) return;

  const button = document.getElementById("shutdown-button");
  button.disabled = true;
  button.textContent = "Ukončuji...";
  try {
    await fetch("/api/shutdown", { method: "POST" });
  } catch (err) {
    // Server může spojení zavřít dřív, než se odpověď stihne doručit --
    // to je po odeslání potvrzení očekávané, ne chyba.
    console.debug("Ukončení: spojení se serverem skončilo", err);
  }
  for (const intervalId of refreshIntervalIds) {
    clearInterval(intervalId);
  }
  document.body.innerHTML = '<p class="shutdown-message">Station Agent byl ukončen. Toto okno můžeš zavřít.</p>';
});

syncHeaderHeight();
window.addEventListener("resize", syncHeaderHeight);
if (typeof ResizeObserver !== "undefined") {
  new ResizeObserver(syncHeaderHeight).observe(document.getElementById("app-header"));
}

refreshStatus();
refreshCandidates();
refreshQsoHistory();
const refreshIntervalIds = [
  setInterval(refreshStatus, 5000),
  setInterval(refreshCandidates, 5000),
  setInterval(refreshQsoHistory, 15000),
  setInterval(renderHoldCountdown, 1000),
];
