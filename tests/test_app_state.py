import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from station_agent.adapters.log4om_grid import GridSnapshot, parse_grid
from station_agent.app_state import AppState, PollingLoop
from station_agent.config import AppConfig, AutoTuneConfig
from station_agent.db import Database
from station_agent.log4om_lookup import QSOVerificationResult, QSOVerificationStatus
from station_agent.models import Candidate
from station_agent.rig.mock_rig import MockRig
from station_agent.rig.rigctld import RigctldError
from station_agent.web.server import _build_status


class AutoTuneSnapshotTests(unittest.TestCase):
    now = 1000

    def setUp(self):
        self.source = Mock(name="cluster")
        self.source.name = "log4om"
        self.rig = MockRig()
        db = Database()
        self.addCleanup(db.close)
        self.app = AppState(AppConfig(autotune=AutoTuneConfig(
            enabled=True, min_hold_seconds=120, min_reliability=0, min_reliability_delta=50,
        )), db, self.rig, self.source)
        self.current = Candidate("OK1ABC", 14_195_000, "SSB", "20m", self.now, reliability_pct=95)
        self.other = Candidate("OK2XYZ", 7_030_000, "CW", "40m", self.now, reliability_pct=40)
        self.assertEqual(self.poll((self.current, self.other)).candidate, self.current)

    def poll(self, rows, elapsed=0):
        self.source.fetch.return_value = GridSnapshot(tuple(rows), status="ok")
        self.app.refresh_candidates(self.now + elapsed)
        return self.app.run_autotune_cycle(self.now + elapsed)

    def status(self, elapsed=0):
        with patch("station_agent.web.server.time.time", return_value=self.now + elapsed):
            return _build_status(self.app)

    def test_paused_reads_keep_last_list_until_spots_expire_and_resume_on_success(self):
        self.app.config.spot_max_age_minutes = 1
        newer = replace(self.other, last_seen=self.now + 30)
        self.poll((self.current, newer), 30)
        self.source.fetch.return_value = parse_grid('{"ok":false,"error":"log4om_in_use"}')
        for elapsed, expected in ((60, [self.current, newer]), (61, [newer])):
            with self.subTest(elapsed=elapsed):
                self.assertEqual(self.app.refresh_candidates(self.now + elapsed), expected)
                self.assertEqual(self.app.visible_candidates(self.now + elapsed), expected)
                status = self.status(elapsed)
                self.assertEqual(status["sources"], [{"name": "log4om", "status": "paused", "last_error": None}])
                decision = self.app.run_autotune_cycle(self.now + elapsed)
                self.assertEqual(decision.action, "NONE")
                self.assertEqual(decision.reason, "Pracuješ v Log4OM2 – čtení je pozastavené")
                self.assertEqual(status["autotune_block_reason"], decision.reason)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])
        self.assertEqual(self.poll((newer,), 62).candidate, newer)

    def test_entry_keeps_updating_rows_and_respects_last_tune_time_after_clear(self):
        self.app.db.save_autotune_preferences(True, False, 120, 50, 0)
        saved = self.app.db.load_autotune_preferences()
        self.source.fetch.return_value = GridSnapshot((self.other,), status="ok", entry="OK3ABC/P")
        self.assertEqual(self.app.refresh_candidates(self.now + 1), [self.other])
        decision = self.app.run_autotune_cycle(self.now + 1)
        self.assertEqual(decision.action, "NONE")
        self.assertEqual(decision.reason, "v Log4OM2 máš rozepsané spojení s OK3ABC/P")
        self.assertEqual(self.status(1)["autotune_block_reason"], decision.reason)
        for elapsed in (2, 119):
            self.assertIn("minimální doba držení", self.poll((self.other,), elapsed).reason)
            self.assertEqual(self.app.current_rig_state.tuned_at, self.now)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])
        self.assertEqual(self.poll((self.other,), 120).candidate, self.other)
        self.assertFalse(self.app.config.autotune.hold)
        self.assertTrue(self.app.config.autotune.enabled)
        self.assertEqual(self.app.db.load_autotune_preferences(), saved)

    def test_manual_tune_works_during_both_operator_activity_states(self):
        for snapshot in (
            parse_grid('{"ok":false,"error":"log4om_in_use"}'),
            GridSnapshot((self.other,), status="ok", entry="OK3ABC"),
        ):
            with self.subTest(snapshot=snapshot):
                self.app.config.autotune.enabled = False
                self.app.config.autotune.hold = True
                self.app.db.save_autotune_preferences(False, True, 120, 50, 0)
                saved = self.app.db.load_autotune_preferences()
                self.source.fetch.return_value = snapshot
                self.app.refresh_candidates(self.now + 1)
                self.assertEqual(self.app.run_autotune_cycle(self.now + 1).action, "NONE")
                self.assertTrue(self.app.config.autotune.hold)
                self.assertEqual(self.app.db.load_autotune_preferences(), saved)
                with patch("station_agent.app_state.time.time", return_value=self.now + 1):
                    manual = self.app.manual_tune(self.other.callsign, self.other.freq_hz, self.other.mode)
                self.assertEqual(manual.candidate, self.other)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz, self.other.freq_hz, self.other.freq_hz])

    def test_shortened_reordered_snapshot_updates_exact_spot_then_clears_it_on_drop(self):
        updated = replace(self.current, reliability_pct=91, last_seen=self.now + 1)
        self.assertEqual(self.poll((self.other, updated), 1).action, "NONE")
        self.assertEqual(self.status(1)["rig"]["reliability_pct"], 91)

        self.source.fetch.return_value = GridSnapshot((self.other,), status="ok")
        self.app.refresh_candidates(self.now + 2)
        self.assertIsNone(self.app.current_rig_state.reliability_pct)
        status = self.status(2)
        self.assertEqual(status["rig"]["spot_status"], "missing")
        self.assertEqual(status["rig"]["callsign"], self.current.callsign)
        self.assertEqual(status["rig"]["freq_hz"], self.current.freq_hz)
        self.assertIsNone(status["rig"]["reliability_pct"])
        self.assertIsNone(status["autotune"]["autotune_remaining_seconds"])
        decision = self.app.run_autotune_cycle(self.now + 2)
        self.assertEqual(decision.candidate, self.other)
        self.assertIn("dosavadní spot v clusteru chybí nebo vypršel", decision.reason)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz, self.other.freq_hz])
        self.assertEqual(self.app.current_rig_state.tuned_at, self.now + 2)

    def test_failed_poll_and_log4om_restart_do_not_retune_on_cached_or_error_rows(self):
        for snapshot in (
            GridSnapshot((self.other,), status="error", error="Čtení tabulky selhalo."),
            parse_grid('{"ok":false,"error":"cluster_grid_not_found"}'),
            parse_grid('{"ok":false,"error":"log4om_not_running"}'),
            parse_grid('{"ok":false,"error":"log4om_starting"}'),
        ):
            with self.subTest(error=snapshot.error):
                self.source.fetch.return_value = snapshot
                self.assertEqual(self.app.refresh_candidates(self.now + 1), [])
                decision = self.app.run_autotune_cycle(self.now + 1)
                self.assertEqual((decision.action, decision.reason), ("NONE", snapshot.error))
                status = self.status(1)
                self.assertEqual(status["autotune_block_reason"], snapshot.error)
                self.assertEqual(status["rig"]["spot_status"], "unavailable")
                self.assertIsNone(status["rig"]["reliability_pct"])
                self.assertEqual(status["rig"]["callsign"], self.current.callsign)
                self.assertEqual(self.poll((self.other, self.current), 2).action, "NONE")
                self.assertEqual(self.status(2)["rig"]["spot_status"], "visible")
                self.assertEqual(self.status(2)["rig"]["reliability_pct"], 95)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])

    def test_source_exception_invalidates_previous_snapshot(self):
        self.source.fetch.side_effect = OSError("read failed")
        with self.assertLogs("station_agent.app_state", level="ERROR"):
            self.assertEqual(self.app.refresh_candidates(self.now + 1), [])
        self.assertIn("nelze načíst", self.app.run_autotune_cycle(self.now + 1).reason)
        self.assertEqual(self.status(1)["rig"]["spot_status"], "unavailable")
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])

    def test_expiry_without_new_read_at_inclusive_age_boundary(self):
        self.app.config.spot_max_age_minutes = 1
        stronger = replace(self.other, last_seen=self.now + 59, reliability_pct=100)
        self.assertIn("doba držení", self.poll((self.current, stronger), 60).reason)
        self.assertEqual(self.status(60)["rig"]["spot_status"], "visible")
        self.assertEqual(self.status(61)["rig"]["spot_status"], "missing")
        self.assertIsNone(self.status(61)["rig"]["reliability_pct"])
        self.assertEqual(self.app.run_autotune_cycle(self.now + 61).candidate, stronger)

    def test_same_callsign_other_frequency_mode_and_band_require_new_decision(self):
        self.app.config.autotune.min_reliability = 50
        other_band = replace(self.current, freq_hz=7_065_000, band="40m", reliability_pct=40)
        for replacement, reason in (
            (replace(self.current, freq_hz=14_205_000, reliability_pct=None), "nemá známou Reliability"),
            (replace(self.current, freq_hz=14_205_000, mode="CW", reliability_pct=40), "minimální Reliability 50 %"),
            (other_band, "minimální Reliability 50 %"),
        ):
            with self.subTest(replacement=replacement):
                decision = self.poll((replacement,), 1)
                self.assertEqual(decision.action, "NONE")
                self.assertIn(reason, decision.reason)
                self.assertIsNone(self.app.current_rig_state.reliability_pct)
                self.assertEqual(self.status(1)["rig"]["spot_status"], "missing")
        band = self.app.config.bands
        self.app.config.bands = ["20m"]
        self.assertIn("vybranému pásmu a módu", self.poll((other_band,), 2).reason)
        self.app.config.bands = band
        self.app.config.autotune.min_reliability = 40
        self.assertEqual(self.poll((other_band,), 3).candidate, other_band)
        self.assertEqual(self.status(3)["rig"]["reliability_pct"], 40)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz, other_band.freq_hz])

    def test_same_callsign_can_move_to_new_valid_mode_or_frequency(self):
        moved = replace(self.current, freq_hz=14_205_000, reliability_pct=40)
        self.assertEqual(self.poll((moved,), 1).candidate, moved)
        digital = replace(moved, freq_hz=14_074_000, mode="FT8", reliability_pct=30)
        self.app.config.modes = ["SSB"]
        self.assertIn("vybranému pásmu a módu", self.poll((digital,), 2).reason)
        self.app.config.modes = ["FT8"]
        self.assertEqual(self.poll((digital,), 3).candidate, digital)
        self.assertEqual(self.rig.set_mode_calls, ["SSB", "SSB", "FT8"])

    def test_empty_table_and_unknown_reliability_are_different_reasons(self):
        self.assertIn("tabulka clusteru Log4OM2 je prázdná", self.poll((), 1).reason)
        self.assertEqual(self.status(1)["rig"]["spot_status"], "missing")
        unknown = replace(self.current, reliability_pct=None)
        self.assertIn("nemá známou Reliability", self.poll((unknown,), 2).reason)
        self.assertEqual(self.status(2)["rig"]["spot_status"], "visible")
        self.assertIsNone(self.status(2)["rig"]["reliability_pct"])
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])

    def test_unknown_reliability_of_current_spot_keeps_hold_then_compares_against_zero(self):
        unknown = replace(self.current, reliability_pct=None)
        self.assertIn("doba držení", self.poll((unknown, self.other), 119).reason)
        self.assertIn("rozdíl Reliability 40 p. b.", self.poll((unknown, self.other), 120).reason)
        minimum_delta = replace(self.other, reliability_pct=50)
        self.assertEqual(self.poll((unknown, minimum_delta), 121).candidate, minimum_delta)

    def test_filtered_current_station_stays_only_when_no_candidate_meets_minimum(self):
        self.app.config.modes = ["CW"]
        self.app.config.autotune.min_reliability = 41
        decision = self.poll((self.other, self.current), 1)
        self.assertEqual(decision.action, "NONE")
        self.assertIn("naladěná stanice neodpovídá filtru", decision.reason)
        self.assertIn("minimální Reliability 41 %", decision.reason)
        status = self.status(1)
        self.assertEqual(status["rig"]["spot_status"], "hidden")
        self.assertEqual(status["rig"]["reliability_pct"], 95)
        self.assertIsNone(status["autotune"]["autotune_remaining_seconds"])
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])
        self.app.config.autotune.min_reliability = 40
        self.assertEqual(self.app.run_autotune_cycle(self.now + 2).candidate, self.other)

    def test_merged_spot_keeps_hold_and_delta_until_worked_filter_excludes_it(self):
        merged = replace(self.current, freq_hz=14_205_000, reliability_pct=30)
        self.source.fetch.return_value = GridSnapshot(
            (merged, self.other), observed_candidates=(self.current, merged, self.other), status="ok"
        )
        self.app.refresh_candidates(self.now + 1)
        self.assertEqual(self.status(1)["rig"]["spot_status"], "hidden")
        self.assertIn("doba držení", self.app.run_autotune_cycle(self.now + 1).reason)
        self.assertIn("rozdíl Reliability -55 p. b.", self.app.run_autotune_cycle(self.now + 120).reason)

        checker = Mock()
        checker.check.side_effect = lambda call, mode, freq: QSOVerificationResult(
            QSOVerificationStatus.MATCH if freq == self.current.freq_hz else QSOVerificationStatus.NO_MATCH,
            "ověřeno",
        )
        self.app.log4om_checker = checker
        self.app.log4om_filter_enabled = True
        self.app.apply_candidate_filters(self.now + 120)
        decision = self.app.run_autotune_cycle(self.now + 120)
        self.assertEqual(decision.candidate, self.other)
        self.assertIn("filtru potvrzených QSO", decision.reason)
        checker.check.assert_any_call(self.current.callsign, self.current.mode, self.current.freq_hz)

    def test_actual_receiver_mode_and_band_are_used_after_external_change(self):
        self.app.config.bands = ["20m", "40m"]
        self.app.config.modes = ["SSB", "CW"]
        with patch.object(self.rig, "get_mode", return_value="FT8"):
            decision = self.poll((self.other, self.current), 1)
        self.assertEqual(decision.candidate, self.current)
        self.assertIn("naladěná stanice neodpovídá filtru", decision.reason)
        with patch.object(self.rig, "get_frequency", return_value=21_195_000):
            decision = self.poll((self.other, self.current), 2)
        self.assertEqual(decision.candidate, self.current)
        self.assertIn("naladěná stanice neodpovídá filtru", decision.reason)

    def test_receiver_read_error_blocks_tuning_and_recovers(self):
        self.app.config.modes = ["CW"]
        with patch.object(self.rig, "get_status", side_effect=RigctldError("disconnected")):
            decision = self.poll((self.other, self.current), 1)
        self.assertEqual(decision.action, "NONE")
        self.assertIn("přijímače nelze načíst", decision.reason)
        self.assertEqual(self.status(1)["autotune_block_reason"], decision.reason)
        self.assertEqual(self.rig.set_frequency_calls, [self.current.freq_hz])
        self.assertEqual(self.app.run_autotune_cycle(self.now + 2).candidate, self.other)

    def test_rig_errors_report_actual_readback_and_retry(self):
        self.source.fetch.return_value = GridSnapshot((self.other,), status="ok")
        self.app.refresh_candidates(self.now + 1)
        for method, expected_frequency, expected_call in (
            ("set_frequency", self.current.freq_hz, self.current.callsign),
            ("set_mode", self.other.freq_hz, None),
        ):
            with self.subTest(method=method):
                with patch.object(self.rig, method, side_effect=RigctldError("disconnected")):
                    with self.assertRaises(RigctldError):
                        self.app.run_autotune_cycle(self.now + 1)
                status = self.status(1)
                self.assertEqual(status["last_decision"]["action"], "ERROR")
                self.assertIn("naladění na OK2XYZ selhalo", status["last_decision"]["reason"])
                self.assertEqual(status["rig"]["freq_hz"], expected_frequency)
                self.assertEqual(status["rig"]["callsign"], expected_call)
                self.assertEqual(len(self.app.db.autotune_history()), 1)
        self.assertEqual(self.app.run_autotune_cycle(self.now + 2).candidate, self.other)
        self.assertEqual(len(self.app.db.autotune_history()), 2)

    def test_failed_rig_readback_clears_unverified_state(self):
        self.source.fetch.return_value = GridSnapshot((self.other,), status="ok")
        self.app.refresh_candidates(self.now + 1)
        with patch.object(self.rig, "set_mode", side_effect=RigctldError("disconnected")), patch.object(
            self.rig, "get_status", side_effect=[self.rig.get_status(), RigctldError("disconnected")]
        ):
            with self.assertRaises(RigctldError):
                self.app.run_autotune_cycle(self.now + 1)
        self.assertIsNone(self.status(1)["rig"])


class PollingLoopRigctldConnectionErrorTests(unittest.TestCase):
    """Regrese pro ConnectionResetError WinError 10054 při autotune volání
    rigctld: polling smyčka musí přerušené spojení k rigu rozlišit od
    ostatních neočekávaných chyb aplikace (RigctldClient._command ho
    signalizuje jako RigctldError, viz rig/rigctld.py) a zvládnout ho bez
    pádu vlákna, jen stručným varováním -- příští cyklus se sám znovu
    připojí, není proto potřeba celý traceback jako u skutečné chyby."""

    def _run_single_iteration(self, app_state) -> None:
        loop = PollingLoop(app_state, interval_seconds=0)

        def stop_after_first_wait(timeout=None):
            loop._stop_event.set()
            return True

        loop._stop_event.wait = stop_after_first_wait
        loop._run()

    def test_rigctld_connection_error_is_logged_as_warning_and_loop_survives(self):
        calls: list[int] = []

        class FailingAppState:
            def refresh_candidates(self, now=None):
                pass

            def run_autotune_cycle(self, now=None):
                calls.append(1)
                raise RigctldError(
                    "spojení s rigctld (127.0.0.1:4532) bylo přerušeno: "
                    "[WinError 10054] Vzdálený hostitel násilně přerušil "
                    "existující připojení"
                )

        with self.assertLogs("station_agent.app_state", level="WARNING") as captured:
            self._run_single_iteration(FailingAppState())

        self.assertEqual(calls, [1], "cyklus musí proběhnout přesně jednou a chybu nesmí polknout dřív")
        self.assertEqual(len(captured.records), 1)
        self.assertEqual(captured.records[0].levelname, "WARNING")
        self.assertIn("rigctld", captured.output[0])

    def test_unrelated_exception_still_logged_with_full_traceback(self):
        """Rozlišení musí platit oběma směry: nesouvisející chyba (mimo rozsah
        tohoto ticketu) musí dál procházet přes logger.exception() beze
        změny chování."""

        class OtherlyFailingAppState:
            def refresh_candidates(self, now=None):
                pass

            def run_autotune_cycle(self, now=None):
                raise RuntimeError("neočekávaná chyba mimo rigctld spojení")

        with self.assertLogs("station_agent.app_state", level="ERROR") as captured:
            self._run_single_iteration(OtherlyFailingAppState())

        self.assertEqual(captured.records[0].levelname, "ERROR")
        self.assertIsNotNone(captured.records[0].exc_info)


if __name__ == "__main__":
    unittest.main()
