"""Hourly, evidence-backed propagation context from public space-weather APIs."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException

logger = logging.getLogger(__name__)

DEFAULT_KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
DEFAULT_SFI_URL = "https://services.swpc.noaa.gov/json/f107_cm_flux.json"
SOLAR_WIND_SPEED_URL = "https://services.swpc.noaa.gov/products/summary/solar-wind-speed.json"


@dataclass(frozen=True)
class PropagationContext:
    kp: float | None
    solar_flux: float | None
    observed_at: float
    source: str
    solar_wind_speed_km_s: float | None = None

    @property
    def age_seconds(self) -> float:
        return max(0.0, time.time() - self.observed_at)


def _latest_numeric(rows: list, key: str | tuple[str, ...]) -> float | None:
    """Read the newest value from dict rows or NOAA's header + array format."""
    keys = (key,) if isinstance(key, str) else key
    if rows and isinstance(rows[0], list):
        header = [str(value).strip().lower() for value in rows[0]]
        wanted = {candidate.lower() for candidate in keys}
        indexes = [index for index, name in enumerate(header) if name in wanted]
        for row in reversed(rows[1:]):
            if not isinstance(row, list):
                continue
            for index in indexes:
                if index < len(row):
                    try:
                        return float(row[index])
                    except (TypeError, ValueError):
                        pass
        return None
    dict_rows = [row for row in rows if isinstance(row, dict)]
    if dict_rows and any("time_tag" in row for row in dict_rows):
        dict_rows.sort(key=lambda row: str(row.get("time_tag", "")))
    for row in reversed(dict_rows):
        normalized_row = {str(name).strip().lower(): value for name, value in row.items()}
        for candidate in (name.lower() for name in keys):
            try:
                return float(normalized_row[candidate])
            except (KeyError, TypeError, ValueError):
                continue
    return None


def fetch_noaa_context(
    kp_url: str = DEFAULT_KP_URL,
    sfi_url: str = DEFAULT_SFI_URL,
    timeout_s: float = 15.0,
    now: float | None = None,
) -> PropagationContext:
    """Fetch required Kp and SFI and optional solar wind speed."""
    def load(url: str) -> list | dict:
        request = urllib.request.Request(url, headers={"User-Agent": "station-agent/1.0"})
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return json.loads(response.read().decode("utf-8"))

    kp_rows = load(kp_url)
    sfi_rows = load(sfi_url)
    kp = _latest_numeric(kp_rows, ("kp_index", "kp"))
    sfi = _latest_numeric(sfi_rows, ("f10.7", "flux", "adjusted_flux", "solar_flux"))
    if kp is None or sfi is None:
        raise ValueError("NOAA response neobsahuje číselné Kp a SFI")

    wind_speed = None
    try:
        wind_rows = load(SOLAR_WIND_SPEED_URL)
        if isinstance(wind_rows, dict):
            wind_rows = [wind_rows]
        if isinstance(wind_rows, list):
            speed = _latest_numeric(wind_rows, ("proton_speed", "WindSpeed"))
            if speed is not None and math.isfinite(speed) and speed >= 0:
                wind_speed = speed
    except (OSError, HTTPException, ValueError, OverflowError) as exc:
        logger.warning("NOAA solar wind speed unavailable: %s", exc)

    observed_at = time.time() if now is None else now
    return PropagationContext(
        kp=kp, solar_flux=sfi, observed_at=observed_at, source="NOAA SWPC",
        solar_wind_speed_km_s=wind_speed,
    )


class PropagationService:
    """Thread-safe hourly cache for the space-weather display."""

    def __init__(self, refresh_seconds: float = 3600.0,
                 fetcher=fetch_noaa_context, kp_url: str = DEFAULT_KP_URL,
                 sfi_url: str = DEFAULT_SFI_URL):
        self.refresh_seconds = refresh_seconds
        self.fetcher = fetcher
        self.kp_url = kp_url
        self.sfi_url = sfi_url
        self._context: PropagationContext | None = None
        self._last_attempt_at: float | None = None
        self._last_error: str | None = None
        self._lock = threading.Lock()

    def refresh_if_due(self, now: float | None = None) -> PropagationContext | None:
        now = time.time() if now is None else now
        with self._lock:
            if self._last_attempt_at is not None and now - self._last_attempt_at < self.refresh_seconds:
                return self._context
            self._last_attempt_at = now
        try:
            context = self.fetcher(kp_url=self.kp_url, sfi_url=self.sfi_url, now=now)
            error = None
        except Exception as exc:
            context = None
            error = f"{type(exc).__name__}: {exc}"
            logger.warning("Propagační data NOAA se nepodařilo načíst: %s", exc)
        with self._lock:
            self._context = context
            self._last_error = error
        return context

    @property
    def context(self) -> PropagationContext | None:
        with self._lock:
            return self._context

    @property
    def verified(self) -> bool:
        with self._lock:
            return self._context is not None and self._last_error is None

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error
