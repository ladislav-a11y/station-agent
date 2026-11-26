"""AUTO TUNE rozhodovací logika.

Volá výhradně ``RigControl.set_frequency`` / ``set_mode`` (viz
rig/base.py) -- žádná jiná akce nad rigem se z této logiky nikdy nevolá,
a už vůbec ne vysílání (rozhraní RigControl žádnou takovou metodu ani
nemá). Viz AGENTS.md pravidlo 1.

Pravidla (v tomto pořadí):
0. HOLD ani AUTO TUNE se nikdy nepřepínají samy -- ``min_hold_seconds`` u
   aktivního HOLD NENÍ časový limit, po kterém by HOLD vypršel. Jednou
   zapnutý HOLD (ruční NALADIT, viz app_state.manual_tune, nebo explicitní
   POST /api/autotune {"hold": true}) zůstává aktivní, dokud ho operátor
   výslovně neuvolní -- žádný automatický timer ani polling cyklus (viz
   PollingLoop.run_autotune_cycle) stav nesmí přepsat. Stejně tak AUTO TUNE
   se smí zapnout jen explicitní akcí operátora (POST /api/autotune
   {"enabled": true}), nikdy samo od sebe. Diagnostikovaný bug: engine dřív
   po uplynutí ``min_hold_seconds`` sám nastavoval ``cfg.hold = False`` a
   ``cfg.enabled = True``, takže se Station Agent po ručním naladění nebo
   po zapnutí HOLD časem sám vrátil do AUTO TUNE bez zásahu operátora.
1. Pokud AUTO TUNE není zapnuté -> NONE.
2. Pokud je aktivní HOLD -> NONE.
2b. Kandidáti mimo aktuálně aktivní ``allowed_bands``/``allowed_modes`` se
    zahodí -- toto filtrování dělá primárně aggregator (viz aggregator.py),
    ale engine ho vynucuje i sám (defense-in-depth), aby výběr AUTO TUNE
    nikdy nezávisel jen na tom, že mu volající předá už filtrovaný seznam.
3. Žádný kandidát se známou Reliability nedosahuje min_score -> NONE.
4. Rig není naladěn na nic konkrétního -> přeladit na nejlepšího kandidáta.
4b. Aktuální mód/pásmo riggu už neodpovídá aktivním filtrům (operátor je
    za běhu vypnul) -> přeladit na nejlepšího kandidáta bez ohledu na
    min_hold_seconds/min_score_delta -- AUTO TUNE nesmí zůstat na
    zakázaném módu/pásmu jen proto, že přeladění by "nestálo za to".
5. Nejlepší kandidát == aktuální stanice -> NONE.
6. Doba na aktuální stanici < min_hold_seconds -> NONE.
7. Zlepšení Reliability v procentních bodech < min_score_delta -> NONE.
8. Jinak -> TUNE na nejlepšího kandidáta.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from station_agent.bandplan import freq_to_band, validate_mode_frequency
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
    def __init__(self, cfg: AutoTuneConfig, min_score: int):
        self.cfg = cfg
        self.min_score = min_score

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
            if reliability is not None and reliability >= self.min_score:
                eligible.append((reliability, candidate))
        if not eligible:
            return TuneDecision(
                "NONE", None, f"žádný kandidát nedosahuje minimální Reliability {self.min_score} %"
            )
        best_reliability, best = max(
            eligible,
            key=lambda entry: (
                entry[0],
                entry[1].score.total if entry[1].score else -1,
                entry[1].last_seen,
            ),
        )

        if current is None or current.callsign is None:
            return TuneDecision(
                "TUNE",
                best,
                f"rig není naladěn na žádnou konkrétní stanici, ladím na {best.callsign} "
                f"(Reliability {best_reliability} %)",
            )

        current_band = freq_to_band(current.freq_hz)
        current_disallowed = (allowed_modes is not None and current.mode not in allowed_modes) or (
            allowed_bands is not None and current_band not in allowed_bands
        )
        if current_disallowed and best.callsign != current.callsign:
            return TuneDecision(
                "TUNE",
                best,
                f"aktuální stanice {current.callsign} ({current.mode}, {current_band}) už "
                f"neodpovídá aktivním filtrům módů/pásem, ladím na {best.callsign} "
                f"(Reliability {best_reliability} %)",
            )

        if best.callsign == current.callsign:
            return TuneDecision(
                "NONE", None, f"aktuální stanice {current.callsign} je již nejlepší kandidát "
                f"(Reliability {best_reliability} %)"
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
        if delta < self.cfg.min_score_delta:
            return TuneDecision(
                "NONE",
                None,
                f"rozdíl Reliability {delta} p. b. nedosahuje minima {self.cfg.min_score_delta:g} p. b.",
            )

        current_label = "?" if current_reliability is None else f"{current_reliability} %"
        return TuneDecision(
            "TUNE",
            best,
            f"přeladění na {best.callsign} (Reliability {best_reliability} %, aktuální {current_label})",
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

    # Ochrana do hloubky: aggregator.build_candidates() už neplatné
    # kombinace (freq_hz, mode) vyřazuje před sestavením kandidáta, ale
    # tohle je poslední místo před samotným voláním rig rozhraní, takže
    # kontrolu opakuje -- viz MODE_FREQUENCY_VALIDATION_RESEARCH.md bod 6.
    # Neplatnou kombinaci nikdy nezapisujeme do riggu ani jí sami neměníme
    # mód, jen ji zahodíme a nahlásíme jako chybu volajícímu.
    validation = validate_mode_frequency(candidate.freq_hz, candidate.mode)
    if not validation.valid:
        logger.error(
            "Kandidát %s (%s Hz, %s) odmítnut těsně před laděním: %s (%s)",
            candidate.callsign, candidate.freq_hz, candidate.mode,
            validation.reason, validation.rule_id or "bez pravidla",
        )
        raise ValueError(
            f"kandidát {candidate.callsign} ({candidate.freq_hz} Hz, {candidate.mode}) "
            f"neprošel kontrolou pásmového plánu: {validation.reason}"
        )

    rig.set_frequency(candidate.freq_hz)
    rig.set_mode(candidate.mode)

    score_total = candidate.score.total if candidate.score else None
    if db is not None:
        db.log_autotune(candidate.callsign, candidate.freq_hz, candidate.mode, score_total, decision.reason)

    return RigState(
        freq_hz=candidate.freq_hz,
        mode=candidate.mode,
        tuned_at=time.time(),
        callsign=candidate.callsign,
        score=score_total,
        country=candidate.country,
        bearing_deg=candidate.bearing_deg,
        distance_km=candidate.distance_km,
        reliability_pct=candidate.reliability_pct,
    )
