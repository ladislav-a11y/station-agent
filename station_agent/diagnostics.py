"""Explicitní diagnostika lokální databáze a síťových endpointů.

Diagnostika nic nezapisuje do provozních tabulek a nespouští běžný polling.
U UDP endpointu lze ověřit jen překlad adresy a lokální síťovou cestu;
protokol neposkytuje potvrzení, že cílová aplikace paket přijala.
"""

from __future__ import annotations

import socket
import sqlite3
from dataclasses import dataclass

from station_agent.config import AppConfig


@dataclass(frozen=True)
class DiagnosticResult:
    component: str
    ok: bool
    detail: str
    verified: bool = True


def check_database(path: str) -> DiagnosticResult:
    """Ověří otevření a integritu SQLite bez změny aplikačních dat."""
    connection: sqlite3.Connection | None = None
    try:
        uri = f"file:{path}?mode=rw"
        connection = sqlite3.connect(uri, uri=True, timeout=2.0)
        row = connection.execute("PRAGMA quick_check").fetchone()
        if row != ("ok",):
            return DiagnosticResult("database", False, f"SQLite quick_check: {row!r}")
    except (OSError, sqlite3.Error) as exc:
        return DiagnosticResult("database", False, f"SQLite nelze ověřit: {exc}")
    finally:
        if connection is not None:
            connection.close()
    return DiagnosticResult("database", True, f"SQLite je dostupná a integrita je v pořádku: {path}")


def check_log4om_endpoint(host: str, port: int) -> DiagnosticResult:
    """Ověří adresaci UDP endpointu bez odeslání prefill dat.

    UDP nemá handshake, proto úspěch nesmí být vydáván za potvrzení příjmu
    běžící aplikací. Skutečné předvyplnění zůstává pouze ruční akcí operátora.
    """
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
        if not addresses:
            raise OSError("překlad adresy nevrátil žádný výsledek")
        family, socktype, protocol, _, address = addresses[0]
        with socket.socket(family, socktype, protocol) as sock:
            sock.connect(address)
            local_address = sock.getsockname()
    except OSError as exc:
        return DiagnosticResult("log4om_prefill", False, f"UDP endpoint {host}:{port} nelze připravit: {exc}")
    return DiagnosticResult(
        "log4om_prefill",
        True,
        f"UDP cesta {local_address[0]} -> {host}:{port} je připravená; příjem aplikací nelze přes UDP potvrdit",
        verified=False,
    )


def run_live_diagnostics(config: AppConfig) -> list[DiagnosticResult]:
    """Vrátí výsledky pro databázi a konfiguraci prefillu Log4OM2."""
    results = [check_database(config.database.path)]
    if config.log4om.enabled:
        results.append(check_log4om_endpoint(config.log4om.host, config.log4om.port))
    else:
        results.append(DiagnosticResult("log4om_prefill", True, "integrace je v configu vypnutá", verified=False))

    return results
