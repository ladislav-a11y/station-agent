"""SQLite perzistence: audit ladění, historie QSO a nastavení GUI.

Žádná ORM vrstva navíc -- stdlib sqlite3 je pro rozsah projektu dostatečný
a snadno testovatelný přes ``:memory:`` databázi.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS autotune_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    callsign TEXT NOT NULL,
    freq_hz INTEGER NOT NULL,
    mode TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS qso_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    callsign TEXT NOT NULL,
    freq_hz INTEGER NOT NULL,
    mode TEXT NOT NULL,
    band TEXT NOT NULL,
    bearing_deg REAL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_qso_history_ts ON qso_history(ts);

CREATE TABLE IF NOT EXISTS filter_preferences (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    bands_json TEXT NOT NULL,
    modes_json TEXT NOT NULL
);

-- Původní názvy prahů v SQLite kvůli kompatibilitě se staršími databázemi.
CREATE TABLE IF NOT EXISTS autotune_preferences (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    enabled INTEGER NOT NULL,
    hold INTEGER NOT NULL,
    min_hold_seconds REAL NOT NULL,
    min_score_delta REAL NOT NULL,
    min_score INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS log4om_filter_preference (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    exclude_worked_qsos INTEGER NOT NULL
);
"""


class Database:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        try:
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(SCHEMA)
            self._enable_incremental_vacuum()
        except Exception:
            # Např. `path` míří na existující soubor, který není platná
            # SQLite databáze (sqlite3.DatabaseError "file is not a
            # database") -- bez tohoto by `self._conn` zůstalo otevřené a
            # drželo by OS zámek na souboru, i když konstruktor selhal a
            # instance se nikdy nevrátila volajícímu (viz cli.py
            # build_app_state, stejný vzor pro selhání po úspěšném
            # otevření DB).
            self._conn.close()
            raise

    def _enable_incremental_vacuum(self) -> None:
        """Zapne ``auto_vacuum = INCREMENTAL`` a jednorázově zkomprimuje
        soubor.

        Uvolní stránky po vyčištění starších databází.
        """
        if self.path == ":memory:":
            return
        current_mode = self._conn.execute("PRAGMA auto_vacuum").fetchone()[0]
        if current_mode == 2:
            return
        self._conn.execute("PRAGMA auto_vacuum = INCREMENTAL")
        self._conn.execute("VACUUM")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- GUI filtry -----------------------------------------------------------

    def save_filter_preferences(
        self, bands: list[str], modes: list[str], *, exclude_worked_qsos: bool | None = None
    ) -> None:
        """Atomicky uloží módy, pásma a případnou změnu filtru hotových QSO."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO filter_preferences (id, bands_json, modes_json)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    bands_json = excluded.bands_json,
                    modes_json = excluded.modes_json
                """,
                (json.dumps(bands), json.dumps(modes)),
            )
            if exclude_worked_qsos is not None:
                self._write_exclude_worked_qsos_preference(exclude_worked_qsos)

    def load_filter_preferences(self) -> tuple[list[str], list[str]] | None:
        """Vrátí poslední GUI filtry, nebo ``None`` před první volbou."""
        row = self._conn.execute(
            "SELECT bands_json, modes_json FROM filter_preferences WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        try:
            bands = json.loads(row["bands_json"])
            modes = json.loads(row["modes_json"])
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(bands, list) or not all(isinstance(value, str) for value in bands):
            return None
        if not isinstance(modes, list) or not all(isinstance(value, str) for value in modes):
            return None
        return bands, modes

    # -- GUI AUTO TUNE preferences -----------------------------------------

    def save_autotune_preferences(
        self,
        enabled: bool,
        hold: bool,
        min_hold_seconds: float,
        min_reliability_delta: float,
        min_reliability: int,
    ) -> None:
        """Atomicky zapamatuje poslední hodnoty formuláře AUTO TUNE (viz
        web/server.py POST /api/autotune), aby se po restartu obnovilo
        stejné nastavení, ne výchozí hodnoty z config.yaml."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO autotune_preferences
                    (id, enabled, hold, min_hold_seconds, min_score_delta, min_score)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    enabled = excluded.enabled,
                    hold = excluded.hold,
                    min_hold_seconds = excluded.min_hold_seconds,
                    min_score_delta = excluded.min_score_delta,
                    min_score = excluded.min_score
                """,
                (int(enabled), int(hold), min_hold_seconds, min_reliability_delta, min_reliability),
            )

    def load_autotune_preferences(self) -> dict[str, object] | None:
        """Vrátí poslední uložené AUTO TUNE nastavení, nebo ``None`` před
        první uloženou volbou."""
        row = self._conn.execute(
            "SELECT enabled, hold, min_hold_seconds, min_score_delta, min_score "
            "FROM autotune_preferences WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return {
            "enabled": bool(row["enabled"]),
            "hold": bool(row["hold"]),
            "min_hold_seconds": row["min_hold_seconds"],
            "min_reliability_delta": row["min_score_delta"],
            "min_reliability": row["min_score"],
        }

    # -- GUI Log4OM2 "skrýt odbavené" filtr ----------------------------------

    def save_exclude_worked_qsos_preference(self, enabled: bool) -> None:
        """Atomicky zapamatuje poslední stav přepínače "Skrýt přesná QSO
        potvrzená v Log4OM2" (viz web/server.py POST /api/filters)."""
        with self._conn:
            self._write_exclude_worked_qsos_preference(enabled)

    def _write_exclude_worked_qsos_preference(self, enabled: bool) -> None:
        self._conn.execute(
            """
            INSERT INTO log4om_filter_preference (id, exclude_worked_qsos)
            VALUES (1, ?)
            ON CONFLICT(id) DO UPDATE SET exclude_worked_qsos = excluded.exclude_worked_qsos
            """,
            (int(enabled),),
        )

    def load_exclude_worked_qsos_preference(self) -> bool | None:
        """Vrátí poslední uložený stav přepínače, nebo ``None`` před první
        uloženou volbou."""
        row = self._conn.execute(
            "SELECT exclude_worked_qsos FROM log4om_filter_preference WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return bool(row["exclude_worked_qsos"])

    # -- AUTO TUNE audit log ------------------------------------------------

    def log_autotune(
        self,
        callsign: str,
        freq_hz: int,
        mode: str,
        reason: str,
        ts: float | None = None,
    ) -> None:
        ts = time.time() if ts is None else ts
        self._conn.execute(
            """
            INSERT INTO autotune_log (ts, callsign, freq_hz, mode, reason)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ts, callsign, freq_hz, mode, reason),
        )
        self._conn.commit()

    def autotune_history(self, limit: int = 50) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM autotune_log ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()

    # -- operátorem potvrzená historie QSO -------------------------------

    def log_qso(
        self,
        callsign: str,
        freq_hz: int,
        mode: str,
        band: str,
        bearing_deg: float | None = None,
        note: str = "",
        ts: float | None = None,
    ) -> None:
        """Uloží lokální historický záznam pouze po explicitní akci operátora.

        Metoda nijak nekomunikuje s Log4OM2 a nepotvrzuje záznam v externím
        deníku; webové API ji nabízí jen přes samostatné tlačítko v GUI.
        """
        ts = time.time() if ts is None else ts
        self._conn.execute(
            """
            INSERT INTO qso_history (ts, callsign, freq_hz, mode, band, bearing_deg, note)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (ts, callsign, freq_hz, mode, band, bearing_deg, note),
        )
        self._conn.commit()

    def recent_qsos(self, limit: int = 50) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM qso_history ORDER BY ts DESC LIMIT ?", (limit,)
        ).fetchall()

    # -- údržba: úplné vyčištění obsahu ------------------------------------

    #: Všechny tabulky s daty, které `clear_all_data()` maže. Soubor,
    #: schéma (`SCHEMA` výše) a config.yaml zůstávají nedotčené -- mažou
    #: se jen řádky.
    RUNTIME_DATA_TABLES = ("autotune_log", "qso_history")
    DATA_TABLES = RUNTIME_DATA_TABLES + (
        "filter_preferences",
        "autotune_preferences",
        "log4om_filter_preference",
    )

    LEGACY_DATA_TABLES = ("spots", "worked_entities", "band_openings")

    def clear_all_data(self) -> dict[str, int]:
        """Smaže veškerý obsah databáze (spoty, AUTO TUNE log, band-opening
        historii, QSO historii, worked-DXCC cache i uložené GUI filtry) a
        vrátí počet smazaných řádků na tabulku.

        Soubor, schéma (struktura tabulek) i zdrojový kód zůstávají beze
        změny -- maže se jen obsah. Běží v jedné transakci; při jakémkoli
        selhání (výjimka, nebo neočekávaně neprázdná tabulka po commitu)
        vyhodí ``RuntimeError`` a transakci vrátí zpět, aby volající nikdy
        nepokračoval s neověřeným nebo částečně vyčištěným stavem.
        """
        return self._clear_data(self.DATA_TABLES)

    def clear_runtime_data(self) -> dict[str, int]:
        """Smaže historii a provozní cache a zachová uživatelské předvolby."""
        return self._clear_data(self.RUNTIME_DATA_TABLES)

    def _clear_data(self, data_tables: tuple[str, ...]) -> dict[str, int]:
        try:
            existing = {
                row[0] for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            tables = data_tables + tuple(
                table for table in self.LEGACY_DATA_TABLES if table in existing
            )
            removed = {
                table: self._conn.execute(f"DELETE FROM {table}").rowcount
                for table in tables
            }
            self._conn.commit()
        except Exception as exc:
            try:
                self._conn.rollback()
            except Exception:
                # Spojení může být mezitím zavřené/nedostupné (např. jiný
                # proces) -- selhání samotného rollbacku nesmí zamaskovat
                # původní chybu čištění hlášenou níže.
                pass
            raise RuntimeError(
                f"Vyčištění databáze '{self.path}' selhalo, žádná data nebyla "
                f"změněna: {exc}"
            ) from exc

        not_empty = {
            table: count
            for table in tables
            if (count := self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        }
        if not_empty:
            raise RuntimeError(
                f"Vyčištění databáze '{self.path}' proběhlo, ale ověření po "
                f"zápisu zjistilo neprázdné tabulky (možný souběžný zápis "
                f"nebo poškozený stav): {not_empty}"
            )

        if self.path != ":memory:":
            # Bez incremental
            # vacuum by DELETE jen naplnil freelist a soubor na disku by si
            # držel starou velikost i po úplném vyčištění obsahu.
            try:
                self._conn.execute("PRAGMA incremental_vacuum").fetchall()
                self._conn.commit()
            except Exception as exc:
                raise RuntimeError(
                    f"Data databáze '{self.path}' byla vyčištěna, ale "
                    f"uvolnění místa na disku (incremental_vacuum) selhalo: "
                    f"{exc}"
                ) from exc

        return removed
