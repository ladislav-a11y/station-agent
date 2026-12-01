"""Jeden řádek clusteru Log4OM2 a aktuální stav přijímače."""

from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Candidate:
    callsign: str
    freq_hz: int
    mode: str
    band: str
    last_seen: float
    country: str | None = None
    reliability_pct: float | None = None
    bearing_deg: float | None = None
    reporter: str = ""
    note: str = ""
    sideband: str | None = None
    mode_corrected: bool = False

    @property
    def age_seconds(self) -> float:
        return max(0.0, time.time() - self.last_seen)


@dataclass
class RigState:
    freq_hz: int
    mode: str
    tuned_at: float
    callsign: str | None = None
    country: str | None = None
    bearing_deg: float | None = None
    reliability_pct: float | None = None
