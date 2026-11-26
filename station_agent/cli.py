"""Entry point: `python -m station_agent` / `station-agent`."""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path

from station_agent.adapters.log4om_grid import Log4OMGridSource
from station_agent.app_state import AppState, PollingLoop
from station_agent.bandplan import SUPPORTED_BANDS
from station_agent.config import AppConfig, load_config
from station_agent.db import Database
from station_agent.diagnostics import run_live_diagnostics
from station_agent.log4om import Log4OMBridge
from station_agent.log4om_lookup import Log4OMQSOChecker
from station_agent.modes import SUPPORTED_MODES
from station_agent.rig import create_rig_control
from station_agent.web.server import create_server

logger = logging.getLogger(__name__)

PROJECT_ROOT = (
    Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.yaml"


def build_app_state(config: AppConfig) -> AppState:
    try:
        db = Database(config.database.path)
    except sqlite3.DatabaseError as exc:
        # sqlite3.DatabaseError pokrývá dvě reálné třídy "Station Agent
        # nejde spustit" na database.path: podtřídu OperationalError (např.
        # nadřazený adresář neexistuje) i samostatný DatabaseError, když
        # cesta míří na existující soubor, který ale není platná SQLite
        # databáze (poškozený/cizí soubor na tom místě -- "file is not a
        # database"). Bez tohoto převodu by main() spadl na nezachyceném
        # tracebacku (cli.main odchytává jen FileNotFoundError/ValueError),
        # stejná třída chyby jako ostatní problémy v config.yaml (viz
        # DIAGNOSIS_P5.md).
        raise ValueError(
            f"Nelze otevřít databázi '{config.database.path}' (database.path "
            f"v config.yaml): {exc}. Zkontroluj, že nadřazený adresář existuje, "
            "máš do něj právo zápisu a že soubor (pokud existuje) je platná "
            "SQLite databáze."
        ) from exc
    rig = None
    try:
        saved_filters = db.load_filter_preferences()
        if saved_filters is not None:
            saved_bands, saved_modes = saved_filters
            valid_bands = [band for band in saved_bands if band in SUPPORTED_BANDS]
            valid_modes = [mode for mode in saved_modes if mode in SUPPORTED_MODES]
            config.bands = valid_bands
            config.modes = valid_modes
        saved_autotune = db.load_autotune_preferences()
        if saved_autotune is not None:
            # Poslední hodnoty formuláře AUTO TUNE (viz web/server.py POST
            # /api/autotune) musí po restartu nahradit výchozí hodnoty z
            # config.yaml -- stejný princip jako u saved_filters výše.
            config.autotune.enabled = bool(saved_autotune["enabled"])
            config.autotune.hold = bool(saved_autotune["hold"])
            config.autotune.min_hold_seconds = float(saved_autotune["min_hold_seconds"])
            config.autotune.min_reliability_delta = float(saved_autotune["min_reliability_delta"])
            config.autotune.min_reliability = int(saved_autotune["min_reliability"])
        rig = create_rig_control(config.rig)
    except Exception:
        db.close()
        if rig is not None:
            rig.close()
        raise
    log4om_bridge = None
    if config.log4om.enabled:
        # Payload/odesílání jsou hotové a otestované (station_agent/log4om.py),
        # ale nikdy dřív nebyly zapojené do běžícího agenta -- config.log4om
        # se načetl, ale nic ho nepoužilo. Bridge se sestrojí jen při
        # explicitním opt-inu uživatele (AGENTS.md pravidlo 4/6) a nikdy nic
        # neukládá/nepotvrzuje sám -- viz web/server.py POST /api/qso/history,
        # jediné místo, které ho volá, po stejné explicitní ruční akci
        # operátora, co zapisuje lokální QSO historii.
        log4om_bridge = Log4OMBridge(
            host=config.log4om.host,
            port=config.log4om.port,
            station_callsign=config.station.callsign,
        )
    app_state = AppState(
        config,
        db,
        rig,
        Log4OMGridSource(),
        log4om_bridge=log4om_bridge,
        log4om_checker=(
            Log4OMQSOChecker(
                config.log4om_lookup.path,
                config.log4om_lookup.username,
                config.log4om_lookup.password,
            )
            if config.log4om_lookup.enabled
            else None
        ),
    )
    saved_exclude_worked_qsos = db.load_exclude_worked_qsos_preference()
    if saved_exclude_worked_qsos is not None:
        # Stejné pravidlo jako ve web/server.py POST /api/filters -- přepínač
        # nesmí vypadat aktivní, dokud není checker skutečně nakonfigurovaný.
        app_state.log4om_filter_enabled = (
            saved_exclude_worked_qsos and app_state.log4om_checker is not None
        )
    if config.rig.mode == "live":
        try:
            app_state.sync_rig_state_from_hardware()
        except Exception as exc:
            # rigctld nemusí v okamžiku startu ještě běžet (nebo je dočasně
            # nedostupný) -- start agenta na tom nesmí ztroskotat, GUI i
            # AUTO TUNE zvládají current_rig_state == None (viz web/server.py
            # rig_state_to_dict a PollingLoop, který má stejný fail-open
            # vzor pro selhání za běhu).
            logger.warning(
                "Počáteční synchronizace stavu riggu selhala, pokračuji bez ní: %s", exc
            )
    return app_state


def clear_database(config: AppConfig) -> int:
    """Samostatná údržbová operace pro `--clear-database`: otevře databázi
    danou `config.database.path`, vyčistí celý její obsah (spoty, AUTO TUNE
    log, band-opening a QSO historii, worked-DXCC cache i uložené GUI
    filtry) přes `Database.clear_all_data()` a skončí -- nespouští agenta
    ani web GUI. Soubor, schéma a config.yaml zůstávají nedotčené.

    Při selhání (nejde otevřít databáze, nebo `clear_all_data()` zjistí
    neověřený/částečně vyčištěný stav) vrátí nenulový exit kód a nahlásí
    důvod -- volající nesmí pokračovat, jako by čištění proběhlo.
    """
    try:
        db = Database(config.database.path)
    except sqlite3.DatabaseError as exc:
        logger.error(
            "Nelze otevřít databázi '%s' (database.path v config.yaml): %s",
            config.database.path,
            exc,
        )
        return 1
    try:
        removed = db.clear_all_data()
    except RuntimeError as exc:
        logger.error("Vyčištění databáze '%s' selhalo: %s", config.database.path, exc)
        return 1
    finally:
        db.close()
    logger.info(
        "Databáze '%s' vyčištěna (soubor, schéma i konfigurace zachovány), "
        "smazané řádky: %s",
        config.database.path,
        removed,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="station-agent", description="Station Agent DX asistent")
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help=(
            "cesta ke konfiguraci (výchozí: lokální config.yaml v kořeni "
            "projektu; relativní explicitní cesta se vyhodnocuje vůči "
            "aktuálnímu pracovnímu adresáři)"
        ),
    )
    parser.add_argument("--poll-interval", type=float, default=10.0, help="interval pollingu v sekundách")
    parser.add_argument(
        "--clear-database",
        action="store_true",
        help=(
            "vyčistí historii ladění, místní historii QSO a nastavení GUI, "
            "zachová soubor, schéma i "
            "config.yaml, a skončí bez spuštění agenta"
        ),
    )
    parser.add_argument(
        "--diagnose-live",
        action="store_true",
        help="ověří přístup k databázi a nastavenému UDP endpointu Log4OM2 a skončí",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        config = load_config(args.config)
    except FileNotFoundError as exc:
        logger.error(str(exc))
        return 1
    except ValueError as exc:
        logger.error("Konfigurace '%s' je neplatná: %s", args.config, exc)
        return 1

    if args.clear_database:
        return clear_database(config)

    if args.diagnose_live:
        try:
            results = run_live_diagnostics(config)
        except (TypeError, ValueError) as exc:
            logger.error("Diagnostiku nelze spustit kvůli neplatné konfiguraci endpointu: %s", exc)
            return 1
        for result in results:
            level = logging.INFO if result.ok else logging.ERROR
            verification = "ověřeno" if result.verified else "nepotvrzeno"
            logger.log(level, "[%s] %s: %s", verification, result.component, result.detail)
        return 0 if all(result.ok for result in results) else 1

    try:
        app_state = build_app_state(config)
    except FileNotFoundError as exc:
        logger.error(str(exc))
        return 1
    except ValueError as exc:
        logger.error("Konfigurace '%s' je neplatná: %s", args.config, exc)
        return 1

    try:
        app_state.db.clear_runtime_data()
    except RuntimeError as exc:
        logger.error(
            "Vyčištění databáze při startu selhalo, Station Agent se nespustí "
            "s neověřeným stavem databáze: %s",
            exc,
        )
        app_state.db.close()
        app_state.rig.close()
        return 1

    loop = PollingLoop(app_state, interval_seconds=args.poll_interval)

    try:
        server = create_server(app_state, loop)
    except OSError as exc:
        # web.port projde load_config()/WebConfig validaci rozsahu (viz
        # DIAGNOSIS_P5.md), ale platný port muze byt uz obsazeny jinym
        # procesem (typicky uz bezici instance Station Agenta, nebo jina
        # aplikace na stejnem portu) -- socket.bind() v create_server() na
        # tom vyhazuje OSError (na Windows konkretne PermissionError
        # WinError 10013 pri exkluzivnim obsazeni portu, na Linuxu typicky
        # "Address already in use"). Puvodne bezelo mimo jakykoli
        # try/except v main(), takze to spadlo na nezachycenem tracebacku
        # presto, ze cely config i build_app_state() probehly v poradku --
        # stejna trida "Station Agent nejde spustit" jako predchozich 9
        # oprav, jen odhalena az v tomto pozdejsim kroku startu. Zivě
        # reprodukovano pred opravou pomoci soketu s SO_EXCLUSIVEADDRUSE
        # drzicim stejny port.
        logger.error(
            "Nelze spustit webové GUI na %s:%d -- %s. Pravděpodobně už na "
            "tomto portu běží jiná instance Station Agenta nebo jiná "
            "aplikace. Ukonči ji, nebo změň web.port v config.yaml.",
            config.web.host,
            config.web.port,
            exc,
        )
        loop.stop()
        app_state.db.close()
        app_state.rig.close()
        return 1
    logger.info(
        "Station Agent GUI na http://%s:%d (rig mode=%s)",
        config.web.host,
        config.web.port,
        config.rig.mode,
    )
    try:
        loop.start()
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        shutdown_thread = getattr(server, "shutdown_thread", None)
        if shutdown_thread is not None:
            shutdown_thread.join()
        else:
            loop.stop()
            app_state.db.close()
            app_state.rig.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
