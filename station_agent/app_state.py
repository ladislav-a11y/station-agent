"""Sdílený běhový stav aplikace -- drátuje config, DB, adaptéry, rig a
AUTO TUNE dohromady. Používá ho jak CLI/polling smyčka, tak web GUI.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from dataclasses import replace

from station_agent.adapters.log4om_grid import READ_PAUSED, GridSnapshot, Log4OMGridSource
from station_agent.autotune import AutoTuneEngine, TuneDecision, apply_decision
from station_agent.band_opening import BandOpeningHistory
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
        self.band_opening = BandOpeningHistory(config.band_opening)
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
        self._protect_log4om_entry_hold = False
        self.lock = threading.RLock()

    def refresh_candidates(self, now: float | None = None) -> list[Candidate]:
        # Windows UI Automation může čekat až 20 s. Během čtení může GUI
        # dál zobrazovat poslední zveřejněný snapshot a ovládat HOLD.
        try:
            grid = self.source.fetch()
        except Exception:
            logger.exception("Čtení tabulky clusteru Log4OM2 selhalo")
            grid = GridSnapshot(status="error", error="Tabulku clusteru Log4OM2 nelze načíst.")
        now = time.time() if now is None else now
        with self.lock:
            self.band_opening.record(grid, now)
            if grid.status == "paused":
                if self.grid.status in ("ok", "paused"):
                    grid = replace(grid, candidates=self.grid.candidates, observed_candidates=self.grid.observed_candidates)
                self.grid = grid
                self._sync_current_reliability(self.current_cluster_candidate(now))
                self.latest_candidates = self._fresh_candidates(self.latest_candidates, now)
                return self.latest_candidates
            self.grid = grid
            if grid.entry:
                self._protect_log4om_entry_hold = True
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
            self._sync_current_reliability(self.current_cluster_candidate(now))
            if self.grid.status not in ("ok", "paused"):
                self.latest_candidates = []
                self.log4om_verification = None
                return self.latest_candidates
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

    def current_cluster_candidate(self, now: float) -> Candidate | None:
        """Najde přesný čerstvý spot před použitím filtrů seznamu."""
        state = self.current_rig_state
        if self.grid.status not in ("ok", "paused") or state is None or state.callsign is None:
            return None
        observed = self.grid.observed_candidates
        candidates = self.grid.candidates if observed is None else observed
        return max(
            (c for c in self._fresh_candidates(candidates, now)
             if (c.callsign, c.freq_hz, c.mode) == (state.callsign, state.freq_hz, state.mode)),
            key=lambda c: c.last_seen,
            default=None,
        )

    def _sync_current_reliability(self, candidate: Candidate | None) -> None:
        if self.current_rig_state is not None:
            self.current_rig_state.reliability_pct = candidate.reliability_pct if candidate else None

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

    def evaluate_autotune(self, now: float) -> TuneDecision:
        """Stejné rozhodnutí pro polling i aktuální důvod ve webu, bez ladění."""
        with self.lock:
            if self.grid.status == "paused":
                return TuneDecision("NONE", None, READ_PAUSED)
            if self.grid.entry:
                return TuneDecision("NONE", None, f"v Log4OM2 máš rozepsané spojení s {self.grid.entry}")
            candidates = self.visible_candidates(now)
            current_spot = self.current_cluster_candidate(now)
            current = self.current_rig_state
            if current is not None:
                current = replace(current, reliability_pct=current_spot.reliability_pct if current_spot else None)
            unavailable = None
            if self.grid.status == "error":
                unavailable = self.grid.error or "Tabulku clusteru Log4OM2 nelze načíst."
            elif self.grid.status != "ok":
                unavailable = "Čekám na načtení tabulky clusteru Log4OM2."
            empty_reason = "tabulka clusteru Log4OM2 je prázdná"
            if not candidates and self.grid.candidates:
                fresh = self._fresh_candidates(self.grid.candidates, now)
                if not fresh:
                    empty_reason = "v tabulce clusteru nejsou žádné čerstvé spoty"
                elif not any(c.band in self.config.bands and c.mode in self.config.modes for c in fresh):
                    empty_reason = "žádný kandidát neodpovídá vybranému pásmu a módu"
                elif self.log4om_filter_enabled:
                    empty_reason = "všechny kandidáty skryl filtr potvrzených QSO"
                else:
                    empty_reason = "v seznamu nejsou žádné aktuální kandidáty"
            current_spot_missing = current is not None and current.callsign is not None and current_spot is None
            if current_spot_missing and self._protect_log4om_entry_hold:
                # Po rozepsaném QSO nesmí chybějící spot zkrátit držení od posledního naladění.
                current_spot_missing = now - current.tuned_at >= self.autotune_engine.cfg.min_hold_seconds
            return self.autotune_engine.decide(
                candidates,
                current,
                now=now,
                allowed_bands=set(self.config.bands),
                allowed_modes=set(self.config.modes),
                unavailable_reason=unavailable,
                empty_reason=empty_reason,
                current_spot_missing=current_spot_missing,
            )

    def _record_tune_error(self, candidate: Candidate, reason: str) -> None:
        self.last_decision = TuneDecision("ERROR", candidate, reason)
        # Nastavení frekvence mohlo uspět před selháním nastavení módu.
        previous = self.current_rig_state
        try:
            actual = self.rig.get_status()
        except Exception:
            self.current_rig_state = None
            return
        if previous is None or (actual.freq_hz, actual.mode) != (previous.freq_hz, previous.mode):
            self.current_rig_state = actual

    def run_autotune_cycle(self, now: float | None = None) -> TuneDecision:
        with self.lock:
            evaluated_at = time.time() if now is None else now
            self._sync_current_reliability(self.current_cluster_candidate(evaluated_at))
            decision = self.evaluate_autotune(evaluated_at)
            if decision.action == "TUNE" and decision.candidate is not None:
                candidate = decision.candidate
                try:
                    self.current_rig_state = apply_decision(self.rig, decision, now=now)
                    self._protect_log4om_entry_hold = False
                except Exception:
                    self._record_tune_error(candidate, f"AUTO TUNE: naladění na {candidate.callsign} selhalo.")
                    raise
                try:
                    self.db.log_autotune(candidate.callsign, candidate.freq_hz, candidate.mode, decision.reason)
                except sqlite3.Error:
                    logger.exception("Automatické naladění proběhlo, zápis do databáze selhal")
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
                if isinstance(exc, ValueError):
                    self.last_decision = TuneDecision("ERROR", candidate, reason)
                else:
                    self._record_tune_error(candidate, reason)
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
