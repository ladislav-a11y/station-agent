"""Webové GUI -- HTTP server VÝHRADNĚ na localhost.

Bezpečnost je vynucená v kódu (ne jen v configu, viz AGENTS.md pravidlo 5):
``create_server`` odmítne cokoli jiného než loopback adresu, ať už je
v config.yaml cokoliv.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
import socket
import sys
import threading
import time
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from station_agent.app_state import AppState, PollingLoop
from station_agent.bandplan import SUPPORTED_BANDS
from station_agent.modes import SUPPORTED_MODES
from station_agent.web.serialization import candidate_to_dict, decision_to_dict, rig_state_to_dict

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

_STATIC_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
}

# Klient (prohlížeč) může kdykoli zavřít spojení uprostřed zápisu odpovědi
# (zavřená karta, refresh, ...). Na Windows se to hlásí jako WinError 10053
# ("Software caused connection abort"), který Python mapuje na
# ConnectionAbortedError; na jiných platformách typicky BrokenPipeError/
# ConnectionResetError. Jde o benigní, běžné odpojení klienta -- nesmí
# skončit dlouhým tracebackem v konzoli (viz _is_benign_disconnect níže).
_BENIGN_DISCONNECT_ERRORS = (ConnectionAbortedError, BrokenPipeError, ConnectionResetError)
_BENIGN_DISCONNECT_WINERRORS = {10053, 10054, 10038}


def _is_benign_disconnect(exc: BaseException) -> bool:
    if isinstance(exc, _BENIGN_DISCONNECT_ERRORS):
        return True
    return isinstance(exc, OSError) and getattr(exc, "winerror", None) in _BENIGN_DISCONNECT_WINERRORS


def _autotune_remaining_seconds(app_state: AppState, now: float, has_current_spot: bool) -> float | None:
    """Kolik sekund AUTO TUNE ještě musí držet aktuální stanici.

    ``min_hold_seconds`` je prodleva mezi automatickými přeladěními, nikoli
    časový limit režimu HOLD. HOLD ladění blokuje bez odpočtu.
    """
    cfg = app_state.config.autotune
    state = app_state.current_rig_state
    if not cfg.enabled or cfg.hold or state is None or not has_current_spot:
        return None
    if not app_state.current_station_matches_filters():
        return None
    return round(max(0.0, cfg.min_hold_seconds - max(0.0, now - state.tuned_at)), 1)


def _build_status(app_state: AppState) -> dict:
    cfg = app_state.config
    with app_state.lock:
        now = time.time()
        rig = rig_state_to_dict(app_state.current_rig_state)
        current_spot = app_state.current_cluster_candidate(now)
        if rig is not None and rig["callsign"] is not None:
            if app_state.grid.status not in ("ok", "paused"):
                spot_status = "unavailable"
            elif current_spot is None:
                spot_status = "missing"
            elif any(
                (c.callsign, c.freq_hz, c.mode) == (current_spot.callsign, current_spot.freq_hz, current_spot.mode)
                for c in app_state.visible_candidates(now)
            ):
                spot_status = "visible"
            else:
                spot_status = "hidden"
            rig["spot_status"] = spot_status
            rig["reliability_pct"] = current_spot.reliability_pct if current_spot else None
        decision = app_state.evaluate_autotune(now)
        propagation = app_state.propagation.context if app_state.propagation else None
        propagation_verified = bool(
            propagation is not None
            and getattr(app_state.propagation, "verified", True)
        )
        propagation_error = (
            getattr(app_state.propagation, "last_error", None)
            if app_state.propagation else None
        )
        log4om_result = app_state.log4om_verification
        return {
            "rig": rig,
            "autotune": {
                "enabled": cfg.autotune.enabled,
                "hold": cfg.autotune.hold,
                # Zachování API klíče pro starší klienty; HOLD nemá časový limit.
                "hold_remaining_seconds": None,
                "autotune_remaining_seconds": _autotune_remaining_seconds(app_state, now, current_spot is not None),
                "min_hold_seconds": cfg.autotune.min_hold_seconds,
                "min_reliability": cfg.autotune.min_reliability,
                "min_reliability_delta": cfg.autotune.min_reliability_delta,
            },
            "bands": cfg.bands,
            "modes": cfg.modes,
            "band_opening": asdict(app_state.band_opening.summarize(now, cfg.modes)),
            "rig_mode": cfg.rig.mode,
            "propagation": {
                "verified": propagation_verified,
                "status": "verified" if propagation_verified else "unverified",
                "error": propagation_error,
                "kp": propagation.kp if propagation else None,
                "solar_flux": propagation.solar_flux if propagation else None,
                "solar_wind_speed_km_s": propagation.solar_wind_speed_km_s if propagation else None,
                "observed_at": propagation.observed_at if propagation else None,
                "source": propagation.source if propagation else None,
            },
            "log4om_verification": {
                "configured": app_state.log4om_checker is not None,
                "filter_enabled": app_state.log4om_filter_enabled,
                "verified": bool(log4om_result and log4om_result.verified),
                "status": log4om_result.status.value if log4om_result else "pending",
                "diagnostic": (
                    log4om_result.diagnostic
                    if log4om_result
                    else "Ověření databáze Log4OM2 zatím neproběhlo."
                ),
                "autotune_blocked": False,
            },
            "last_decision": decision_to_dict(app_state.last_decision),
            "autotune_block_reason": decision.reason if decision.action == "NONE" else None,
            "sources": [{
                "name": app_state.source.name,
                "status": app_state.grid.status,
                "last_error": app_state.grid.error,
            }],
            "presets": [
                {"key": key, "label": preset.label, "bands": preset.bands, "modes": preset.modes}
                for key, preset in cfg.presets.items()
            ],
        }


def _perform_shutdown(
    app_state: AppState, polling_loop: PollingLoop | None, http_server: ThreadingHTTPServer
) -> None:
    """Bezpečné ukončení vyžádané tlačítkem "Ukončit" v GUI.

    Pořadí je závazné (viz DoD): nejdřív zastavit polling a webový server,
    pak uzavřít spojení s přijímačem a teprve pak vyčistit
    obsah databáze -- v tomto pořadí nemůže žádný souběžný poll ani HTTP
    request zapsat do DB uprostřed čištění. Běží v samostatném vlákně (viz
    volání níže v do_POST), aby handler mohl klientovi nejdřív odeslat
    potvrzení a až pak se server sám zastavil (ThreadingHTTPServer.shutdown()
    blokuje, dokud serve_forever() ve vlákně, které ho spustilo, neskončí).
    """
    logger.info("Ukončení Station Agenta vyžádáno z GUI (tlačítko Ukončit)")
    if polling_loop is not None:
        try:
            polling_loop.stop()
        except Exception:
            logger.exception("Zastavení pollingu při ukončení selhalo")
    try:
        http_server.shutdown()
    except Exception:
        logger.exception("Zastavení web serveru při ukončení selhalo")
    with app_state.lock:
        try:
            app_state.rig.close()
        except Exception:
            logger.exception("Uzavření spojení s riggem při ukončení selhalo")
        try:
            app_state.db.clear_runtime_data()
        except RuntimeError:
            logger.exception("Vyčištění databáze při ukončení selhalo")
        finally:
            app_state.db.close()


def _make_handler(app_state: AppState, polling_loop: PollingLoop | None = None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "StationAgent/0.1"

        def log_message(self, fmt, *args):  # quieter default logging
            logger.debug("%s - %s", self.address_string(), fmt % args)

        def _safe_send_error(self, status: int, message: str | None = None) -> None:
            try:
                self.send_error(status, message)
            except OSError as exc:
                if not _is_benign_disconnect(exc):
                    raise
                logger.debug("Klient %s se odpojil při zápisu chybové odpovědi: %s", self.address_string(), exc)
                self.close_connection = True

        def _send_json(self, obj, status: int = 200) -> None:
            body = json.dumps(obj).encode("utf-8")
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError as exc:
                if not _is_benign_disconnect(exc):
                    raise
                logger.debug("Klient %s se odpojil při zápisu odpovědi: %s", self.address_string(), exc)
                self.close_connection = True

        def _send_static(self, rel_path: str) -> None:
            target = (STATIC_DIR / rel_path).resolve()
            if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
                self._safe_send_error(404)
                return
            if not target.is_file():
                self._safe_send_error(404)
                return
            content_type = _STATIC_CONTENT_TYPES.get(target.suffix, "application/octet-stream")
            body = target.read_bytes()
            try:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError as exc:
                if not _is_benign_disconnect(exc):
                    raise
                logger.debug("Klient %s se odpojil při zápisu odpovědi: %s", self.address_string(), exc)
                self.close_connection = True

        def do_GET(self) -> None:  # noqa: N802 (stdlib naming)
            path = urlparse(self.path).path
            if path == "/":
                self._send_static("index.html")
            elif path in ("/app.js", "/autotune_controls.js", "/style.css"):
                self._send_static(path.lstrip("/"))
            elif path == "/api/candidates":
                candidates = app_state.visible_candidates()
                self._send_json(
                    {"candidates": [candidate_to_dict(c) for c in candidates]}
                )
            elif path == "/api/status":
                self._send_json(_build_status(app_state))
            elif path == "/api/autotune/history":
                with app_state.lock:
                    rows = app_state.db.autotune_history()
                self._send_json(
                    {
                        "history": [
                            {
                                "ts": row["ts"],
                                "callsign": row["callsign"],
                                "freq_hz": row["freq_hz"],
                                "mode": row["mode"],
                                "reason": row["reason"],
                            }
                            for row in rows
                        ]
                    }
                )
            elif path == "/api/qso/history":
                with app_state.lock:
                    rows = app_state.db.recent_qsos()
                self._send_json(
                    {"history": [
                        {
                            "ts": row["ts"], "callsign": row["callsign"],
                            "freq_hz": row["freq_hz"], "mode": row["mode"],
                            "band": row["band"], "bearing_deg": row["bearing_deg"],
                            "note": row["note"],
                        }
                        for row in rows
                    ]}
                )
            else:
                self._safe_send_error(404)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path not in (
                "/api/autotune", "/api/filters", "/api/tune", "/api/qso/history", "/api/shutdown",
            ):
                self._safe_send_error(404)
                return
            if path == "/api/shutdown":
                # Odpověď se posílá hned, ať klient dostane potvrzení dřív,
                # než se server sám zastaví -- viz _perform_shutdown výše.
                self._send_json({"ok": True, "message": "Station Agent se ukončuje"})
                with app_state.lock:
                    if getattr(self.server, "shutdown_thread", None) is None:
                        thread = threading.Thread(
                            target=_perform_shutdown,
                            args=(app_state, polling_loop, self.server),
                            name="station-agent-shutdown",
                            daemon=True,
                        )
                        self.server.shutdown_thread = thread
                        thread.start()
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                self._send_json({"error": "invalid JSON"}, status=400)
                return

            if path == "/api/qso/history":
                callsign = payload.get("callsign")
                freq_hz = payload.get("freq_hz")
                mode = payload.get("mode")
                band = payload.get("band")
                note = payload.get("note", "")
                valid = (
                    isinstance(callsign, str) and bool(callsign.strip())
                    and isinstance(freq_hz, (int, float)) and not isinstance(freq_hz, bool)
                    and math.isfinite(freq_hz) and math.isfinite(freq_hz) and freq_hz > 0
                    and isinstance(mode, str) and mode in SUPPORTED_MODES
                    and isinstance(band, str) and band in SUPPORTED_BANDS
                    and isinstance(note, str) and len(note) <= 500
                )
                if not valid:
                    self._send_json({"error": "neplatný QSO záznam"}, status=400)
                    return
                with app_state.lock:
                    candidate = next(
                        (c for c in app_state.visible_candidates()
                         if c.callsign == callsign.strip().upper()
                         and c.freq_hz == int(freq_hz) and c.mode == mode and c.band == band),
                        None,
                    )
                    if candidate is None:
                        self._send_json({"error": "QSO musí odpovídat aktuálnímu kandidátovi"}, status=409)
                        return
                    app_state.db.log_qso(
                        callsign.strip().upper(), int(freq_hz), mode.strip(), band,
                        candidate.bearing_deg, note.strip(),
                    )
                    if app_state.log4om_bridge is not None:
                        # Stejná explicitní ruční akce operátora, co zapisuje
                        # lokální QSO historii, jen navíc PŘEDVYPLNÍ řádek
                        # v Log4OM2 (fire-and-forget UDP, viz log4om.py) --
                        # nic se tím v Log4OM2 automaticky neukládá ani
                        # nepotvrzuje (AGENTS.md pravidlo 3). Log4OM2 nemusí
                        # běžet nebo poslouchat na configovaném portu; selhání
                        # odeslání nesmí shodit už úspěšně zapsanou lokální
                        # QSO historii.
                        try:
                            app_state.log4om_bridge.prefill(candidate)
                        except OSError:
                            logger.warning(
                                "Log4OM2 prefill se nepodařilo odeslat na %s:%d",
                                app_state.log4om_bridge.host, app_state.log4om_bridge.port,
                            )
                self._send_json({"ok": True}, status=201)
                return

            if path == "/api/tune":
                callsign = payload.get("callsign")
                freq_hz = payload.get("freq_hz")
                mode = payload.get("mode")
                valid = (
                    isinstance(callsign, str)
                    and callsign.strip() != ""
                    and isinstance(freq_hz, (int, float))
                    and not isinstance(freq_hz, bool)
                    and math.isfinite(freq_hz) and freq_hz > 0
                    and isinstance(mode, str)
                    and mode.strip() != ""
                )
                if not valid:
                    self._send_json(
                        {"error": "callsign, freq_hz a mode jsou povinné a musí popisovat platného kandidáta"},
                        status=400,
                    )
                    return
                with app_state.lock:
                    status_code = 200
                    error = None
                    try:
                        decision = app_state.manual_tune(callsign, int(freq_hz), mode)
                        if decision.action != "TUNE":
                            error = f"Naladění selhalo: {decision.reason}"
                    except Exception:
                        logger.exception("Ruční naladění selhalo")
                        status_code = 502
                        error = app_state.last_decision.reason
                    body = _build_status(app_state)
                    if error:
                        body["error"] = error
                self._send_json(body, status=status_code)
                return

            if path == "/api/autotune":
                if not isinstance(payload, dict):
                    self._send_json({"error": "Neplatné nastavení AUTO TUNE."}, status=400)
                    return
                updates = {}
                for key in ("enabled", "hold"):
                    if key in payload:
                        if not isinstance(payload[key], bool):
                            self._send_json({"error": f"Neplatná hodnota {key}."}, status=400)
                            return
                        updates[key] = payload[key]
                for key in ("min_hold_seconds", "min_reliability_delta", "min_reliability"):
                    if key not in payload:
                        continue
                    value = payload[key]
                    valid = type(value) in (int, float) and 0 <= value <= sys.float_info.max
                    if key == "min_reliability" and valid:
                        valid = value <= 100 and int(value) == value
                    if not valid:
                        self._send_json({"error": f"Neplatná hodnota {key}."}, status=400)
                        return
                    updates[key] = int(value) if key == "min_reliability" else float(value)
                with app_state.lock:
                    if updates.get("hold"):
                        updates["enabled"] = False
                    elif updates.get("enabled"):
                        updates["hold"] = False
                    cfg = replace(app_state.config.autotune, **updates)
                    try:
                        app_state.db.save_autotune_preferences(
                            cfg.enabled, cfg.hold, cfg.min_hold_seconds, cfg.min_reliability_delta,
                            cfg.min_reliability,
                        )
                    except sqlite3.Error:
                        logger.exception("Uložení nastavení AUTO TUNE selhalo")
                        self._send_json({"error": "Nastavení AUTO TUNE se nepodařilo uložit."}, status=500)
                        return
                    app_state.config.autotune = app_state.autotune_engine.cfg = cfg
            else:  # /api/filters
                if not isinstance(payload, dict) or any(
                    key in payload and not isinstance(payload[key], list)
                    for key in ("bands", "modes")
                ):
                    self._send_json({"error": "Neplatný výběr filtrů."}, status=400)
                    return
                with app_state.lock:
                    bands = [b for b in payload.get("bands", app_state.config.bands) if b in SUPPORTED_BANDS]
                    modes = [m for m in payload.get("modes", app_state.config.modes) if m in SUPPORTED_MODES]
                    exclude_worked = None
                    if "exclude_worked_qsos" in payload:
                        exclude_worked = bool(
                            payload["exclude_worked_qsos"]
                        ) and app_state.log4om_checker is not None
                    try:
                        app_state.db.save_filter_preferences(
                            bands, modes, exclude_worked_qsos=exclude_worked
                        )
                    except sqlite3.Error:
                        logger.exception("Uložení filtrů selhalo")
                        self._send_json({"error": "Filtry se nepodařilo uložit."}, status=500)
                        return
                    app_state.config.bands = bands
                    app_state.config.modes = modes
                    if exclude_worked is not None:
                        app_state.log4om_filter_enabled = exclude_worked
                        app_state.log4om_verification = None
                    app_state.apply_candidate_filters()
                    try:
                        app_state.run_autotune_cycle()
                    except Exception:
                        # Filtry jsou uložené, výsledek ladění je dostupný ve stavu.
                        logger.exception("AUTO TUNE po změně filtrů selhalo")

            self._send_json(_build_status(app_state))

    return Handler


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """Jako ``ThreadingHTTPServer``, ale benigní odpojení klienta (zavřená
    karta v prohlížeči apod.) nezaloguje jako dlouhý traceback -- viz
    ``_is_benign_disconnect`` a AGENTS.md/dod bod o WinError 10053."""

    # Na Windows SO_REUSEADDR dovolí dvěma procesům poslouchat na stejném
    # portu. Druhá instance by pak sama přelaďovala rádio a požadavky z GUI by
    # chodily náhodně do jedné či druhé -- port se proto zabírá výlučně.
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address) -> None:
        exc = sys.exc_info()[1]
        if exc is not None and _is_benign_disconnect(exc):
            logger.debug("Klient %s se odpojil: %s", client_address, exc)
            return
        super().handle_error(request, client_address)


def create_server(app_state: AppState, polling_loop: PollingLoop | None = None) -> ThreadingHTTPServer:
    host = app_state.config.web.host
    if host not in LOOPBACK_HOSTS:
        raise ValueError(
            f"Web GUI smí běžet pouze na localhost, ne na {host!r} -- "
            "toto omezení je vynucené v kódu bez ohledu na config.yaml."
        )
    handler_cls = _make_handler(app_state, polling_loop)
    return _QuietThreadingHTTPServer((host, app_state.config.web.port), handler_cls)
