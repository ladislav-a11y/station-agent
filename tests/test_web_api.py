"""Integrační test webového GUI/API -- ověřuje i to, že server běží
výhradně na loopback adrese (viz AGENTS.md pravidlo 5)."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
import urllib.error
import urllib.request

from station_agent.adapters.log4om_grid import GridSnapshot
from station_agent.app_state import AppState, PollingLoop
from station_agent.cli import build_app_state
from station_agent.config import AppConfig, DatabaseConfig, WebConfig
from station_agent.db import Database
from station_agent.log4om import Log4OMBridge
from station_agent.log4om_lookup import QSOVerificationResult, QSOVerificationStatus
from station_agent.models import Candidate, RigState
from station_agent.propagation import PropagationContext
from station_agent.rig.mock_rig import MockRig
from station_agent.web import server as server_module
from station_agent.web.server import create_server


class FixtureGridSource:
    name = "log4om"

    def fetch(self):
        now = time.time()
        return GridSnapshot((
            Candidate("ZS6DEF", 7_030_000, "CW", "40m", now, "South Africa", 100, 146, reporter="G4XYZ"),
            Candidate("JA1XYZ", 14_195_000, "SSB", "20m", now, "Japan", 95, 38, reporter="OK1KT"),
            Candidate("VK3ABC", 21_074_000, "FT8", "15m", now, "Australia", 94, 77, reporter="DL2ABC"),
        ), status="ok")


def build_test_app_state(port: int = 0, log4om_bridge=None, db_path=":memory:") -> AppState:
    config = AppConfig(web=WebConfig(host="127.0.0.1", port=port))
    state = AppState(config, Database(db_path), MockRig(), FixtureGridSource(), log4om_bridge=log4om_bridge)
    state.refresh_candidates()
    return state


class WebApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_state = build_test_app_state()
        cls.server = create_server(cls.app_state)
        assert cls.server.server_address[0] in ("127.0.0.1", "::1")
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(timeout=5)
        cls.server.server_close()
        cls.app_state.db.close()

    def _get(self, path: str):
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def _post_json(self, path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())

    def test_server_binds_to_loopback_only(self):
        self.assertIn(self.server.server_address[0], ("127.0.0.1", "::1"))

    def test_index_html_served(self):
        status, content_type, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", content_type)
        self.assertIn(b"Station Agent", body)

    def test_gui_contains_optional_log4om_candidate_filter(self):
        status, _, body = self._get("/")
        self.assertEqual(status, 200)
        page = body.decode("utf-8")
        self.assertIn('id="exclude-worked-qsos"', page)
        self.assertIn("Skrýt přesná QSO potvrzená v Log4OM2", page)

    def test_static_assets_served(self):
        status, content_type, body = self._get("/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", content_type)

        status, content_type, body = self._get("/autotune_controls.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", content_type)
        self.assertIn(b"StationAutotuneControls", body)

        status, content_type, _ = self._get("/style.css")
        self.assertEqual(status, 200)
        self.assertIn("css", content_type)

    def test_candidate_table_shows_log4om_columns(self):
        _, _, html = self._get("/")
        _, _, script = self._get("/app.js")
        page = html.decode("utf-8")
        javascript = script.decode("utf-8")
        self.assertNotIn("Priorita / spojení", page)
        self.assertNotIn("c.connection_potential", javascript)
        self.assertNotIn("Důvody skóre", javascript)
        self.assertIn("<th>Reporter</th>", page)
        self.assertIn("Min. Reliability (%)", page)
        self.assertIn("Min. zlepšení Reliability (p. b.)", page)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the table sort regression")
    def test_reliability_column_sorts_displayed_rows_only(self):
        _, _, html = self._get("/")
        page = html.decode("utf-8")
        self.assertIn('aria-sort="descending"', page)
        self.assertIn('>Reliability<span aria-hidden="true"></span></button>', page)
        script_path = Path(server_module.STATIC_DIR) / "app.js"
        scenario = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const elements = new Map();
function element() {
  return {
    handlers: {},
    classList: { add() {}, remove() {} },
    addEventListener(name, handler) { this.handlers[name] = handler; },
    querySelector() { return element(); },
  };
}
const document = {
  getElementById(id) {
    if (id === "app-header") return null;
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
  createElement: element,
};
const tbody = document.getElementById("candidates-body");
Object.defineProperty(tbody, "innerHTML", { set() { tbody.rows = []; } });
tbody.appendChild = (row) => tbody.rows.push(row);
const sort = document.getElementById("reliability-sort");
sort.parentElement = { setAttribute(name, value) { this[name] = value; } };
const context = vm.createContext({
  document,
  window: element(),
  StationAutotuneControls: { bind() {} },
  fetch: () => new Promise(() => {}),
  setInterval() {},
});
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), context);
vm.runInContext(`
  state.candidates = [
    ["UNKNOWN", null, 200],
    ["LOW", 50, 200],
    ["MIDOLD", 75, 100],
    ["MIDNEWEST", 75, 300],
    ["MIDNEW", 75, 100.01],
    ["HIGH", 94, 90],
  ].map(([callsign, reliability_pct, last_seen]) => ({
    callsign, reliability_pct, last_seen,
    band: "20m", mode: "SSB", freq_hz: 14195000, freq_mhz: 14.195,
    age_seconds: 0,
  }));
  renderCandidates();
`, context);
const rows = () => tbody.rows.filter((row) => row.className === "candidate-row");
const callsigns = () => rows().map((row) => row.innerHTML.match(/<strong>(.*?)<\/strong>/)[1]);
assert.deepEqual(callsigns(), ["HIGH", "MIDNEWEST", "MIDNEW", "MIDOLD", "LOW", "UNKNOWN"]);
assert.match(rows()[0].innerHTML, /reliability-high">94%/);
assert.match(rows()[1].innerHTML, /reliability-mid">75%/);
assert.match(rows()[4].innerHTML, /reliability-low">50%/);
assert.match(rows()[5].innerHTML, /reliability-badge ">\?/);
sort.handlers.click({ currentTarget: sort });
assert.equal(sort.parentElement["aria-sort"], "ascending");
assert.deepEqual(callsigns(), ["LOW", "MIDNEWEST", "MIDNEW", "MIDOLD", "HIGH", "UNKNOWN"]);
assert.equal(
  vm.runInContext('state.candidates.map(c => c.callsign).join(",")', context),
  "UNKNOWN,LOW,MIDOLD,MIDNEWEST,MIDNEW,HIGH",
);
"""
        result = subprocess.run(
            [shutil.which("node"), "-e", scenario, str(script_path)],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the filter refresh regression")
    def test_filter_controls_resync_after_restart_and_ignore_stale_status_while_posting(self):
        result = subprocess.run(
            [shutil.which("node"), str(Path(__file__).with_name("filter_status_scenario.js")),
             str(server_module.STATIC_DIR / "app.js")],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_gui_has_visible_shutdown_button_wired_to_shutdown_endpoint(self):
        _, _, html = self._get("/")
        page = html.decode("utf-8")
        self.assertIn('id="shutdown-button"', page)
        self.assertIn("Ukončit", page)

        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn('getElementById("shutdown-button")', script)
        self.assertIn('fetch("/api/shutdown"', script)
        self.assertIn("window.confirm(", script)

    def test_autotune_and_hold_use_labeled_controls(self):
        _, _, html = self._get("/")
        page = html.decode("utf-8")
        self.assertIn('<span class="autotune-mode-name">AUTO TUNE</span>', page)
        self.assertIn('id="at-enabled-ok"', page)
        self.assertIn("Zapnout AUTO TUNE", page)
        self.assertIn('<span class="autotune-mode-name">HOLD</span>', page)
        self.assertIn('id="at-hold-ok"', page)
        self.assertIn("Zapnout HOLD", page)
        self.assertIn('class="autotune-mode-box"', page)

        self.assertIn('<script src="/autotune_controls.js"></script>', page)

    def test_gui_clarity_layout_uses_disclosures_and_explicit_action_labels(self):
        """Regrese k přehlednosti GUI (viz AUDIT_ITERATION_1.md): legenda a
        propagační výhled jsou schované za <details>, ne trvale zabírají
        místo v hlavním pracovním toku. Tlačítka mají popisné texty."""
        _, _, html = self._get("/")
        page = html.decode("utf-8")

        # Legenda stavu zdrojů je v rozbalovacím panelu.
        self.assertIn('<details class="panel legend">', page)
        self.assertIn("Nápověda k barvám a stavům", page)

        # Zdroje v headeru mají kompaktní souhrn a detail schovaný za <details>.
        self.assertIn('id="sources-summary"', page)
        self.assertIn('<details class="sources-detail">', page)

        # Propagační rozpad po pásmech je schovaný za "Zobrazit výhled pásem".

        # AUTO TUNE prahové hodnoty jsou v rozbalovacím bloku "Nastavení ladění".
        self.assertIn('<details class="autotune-settings">', page)
        self.assertIn("Nastavení ladění", page)

        self.assertIn("Zapsat do místní historie", page)
        self.assertIn('title="Neukládá QSO do Log4OM2"', page)

        # Log4OM2 karta v headeru je popsaná jako kontrola historie.
        self.assertIn("Kontrola historie Log4OM2", page)

        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")

    def test_gui_layout_puts_candidates_first_and_supporting_panels_last(self):
        """Pořadí ploch podle pracovní priority (AUDIT_ITERATION_1.md §3):
        v DOM (= pořadí v úzkém okně) jdou kandidáti, rychlé filtry, AUTO
        TUNE a až potom propagace, notifikace, historie a legenda; na
        desktopu totéž řeší grid-template-areas v style.css. Hlavička nese
        i souhrn AUTO TUNE, aby byl režim vidět bez scrollování."""
        _, _, html = self._get("/")
        page = html.decode("utf-8")
        order = [
            page.index('class="panel candidates-panel"'),
            page.index('class="panel filters"'),
            page.index('class="panel autotune"'),
            page.index('class="panel history-panel"'),
            page.index('class="panel legend"'),
        ]
        self.assertEqual(order, sorted(order))

        header = page[page.index("<header"):page.index("</header>")]
        self.assertIn('id="autotune-status"', header)
        self.assertIn('id="sources-summary"', header)
        self.assertIn('id="propagation-status"', header)
        self.assertIn('id="log4om-status"', header)

        # Rychlé filtry: předvolba + počet zobrazených kandidátů viditelné,
        # jednotlivá pásma/módy až v "Pokročilé filtry".
        self.assertIn("Rychlé filtry", page)
        self.assertIn('id="filter-summary"', page)
        self.assertIn('<details class="advanced-filters">', page)
        self.assertIn("Pokročilé filtry", page)
        advanced = page[page.index('<details class="advanced-filters">'):page.index("</details>", page.index('<details class="advanced-filters">'))]
        self.assertIn('id="mode-filters"', advanced)
        self.assertIn('id="band-filters"', advanced)

        _, _, css = self._get("/style.css")
        stylesheet = css.decode("utf-8")
        self.assertIn("grid-template-areas", stylesheet)
        self.assertIn('"candidates filters"', stylesheet)
        self.assertIn('"candidates autotune"', stylesheet)
        # AUTO TUNE musí sedět přímo pod rychlými filtry: kandidáti spanují
        # dva řádky a bez explicitních řádků by se jejich výška rozdělila
        # mezi oba a AUTO TUNE by spadl s prázdnou mezerou dolů (ověřeno
        # v živém GUI, 1500 px). Řádek filtrů podle obsahu, druhý pohltí zbytek.
        dashboard = stylesheet[stylesheet.index(".dashboard {"):stylesheet.index("grid-template-areas")]
        self.assertIn("grid-template-rows: auto 1fr", dashboard)
        # Připnuté záhlaví tabulky kandidátů.
        self.assertIn("#candidates-table thead th", stylesheet)
        self.assertIn("position: sticky", stylesheet[stylesheet.index("#candidates-table thead th"):])
        # Na desktopu nesmí široká tabulka kandidátů přetéct z levého panelu
        # přes pravý sloupec: pevný layout ji drží v rámečku. Ovladač detailu
        # se při nedostatku místa zalomí, aby stejný invariant neobcházel.
        candidates = stylesheet[stylesheet.index("#candidates-table {"):]
        self.assertIn("table-layout: fixed", candidates)
        self.assertIn("overflow-wrap: break-word", candidates)
        # Skryté nastavení ladění se po rozbalení musí vejít do rámečku AUTO TUNE.
        autotune_form = stylesheet[stylesheet.index("#autotune-form {"):]
        self.assertIn("flex-wrap: wrap", autotune_form)
        # V úzkém okně je panel kandidátů vodorovný scroll kontejner, kde by
        # se sticky záhlaví lepilo dovnitř panelu a posun o výšku hlavičky
        # ho odsunul pod první řádek -- tam musí být záhlaví běžné (static).
        narrow = stylesheet[stylesheet.index("@media (max-width: 760px)"):]
        self.assertIn("#candidates-table thead th", narrow)
        self.assertIn("position: static", narrow[narrow.index("#candidates-table thead th"):])
        self.assertIn("#candidates-table", narrow)
        self.assertIn("table-layout: auto", narrow[narrow.index("#candidates-table"):])

        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn("function renderFilterSummary(", script)
        self.assertIn("function syncHeaderHeight()", script)

    def test_candidates_area_and_hidden_settings_fit_their_frames(self):
        """DoD layout ověření:
        1. Oblast kandidátů (.candidates-panel, #candidates-table) se vejde
           do svého rámečku i při mnoha providerech a všech zvolených módech:
           globální box-sizing: border-box, max-width: 100%,
           table-layout: fixed, buňky s overflow-wrap: break-word a word-break: break-word.
        2. Zobrazené skryté nastavení (.autotune-settings, #autotune-form) se
           vejde do rámečku AUTO TUNE: flex-wrap: wrap, max-width: 100% na
           formuláři, popiscích i inputech."""
        _, _, html = self._get("/")
        page = html.decode("utf-8")
        self.assertIn('class="panel candidates-panel"', page)
        self.assertIn('id="candidates-table"', page)
        self.assertIn('class="autotune-settings"', page)
        self.assertIn('id="autotune-form"', page)

        _, _, css = self._get("/style.css")
        stylesheet = css.decode("utf-8")
        self.assertIn("box-sizing: border-box", stylesheet)

        # Rámeček kandidátů
        panel_rule = stylesheet[stylesheet.index(".candidates-panel {"):stylesheet.index("}", stylesheet.index(".candidates-panel {"))]
        self.assertIn("max-width: 100%", panel_rule)
        self.assertIn("min-width: 0", panel_rule)

        table_rule = stylesheet[stylesheet.index("#candidates-table {"):stylesheet.index("}", stylesheet.index("#candidates-table {"))]
        self.assertIn("table-layout: fixed", table_rule)
        self.assertIn("width: 100%", table_rule)
        self.assertIn("max-width: 100%", table_rule)

        # Rámeček skrytého nastavení
        autotune_panel = stylesheet[stylesheet.index(".autotune {"):stylesheet.index("}", stylesheet.index(".autotune {"))]
        self.assertIn("max-width: 100%", autotune_panel)

        form_rule = stylesheet[stylesheet.index("#autotune-form {"):stylesheet.index("}", stylesheet.index("#autotune-form {"))]
        self.assertIn("flex-wrap: wrap", form_rule)
        self.assertIn("max-width: 100%", form_rule)

        label_rule = stylesheet[stylesheet.index("#autotune-form label {"):stylesheet.index("}", stylesheet.index("#autotune-form label {"))]
        self.assertIn("flex-wrap: wrap", label_rule)
        self.assertIn("max-width: 100%", label_rule)

        input_rule = stylesheet[stylesheet.index("#autotune-form input {"):stylesheet.index("}", stylesheet.index("#autotune-form input {"))]
        self.assertIn("max-width: 100%", input_rule)

    def test_gui_candidate_actions_use_row_buttons_and_mark_corrected_modes(self):
        _, _, html = self._get("/")
        page = html.decode("utf-8")
        self.assertIn('<th scope="col">Ladění</th>', page)
        self.assertNotIn('id="tune-button"', page)
        self.assertNotIn("Důvody skóre", page)

        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn('tuneButton.addEventListener("click", () => tuneCandidate(c))', script)
        self.assertIn('title="mód opraven podle frekvence"', script)
        self.assertNotIn("Důvody skóre", script)

    def test_gui_status_indicators_combine_icon_and_text(self):
        """Stavové indikace (AUDIT_ITERATION_1.md §5): ikona + text + barva
        pro každý stav zdroje, backoff s časem dalšího pokusu, konkrétní
        chyba nikdy skrytá; AUTO TUNE rozhodnutí má titulek podle výsledku
        a propagace ukazuje slovní závěr pro aktuální pásmo."""
        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn('ok: "● V pořádku"', script)
        self.assertIn('pending: "◌ Načítám tabulku"', script)
        self.assertIn('error: "! Tabulka nedostupná"', script)
        self.assertIn('"Poslední naladění"', script)
        self.assertIn('"Proč se nyní neladí"', script)


    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the browser click regression")
    def test_autotune_ok_controls_execute_runtime_click_handlers(self):
        controls_path = Path(server_module.STATIC_DIR) / "autotune_controls.js"
        scenario = r'''
const controls = require(process.argv[1]);
const listeners = {};
const document = { getElementById(id) { return {
  addEventListener(event, callback) { listeners[id + ":" + event] = callback; }
}; }};
const calls = [];
let hold = false;
controls.bind({
  document,
  isHoldActive() { return hold; },
  updateAutotune(payload) { calls.push(["update", payload]); }
});
listeners["at-enabled-ok:click"]();
listeners["at-hold-ok:click"]();
hold = true;
listeners["at-hold-ok:click"]();
const expected = [
  ["update", {enabled: true, hold: false}],
  ["update", {enabled: false, hold: true}],
  ["update", {hold: false}]
];
if (JSON.stringify(calls) !== JSON.stringify(expected)) {
  throw new Error("Unexpected click effects: " + JSON.stringify(calls));
}
'''
        completed = subprocess.run(
            [shutil.which("node"), "-e", scenario, str(controls_path)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)


    def test_gui_shows_distinct_text_for_each_autotune_hold_visibility_state(self):
        """Viditelnost stavu v GUI: rocker přepínač sám o sobě nerozliší
        "obojí vypnuto" od chybějícího "checked" atributu, takže
        renderHoldCountdown (viz app.js) musí pro každý ze tří vzájemně
        výlučných stavů (HOLD aktivní / AUTO TUNE aktivní / obojí vypnuté)
        vypsat textem odlišitelný stav."""
        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn("function renderHoldCountdown()", script)
        self.assertIn('el.textContent = "HOLD aktivní — ruční ladění"', script)
        self.assertIn('el.textContent = "AUTO TUNE vypnuto"', script)
        self.assertIn('el.textContent = "AUTO TUNE aktivní"', script)
        # Totéž se zrcadlí do karty AUTO TUNE v hlavičce.
        self.assertIn('getElementById("autotune-status")', script)

    def test_candidates_endpoint_returns_grid_fields(self):
        status, content_type, body = self._get("/api/candidates")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIn("candidates", data)
        self.assertGreater(len(data["candidates"]), 0)
        first = data["candidates"][0]
        for key in (
            "callsign", "freq_hz", "mode", "band", "country",
            "bearing_deg", "age_seconds", "reliability_pct", "mode_corrected", "reporter", "note",
        ):
            self.assertIn(key, first)
        self.assertNotIn("locator", first)
        self.assertNotIn("locator_source", first)
        self.assertNotIn("locator_reason", first)
        self.assertNotIn("score", first)
        self.assertNotIn("ranking", first)
        self.assertNotIn("distance_km", first)

    def test_status_endpoint_reports_bands_modes_and_autotune(self):
        status, _, body = self._get("/api/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["bands"], self.app_state.config.bands)
        self.assertEqual(data["modes"], self.app_state.config.modes)
        self.assertIn("autotune", data)
        self.assertIn("min_reliability", data["autotune"])
        self.assertEqual(data["rig_mode"], "mock")

    def test_status_endpoint_reports_source_status(self):
        self.app_state.refresh_candidates()
        status, _, body = self._get("/api/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIn("sources", data)
        self.assertEqual(data["sources"], [
            {"name": "log4om", "status": "ok", "last_error": None},
        ])

    def test_status_endpoint_reports_presets(self):
        status, _, body = self._get("/api/status")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertIn("presets", data)
        self.assertTrue(data["presets"])
        for preset in data["presets"]:
            for key in ("key", "label", "bands", "modes"):
                self.assertIn(key, preset)

    def test_status_endpoint_reports_bearing_and_country_for_tuned_rig(self):
        """Bearing a země musí být u rig live, ne jen u kandidátů."""
        self.app_state.current_rig_state = RigState(
            freq_hz=14_195_000, mode="SSB", tuned_at=1000.0, callsign="DX1AA",
            country="Testlandia", bearing_deg=123.4,
        )
        try:
            status, _, body = self._get("/api/status")
            self.assertEqual(status, 200)
            rig = json.loads(body)["rig"]
            self.assertEqual(rig["country"], "Testlandia")
            self.assertEqual(rig["bearing_deg"], 123.4)
        finally:
            self.app_state.current_rig_state = None

        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn("rig.country", script)

    def test_status_and_gui_expose_current_kp_in_header_corner(self):
        context = PropagationContext(
            kp=4.0, solar_flux=130.0, observed_at=1_700_000_000.0,
            source="NOAA fixture", solar_wind_speed_km_s=326,
        )

        class FixturePropagationService:
            @property
            def context(self):
                return context

        self.app_state.propagation = FixturePropagationService()
        status, _, body = self._get("/api/status")
        self.assertEqual(status, 200)
        propagation = json.loads(body)["propagation"]
        self.assertEqual(propagation["kp"], 4.0)
        self.assertEqual(propagation["solar_wind_speed_km_s"], 326)
        self.assertTrue(propagation["verified"])
        self.assertEqual(propagation["status"], "verified")

        _, _, html = self._get("/")
        page = html.decode("utf-8")
        self.assertIn('id="propagation-status"', page)
        _, _, javascript = self._get("/app.js")
        script = javascript.decode("utf-8")
        self.assertIn("renderPropagation(status)", script)
        self.assertIn("`Kp: ${p.kp.toFixed(1)}", script)
        self.assertIn("p.solar_flux.toFixed(1)", script)
        self.assertIn("p.solar_wind_speed_km_s == null", script)
        self.assertIn(" · vítr ${wind}", script)

    def test_status_marks_failed_propagation_source_as_unverified(self):
        class FailedPropagationService:
            context = None
            verified = False
            last_error = "OSError: offline"

        self.app_state.propagation = FailedPropagationService()
        status, _, body = self._get("/api/status")
        self.assertEqual(status, 200)
        propagation = json.loads(body)["propagation"]
        self.assertFalse(propagation["verified"])
        self.assertEqual(propagation["status"], "unverified")
        self.assertEqual(propagation["error"], "OSError: offline")
        self.assertIsNone(propagation["kp"])
        self.assertIsNone(propagation["solar_flux"])
        self.assertIsNone(propagation["solar_wind_speed_km_s"])
        self.assertNotIn("band_quality", propagation)

    def test_band_opening_api_was_removed(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/api/notifications")
        self.assertEqual(ctx.exception.code, 404)

    def test_qso_history_requires_explicit_post_and_preserves_bearing(self):
        self.app_state.refresh_candidates()
        candidate = self.app_state.latest_candidates[0]
        _, _, body = self._get("/api/qso/history")
        before = len(json.loads(body)["history"])
        status, data = self._post_json(
            "/api/qso/history",
            {"callsign": candidate.callsign, "freq_hz": candidate.freq_hz,
             "mode": candidate.mode, "band": candidate.band, "bearing_deg": -999},
        )
        self.assertEqual(status, 201)
        self.assertTrue(data["ok"])
        _, _, body = self._get("/api/qso/history")
        history = json.loads(body)["history"]
        self.assertEqual(len(history), before + 1)
        self.assertEqual(history[0]["callsign"], candidate.callsign)
        self.assertEqual(history[0]["bearing_deg"], candidate.bearing_deg)

    def test_qso_history_rejects_non_candidate_and_non_finite_frequency(self):
        self.app_state.refresh_candidates()
        for payload in (
            {"callsign": "FAKE", "freq_hz": 14195000, "mode": "SSB", "band": "20m"},
            {"callsign": "FAKE", "freq_hz": float("inf"), "mode": "SSB", "band": "20m"},
        ):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._post_json("/api/qso/history", payload)
            self.assertIn(ctx.exception.code, (400, 409))

    def test_post_autotune_updates_settings(self):
        status, data = self._post_json(
            "/api/autotune", {"enabled": True, "min_reliability": 42, "min_hold_seconds": 30, "min_reliability_delta": 3}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["autotune"]["enabled"])
        self.assertEqual(data["autotune"]["min_reliability"], 42)

        _, _, body = self._get("/api/status")
        refreshed = json.loads(body)
        self.assertTrue(refreshed["autotune"]["enabled"])
        self.assertEqual(refreshed["autotune"]["min_reliability"], 42)
        self.assertEqual(refreshed["autotune"]["min_hold_seconds"], 30)
        self.assertEqual(refreshed["autotune"]["min_reliability_delta"], 3)

    def test_post_autotune_persists_settings_to_database(self):
        status, data = self._post_json(
            "/api/autotune",
            {"enabled": True, "hold": False, "min_reliability": 44, "min_hold_seconds": 33, "min_reliability_delta": 6},
        )
        self.assertEqual(status, 200)
        saved = self.app_state.db.load_autotune_preferences()
        self.assertEqual(saved["enabled"], True)
        self.assertEqual(saved["hold"], False)
        self.assertEqual(saved["min_hold_seconds"], 33.0)
        self.assertEqual(saved["min_reliability_delta"], 6.0)
        self.assertEqual(saved["min_reliability"], 44)

        status, data = self._post_json("/api/autotune", {"hold": True})
        self.assertEqual(status, 200)
        saved = self.app_state.db.load_autotune_preferences()
        # Partial payload -- perzistuje se úplný efektivní stav po aplikaci
        # payloadu (enabled/hold jsou vzájemně výlučné), ne jen odeslaná pole.
        self.assertEqual(saved["enabled"], False)
        self.assertEqual(saved["hold"], True)
        self.assertEqual(saved["min_reliability"], 44)

    def test_post_filters_persists_exclude_worked_qsos_preference_to_database(self):
        original_checker = self.app_state.log4om_checker
        original_filter = self.app_state.log4om_filter_enabled
        try:
            self.app_state.log4om_checker = mock.Mock()
            self.app_state.log4om_checker.check.return_value = QSOVerificationResult(
                QSOVerificationStatus.NO_MATCH, "ověřená neshoda"
            )

            status, _ = self._post_json("/api/filters", {"exclude_worked_qsos": True})
            self.assertEqual(status, 200)
            self.assertTrue(self.app_state.db.load_exclude_worked_qsos_preference())

            status, _ = self._post_json("/api/filters", {"exclude_worked_qsos": False})
            self.assertEqual(status, 200)
            self.assertFalse(self.app_state.db.load_exclude_worked_qsos_preference())
        finally:
            self.app_state.log4om_checker = original_checker
            self.app_state.log4om_filter_enabled = original_filter
            self.app_state.log4om_verification = None

    def test_post_autotune_enabled_true_forces_hold_off(self):
        """AUTO TUNE a HOLD jsou vzájemně výlučné -- zapnutí AUTO TUNE musí
        vždy vypnout HOLD, i kdyby HOLD byl předtím zapnutý."""
        self._post_json("/api/autotune", {"enabled": False, "hold": True})
        status, data = self._post_json("/api/autotune", {"enabled": True})
        self.assertEqual(status, 200)
        self.assertTrue(data["autotune"]["enabled"])
        self.assertFalse(data["autotune"]["hold"])

    def test_post_autotune_hold_true_forces_enabled_off(self):
        self._post_json("/api/autotune", {"enabled": True, "hold": False})
        status, data = self._post_json("/api/autotune", {"hold": True})
        self.assertEqual(status, 200)
        self.assertFalse(data["autotune"]["enabled"])
        self.assertTrue(data["autotune"]["hold"])

    def test_post_autotune_both_true_in_same_payload_hold_wins(self):
        status, data = self._post_json("/api/autotune", {"enabled": True, "hold": True})
        self.assertEqual(status, 200)
        self.assertFalse(data["autotune"]["enabled"])
        self.assertTrue(data["autotune"]["hold"])

    def test_status_countdown_runs_only_during_autotune(self):
        self.app_state.refresh_candidates()
        self.app_state.current_rig_state = RigState(
            freq_hz=14_195_000, mode="SSB", tuned_at=900.0, callsign="JA1XYZ",
        )
        self.app_state.config.autotune.min_hold_seconds = 120.0
        self._post_json("/api/autotune", {"enabled": True, "hold": False})
        with mock.patch.object(server_module.time, "time", return_value=950.0):
            _, _, body = self._get("/api/status")
        data = json.loads(body)
        self.assertEqual(data["autotune"]["autotune_remaining_seconds"], 70.0)
        self.assertIsNone(data["autotune"]["hold_remaining_seconds"])

        self._post_json("/api/autotune", {"enabled": False, "hold": False})
        _, _, body = self._get("/api/status")
        data = json.loads(body)
        self.assertIsNone(data["autotune"]["autotune_remaining_seconds"])

        self._post_json("/api/autotune", {"hold": True})
        _, _, body = self._get("/api/status")
        data = json.loads(body)
        self.assertIsNone(data["autotune"]["autotune_remaining_seconds"])
        self.assertIsNone(data["autotune"]["hold_remaining_seconds"])

    def test_explicit_hold_via_api_without_manual_tune_never_auto_resumes_autotune(self):
        """HOLD zapnutý explicitně přes POST /api/autotune (bez ručního
        NALADIT) nesmí AUTO TUNE nikdy sám znovu aktivovat -- ani po
        dlouhé době, ani když by min_hold_seconds/min_reliability_delta jinak
        přeladění dovolily. Pokrývá jinou cestu než ruční NALADIT (viz
        tests/test_manual_tune.py), konkrétně explicitní zapnutí HOLD
        operátorem přes formulář/GUI bez výběru kandidáta."""
        self.app_state.refresh_candidates()
        self.app_state.config.autotune.min_hold_seconds = 10.0
        self.app_state.config.autotune.min_reliability_delta = 0
        self.app_state.config.autotune.min_reliability = 0

        status, data = self._post_json("/api/autotune", {"enabled": False, "hold": True})
        self.assertEqual(status, 200)
        self.assertFalse(data["autotune"]["enabled"])
        self.assertTrue(data["autotune"]["hold"])

        base_now = time.time()
        for elapsed in (0.0, 60.0, 3600.0, 86_400.0):
            decision = self.app_state.run_autotune_cycle(now=base_now + elapsed)
            self.assertEqual(decision.action, "NONE")
            self.assertIn("HOLD režim je aktivní", decision.reason)
            self.assertFalse(self.app_state.config.autotune.enabled)
            self.assertTrue(self.app_state.config.autotune.hold)

        _, _, body = self._get("/api/status")
        refreshed = json.loads(body)
        self.assertFalse(refreshed["autotune"]["enabled"])
        self.assertTrue(refreshed["autotune"]["hold"])

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._get("/does-not-exist")
        self.assertEqual(ctx.exception.code, 404)

    def test_no_ptt_endpoint_exists(self):
        for path in ("/api/ptt", "/api/tx", "/api/transmit", "/ptt"):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._get(path)
            self.assertEqual(ctx.exception.code, 404)

    def test_post_filters_updates_bands_and_modes(self):
        original_bands = list(self.app_state.config.bands)
        original_modes = list(self.app_state.config.modes)
        try:
            allowed_modes = ["SSB", "FT8", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"]  # bez CW
            allowed_bands = ["20m", "17m", "15m", "12m", "10m"]  # bez 40m
            status, data = self._post_json("/api/filters", {"bands": allowed_bands, "modes": allowed_modes})
            self.assertEqual(status, 200)
            self.assertEqual(data["bands"], allowed_bands)
            self.assertEqual(data["modes"], allowed_modes)
            self.assertEqual(
                self.app_state.db.load_filter_preferences(),
                (allowed_bands, allowed_modes),
            )

            _, _, body = self._get("/api/status")
            refreshed = json.loads(body)
            self.assertEqual(refreshed["bands"], allowed_bands)
            self.assertEqual(refreshed["modes"], allowed_modes)
        finally:
            self._post_json("/api/filters", {"bands": original_bands, "modes": original_modes})

    def test_log4om_filter_toggle_only_changes_candidate_filtering(self):
        class ExactMatchChecker:
            def __init__(self):
                self.calls = []

            def check(self, callsign, mode, freq_hz):
                self.calls.append((callsign, mode, freq_hz))
                return QSOVerificationResult(
                    QSOVerificationStatus.MATCH, "ověřená přesná shoda"
                )

        checker = ExactMatchChecker()
        original_checker = self.app_state.log4om_checker
        original_filter = self.app_state.log4om_filter_enabled
        autotune_before = (
            self.app_state.config.autotune.enabled,
            self.app_state.config.autotune.hold,
            self.app_state.config.autotune.min_hold_seconds,
            self.app_state.config.autotune.min_reliability_delta,
            self.app_state.config.autotune.min_reliability,
        )
        try:
            self.app_state.log4om_checker = checker

            _, disabled = self._post_json(
                "/api/filters", {"exclude_worked_qsos": False}
            )
            _, _, body = self._get("/api/candidates")
            self.assertGreater(len(json.loads(body)["candidates"]), 0)
            self.assertEqual(checker.calls, [])
            self.assertFalse(disabled["log4om_verification"]["filter_enabled"])

            _, enabled = self._post_json(
                "/api/filters", {"exclude_worked_qsos": True}
            )
            _, _, body = self._get("/api/candidates")
            self.assertEqual(json.loads(body)["candidates"], [])
            self.assertGreater(len(checker.calls), 0)
            self.assertTrue(enabled["log4om_verification"]["filter_enabled"])
            self.assertEqual(
                autotune_before,
                (
                    self.app_state.config.autotune.enabled,
                    self.app_state.config.autotune.hold,
                    self.app_state.config.autotune.min_hold_seconds,
                    self.app_state.config.autotune.min_reliability_delta,
                    self.app_state.config.autotune.min_reliability,
                ),
            )
        finally:
            self.app_state.log4om_checker = original_checker
            self.app_state.log4om_filter_enabled = original_filter
            self.app_state.log4om_verification = None

    def test_post_filters_ignores_unknown_values(self):
        original_bands = list(self.app_state.config.bands)
        original_modes = list(self.app_state.config.modes)
        try:
            status, data = self._post_json(
                "/api/filters", {"bands": ["20m", "not-a-band"], "modes": ["FT8", "XYZ"]}
            )
            self.assertEqual(status, 200)
            self.assertEqual(data["bands"], ["20m"])
            self.assertEqual(data["modes"], ["FT8"])
        finally:
            self._post_json("/api/filters", {"bands": original_bands, "modes": original_modes})

    def test_filter_save_failure_rolls_back_and_leaves_active_filters_unchanged(self):
        state = self.app_state
        db = state.db
        original = db.load_filter_preferences()
        bands, modes = state.config.bands, state.config.modes
        db._conn.execute("""
            CREATE TEMP TRIGGER reject_worked_setting
            BEFORE INSERT ON log4om_filter_preference
            BEGIN SELECT RAISE(ABORT, 'cannot write preference'); END
        """)
        try:
            with self.assertLogs("station_agent.web.server", level="ERROR"):
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    self._post_json("/api/filters", {
                        "bands": [], "modes": [], "exclude_worked_qsos": True,
                    })
            with raised.exception as response:
                self.assertEqual(response.code, 500)
                self.assertEqual(json.load(response)["error"], "Filtry se nepodařilo uložit.")
            self.assertEqual((state.config.bands, state.config.modes), (bands, modes))
            self.assertEqual(db.load_filter_preferences(), original)
        finally:
            db._conn.execute("DROP TRIGGER reject_worked_setting")


class AutoTuneRespectsGuiFiltersTests(unittest.TestCase):
    """Regrese: praktický test GUI odhalil, že AUTO TUNE naladil ZS6DEF na
    7.030 MHz CW, přestože GUI mělo CW i 40m vypnuté a tabulka kandidátů
    byla filtrovaná správně. Příčina: GUI filtry (checkboxy) se nikdy
    neposílaly na backend, takže AutoTuneEngine dostával kandidáty
    postavené nad výchozí (neomezenou) sadou módů/pásem z configu."""

    def setUp(self):
        self.app_state = build_test_app_state()
        self.server = create_server(self.app_state)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.app_state.db.close()

    def _post_json(self, path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())

    def _enable_autotune(self):
        self._post_json(
            "/api/autotune",
            {"enabled": True, "hold": False, "min_reliability": 0, "min_hold_seconds": 0, "min_reliability_delta": 0},
        )

    def _get_status(self):
        with urllib.request.urlopen(f"{self.base_url}/api/status", timeout=5) as response:
            return json.load(response)

    def test_runtime_tuning_settings_apply_immediately_and_restore_on_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "station.sqlite3")
            with Database(path) as db, mock.patch.object(self.app_state, "db", db):
                now = time.time()
                with mock.patch.object(server_module.time, "time", return_value=now):
                    cfg = {"enabled": True, "hold": False, "min_hold_seconds": 120,
                           "min_reliability_delta": 8, "min_reliability": 90}
                    before = self._get_status()
                    self._post_json("/api/filters", {"bands": ["20m"], "modes": ["SSB"]})
                    _, data = self._post_json("/api/autotune", dict(cfg, min_reliability=100))
                    self.assertIn("minimální Reliability 100 %", data["autotune_block_reason"])
                    self.assertEqual(self.app_state.run_autotune_cycle().action, "NONE")
                    _, data = self._post_json("/api/autotune", cfg)
                    self.assertIsNone(data["autotune_block_reason"])
                    self._post_json("/api/filters", {"bands": before["bands"], "modes": before["modes"]})
                    _, data = self._post_json("/api/tune", {
                        "callsign": "JA1XYZ", "freq_hz": 14_195_000, "mode": "SSB",
                    })
                    self.assertTrue(data["autotune"]["hold"])
                    self.assertIn("HOLD", data["autotune_block_reason"])
                    _, data = self._post_json("/api/autotune", {"enabled": True})
                    self.assertIn("doba držení", data["autotune_block_reason"])
                    self.assertEqual(data["autotune"]["autotune_remaining_seconds"], 120)
                    _, data = self._post_json("/api/autotune", {"min_hold_seconds": 0})
                    self.assertIn("rozdíl Reliability 5 p. b.", data["autotune_block_reason"])
                    self.assertEqual(self.app_state.run_autotune_cycle().action, "NONE")
                    _, data = self._post_json("/api/autotune", {"min_reliability_delta": 5})
                    self.assertIsNone(data["autotune_block_reason"])
                    self.assertEqual(self.app_state.run_autotune_cycle().candidate.callsign, "ZS6DEF")

                    _, data = self._post_json("/api/autotune", {"enabled": False})
                    self.assertEqual(data["autotune_block_reason"], "AUTO TUNE je vypnuté")
                    saved = dict(cfg, enabled=False, hold=True, min_hold_seconds=0,
                                 min_reliability_delta=5, min_reliability=100)
                    _, data = self._post_json("/api/autotune", saved)
                    self.assertEqual(db.load_autotune_preferences(), saved)
            restarted = build_app_state(AppConfig(database=DatabaseConfig(path=path)))
            try:
                self.assertEqual(vars(restarted.config.autotune), saved)
                restarted.source = FixtureGridSource()
                restarted.refresh_candidates()
                self.assertIn("HOLD", restarted.run_autotune_cycle().reason)
                self.assertEqual(restarted.rig.set_frequency_calls, [])
            finally:
                restarted.rig.close()
                restarted.db.close()

    def test_status_distinguishes_disappeared_spot_and_unavailable_cluster(self):
        self._enable_autotune()
        tuned = self.app_state.run_autotune_cycle().candidate
        source = mock.Mock(name="cluster")
        source.name = "log4om"
        self.app_state.source = source
        source.fetch.return_value = GridSnapshot(status="error", error="Log4OM2 neběží.")
        self.app_state.refresh_candidates()
        status = self._get_status()
        self.assertEqual(status["rig"]["callsign"], tuned.callsign)
        self.assertEqual(status["rig"]["freq_hz"], tuned.freq_hz)
        self.assertEqual(status["rig"]["spot_status"], "unavailable")
        self.assertIsNone(status["rig"]["reliability_pct"])
        self.assertEqual(status["autotune_block_reason"], "Log4OM2 neběží.")

        source.fetch.return_value = GridSnapshot(status="ok")
        self.app_state.refresh_candidates()
        status = self._get_status()
        self.assertEqual(status["rig"]["spot_status"], "missing")
        self.assertIsNone(status["rig"]["reliability_pct"])
        self.assertIn("tabulka clusteru Log4OM2 je prázdná", status["autotune_block_reason"])
        self.assertEqual(self.app_state.rig.set_frequency_calls, [tuned.freq_hz])

    @unittest.skipUnless(shutil.which("node"), "test vykreslení vyžaduje Node.js")
    def test_gui_labels_unavailable_or_missing_spot_and_disables_qso_action(self):
        with urllib.request.urlopen(f"{self.base_url}/app.js", timeout=5) as response:
            javascript = response.read().decode("utf-8")
        functions = (
            ("tunedCandidate", "buildFilterCheckboxes"),
            ("renderQsoAction", "renderFilterSummary"),
            ("renderRigStatus", "fmtObservedAge"),
        )
        script = "\n".join(
            javascript[javascript.index(f"function {start}("):javascript.index(f"function {end}(")]
            for start, end in functions
        )
        script += """
const assert = require("node:assert/strict");
const elements = {"rig-status": {}, "qso-button": {}, "qso-target": {}};
const document = {getElementById: id => elements[id]};
const MODE_LABELS = {SSB: "SSB"};
const candidate = {callsign: "OK1ABC", freq_hz: 14195000, mode: "SSB", band: "20m",
                   country: "Česko", bearing_deg: 120};
const state = {candidates: [candidate], modes: new Set(["SSB"]), bands: new Set(["20m"]),
               tunePending: false, qsoPending: false};
for (const [spot_status, label] of [
  ["visible", "Česko"],
  ["hidden", "spot je skrytý v seznamu"],
  ["missing", "spot chybí nebo vypršel"],
  ["unavailable", "spot nelze ověřit"],
]) {
  renderRigStatus({rig: {...candidate, spot_status}});
  assert.ok(elements["rig-status"].innerHTML.includes("14.195 MHz · SSB · OK1ABC"));
  assert.ok(elements["rig-status"].innerHTML.includes(label));
  assert.equal(elements["qso-button"].disabled, spot_status !== "visible");
}
"""
        result = subprocess.run(
            ["node", "-"], input=script, encoding="utf-8", capture_output=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_or_unsaved_settings_do_not_change_running_config(self):
        self._enable_autotune()
        original = self._get_status()["autotune"]
        saved = self.app_state.db.load_autotune_preferences()
        for key, bad_value in (
            ("hold", "false"), ("min_reliability", 101), ("min_reliability", 50.5),
            ("min_hold_seconds", None), ("min_reliability_delta", -1),
        ):
            with self.subTest(key=key, value=bad_value):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    self._post_json("/api/autotune", {"enabled": False, key: bad_value})
                self.assertEqual(error.exception.code, 400)
                error.exception.close()
                self.assertEqual(self._get_status()["autotune"], original)
        with mock.patch.object(self.app_state.db, "save_autotune_preferences",
                               side_effect=sqlite3.OperationalError("write failed")):
            with self.assertLogs("station_agent.web.server", level="ERROR"):
                with self.assertRaises(urllib.error.HTTPError) as error:
                    self._post_json("/api/autotune", {"enabled": False, "min_reliability": 100})
            self.assertEqual(error.exception.code, 500)
            error.exception.close()
        self.assertEqual(self._get_status()["autotune"], original)
        self.assertEqual(self.app_state.db.load_autotune_preferences(), saved)

    def test_zs6def_cw_wins_unfiltered_but_must_not_be_picked_when_cw_and_40m_disabled(self):
        # Nejprve ověříme, že mock ZS6DEF/7.030 CW má skutečně nejvyšší
        # skóre, aby test věrně reprodukoval nahlášenou situaci -- bez
        # tohoto předpokladu by test nic neověřoval.
        self.app_state.refresh_candidates()
        best_unfiltered = self.app_state.latest_candidates[0]
        self.assertEqual(best_unfiltered.callsign, "ZS6DEF")
        self.assertEqual(best_unfiltered.mode, "CW")
        self.assertEqual(best_unfiltered.band, "40m")

        self._enable_autotune()
        # GUI: SSB, FT8, RTTY, PSK31, PSK63, Other Digital zapnuté, CW vypnuté;
        # 20m/17m/15m/12m/10m zapnuté, 40m vypnuté.
        status, data = self._post_json(
            "/api/filters",
            {
                "modes": ["SSB", "FT8", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"],
                "bands": ["20m", "17m", "15m", "12m", "10m"],
            },
        )
        self.assertEqual(status, 200)

        candidates = self.app_state.refresh_candidates()
        self.assertTrue(all(c.mode != "CW" for c in candidates))
        self.assertTrue(all(c.band != "40m" for c in candidates))
        self.assertFalse(any(c.callsign == "ZS6DEF" for c in candidates))

        self.assertEqual(data["last_decision"]["action"], "TUNE")
        self.assertEqual(data["rig"]["callsign"], "JA1XYZ")
        self.assertEqual(self.app_state.rig.get_mode(), "SSB")

    def test_ssb_filter_immediately_retunes_from_ft8_100_to_ssb_99(self):
        now = time.time()
        ft8 = Candidate("VK3ABC", 14_074_000, "FT8", "20m", now, reliability_pct=100)
        ssb = Candidate("JA1XYZ", 14_195_000, "SSB", "20m", now, reliability_pct=99)
        with mock.patch.object(self.app_state.source, "fetch", return_value=GridSnapshot(
            (ft8, ssb), status="ok",
        )) as fetch, mock.patch.object(server_module.time, "time", return_value=now):
            self.app_state.refresh_candidates()
            self._post_json("/api/autotune", {
                "enabled": True, "min_reliability": 99,
                "min_hold_seconds": 120, "min_reliability_delta": 8,
            })
            self.assertEqual(self.app_state.run_autotune_cycle().candidate, ft8)
            self.assertEqual(self._get_status()["autotune"]["autotune_remaining_seconds"], 120)

            # Hamlib hlásí FT8 jako obecný datový mód.
            with mock.patch.object(self.app_state.rig, "get_mode", return_value="OTHER_DIGITAL"):
                self.assertEqual(self.app_state.run_autotune_cycle().action, "NONE")
                status, data = self._post_json("/api/filters", {"modes": ["SSB"]})
            fetch.assert_called_once()

        self.assertEqual(status, 200)
        self.assertEqual(data["last_decision"]["action"], "TUNE")
        self.assertEqual(data["rig"]["callsign"], ssb.callsign)
        self.assertIn("naladěná stanice neodpovídá filtru", data["last_decision"]["reason"])
        self.assertEqual(self.app_state.rig.set_frequency_calls, [ft8.freq_hz, ssb.freq_hz])
        self.assertEqual(self.app_state.rig.set_mode_calls, ["FT8", "SSB"])

    def test_filter_change_respects_tuning_blocks(self):
        self._enable_autotune()
        cw = self.app_state.run_autotune_cycle().candidate
        original = self.app_state.grid
        cfg = self.app_state.config.autotune
        for enabled, hold, grid, reason in (
            (True, True, original, "HOLD"),
            (False, False, original, "AUTO TUNE je vypnuté"),
            (True, False, GridSnapshot(status="paused"), "čtení je pozastavené"),
            (True, False, GridSnapshot(original.candidates, status="ok", entry="OK1ABC"), "rozepsané spojení"),
            (True, False, GridSnapshot(status="error", error="Čtení selhalo."), "Čtení selhalo."),
        ):
            with self.subTest(reason=reason):
                cfg.enabled, cfg.hold = enabled, hold
                with mock.patch.object(self.app_state.source, "fetch", return_value=grid):
                    self.app_state.refresh_candidates()
                self.app_state.config.modes = ["CW", "SSB"]
                _, data = self._post_json("/api/filters", {"modes": ["SSB"]})
                self.assertIn(reason, data["autotune_block_reason"])
                self.assertEqual(data["rig"]["callsign"], cw.callsign)
                self.assertEqual(self.app_state.rig.set_frequency_calls, [cw.freq_hz])


class _RaisingWfile:
    def __init__(self, exc: BaseException):
        self._exc = exc

    def write(self, data):
        raise self._exc


class BenignClientDisconnectTests(unittest.TestCase):
    """Live test hlásil ConnectionAbortedError/BrokenPipeError/WinError 10053
    při zápisu HTTP odpovědi, když prohlížeč mezitím zavře spojení -- ty se
    musí ošetřit jako benigní odpojení klienta (bez dlouhého tracebacku),
    ne jako neočekávaná chyba serveru. Testuje se přímo na vrstvě
    Handler._send_json/_send_static, protože reprodukovat přesné OS chyby
    přes reálný socket je nedeterministické (timing race)."""

    def setUp(self):
        self.app_state = build_test_app_state()

    def tearDown(self):
        self.app_state.db.close()

    def _handler(self):
        handler_cls = server_module._make_handler(self.app_state)
        handler = handler_cls.__new__(handler_cls)
        handler.client_address = ("127.0.0.1", 55000)
        handler.request_version = "HTTP/1.1"
        handler.command = "GET"
        handler.requestline = "GET / HTTP/1.1"
        handler.close_connection = False
        handler._headers_buffer = []
        return handler

    def _assert_send_json_swallows(self, exc: BaseException):
        handler = self._handler()
        handler.wfile = _RaisingWfile(exc)
        handler._send_json({"ok": True})  # nesmí propagovat výjimku
        self.assertTrue(handler.close_connection)

    def test_send_json_swallows_connection_aborted_error(self):
        self._assert_send_json_swallows(ConnectionAbortedError("client aborted"))

    def test_send_json_swallows_broken_pipe_error(self):
        self._assert_send_json_swallows(BrokenPipeError("broken pipe"))

    def test_send_json_swallows_connection_reset_error(self):
        self._assert_send_json_swallows(ConnectionResetError("connection reset"))

    def test_send_json_swallows_winerror_10053(self):
        exc = OSError("Software caused connection abort")
        exc.winerror = 10053
        self._assert_send_json_swallows(exc)

    def test_send_json_reraises_unrelated_oserror(self):
        handler = self._handler()
        handler.wfile = _RaisingWfile(OSError("nesouvisející chyba"))
        with self.assertRaises(OSError):
            handler._send_json({"ok": True})

    def test_send_static_swallows_connection_aborted_error(self):
        handler = self._handler()
        handler.wfile = _RaisingWfile(ConnectionAbortedError("client aborted"))
        handler._send_static("index.html")  # nesmí propagovat výjimku
        self.assertTrue(handler.close_connection)

    def test_is_benign_disconnect_helper(self):
        self.assertTrue(server_module._is_benign_disconnect(ConnectionAbortedError()))
        self.assertTrue(server_module._is_benign_disconnect(BrokenPipeError()))
        self.assertTrue(server_module._is_benign_disconnect(ConnectionResetError()))
        winerr = OSError()
        winerr.winerror = 10053
        self.assertTrue(server_module._is_benign_disconnect(winerr))
        self.assertFalse(server_module._is_benign_disconnect(ValueError("not an OSError")))
        self.assertFalse(server_module._is_benign_disconnect(OSError("unrelated")))


class AbruptSocketDisconnectIntegrationTests(unittest.TestCase):
    """Doplňkový end-to-end test: klient se odpojí hned po odeslání
    requestu, aniž by si přečetl odpověď -- server nesmí spadnout ani
    přestat obsluhovat další klienty."""

    def setUp(self):
        self.app_state = build_test_app_state()
        self.server = create_server(self.app_state)
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.app_state.db.close()

    def test_server_stays_responsive_after_abrupt_client_disconnect(self):
        sock = socket.create_connection((self.host, self.port), timeout=2)
        sock.sendall(b"GET /api/status HTTP/1.1\r\nHost: localhost\r\n\r\n")
        sock.close()  # odpojíme se dřív, než si přečteme odpověď

        with urllib.request.urlopen(f"http://{self.host}:{self.port}/api/status", timeout=5) as resp:
            self.assertEqual(resp.status, 200)


class ShutdownEndpointTests(unittest.TestCase):
    """POST /api/shutdown je tlačítko "Ukončit" v GUI (DoD): musí v tomto
    pořadí zastavit polling, zastavit web server, uzavřít spojení a teprve
    pak vyčistit provozní data a zachovat předvolby."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.db_path = str(Path(self.tmpdir.name) / "station_agent.sqlite3")

        self.app_state = build_test_app_state(db_path=self.db_path)
        db = self.app_state.db
        db.log_autotune("OK1ABC", 14_195_000, "SSB", "test reason")
        db.log_qso("OK1ABC", 14_195_000, "SSB", "20m")
        db.save_filter_preferences(["20m"], ["SSB"])
        db.save_autotune_preferences(True, False, 30.0, 5.0, 50)
        db.save_exclude_worked_qsos_preference(True)

        self.polling_loop = PollingLoop(self.app_state, interval_seconds=0.05)
        self.polling_loop.start()

        self.server = create_server(self.app_state, self.polling_loop)
        self.host, self.port = self.server.server_address[0], self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def _wait_until(self, predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(interval)
        return predicate()

    def test_shutdown_stops_polling_and_server_then_clears_database_content(self):
        check_conn = sqlite3.connect(self.db_path)
        try:
            qsos_before = check_conn.execute("SELECT COUNT(*) FROM qso_history").fetchone()[0]
        finally:
            check_conn.close()
        self.assertGreater(qsos_before, 0)

        req = urllib.request.Request(
            f"http://{self.host}:{self.port}/api/shutdown", data=b"{}", method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read())
            self.assertTrue(data["ok"])

        # Polling se zastaví (vlákno se ukončí a PollingLoop.stop() ho vyresetuje na None).
        self.assertTrue(self._wait_until(lambda: self.polling_loop._thread is None))
        # Web server přestane obsluhovat serve_forever().
        self.assertTrue(self._wait_until(lambda: not self.thread.is_alive()))

        def _original_connection_closed() -> bool:
            with self.app_state.lock:
                try:
                    self.app_state.db._conn.execute("SELECT 1")
                    return False
                except sqlite3.ProgrammingError:
                    return True

        # Čeká, až _perform_shutdown skutečně zavolá db.close() -- ne jen na
        # to, že data jsou vyčištěná (commit by mohl proběhnout dřív, než
        # se stihne zavolat close(), a soubor by tak na Windows zůstal
        # otevřený/zamčený pro následný úklid tmpdir).
        self.assertTrue(self._wait_until(_original_connection_closed))

        check_conn = sqlite3.connect(self.db_path)
        try:
            for table in Database.RUNTIME_DATA_TABLES:
                count = check_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                self.assertEqual(count, 0, table)
            # Soubor a schéma zůstávají zachované -- žádná tabulka nezmizela.
            tables = {
                row[0]
                for row in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        finally:
            check_conn.close()
        for table in Database.DATA_TABLES:
            self.assertIn(table, tables)
        with Database(self.db_path) as db:
            self.assertEqual(db.load_filter_preferences(), (["20m"], ["SSB"]))
            self.assertEqual(db.load_autotune_preferences(), {
                "enabled": True, "hold": False, "min_hold_seconds": 30.0,
                "min_reliability_delta": 5.0, "min_reliability": 50,
            })
            self.assertIs(db.load_exclude_worked_qsos_preference(), True)

        # DoD: čištění při ukončení smí smazat jen řádky v DB, nikdy config
        # ani zdrojový kód -- tmpdir obsahuje výhradně databázový soubor a
        # repozitářový kód zůstává na disku nedotčený.
        self.assertEqual(
            {p.name for p in Path(self.tmpdir.name).iterdir()},
            {Path(self.db_path).name},
        )
        repo_root = Path(__file__).resolve().parent.parent
        self.assertTrue((repo_root / "station_agent" / "db.py").exists())
        self.assertTrue((repo_root / "station_agent" / "web" / "server.py").exists())


class Log4OMWiringTests(unittest.TestCase):
    """config.log4om je hotový a otestovaný payload/UDP odesílač
    (station_agent/log4om.py), ale nikdy dřív nebyl zapojený do skutečně
    běžícího agenta -- AppState/cli.py ho nikdy nekonstruovaly ani
    nevolaly. Tyto testy ověřují, že explicitní zápis QSO (tlačítko v GUI)
    teď navíc pošle Log4OM2 prefill packet, pořád jen jako fire-and-forget
    UDP bez jakéhokoli automatického uložení/potvrzení QSO (AGENTS.md
    pravidlo 3)."""

    def setUp(self):
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.settimeout(2)
        host, port = self.listener.getsockname()
        bridge = Log4OMBridge(host=host, port=port, station_callsign="OK1TEST")
        self.app_state = build_test_app_state(log4om_bridge=bridge)
        self.server = create_server(self.app_state)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.app_state.db.close()
        self.listener.close()

    def _post_json(self, path: str, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())

    def test_logging_qso_sends_log4om_prefill_packet(self):
        self.app_state.refresh_candidates()
        candidate = self.app_state.latest_candidates[0]
        status, data = self._post_json(
            "/api/qso/history",
            {"callsign": candidate.callsign, "freq_hz": candidate.freq_hz,
             "mode": candidate.mode, "band": candidate.band},
        )
        self.assertEqual(status, 201)
        self.assertTrue(data["ok"])

        received, _ = self.listener.recvfrom(4096)
        self.assertIn(b"<dx_call>" + candidate.callsign.encode("utf-8"), received)
        self.assertIn(b"<operator_call>OK1TEST</operator_call>", received)

    def test_log4om_send_failure_does_not_break_local_qso_logging(self):
        class RaisingBridge:
            host = "127.0.0.1"
            port = 1

            def prefill(self, candidate):
                raise OSError("simulated Log4OM2 unreachable")

        self.app_state.log4om_bridge = RaisingBridge()
        self.app_state.refresh_candidates()
        candidate = self.app_state.latest_candidates[0]
        status, data = self._post_json(
            "/api/qso/history",
            {"callsign": candidate.callsign, "freq_hz": candidate.freq_hz,
             "mode": candidate.mode, "band": candidate.band},
        )
        self.assertEqual(status, 201)
        self.assertTrue(data["ok"])
        with self.app_state.lock:
            rows = self.app_state.db.recent_qsos()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["callsign"], candidate.callsign)


class NoLog4OMConfiguredTests(unittest.TestCase):
    def test_qso_logging_works_unchanged_when_log4om_not_configured(self):
        app_state = build_test_app_state()
        self.assertIsNone(app_state.log4om_bridge)
        server = create_server(app_state)
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            app_state.refresh_candidates()
            candidate = app_state.latest_candidates[0]
            data = json.dumps(
                {"callsign": candidate.callsign, "freq_hz": candidate.freq_hz,
                 "mode": candidate.mode, "band": candidate.band}
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/api/qso/history", data=data,
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                status = resp.status
                body = json.loads(resp.read())
            self.assertEqual(status, 201)
            self.assertTrue(body["ok"])
        finally:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
            app_state.db.close()


class CreateServerSafetyTests(unittest.TestCase):
    def test_rejects_non_loopback_host_even_if_bypassing_dataclass_validation(self):
        app_state = build_test_app_state()
        # WebConfig.__post_init__ by tohle při normální konstrukci odmítl --
        # zde ověřujeme, že create_server() vynucuje loopback i kdyby se
        # konfigurace omylem zmutovala až za běhu.
        app_state.config.web.host = "0.0.0.0"
        with self.assertRaises(ValueError):
            create_server(app_state)
        app_state.db.close()


if __name__ == "__main__":
    unittest.main()
