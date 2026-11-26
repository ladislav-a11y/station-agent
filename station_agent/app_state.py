"""Sdílený běhový stav aplikace -- drátuje config, DB, adaptéry, rig a
AUTO TUNE dohromady. Používá ho jak CLI/polling smyčka, tak web GUI.
"""

from __future__ import annotations

from collections.abc import Sequence

import logging
import sqlite3
import threading
import time

from station_agent.adapters.log4om_grid import GridSnapshot, Log4OMGridSource
from station_agent.autotune import AutoTuneEngine, TuneDecision, apply_decision
from station_agent.config import AppConfig
from station_agent.db import Database
from station_agent.log4om import Log4OMBridge
from station_agent.log4om_lookup import (
    Log4OMQSOChecker,
    QSOVerificationResult,
    QSOVerificationStatus,
)
from station_agent.models import Candidate, RigState
from station_agent.propagation import PropagationService
from station_agent.rig.base import RigControl
from station_agent.rig.rigctld import RigctldError

logger = logging.getLogger(__name__)


class AppState:
    def __init__(
        self,
        config: AppConfig,
        db: Database,
        rig: RigControl,
        source: Log4OMGridSource,
        log4om_bridge: Log4OMBridge | None = None,
        log4om_checker: Log4OMQSOChecker | None = None,
    ):
        self.config = config
        self.db = db
        self.rig = rig
        self.source = source
        self.grid = GridSnapshot()
        self.log4om_bridge = log4om_bridge
        self.log4om_checker = log4om_checker
        # Konfigurace zpřístupňuje read-only zdroj; operátor může jeho použití
        # pro seznam kandidátů kdykoli vypnout v GUI. Oddělený runtime stav je
        # důležitý: vypnutý filtr nesmí databázi ani zkusit otevřít.
        self.log4om_filter_enabled = log4om_checker is not None
        self.log4om_verification: QSOVerificationResult | None = None
        self.propagation = PropagationService(
            refresh_seconds=config.propagation.refresh_seconds,
            kp_url=config.propagation.kp_url, sfi_url=config.propagation.sfi_url,
        ) if config.propagation.enabled else None
        self.autotune_engine = AutoTuneEngine(config.autotune)
        self.current_rig_state: RigState | None = None
        self.latest_candidates: list[Candidate] = []
        self.last_decision: TuneDecision | None = None
        self.lock = threading.RLock()

    def refresh_candidates(self, now: float | None = None) -> list[Candidate]:
        # Windows UI Automation může čekat až 20 s. Během čtení může GUI
        # dál zobrazovat poslední zveřejněný snapshot a ovládat HOLD.
        grid = self.source.fetch()
        now = time.time() if now is None else now
        with self.lock:
            self.grid = grid
            fresh = self._fresh_candidates(grid.candidates, now)
            self._sync_current_reliability(fresh)
            return self.apply_candidate_filters(now)

    def _fresh_candidates(self, candidates: Sequence[Candidate], now: float) -> list[Candidate]:
        cutoff = now - self.config.spot_max_age_minutes * 60
        return [candidate for candidate in candidates if candidate.last_seen >= cutoff]

    def visible_candidates(self, now: float | None = None) -> list[Candidate]:
        now = time.time() if now is None else now
        with self.lock:
            return self._fresh_candidates(self.latest_candidates, now)

    def apply_candidate_filters(self, now: float | None = None) -> list[Candidate]:
        now = time.time() if now is None else now
        with self.lock:
            candidates = [
                c for c in self._fresh_candidates(self.grid.candidates, now)
                if c.band in self.config.bands and c.mode in self.config.modes
            ]
            candidates.sort(
                key=lambda c: (
                    c.reliability_pct if c.reliability_pct is not None else -1, c.last_seen
                ),
                reverse=True,
            )
            self.latest_candidates = []
            self.latest_candidates = self._filter_log4om_candidates(candidates)
            return self.latest_candidates

    def _sync_current_reliability(self, candidates: list[Candidate]) -> None:
        state = self.current_rig_state
        if state is None or state.callsign is None:
            return
        for candidate in candidates:
            if (candidate.callsign, candidate.freq_hz, candidate.mode) == (
                state.callsign, state.freq_hz, state.mode
            ):
                state.reliability_pct = candidate.reliability_pct
                break

    def _filter_log4om_candidates(self, candidates: list[Candidate]) -> list[Candidate]:
        """Odstraní pouze přesné, ověřené shody z externí historie.

        Chyba externí databáze nesmí být zaměněna za ověřenou absenci. V tom
        případě kandidáty ponecháme a uložíme pouze diagnostický stav pro GUI;
        automatické ladění pokračuje se svými původními pravidly.
        """
        checker = self.log4om_checker
        if checker is None or not self.log4om_filter_enabled:
            self.log4om_verification = None
            return candidates

        if not candidates:
            self.log4om_verification = checker.check("", "", 0)
            return candidates

        usable: list[Candidate] = []
        last_verified: QSOVerificationResult | None = None
        for candidate in candidates:
            result = checker.check(candidate.callsign, candidate.mode, candidate.freq_hz)
            if not result.verified:
                # Výsledek filtru je atomický: při jediné chybě nelze vědět,
                # zda dříve kontrolované shody reprezentují konzistentní
                # snapshot. Proto se vrátí úplný původní seznam.
                self.log4om_verification = result
                return candidates
            last_verified = result
            if result.status is not QSOVerificationStatus.MATCH:
                usable.append(candidate)

        self.log4om_verification = last_verified
        return usable

    def run_autotune_cycle(self, now: float | None = None) -> TuneDecision:
        now = time.time() if now is None else now
        with self.lock:
            # Lookup je doplňkový filtr duplicit. Jeho nedostupnost se zobrazí
            # operátorovi, ale nesmí vyřadit jinak funkční cestu AUTO TUNE.
            # Všechny původní bezpečnostní brány AutoTuneEngine zůstávají.
            decision = self.autotune_engine.decide(
                self.visible_candidates(now),
                self.current_rig_state,
                now=now,
                allowed_bands=set(self.config.bands),
                allowed_modes=set(self.config.modes),
            )
            if decision.action == "TUNE":
                new_state = apply_decision(self.rig, decision, self.db)
                if new_state is not None:
                    self.current_rig_state = new_state
            self.last_decision = decision
            return decision

    def manual_tune(self, callsign: str, freq_hz: int, mode: str) -> TuneDecision:
        """Ruční naladění vybraného kandidáta (tlačítko NALADIT v GUI).

        Kandidát musí přesně odpovídat (callsign, freq_hz, mode) položce
        aktuálně v ``latest_candidates`` -- to zajišťuje, že se nikdy
        nenaladí na kandidáta, který mezitím zmizel ze seznamu (např. kvůli
        expiraci spotu nebo změně filtrů), i kdyby GUI poslalo zastaralý
        výběr. Volá stejnou ``apply_decision`` cestu jako AUTO TUNE, takže
        prochází přes stejný Hamlib/rigctld klient. Úspěšné ladění zapne
        HOLD a zapíše se do historie v DB.
        """
        with self.lock:
            candidate = next(
                (
                    c
                    for c in self.visible_candidates()
                    if c.callsign == callsign and c.freq_hz == freq_hz and c.mode == mode
                ),
                None,
            )
            if candidate is None:
                decision = TuneDecision(
                    "NONE",
                    None,
                    f"kandidát {callsign} ({mode}, {freq_hz} Hz) není mezi aktuálně "
                    "zobrazenými kandidáty. Zkus naladit stanici z aktuální tabulky.",
                )
                self.last_decision = decision
                return decision

            decision = TuneDecision(
                "TUNE",
                candidate,
                f"ruční naladění tlačítkem NALADIT na {candidate.callsign} "
                f"({candidate.mode}, {candidate.freq_hz} Hz)",
            )
            try:
                new_state = apply_decision(self.rig, decision)
            except Exception as exc:
                reason = f"Naladění na {candidate.callsign} selhalo."
                if isinstance(exc, ValueError):
                    reason += f" {exc}"
                self.last_decision = TuneDecision("ERROR", candidate, reason)
                raise
            self.current_rig_state = new_state
            cfg = self.autotune_engine.cfg
            cfg.enabled = False
            cfg.hold = True
            self.last_decision = decision
            try:
                self.db.save_autotune_preferences(
                    cfg.enabled, cfg.hold, cfg.min_hold_seconds, cfg.min_reliability_delta,
                    cfg.min_reliability,
                )
                self.db.log_autotune(candidate.callsign, candidate.freq_hz, candidate.mode, decision.reason)
            except sqlite3.Error:
                logger.exception("Ruční naladění proběhlo, zápis do databáze selhal")
            return decision

    def sync_rig_state_from_hardware(self) -> None:
        """Načte aktuální frekvenci/mód z riggu (např. při startu), aby
        AUTO TUNE znal skutečný stav i mimo vlastní historii ladění."""
        with self.lock:
            status = self.rig.get_status()
            if self.current_rig_state is None:
                self.current_rig_state = status


class PollingLoop:
    """Periodicky volá refresh_candidates() + run_autotune_cycle() na pozadí."""

    def __init__(self, app_state: AppState, interval_seconds: float = 10.0):
        self.app_state = app_state
        self.interval_seconds = interval_seconds
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.app_state.refresh_candidates()
                if not self._stop_event.is_set():
                    self.app_state.run_autotune_cycle()
            except RigctldError as exc:
                # Přerušené TCP spojení k rigctld (např. ConnectionResetError
                # WinError 10054, když OS/rigctld mezitím zavře socket) je
                # očekávaná, přechodná situace -- RigctldClient._command už
                # při ní zahodil mrtvý socket, takže příští cyklus si sám
                # znovu naváže spojení (viz rig/rigctld.py). Nejde tedy
                # o neočekávanou chybu aplikace: stačí stručné varování bez
                # celého tracebacku, aby to nezahlcovalo log stejně jako
                # ostatní benigní odpojení (viz web/server.py
                # _is_benign_disconnect).
                logger.warning("Spojení s rigctld přerušeno, zkusím znovu příští cyklus: %s", exc)
            except Exception:
                logger.exception("Chyba v polling smyčce")
            self._stop_event.wait(max(0, self.interval_seconds - (time.monotonic() - started)))

    def _run_propagation(self, propagation: PropagationService) -> None:
        while not self._stop_event.is_set():
            propagation.refresh_if_due()
            self._stop_event.wait(propagation.refresh_seconds)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="station-agent-poll", daemon=True)
        self._thread.start()
        if self.app_state.propagation is not None:
            threading.Thread(
                target=self._run_propagation,
                args=(self.app_state.propagation,),
                name="station-agent-noaa",
                daemon=True,
            ).start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join()
            self._thread = None
