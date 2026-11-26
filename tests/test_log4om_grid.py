from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from station_agent.adapters.log4om_grid import Log4OMGridSource, helper_path, parse_grid
from station_agent.app_state import AppState, PollingLoop
from station_agent.cli import build_app_state
from station_agent.config import AppConfig, config_from_dict
from station_agent.db import Database
from station_agent.rig.mock_rig import MockRig
from station_agent.web.serialization import candidate_to_dict
from station_agent.web.server import _build_status

SAMPLE = (Path(__file__).parent / "data" / "log4om_grid_sample.json").read_text(encoding="utf-8-sig")
SAMPLE_TIME = datetime(2026, 11, 26, 10, 59, tzinfo=timezone.utc).timestamp()


def payload(*rows: object) -> str:
    return json.dumps({"ok": True, "rows": rows})


class GridParserTests(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads(SAMPLE)["rows"]

    def test_maps_real_log4om_row(self):
        grid = parse_grid(SAMPLE)
        self.assertEqual(grid.status, "ok")
        first = grid.candidates[0]
        self.assertEqual((first.callsign, first.freq_hz, first.mode, first.band), ("ZC4MK", 21_020_000, "CW", "15m"))
        self.assertEqual(first.country, "Uk Bases On Cyprus")
        self.assertEqual(first.reliability_pct, 100)
        self.assertEqual(first.bearing_deg, 129)
        self.assertFalse(first.mode_corrected)
        self.assertEqual(first.reporter, "II1VVF")
        self.assertEqual(first.note, "QSX 21021.00 9+20")
        self.assertEqual(first.last_seen, SAMPLE_TIME)
        self.assertEqual(candidate_to_dict(first)["rotator_bearing_deg"], 129)

    def test_operator_activity_pauses_reads_without_a_source_error(self):
        grid = parse_grid('{"ok":false,"error":"log4om_in_use"}')
        self.assertEqual(grid.status, "paused")
        self.assertIsNone(grid.error)

    def test_optional_entry_keeps_cluster_rows(self):
        for entry in ("OK1ABC/P", "", None):
            with self.subTest(entry=entry):
                grid = parse_grid(json.dumps({"ok": True, "rows": self.rows, "entry": entry}))
                self.assertEqual(grid.status, "ok")
                self.assertEqual(grid.entry, entry or "")
                self.assertEqual(grid.candidates, parse_grid(SAMPLE).candidates)
        self.assertEqual(parse_grid(SAMPLE).entry, "")

    def test_newest_row_wins_even_with_lower_reliability_and_out_of_order_rows(self):
        base = self.rows[0]
        newer = dict(base, Time="1100Z", Frequency="21021,1", Reliability="0", Reporter="NEW")
        other_mode = {**base, "Spot Mode": "FT8", "Frequency": "21074,0"}
        other_band = dict(base, Band="20m", Frequency="14031,3")
        for order in ((base, newer), (newer, base)):
            with self.subTest(order=order):
                rows = parse_grid(payload(*order, other_mode, other_band)).candidates
                self.assertEqual(len(rows), 3)
                updated = next(c for c in rows if c.mode == "CW" and c.band == "15m")
                self.assertEqual((updated.freq_hz, updated.reliability_pct, updated.reporter), (21_021_100, 0, "NEW"))
                self.assertEqual(updated.last_seen, SAMPLE_TIME + 60)

    def test_mode_priority_and_digital_fallback_preserve_frequency(self):
        for mode, emission, frequency, expected in (
            ("LSB", "DIGITAL", "7105,7", "SSB"),
            ("USB", "CW", "14205,7", "SSB"),
            ("SSB", "CW", "14205,7", "SSB"),
            ("FT4", "PHONE", "7074,0", "FT8"),
            ("", "PHONE", "7105,7", "SSB"),
            ("", "CW", "7033,0", "CW"),
            ("", "DIGITAL", "7075,1", "FT8"),
            ("", "DIGITAL", "7048,4", "FT4"),
            ("", "DIGITAL", "7100,0", "OTHER_DIGITAL"),
        ):
            with self.subTest(mode=mode, emission=emission, frequency=frequency):
                row = {**self.rows[0], "Spot Mode": mode, "Emission Type": emission, "Frequency": frequency}
                (c,) = parse_grid(payload(row)).candidates
                self.assertEqual(c.mode, expected)
                self.assertEqual(c.freq_hz, int(frequency.replace(",", "")) * 100)

    def test_frequency_correction_marks_conflicting_spot_and_emission_modes(self):
        for mode, emission, frequency, expected, corrected in (
            ("SSB", "PHONE", "14025,0", "CW", True),
            ("RTTY", "DIGITAL", "7035,0", "CW", True),
            ("", "PHONE", "7041,0", "OTHER_DIGITAL", True),
            ("", "PHONE", "7069,0", "FT8", True),   # hranice ochrany −5 kHz
            ("SSB", "PHONE", "7079,0", "FT8", True),  # hranice ochrany +5 kHz
            ("SSB", "PHONE", "7080,1", "SSB", False),
            ("SSB", "PHONE", "14080,0", "FT4", True),
            ("CW", "CW", "14084,0", "FT2", True),
            ("FT4", "DIGITAL", "1840,0", "FT4", False),  # společný dial FT8/FT4
            ("", "DIGITAL", "14085,2", "FT2", False),
            ("CW", "PHONE", "14200,0", "CW", False),  # smíšený segment
        ):
            with self.subTest(frequency=frequency, mode=mode, emission=emission):
                row = {**self.rows[0], "Spot Mode": mode, "Emission Type": emission,
                       "Modulation Type": "LSB" if frequency.startswith("70") else "USB",
                       "Frequency": frequency}
                (candidate,) = parse_grid(payload(row)).candidates
                self.assertEqual(candidate.mode, expected)
                self.assertEqual(candidate.mode_corrected, corrected)
                self.assertEqual(candidate_to_dict(candidate)["mode_corrected"], corrected)
                if expected != "SSB":
                    self.assertIsNone(candidate.sideband)

    def test_blank_geodata_and_unknown_reliability_stay_unknown(self):
        for reliability in ("", "-1", "101", "NaN"):
            with self.subTest(reliability=reliability):
                row = dict(self.rows[0], Reliability=reliability, Country="", SP="")
                (c,) = parse_grid(payload(row)).candidates
                self.assertIsNone(c.reliability_pct)
                self.assertIsNone(c.country)
                self.assertIsNone(c.bearing_deg)

    def test_bad_rows_do_not_break_usable_rows(self):
        rows = parse_grid(payload(
            None, dict(self.rows[0], Frequency="not a number"),
            dict(self.rows[0], Time="2400Z"), dict(self.rows[0], Time="1059X"),
            dict(self.rows[0], Date="20260230"), self.rows[1],
        )).candidates
        self.assertEqual([c.callsign for c in rows], ["VK9XY"])


class GridSourceTests(unittest.TestCase):
    def test_runs_original_helper_hidden_with_utf8_and_twenty_second_limit(self):
        self.assertTrue(helper_path().is_file())
        with patch("station_agent.adapters.log4om_grid.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=SAMPLE)
            self.assertGreater(len(Log4OMGridSource().fetch().candidates), 0)

        base = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(helper_path())]
        args, kwargs = run.call_args
        # první čtení po startu smí Log4OM2 spustit
        self.assertEqual(args[0], base + ["-StartIfNeeded"])
        self.assertEqual(kwargs["timeout"], 90)
        self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(kwargs["encoding"], "utf-8-sig")
        self.assertTrue(kwargs["capture_output"])

    def test_later_reads_do_not_start_log4om(self):
        with patch("station_agent.adapters.log4om_grid.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=SAMPLE)
            source = Log4OMGridSource()
            source.fetch()
            source.fetch()
        args, kwargs = run.call_args
        self.assertNotIn("-StartIfNeeded", args[0])
        self.assertEqual(kwargs["timeout"], 20)

    def test_onefile_uses_extraction_directory(self):
        source_path = helper_path()
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", "bundle", create=True):
            self.assertEqual(helper_path(), Path("bundle") / "station_agent" / "adapters" / "helpers" / source_path.name)

    def test_known_helper_errors_have_czech_messages_and_no_rows(self):
        for error, expected in (
            ("log4om_not_running", "neběží"),
            ("log4om_window_not_found", "Okno Log4OM2 není dostupné"),
            ("cluster_grid_not_found", "Tabulka clusteru Log4OM2 není dostupná"),
        ):
            with self.subTest(error=error):
                result = parse_grid(json.dumps({"ok": False, "error": error, "rows": json.loads(SAMPLE)["rows"]}))
                self.assertEqual(result.status, "error")
                self.assertIn(expected, result.error)
                self.assertEqual(result.candidates, ())

    def test_timeout_bad_json_and_valid_empty_table(self):
        with patch("station_agent.adapters.log4om_grid.subprocess.run") as run:
            run.side_effect = [
                subprocess.TimeoutExpired("powershell.exe", 20),
                subprocess.CompletedProcess([], 0, stdout="not JSON"),
                subprocess.CompletedProcess([], 0, stdout=payload()),
            ]
            source = Log4OMGridSource()
            timed_out, malformed, empty = (source.fetch() for _ in range(3))
        self.assertIn("20 sekund", timed_out.error)
        self.assertEqual(malformed.status, "error")
        self.assertEqual(malformed.candidates, ())
        self.assertEqual(empty.status, "ok")
        self.assertEqual(empty.candidates, ())


class GridRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.grid = parse_grid(SAMPLE)
        self.source = Mock(spec=Log4OMGridSource, name="grid")
        self.source.name = "log4om"
        self.source.fetch.return_value = self.grid
        self.db = Database()
        self.addCleanup(self.db.close)
        self.rig = MockRig()
        self.state = AppState(AppConfig(), self.db, self.rig, self.source)

    def test_expiry_and_reliability_order_on_sample(self):
        self.state.config.spot_max_age_minutes = 1
        candidates = self.state.refresh_candidates(now=SAMPLE_TIME + 30)
        self.assertTrue(candidates)
        self.assertTrue(all(c.last_seen == SAMPLE_TIME for c in candidates))
        self.assertEqual(candidates[0].reliability_pct, 100)
        self.assertEqual(self.state.visible_candidates(now=SAMPLE_TIME + 61), [])
        self.assertEqual(self.source.fetch.call_count, 1)

    def test_newer_same_band_frequency_does_not_hide_evidence_of_current_spot(self):
        base = json.loads(SAMPLE)["rows"][0]
        newer = dict(base, Time="1100Z", Frequency="21021,1", Reliability="100")
        self.state.config.autotune.enabled = True
        self.state.config.autotune.min_reliability_delta = 0
        self.state.config.autotune.min_hold_seconds = 120
        self.source.fetch.return_value = parse_grid(payload(base))
        self.state.refresh_candidates(SAMPLE_TIME)
        self.assertEqual(self.state.run_autotune_cycle(SAMPLE_TIME).candidate.freq_hz, 21_020_000)
        for order in ((newer, base), (base, newer)):
            self.source.fetch.return_value = parse_grid(payload(*order))
            self.assertEqual([c.freq_hz for c in self.state.refresh_candidates(SAMPLE_TIME + 60)], [21_021_100])
            self.assertIn("doba držení", self.state.run_autotune_cycle(SAMPLE_TIME + 60).reason)
            self.assertEqual(self.state.current_rig_state.reliability_pct, 100)
        self.source.fetch.return_value = parse_grid(payload(newer))
        self.state.refresh_candidates(SAMPLE_TIME + 61)
        self.assertEqual(self.state.run_autotune_cycle(SAMPLE_TIME + 61).candidate.freq_hz, 21_021_100)

    def test_nonempty_table_with_unreadable_rows_is_a_source_error(self):
        snapshot = parse_grid(payload({"Callsign": "ZC4MK"}))
        self.assertEqual(snapshot.status, "error")
        self.assertIn("nelze přečíst žádný řádek", snapshot.error)

    def test_source_failure_discards_snapshot_and_blocks_autotune_until_recovery(self):
        self.state.config.autotune.enabled = True
        self.assertTrue(self.state.refresh_candidates(now=SAMPLE_TIME))
        self.source.fetch.return_value = parse_grid('{"ok":false,"error":"cluster_grid_not_found"}')
        self.assertEqual(self.state.refresh_candidates(now=SAMPLE_TIME), [])
        self.assertEqual(self.state.visible_candidates(now=SAMPLE_TIME), [])
        self.assertEqual(self.state.run_autotune_cycle(now=SAMPLE_TIME).action, "NONE")
        self.assertEqual(self.rig.set_frequency_calls, [])
        (status,) = _build_status(self.state)["sources"]
        self.assertEqual(status["name"], "log4om")
        self.assertEqual(status["status"], "error")
        self.assertIn("Tabulka clusteru Log4OM2", status["last_error"])

        self.source.fetch.return_value = self.grid
        self.assertTrue(self.state.refresh_candidates(now=SAMPLE_TIME))
        self.assertEqual(self.state.run_autotune_cycle(now=SAMPLE_TIME).action, "TUNE")

    def test_corrected_mode_drives_filters_and_both_tuning_paths(self):
        now = time.time()
        stamp = datetime.fromtimestamp(now, timezone.utc)
        row = {
            "Date": stamp.strftime("%Y%m%d"), "Time": stamp.strftime("%H%MZ"),
            "Callsign": "OK1ABC", "Frequency": "14084,0", "Band": "20m",
            "Spot Mode": "USB", "Emission Type": "PHONE", "Reliability": "100",
        }
        self.source.fetch.return_value = parse_grid(payload(row))
        self.state.config.autotune.enabled = True
        self.state.config.modes = ["SSB"]
        self.assertEqual(self.state.refresh_candidates(now), [])

        self.state.config.modes = ["FT2"]
        (candidate,) = self.state.apply_candidate_filters(now)
        displayed = candidate_to_dict(candidate)
        self.assertEqual(displayed["mode"], "FT2")
        self.assertTrue(displayed["mode_corrected"])
        self.assertEqual(self.state.run_autotune_cycle(now).candidate, candidate)
        self.assertEqual(self.state.manual_tune("OK1ABC", 14_084_000, "SSB").action, "NONE")
        self.assertEqual(self.state.manual_tune("OK1ABC", 14_084_000, "FT2").candidate, candidate)
        self.assertEqual(self.rig.set_frequency_calls, [14_084_000, 14_084_000])
        self.assertEqual(self.rig.set_mode_calls, ["FT2", "FT2"])

    def test_uses_sample_lsb_for_auto_and_usb_for_manual_selection(self):
        self.state.config.autotune.enabled = True
        self.state.config.modes = ["SSB"]
        self.state.config.bands = ["40m"]
        candidates = self.state.refresh_candidates(now=SAMPLE_TIME)
        best = self.state.run_autotune_cycle(now=SAMPLE_TIME).candidate
        self.assertEqual(best, candidates[0])
        self.assertEqual((best.mode, best.sideband, best.reliability_pct), ("SSB", "LSB", 99))
        self.assertEqual(self.rig.set_mode_calls, ["LSB"])

        real_usb = next(c for c in self.grid.candidates if c.callsign == "IU1WWH")
        now = datetime.now(timezone.utc).timestamp()
        self.state.latest_candidates = [replace(real_usb, last_seen=now)]
        self.state.manual_tune(real_usb.callsign, real_usb.freq_hz, real_usb.mode)
        self.assertEqual(self.rig.set_mode_calls, ["LSB", "USB"])
        self.assertTrue(self.state.config.autotune.hold)

    def test_slow_helper_runs_in_background_without_locking_reads(self):
        started = threading.Event()
        release = threading.Event()

        def fetch():
            started.set()
            self.assertTrue(release.wait(2))
            return self.grid

        self.source.fetch.side_effect = fetch
        loop = PollingLoop(self.state)
        loop.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertTrue(self.state.lock.acquire(blocking=False))
            try:
                self.assertEqual(self.state.visible_candidates(), [])
                self.assertEqual(_build_status(self.state)["sources"][0]["status"], "pending")
            finally:
                self.state.lock.release()
        finally:
            release.set()
            loop.stop()

    def test_legacy_source_configuration_is_ignored_in_cli_wiring(self):
        config = config_from_dict({
            "database": {"path": ":memory:"},
            "sources": {"mock": {"enabled": True}, "dx_cluster": {"enabled": True, "port": None},
                        "pskreporter": {"enabled": True, "timeout_s": None}, "rbn": {"enabled": True}},
            "qrz": {"enabled": True},
            "polling": {"source_interval_seconds": None},
            "scoring": {"min_score": 77, "spot_max_age_minutes": 12, "weights": "obsolete"},
            "autotune": {"min_score_delta": 11},
        })
        app = build_app_state(config)
        self.addCleanup(app.db.close)
        self.assertIsInstance(app.source, Log4OMGridSource)
        self.assertEqual(_build_status(app)["sources"][0]["name"], "log4om")
        self.assertEqual(config.spot_max_age_minutes, 12)
        self.assertEqual(config.autotune.min_reliability, 77)
        self.assertEqual(config.autotune.min_reliability_delta, 11)
