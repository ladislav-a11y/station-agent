"""Přehled aktivity z časovaných spotů tabulky Log4OM2."""

from __future__ import annotations

import csv
import math
import os
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from station_agent.adapters.log4om_grid import GridSnapshot
from station_agent.bandplan import SUPPORTED_BANDS
from station_agent.config import BandOpeningConfig
from station_agent.models import Candidate


def load_continents(directory: Path) -> dict[str, str]:
    try:
        countries = ET.parse(directory / "country.xml")
        by_code = {}
        for country in countries.iter():
            if country.tag.rsplit("}", 1)[-1] != "Country":
                continue
            code = country.findtext("{*}Dxcc", "").strip()
            continent = country.findtext("{*}Continent", "").strip()
            if code.isascii() and code.isdecimal() and continent:
                by_code[int(code)] = continent
        with (directory / "arrl_dxcc.csv").open(encoding="utf-8-sig", newline="") as file:
            by_name = {}
            for row in csv.reader(file, delimiter=";"):
                if len(row) < 2:
                    continue
                code, name = row[0].strip(), row[1].strip().casefold()
                if code.isascii() and code.isdecimal() and name:
                    by_name[name] = by_code.get(int(code), "?")
            return by_name
    except (OSError, ValueError, LookupError, ET.ParseError, csv.Error):
        return {}


@dataclass(frozen=True)
class BandActivity:
    band: str
    state: str
    current: int
    previous: float
    continents: dict[str, int]


@dataclass(frozen=True)
class BandOpeningStatus:
    collecting_minutes: int | None
    bands: list[BandActivity]


class BandOpeningHistory:
    def __init__(self, config: BandOpeningConfig):
        self.config = config
        appdata = os.environ.get("APPDATA")
        self.continents = load_continents(Path(appdata) / "Log4OM2") if appdata else {}
        self._spots: dict[tuple[str, str, str, float], Candidate] = {}
        self._last_read: float | None = None
        self._started: float | None = None
        self._reading = False

    @property
    def _window_seconds(self) -> float:
        return self.config.window_minutes * 60

    @property
    def _history_seconds(self) -> float:
        return self._window_seconds * (1 + self.config.previous_windows)

    def _read_is_recent(self, now: float) -> bool:
        return (
            self._last_read is not None
            and 0 <= now - self._last_read <= self.config.max_read_gap_minutes * 60
        )

    def record(self, grid: GridSnapshot, now: float) -> None:
        cutoff = now - self._history_seconds
        self._spots = {key: spot for key, spot in self._spots.items() if spot.last_seen >= cutoff}
        self._reading = grid.status == "ok"
        if not self._reading:
            return
        if not self._read_is_recent(now):
            self._started = now
        self._last_read = now
        observed = grid.observed_candidates
        for spot in grid.candidates if observed is None else observed:
            if (cutoff <= spot.last_seen <= now and spot.reliability_pct is not None
                    and spot.reliability_pct >= self.config.min_reliability):
                self._spots[spot.band, spot.callsign, spot.mode, spot.last_seen] = spot

    def summarize(self, now: float, modes: Collection[str]) -> BandOpeningStatus:
        elapsed = 0.0
        recent = self._read_is_recent(now)
        if recent and self._last_read is not None and self._started is not None:
            elapsed = self._last_read - self._started
        ready = self._reading and recent and elapsed >= self._history_seconds
        collecting = None if ready else int(min(elapsed, self._history_seconds) // 60)

        # Každé okno počítá vlastní unikátní značky. Pro kontinent použijeme
        # nejnovější vyhovující spot značky v aktuálním okně.
        current: dict[tuple[str, str], Candidate] = {}
        previous: list[set[tuple[str, str]]] = [set() for _ in range(self.config.previous_windows)]
        window = self._window_seconds
        for spot in self._spots.values():
            age = now - spot.last_seen
            if spot.mode not in modes or not 0 <= age <= self._history_seconds:
                continue
            key = spot.band, spot.callsign
            if age <= window:
                latest = current.get(key)
                if latest is None or spot.last_seen > latest.last_seen:
                    current[key] = spot
            else:
                previous[math.ceil(age / window) - 2].add(key)

        breakdown = {band: Counter() for band in SUPPORTED_BANDS}
        for (band, _), spot in current.items():
            continent = self.continents.get((spot.country or "").strip().casefold(), "?")
            breakdown[band][continent] += 1
        totals = Counter(band for stations in previous for band, _ in stations)
        bands = []
        for band, continents in breakdown.items():
            count = sum(continents.values())
            baseline = totals[band] / self.config.previous_windows
            bands.append(BandActivity(band, self._state(count, baseline, ready), count, baseline, dict(continents)))
        return BandOpeningStatus(collecting, bands)

    def _state(self, current: int, previous: float, ready: bool) -> str:
        cfg = self.config
        if ready:
            if (current >= cfg.min_open_stations and current >= cfg.opening_ratio * previous
                    and current - previous >= cfg.opening_delta):
                return "otevírá se"
            if previous >= cfg.min_closing_previous and current <= cfg.closing_ratio * previous:
                return "zavírá se"
        if current >= cfg.min_open_stations:
            return "otevřené"
        return "slabé" if current else "zavřené"
