"""Výběr podle Reliability z Log4OM2 a ladění přijímače."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from station_agent.bandplan import ModeFrequencyValidation, validate_mode_frequency
from station_agent.config import AutoTuneConfig
from station_agent.db import Database
from station_agent.models import Candidate, RigState
from station_agent.rig.base import RigControl

logger = logging.getLogger(__name__)


@dataclass
class TuneDecision:
    action: str  # "NONE" | "TUNE"
    candidate: Candidate | None
    reason: str


class AutoTuneEngine:
    def __init__(self, cfg: AutoTuneConfig):
        self.cfg = cfg

    def decide(
        self,
        candidates: list[Candidate],
        current: RigState | None,
        now: float | None = None,
        allowed_bands: set[str] | None = None,
        allowed_modes: set[str] | None = None,
    ) -> TuneDecision:
        now = time.time() if now is None else now

        if not self.cfg.enabled:
            return TuneDecision("NONE", None, "AUTO TUNE je vypnuté")
        if self.cfg.hold:
            return TuneDecision("NONE", None, "HOLD režim je aktivní -- přeladění zablokováno")

        if allowed_modes is not None:
            candidates = [c for c in candidates if c.mode in allowed_modes]
        if allowed_bands is not None:
            candidates = [c for c in candidates if c.band in allowed_bands]

        eligible = []
        for candidate in candidates:
            reliability = candidate.reliability_pct
            if reliability is None or reliability < self.cfg.min_reliability:
                continue
            validation = _tuning_validation(candidate)
            if validation.valid and validation.band == candidate.band:
                eligible.append((reliability, candidate))
        if not eligible:
            return TuneDecision(
                "NONE", None, f"žádný kandidát vhodný k naladění s minimální Reliability {self.cfg.min_reliability} %"
            )
        best_reliability, best = max(
            eligible,
            key=lambda entry: (entry[0], entry[1].last_seen),
        )

        if current is None or current.callsign is None:
            return TuneDecision(
                "TUNE",
                best,
                f"rig není naladěn na žádnou konkrétní stanici, ladím na {best.callsign} "
                f"(Reliability {best_reliability:g} %)",
            )

        if (best.callsign, best.freq_hz, best.mode) == (
            current.callsign, current.freq_hz, current.mode
        ):
            return TuneDecision(
                "NONE", None, f"aktuální stanice {current.callsign} je již nejlepší kandidát "
                f"(Reliability {best_reliability:g} %)"
            )

        held_for = now - current.tuned_at
        if held_for < self.cfg.min_hold_seconds:
            return TuneDecision(
                "NONE",
                None,
                f"minimální doba držení ještě neuplynula "
                f"({held_for:.0f}s / {self.cfg.min_hold_seconds:.0f}s)",
            )

        current_reliability = current.reliability_pct
        delta = best_reliability - (current_reliability or 0)
        if delta < self.cfg.min_reliability_delta:
            return TuneDecision(
                "NONE",
                None,
                f"rozdíl Reliability {delta:g} p. b. nedosahuje minima {self.cfg.min_reliability_delta:g} p. b.",
            )

        current_label = "?" if current_reliability is None else f"{current_reliability:g} %"
        return TuneDecision(
            "TUNE",
            best,
            f"přeladění na {best.callsign} (Reliability {best_reliability:g} %, aktuální {current_label})",
        )


def _tuning_validation(candidate: Candidate) -> ModeFrequencyValidation:
    return validate_mode_frequency(
        candidate.freq_hz, candidate.mode, sideband=candidate.sideband
    )


def apply_decision(
    rig: RigControl, decision: TuneDecision, db: Database | None = None
) -> RigState | None:
    """Provede TUNE rozhodnutí (set_frequency + set_mode) a vrátí nový RigState.

    Pro NONE rozhodnutí nedělá nic a vrací None.
    """
    if decision.action != "TUNE" or decision.candidate is None:
        return None
    candidate = decision.candidate

    validation = _tuning_validation(candidate)
    if not validation.valid or validation.band != candidate.band:
        reason = validation.reason if not validation.valid else "pásmo z tabulky neodpovídá frekvenci"
        logger.error(
            "Kandidát %s (%s Hz, %s) odmítnut těsně před laděním: %s (%s)",
            candidate.callsign, candidate.freq_hz, candidate.mode,
            reason, validation.rule_id or "bez pravidla",
        )
        raise ValueError(
            f"kandidát {candidate.callsign} ({candidate.freq_hz} Hz, {candidate.mode}) "
            f"neprošel kontrolou pásmového plánu: {reason}"
        )

    rig.set_frequency(candidate.freq_hz)
    rig.set_mode(candidate.sideband if candidate.mode == "SSB" and candidate.sideband else candidate.mode)
    if db is not None:
        db.log_autotune(candidate.callsign, candidate.freq_hz, candidate.mode, decision.reason)

    return RigState(
        freq_hz=candidate.freq_hz,
        mode=candidate.mode,
        tuned_at=time.time(),
        callsign=candidate.callsign,
        country=candidate.country,
        bearing_deg=candidate.bearing_deg,
        reliability_pct=candidate.reliability_pct,
    )
