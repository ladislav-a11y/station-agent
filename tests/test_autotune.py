from dataclasses import replace
from itertools import product
import time
import unittest

from station_agent.autotune import AutoTuneEngine, TuneDecision, apply_decision
from station_agent.config import AutoTuneConfig
from station_agent.db import Database
from station_agent.models import Candidate, RigState
from station_agent.rig.mock_rig import MockRig


def make_candidate(
    callsign: str, reliability: float | None, band: str = "20m", mode: str = "SSB"
) -> Candidate:
    frequencies = {"20m": 14_195_000, "40m": 7_030_000, "15m": 21_074_000}
    return Candidate(
        callsign=callsign,
        freq_hz=frequencies[band],
        mode=mode,
        band=band,
        last_seen=time.time(),
        reliability_pct=reliability,
    )


class AutoTuneEngineTests(unittest.TestCase):
    def test_first_tune_requires_known_reliability_at_or_above_each_minimum(self):
        for minimum, offset in product((0, 50, 60, 90, 100), (None, -1, 0, 1)):
            with self.subTest(minimum=minimum, offset=offset):
                reliability = None if offset is None else minimum + offset
                if reliability is not None and not 0 <= reliability <= 100:
                    continue
                engine = AutoTuneEngine(AutoTuneConfig(
                    enabled=True, min_reliability=minimum, min_hold_seconds=120, min_reliability_delta=50,
                ))
                candidate = make_candidate("OK1ABC", reliability)
                decision = engine.decide([candidate], current=None, now=1000)
                if offset is not None and offset >= 0:
                    self.assertEqual(decision.action, "TUNE")
                    self.assertIs(decision.candidate, candidate)
                else:
                    self.assertEqual(decision.action, "NONE")
                    reason = "nemá známou Reliability" if offset is None else f"minimální Reliability {minimum} %"
                    self.assertIn(reason, decision.reason)

    def test_settings_matrix_applies_each_gate_at_its_boundary(self):
        now = 1000
        current = RigState(14_195_000, "SSB", now, "W1AW", reliability_pct=50)
        for enabled, hold, minimum, delta, seconds in product(
            (False, True), (False, True), (0, 50, 60, 90, 100), (0, 5, 8, 50), (0, 120),
        ):
            engine = AutoTuneEngine(AutoTuneConfig(
                enabled=enabled, hold=hold, min_reliability=minimum,
                min_reliability_delta=delta, min_hold_seconds=seconds,
            ))
            for elapsed, reliability in product(
                (0, 119.9, 120), (None, 0, 49, 50, 54, 55, 57, 58, 59, 60, 89, 90, 99, 100),
            ):
                with self.subTest(
                    enabled=enabled, hold=hold, minimum=minimum, delta=delta,
                    seconds=seconds, elapsed=elapsed, reliability=reliability,
                ):
                    competitor = replace(make_candidate("OK1ABC", reliability), last_seen=now)
                    decision = engine.decide([competitor], current, now=now + elapsed)
                    if hold:
                        reason = "HOLD režim je aktivní"
                    elif not enabled:
                        reason = "AUTO TUNE je vypnuté"
                    elif reliability is None:
                        reason = "nemá známou Reliability"
                    elif reliability < minimum:
                        reason = f"minimální Reliability {minimum} %"
                    elif elapsed < seconds:
                        reason = "minimální doba držení ještě neuplynula"
                    elif reliability - 50 < delta:
                        reason = f"rozdíl Reliability {reliability - 50} p. b."
                    else:
                        reason = None
                    if reason is None:
                        self.assertEqual(decision.action, "TUNE")
                        self.assertIs(decision.candidate, competitor)
                    else:
                        self.assertEqual(decision.action, "NONE")
                        self.assertIsNone(decision.candidate)
                        self.assertIn(reason, decision.reason)

    def test_delta_accepts_decimal_values_exactly_at_threshold(self):
        engine = AutoTuneEngine(AutoTuneConfig(
            enabled=True, min_reliability=0, min_reliability_delta=8, min_hold_seconds=0,
        ))
        current = RigState(14_195_000, "SSB", 1000, "W1AW", reliability_pct=60.1)
        decision = engine.decide([make_candidate("OK1ABC", 68.1)], current, now=1000)
        self.assertEqual(decision.action, "TUNE")

    def test_disabled_returns_none(self):
        cfg = AutoTuneConfig(enabled=False)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        decision = engine.decide([make_candidate("OK1ABC", 90)], current=None)
        self.assertEqual(decision.action, "NONE")

    def test_hold_returns_none_even_with_great_candidate(self):
        cfg = AutoTuneConfig(enabled=True, hold=True)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        decision = engine.decide([make_candidate("OK1ABC", 95)], current=None)
        self.assertEqual(decision.action, "NONE")
        self.assertIn("HOLD", decision.reason)

    def test_hold_blocks_until_min_hold_seconds_elapses_since_current_tuned_at(self):
        """Po ručním NALADIT (které nastaví HOLD a vypne AUTO TUNE, viz
        app_state.manual_tune) AUTO TUNE nikdy nenaskočí zpátky samo --
        HOLD zůstává aktivní bez ohledu na ``min_hold_seconds``, dokud ho
        operátor výslovně neuvolní."""
        cfg = AutoTuneConfig(enabled=False, hold=True, min_hold_seconds=120, min_reliability_delta=0)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(freq_hz=14_195_000, mode="SSB", tuned_at=now - 60, callsign="W1AW")

        decision = engine.decide([make_candidate("OK1ABC", 95)], current=current, now=now)

        self.assertEqual(decision.action, "NONE")
        self.assertTrue(cfg.hold)
        self.assertFalse(cfg.enabled)

    def test_hold_does_not_auto_expire_after_min_hold_seconds(self):
        """Regrese pro opravený bug: Station Agent se po ručním naladění
        nebo po zapnutí HOLD časem sám nevrací do AUTO TUNE. I dlouho po
        uplynutí ``min_hold_seconds`` od posledního naladění zůstávají HOLD
        aktivní a AUTO TUNE vypnuté, dokud je operátor výslovně nezmění."""
        cfg = AutoTuneConfig(enabled=True, hold=True, min_hold_seconds=120, min_reliability_delta=0)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(freq_hz=14_195_000, mode="SSB", tuned_at=now - 3600, callsign="W1AW")

        decision = engine.decide([make_candidate("OK1ABC", 95)], current=current, now=now)

        self.assertEqual(decision.action, "NONE")
        self.assertIn("HOLD", decision.reason)
        self.assertTrue(cfg.hold)
        self.assertTrue(cfg.enabled)

    def test_hold_without_current_station_never_auto_enables_autotune(self):
        """Bez current (rig ještě na nic naladěný) HOLD zůstává aktivní a
        AUTO TUNE vypnuté -- žádný automatický mechanismus je nesmí
        přepnout."""
        cfg = AutoTuneConfig(enabled=False, hold=True, min_hold_seconds=120)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        decision = engine.decide([make_candidate("OK1ABC", 95)], current=None)
        self.assertEqual(decision.action, "NONE")
        self.assertTrue(cfg.hold)
        self.assertFalse(cfg.enabled)

    def test_no_eligible_candidate(self):
        cfg = AutoTuneConfig(enabled=True, hold=False)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 80
        decision = engine.decide([make_candidate("OK1ABC", 75)], current=None)
        self.assertEqual(decision.action, "NONE")
        self.assertIn("minimální Reliability 80 %", decision.reason)

    def test_unknown_reliability_never_tunes_even_at_zero_threshold(self):
        engine = AutoTuneEngine(AutoTuneConfig(enabled=True, min_reliability=0))
        decision = engine.decide([make_candidate("OK1ABC", None)], current=None)
        self.assertEqual(decision.action, "NONE")

    def test_reliability_first_then_newest(self):
        engine = AutoTuneEngine(AutoTuneConfig(enabled=True, min_reliability=50))
        newest = make_candidate("W1AW", 70)
        older = replace(newest, callsign="OK1ABC", last_seen=newest.last_seen - 1)
        newer_but_weaker = replace(newest, callsign="JA1XYZ", last_seen=newest.last_seen + 1, reliability_pct=69)
        decision = engine.decide([older, newer_but_weaker, newest], current=None)
        self.assertIs(decision.candidate, newest)

    def test_tunes_when_no_current_station(self):
        cfg = AutoTuneConfig(enabled=True, hold=False)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        best = make_candidate("OK1ABC", 90)
        decision = engine.decide([make_candidate("W1AW", 60), best], current=None)
        self.assertEqual(decision.action, "TUNE")
        self.assertEqual(decision.candidate.callsign, "OK1ABC")

    def test_same_station_returns_none(self):
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=0, min_reliability_delta=0)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(freq_hz=14_195_000, mode="SSB", tuned_at=now, callsign="OK1ABC")
        decision = engine.decide([make_candidate("OK1ABC", 90)], current=current, now=now)
        self.assertEqual(decision.action, "NONE")

    def test_min_hold_time_blocks_switch(self):
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=300, min_reliability_delta=0)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(freq_hz=14_195_000, mode="SSB", tuned_at=now - 60, callsign="W1AW")
        decision = engine.decide([make_candidate("OK1ABC", 95)], current=current, now=now)
        self.assertEqual(decision.action, "NONE")
        self.assertIn("doba držení", decision.reason)

    def test_insufficient_reliability_delta_blocks_switch(self):
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=0, min_reliability_delta=20)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(
            freq_hz=14_195_000, mode="SSB", tuned_at=now - 600,
            callsign="W1AW", reliability_pct=75,
        )
        decision = engine.decide([make_candidate("OK1ABC", 88)], current=current, now=now)
        self.assertEqual(decision.action, "NONE")
        self.assertIn("rozdíl Reliability 13 p. b.", decision.reason)

    def test_disallowed_mode_and_band_candidate_never_selected_even_with_higher_reliability(self):
        """Regrese pro bug z praktického GUI testu: CW vypnuté, 40m vypnuté,
        ale kandidát ZS6DEF 7.030 MHz CW s vyšším Reliability stejně vyhrál a
        AUTO TUNE ho naladil. AUTO TUNE musí vybrat nejlepšího POVOLENÉHO
        kandidáta, ne kandidáta s absolutně nejvyšším Reliability."""
        cfg = AutoTuneConfig(enabled=True, hold=False)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        forbidden = make_candidate("ZS6DEF", 95, band="40m", mode="CW")
        best_allowed = make_candidate("OK1ABC", 80, band="20m", mode="SSB")
        worse_allowed = make_candidate("W1AW", 60, band="15m", mode="FT8")

        decision = engine.decide(
            [forbidden, best_allowed, worse_allowed],
            current=None,
            allowed_bands={"20m", "17m", "15m", "12m", "10m"},  # bez 40m
            allowed_modes={"SSB", "FT8", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"},  # bez CW
        )

        self.assertEqual(decision.action, "TUNE")
        self.assertEqual(decision.candidate.callsign, "OK1ABC")
        self.assertNotEqual(decision.candidate.callsign, "ZS6DEF")

    def test_filter_change_keeps_hold_and_delta_gates(self):
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=300, min_reliability_delta=50)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        # Rig je právě teď naladěný na 7.030 MHz CW (40m) -- operátor to
        # před chvílí vypnul v GUI.
        current = RigState(
            freq_hz=7_030_000, mode="CW", tuned_at=now - 5,
            callsign="ZS6DEF", reliability_pct=94,
        )
        best_allowed = make_candidate("OK1ABC", 60, band="20m", mode="SSB")

        decision = engine.decide(
            [best_allowed],
            current=current,
            now=now,
            allowed_bands={"20m", "17m", "15m", "12m", "10m"},
            allowed_modes={"SSB", "FT8", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"},
        )

        self.assertEqual(decision.action, "NONE")
        self.assertIn("doba držení", decision.reason)
        decision = engine.decide(
            [best_allowed], current, now=now + 300, allowed_bands={"20m"}, allowed_modes={"SSB"}
        )
        self.assertEqual(decision.action, "NONE")
        self.assertIn("rozdíl Reliability", decision.reason)

    def test_filters_do_not_affect_decision_when_current_still_allowed(self):
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=300, min_reliability_delta=5)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(freq_hz=14_195_000, mode="SSB", tuned_at=now - 5, callsign="W1AW")
        best_allowed = make_candidate("OK1ABC", 90, band="20m", mode="SSB")

        decision = engine.decide(
            [best_allowed],
            current=current,
            now=now,
            allowed_bands={"20m"},
            allowed_modes={"SSB"},
        )

        self.assertEqual(decision.action, "NONE")
        self.assertIn("doba držení", decision.reason)

    def test_reliability_delta_at_threshold_after_hold_time_tunes(self):
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=100, min_reliability_delta=25)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        now = time.time()
        current = RigState(
            freq_hz=14_195_000, mode="SSB", tuned_at=now - 600,
            callsign="W1AW", reliability_pct=50,
        )
        decision = engine.decide([make_candidate("OK1ABC", 75)], current=current, now=now)
        self.assertEqual(decision.action, "TUNE")
        self.assertEqual(decision.candidate.callsign, "OK1ABC")


class ApplyDecisionTests(unittest.TestCase):
    def test_apply_tune_calls_rig_and_logs_db(self):
        rig = MockRig()
        db = Database(":memory:")
        cfg = AutoTuneConfig(enabled=True, hold=False, min_hold_seconds=0, min_reliability_delta=0)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        candidate = make_candidate("OK1ABC", 90, mode="FT8")
        decision = engine.decide([candidate], current=None)

        new_state = apply_decision(rig, decision, db)

        self.assertEqual(rig.get_frequency(), 14_195_000)
        self.assertEqual(rig.get_mode(), "FT8")
        self.assertEqual(new_state.callsign, "OK1ABC")
        self.assertEqual(new_state.reliability_pct, 90)
        history = db.autotune_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["callsign"], "OK1ABC")
        db.close()

    def test_apply_none_decision_does_nothing(self):
        rig = MockRig()
        cfg = AutoTuneConfig(enabled=False)
        engine = AutoTuneEngine(cfg)
        cfg.min_reliability = 50
        decision = engine.decide([make_candidate("OK1ABC", 90)], current=None)
        result = apply_decision(rig, decision)
        self.assertIsNone(result)
        self.assertEqual(rig.set_frequency_calls, [])

    def test_apply_tune_rejects_invalid_mode_frequency_combination_without_touching_rig(self):
        """Ochrana do hloubky (viz MODE_FREQUENCY_VALIDATION_RESEARCH.md bod 6):
        i kdyby se do TuneDecision dostal kandidát s neplatnou kombinací
        (freq_hz, mode) mimo běžnou cestu přes aggregator.build_candidates(),
        apply_decision ho nesmí poslat do riggu ani mu potichu změnit mód."""
        rig = MockRig()
        db = Database(":memory:")
        candidate = make_candidate("ZS6DEF", 90, band="40m", mode="SSB")
        candidate = replace(candidate, freq_hz=7_000_000)  # CW segment, SSB je zde neplatný
        decision = TuneDecision("TUNE", candidate, "test")

        with self.assertRaises(ValueError):
            apply_decision(rig, decision, db)

        self.assertEqual(rig.set_frequency_calls, [])
        self.assertEqual(rig.set_mode_calls, [])
        self.assertEqual(db.autotune_history(), [])
        db.close()


if __name__ == "__main__":
    unittest.main()
