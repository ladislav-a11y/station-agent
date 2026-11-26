"""Čte tabulku clusteru z běžícího Log4OM2."""

from __future__ import annotations

import json
import logging
import math
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from station_agent.bandplan import freq_to_band, resolve_spot_mode
from station_agent.models import Candidate
from station_agent.modes import normalize_mode

logger = logging.getLogger(__name__)

READ_PAUSED = "Pracuješ v Log4OM2 – čtení je pozastavené"

_ERRORS = {
    "log4om_not_running": "Log4OM2 neběží.",
    "log4om_window_not_found": "Okno Log4OM2 není dostupné.",
    "cluster_grid_not_found": "Tabulka clusteru Log4OM2 není dostupná. Přepněte v Log4OM2 na Cluster (F8).",
    "log4om_starting": "Log4OM2 se spouští…",
    "log4om_not_installed": "Log4OM2 jsem na tomto počítači nenašel.",
}


@dataclass(frozen=True)
class GridSnapshot:
    candidates: tuple[Candidate, ...] = ()
    status: str = "pending"
    error: str | None = None
    # Sloučený seznam může vynechat starší řádek na jiné frekvenci.
    observed_candidates: tuple[Candidate, ...] | None = None
    entry: str = ""


def helper_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "station_agent" / "adapters" / "helpers" / "log4om_grid.ps1"
    return Path(__file__).resolve().parent / "helpers" / "log4om_grid.ps1"


def _number(text: str) -> float | None:
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _parse_row(row: dict) -> Candidate | None:
    def field(name: str) -> str:
        value = row.get(name)
        return str(value).strip() if value is not None else ""

    callsign = field("Callsign").upper()
    if not callsign:
        return None
    date, utc_time = field("Date"), field("Time").upper()
    if not re.fullmatch(r"[0-9]{12}Z", date + utc_time) or len(date) != 8:
        return None
    try:
        timestamp = datetime.strptime(date + utc_time, "%Y%m%d%H%MZ").replace(
            tzinfo=timezone.utc
        ).timestamp()
        hz = Decimal(field("Frequency").replace(",", ".")) * 1000
        if not hz.is_finite() or hz <= 0 or hz != hz.to_integral_value():
            return None
        freq_hz = int(hz)
    except (InvalidOperation, ValueError, OverflowError):
        return None
    band = freq_to_band(freq_hz)
    if band is None:
        return None

    spot_mode = field("Spot Mode").upper()
    emission = field("Emission Type").upper()
    reported = spot_mode or emission
    if spot_mode == "DIGITAL" and emission and normalize_mode(emission) not in {"SSB", "CW"}:
        reported = emission
    reported_mode = normalize_mode(reported) if reported else "UNKNOWN"
    modulation = field("Modulation Type").upper()
    sideband = next((value for value in (reported, modulation) if value in ("USB", "LSB")), None)
    mode = resolve_spot_mode(freq_hz, reported_mode, sideband=sideband)
    mode_corrected = bool(reported) and mode != reported_mode and (reported != "DIGITAL" or mode == "CW")

    reliability = _number(field("Reliability"))
    bearing = _number(field("SP"))
    return Candidate(
        callsign=callsign,
        freq_hz=freq_hz,
        mode=mode,
        band=band,
        last_seen=timestamp,
        country=field("Country") or None,
        reliability_pct=reliability if reliability is not None and 0 <= reliability <= 100 else None,
        bearing_deg=bearing if bearing is not None and 0 <= bearing <= 360 else None,
        reporter=field("Reporter"),
        note=field("Note"),
        sideband=sideband if mode == "SSB" else None,
        mode_corrected=mode_corrected,
    )


def parse_grid(payload: str) -> GridSnapshot:
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("Neplatná odpověď pomocného skriptu")
    if data.get("ok") is False:
        error = data.get("error")
        if error == "log4om_in_use":
            return GridSnapshot(status="paused")
        message = _ERRORS.get(error) if isinstance(error, str) else None
        return GridSnapshot(status="error", error=message or "Tabulku clusteru Log4OM2 nelze načíst.")
    if data.get("ok") is not True or not isinstance(data.get("rows"), list):
        raise ValueError("Odpověď pomocného skriptu neobsahuje řádky")

    entry = data.get("entry")
    entry = entry.strip() if isinstance(entry, str) else ""
    newest: dict[tuple[str, str, str], Candidate] = {}
    observed = []
    for row in data["rows"]:
        candidate = _parse_row(row) if isinstance(row, dict) else None
        if candidate is None:
            continue
        observed.append(candidate)
        key = candidate.callsign, candidate.band, candidate.mode
        previous = newest.get(key)
        if previous is None or candidate.last_seen > previous.last_seen:
            newest[key] = candidate
    if data["rows"] and not observed:
        return GridSnapshot(status="error", error="Z tabulky clusteru Log4OM2 nelze přečíst žádný řádek.", entry=entry)
    return GridSnapshot(tuple(newest.values()), status="ok", observed_candidates=tuple(observed), entry=entry)


def _rows(snapshot: GridSnapshot) -> int:
    return len(snapshot.observed_candidates or ()) if snapshot.status == "ok" else 0


class Log4OMGridSource:
    name = "log4om"

    _start_attempted = False
    _last_rows = 0
    retry_delay = 1.5

    def fetch(self) -> GridSnapshot:
        """Log4OM2 občas během překreslení vydá prázdnou nebo neúplnou tabulku.

        Náhlý propad se proto ověří až dvěma dalšími čteními a použije se to
        nejúplnější; skutečné zmenšení tabulky se po nich přijme.
        """
        best = self._read_once()
        for _ in range(2):
            if best.status == "paused" or self._last_rows < 5 or _rows(best) >= self._last_rows * 0.7:
                break
            time.sleep(self.retry_delay)
            again = self._read_once()
            if again.status == "paused":
                return again
            if again.status == "ok" and (best.status != "ok" or _rows(again) > _rows(best)):
                best = again
        if best.status == "ok":
            self._last_rows = _rows(best)
        return best

    def _read_once(self) -> GridSnapshot:
        # po spuštění Station Agentu jednou povolíme i start Log4OM2
        extra = [] if self._start_attempted else ["-StartIfNeeded"]
        self._start_attempted = True
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(helper_path()), *extra],
                capture_output=True,
                encoding="utf-8-sig",
                timeout=90 if extra else 20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=True,
                stdin=subprocess.DEVNULL,
            )
            return parse_grid(result.stdout)
        except subprocess.TimeoutExpired:
            return GridSnapshot(status="error", error="Čtení tabulky clusteru Log4OM2 překročilo 20 sekund.")
        except (OSError, subprocess.CalledProcessError, ValueError) as exc:
            logger.warning("Čtení tabulky clusteru Log4OM2 selhalo: %s", exc)
            return GridSnapshot(status="error", error="Tabulku clusteru Log4OM2 nelze načíst.")
