"""Převod běhových modelů na JSON pro web."""

from __future__ import annotations

from station_agent.autotune import TuneDecision
from station_agent.bearing import rotator_bearing_deg
from station_agent.models import Candidate, RigState


def candidate_to_dict(candidate: Candidate) -> dict:
    bearing = candidate.bearing_deg
    return {
        "callsign": candidate.callsign,
        "freq_hz": candidate.freq_hz,
        "freq_mhz": candidate.freq_hz / 1_000_000,
        "mode": candidate.mode,
        "mode_corrected": candidate.mode_corrected,
        "band": candidate.band,
        "country": candidate.country,
        "age_seconds": round(candidate.age_seconds, 1),
        "last_seen": candidate.last_seen,
        "reliability_pct": candidate.reliability_pct,
        "bearing_deg": bearing,
        "rotator_bearing_deg": round(rotator_bearing_deg(bearing), 1) if bearing is not None else None,
        "reporter": candidate.reporter,
        "note": candidate.note,
    }


def rig_state_to_dict(state: RigState | None) -> dict | None:
    if state is None:
        return None
    bearing = state.bearing_deg
    return {
        "freq_hz": state.freq_hz,
        "mode": state.mode,
        "callsign": state.callsign,
        "tuned_at": state.tuned_at,
        "country": state.country,
        "bearing_deg": bearing,
        "rotator_bearing_deg": rotator_bearing_deg(bearing) if bearing is not None else None,
    }


def decision_to_dict(decision: TuneDecision | None) -> dict | None:
    if decision is None:
        return None
    return {
        "action": decision.action,
        "reason": decision.reason,
        "candidate_callsign": decision.candidate.callsign if decision.candidate else None,
    }
