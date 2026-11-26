"""Převod interních dataclass modelů na JSON-serializovatelné slovníky pro GUI."""

from __future__ import annotations

from station_agent.autotune import TuneDecision
from station_agent.bandplan import freq_to_band
from station_agent.bearing import rotator_bearing_deg
from station_agent.models import Candidate, RigState
from station_agent.scoring import is_reliable_spot


def candidate_to_dict(candidate: Candidate) -> dict:
    return {
        "callsign": candidate.callsign,
        "freq_hz": candidate.freq_hz,
        "freq_mhz": round(candidate.freq_hz / 1_000_000, 6),
        "mode": candidate.mode,
        "band": candidate.band,
        "country": candidate.country,
        "dxcc": (
            {
                "name": candidate.dxcc.name,
                "country": candidate.dxcc.name,
                "prefix": candidate.dxcc.prefix,
                "continent": candidate.dxcc.continent,
                "cq_zone": candidate.dxcc.cq_zone,
            }
            if candidate.dxcc
            else None
        ),
        "age_seconds": round(candidate.age_seconds, 1),
        "last_seen": candidate.last_seen,
        "confirming_sources": sorted(candidate.confirming_sources),
        "spotters": sorted(candidate.spotters),
        "reliability_pct": candidate.reliability_pct,
        "best_snr_db": candidate.best_snr_db,
        # Log4OM2-styl: reliabilita se odvozuje z počtu nezávislých
        # spotterů/potvrzení spotu (scoring.RELIABLE_SPOTTER_COUNT), ne z
        # identity DX cluster providera -- viz scoring.is_reliable_spot a
        # DX_PROVIDER_RELIABILITY_RESEARCH.md.
        "reliable": is_reliable_spot(candidate),
        "bearing_deg": (round(candidate.bearing_deg, 1) if candidate.bearing_deg is not None else None),
        "rotator_bearing_deg": (
            round(rotator_bearing_deg(candidate.bearing_deg), 1)
            if candidate.bearing_deg is not None
            else None
        ),
        "distance_km": (round(candidate.distance_km, 0) if candidate.distance_km is not None else None),
        "connection_potential": candidate.connection_potential,
        "score": (
            {
                "total": candidate.score.total,
                "reasons": [
                    {
                        "factor": r.factor,
                        "points": r.points,
                        "max_points": r.max_points,
                        "detail": r.detail,
                    }
                    for r in candidate.score.reasons
                ],
            }
            if candidate.score
            else None
        ),
    }


def rig_state_to_dict(state: RigState | None) -> dict | None:
    if state is None:
        return None
    return {
        "freq_hz": state.freq_hz,
        # Odvozené pásmo naladěné frekvence (None mimo amatérská pásma) --
        # GUI podle něj vybírá, pro které pásmo ukázat souhrn propagace,
        # aniž by duplikovalo bandplan na klientu.
        "band": freq_to_band(state.freq_hz),
        "mode": state.mode,
        "callsign": state.callsign,
        "tuned_at": state.tuned_at,
        "score": state.score,
        "country": state.country,
        "bearing_deg": state.bearing_deg,
        "rotator_bearing_deg": (
            rotator_bearing_deg(state.bearing_deg)
            if state.bearing_deg is not None
            else None
        ),
        "distance_km": state.distance_km,
    }


def decision_to_dict(decision: TuneDecision | None) -> dict | None:
    if decision is None:
        return None
    return {
        "action": decision.action,
        "reason": decision.reason,
        "candidate_callsign": decision.candidate.callsign if decision.candidate else None,
    }
