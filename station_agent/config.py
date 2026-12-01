"""Načtení a validace config.yaml.

Pokud je nainstalovaný PyYAML, použije se pro parsování. Jinak se použije
vestavěný minimální YAML parser (``_MiniYamlParser``), který zvládá přesně
ten podmnožinu YAML syntaxe, kterou používá ``config.example.yaml``:
vnořené mapy, skalární hodnoty, seznamy skalárů a komentáře. Díky tomu
projekt funguje i bez jakékoli instalace závislostí.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from station_agent.bearing import maidenhead_to_latlon, validate_latlon
from station_agent.modes import SUPPORTED_MODES
from station_agent.bandplan import SUPPORTED_BANDS

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

def _strip_comment(line: str) -> str:
    in_single = in_double = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if i == 0 or line[i - 1].isspace():
                return line[:i]
    return line


def _parse_flow_list(text: str) -> list:
    """Naparsuje jednořádkový YAML seznam ve "flow" zápisu, např.
    ``["20m", "15m"]`` -- config.example.yaml ho používá u ``presets.*.bands``
    a ``presets.*.modes``. Bez tohoto by se v prostředí bez PyYAML (viz
    _load_yaml_text, plnohodnotný fallback je záměrně bezzávislostní) celá
    hodnota naparsovala jako doslovný text `_parse_scalar` níže, ne jako
    seznam -- filtr proti SUPPORTED_BANDS/SUPPORTED_MODES v config_from_dict
    by pak neprošel ani jeden znak a předvolba by tiše spadla na výchozí
    "všechna pásma/módy" místo zamýšleného užšího výběru (viz DIAGNOSIS_P5.md)."""
    inner = text[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    current = ""
    in_single = in_double = False
    for ch in inner:
        if ch == "'" and not in_double:
            in_single = not in_single
            current += ch
        elif ch == '"' and not in_single:
            in_double = not in_double
            current += ch
        elif ch == "," and not in_single and not in_double:
            items.append(current)
            current = ""
        else:
            current += ch
    if current.strip():
        items.append(current)
    return [_parse_scalar(item) for item in items]


def _parse_scalar(text: str) -> Any:
    text = text.strip()
    if text == "" or text.lower() in ("null", "~"):
        return None
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    if len(text) >= 2 and text[0] == "[" and text[-1] == "]":
        return _parse_flow_list(text)
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


class _MiniYamlParser:
    def __init__(self, text: str):
        self.lines: list[tuple[int, str]] = []
        for raw in text.splitlines():
            no_comment = _strip_comment(raw).rstrip()
            if no_comment.strip() == "":
                continue
            indent = len(no_comment) - len(no_comment.lstrip(" "))
            self.lines.append((indent, no_comment.strip()))
        self.pos = 0

    def parse(self) -> dict:
        if not self.lines:
            return {}
        return self._parse_block(self.lines[0][0])

    def _parse_block(self, indent: int):
        result: dict | list | None = None
        while self.pos < len(self.lines):
            cur_indent, content = self.lines[self.pos]
            if cur_indent < indent:
                break
            if cur_indent > indent:
                raise ValueError(f"Neočekávaná odsazení v configu: {content!r}")

            if content.startswith("- "):
                if result is None:
                    result = []
                item = content[2:].strip()
                self.pos += 1
                result.append(_parse_scalar(item))
            else:
                if result is None:
                    result = {}
                key, sep, rest = content.partition(":")
                if not sep:
                    raise ValueError(f"Řádek configu bez ':' -- {content!r}")
                key = key.strip()
                rest = rest.strip()
                self.pos += 1
                if rest == "":
                    if self.pos < len(self.lines) and self.lines[self.pos][0] > indent:
                        value = self._parse_block(self.lines[self.pos][0])
                    else:
                        value = None
                else:
                    value = _parse_scalar(rest)
                result[key] = value
        return result if result is not None else {}


def _load_yaml_text(text: str) -> dict:
    try:
        import yaml  # type: ignore
    except ImportError:
        return _MiniYamlParser(text).parse()
    try:
        return yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        # yaml.YAMLError neni podtrida ValueError, takze by bez tohoto
        # prevodu propadl skrz load_config nezachyceny -- cli.py::main
        # odchytava jen FileNotFoundError/ValueError (viz DIAGNOSIS_P5.md),
        # ne kazdou moznou vyjimku z libovolneho YAML parseru.
        raise ValueError(f"Neplatný YAML zápis: {exc}") from exc


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass
class StationConfig:
    callsign: str | None = None
    qth_locator: str | None = None
    latitude: float | None = None
    longitude: float | None = None

    def __post_init__(self) -> None:
        # Prázdné hodnoty a YAML null mají stejný význam: údaj není
        # nakonfigurovaný.  Nedosazujeme žádnou ukázkovou identitu.
        callsign = str(self.callsign).strip().upper() if self.callsign is not None else ""
        qth_locator = str(self.qth_locator).strip().upper() if self.qth_locator is not None else ""
        self.callsign = callsign or None
        self.qth_locator = qth_locator or None

    def get_latlon(self) -> tuple[float, float] | None:
        if self.qth_locator:
            return maidenhead_to_latlon(self.qth_locator)
        if self.latitude is None and self.longitude is None:
            return None
        if self.latitude is None or self.longitude is None:
            raise ValueError(
                "Neplatná konfigurace QTH -- station.latitude a "
                "station.longitude musí být uvedeny společně"
            )
        return validate_latlon(self.latitude, self.longitude, label="Souřadnice QTH")


@dataclass
class RigConfig:
    mode: str = "mock"  # "mock" (výchozí) nebo "live"
    rigctld_host: str = "127.0.0.1"
    rigctld_port: int = 4532
    model: str = "IC-7300"

    def __post_init__(self) -> None:
        if self.mode not in ("mock", "live"):
            raise ValueError(f"rig.mode musí být 'mock' nebo 'live', ne {self.mode!r}")


@dataclass
class AutoTuneConfig:
    enabled: bool = False
    hold: bool = False
    min_hold_seconds: float = 120.0
    min_reliability: int = 60
    min_reliability_delta: float = 8.0


@dataclass
class FilterPreset:
    """Pojmenovaná kombinace filtrů pásem/módů pro rychlý výběr v GUI
    ("předvolby") -- čistě lokální UI pohodlí, nesahá na rig ani na žádnou
    externí službu."""

    label: str
    bands: list[str]
    modes: list[str]


# Rozumné výchozí předvolby, použité pokud config.yaml žádné nedefinuje --
# jen kombinace už existujících SUPPORTED_BANDS/SUPPORTED_MODES, nic
# vymyšleného navíc.
DEFAULT_PRESETS: dict[str, FilterPreset] = {
    "all": FilterPreset(label="Vše", bands=list(SUPPORTED_BANDS), modes=list(SUPPORTED_MODES)),
    "ssb": FilterPreset(label="Jen SSB", bands=list(SUPPORTED_BANDS), modes=["SSB"]),
    "cw": FilterPreset(label="Jen CW", bands=list(SUPPORTED_BANDS), modes=["CW"]),
    "digi": FilterPreset(
        label="Jen digi",
        bands=list(SUPPORTED_BANDS),
        modes=["FT8", "FT4", "FT2", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"],
    ),
}


@dataclass
class Log4OMConfig:
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 2333


@dataclass
class Log4OMLookupConfig:
    enabled: bool = False
    path: str = ""
    username: str = ""
    password: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        self.path = str(self.path or "").strip()
        self.username = str(self.username or "").strip()
        self.password = str(self.password or "")
        if bool(self.username) != bool(self.password):
            raise ValueError(
                "log4om_lookup.username a log4om_lookup.password musí být vyplněny společně"
            )

    def __repr__(self) -> str:
        path_marker = "***" if self.path else ""
        password_marker = "***" if self.password else ""
        return (
            f"Log4OMLookupConfig(enabled={self.enabled!r}, path={path_marker!r}, "
            f"username={'***' if self.username else ''!r}, password={password_marker!r})"
        )

    def redacted_dict(self) -> dict[str, object]:
        """Bezpečný tvar pro diagnostiku a serializaci do řídicích systémů."""
        return {
            "enabled": self.enabled,
            "path": "***" if self.path else "",
            "username": "***" if self.username else "",
            "password": "***" if self.password else "",
        }


@dataclass
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 8765

    def __post_init__(self) -> None:
        if self.host not in LOOPBACK_HOSTS:
            raise ValueError(
                f"web.host musí být loopback adresa {sorted(LOOPBACK_HOSTS)}, ne {self.host!r} "
                "-- GUI smí běžet pouze na localhost."
            )
        if not 0 <= self.port <= 65535:
            # Bez tohoto by neplatný port (např. překlep s extra číslicí)
            # projel load_config() v pořádku a spadl by až na nezachyceném
            # OverflowError z socket.bind() uvnitř create_server(), které
            # v main() běží mimo try/except (viz DIAGNOSIS_P5.md).
            raise ValueError(f"web.port musí být v rozsahu 0-65535, ne {self.port!r}")


@dataclass
class DatabaseConfig:
    path: str = "station_agent.sqlite3"


@dataclass
class PropagationConfig:
    """Hourly refresh of external propagation evidence."""

    enabled: bool = False
    refresh_seconds: float = 3600.0
    kp_url: str = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
    sfi_url: str = "https://services.swpc.noaa.gov/json/f107_cm_flux.json"

    def __post_init__(self) -> None:
        if self.refresh_seconds < 3600:
            raise ValueError("propagation.refresh_seconds nesmí být kratší než 3600 sekund")


@dataclass
class BandOpeningConfig:
    window_minutes: float = 15
    previous_windows: int = 2
    max_read_gap_minutes: float = 10
    min_reliability: float = 50
    min_open_stations: int = 5
    opening_ratio: float = 1.5
    opening_delta: float = 2
    min_closing_previous: float = 5
    closing_ratio: float = 0.5

    def __post_init__(self) -> None:
        for name in ("previous_windows", "min_open_stations"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"band_opening.{name} musí být kladné celé číslo")
        for name in ("window_minutes", "max_read_gap_minutes", "min_reliability",
                     "opening_ratio", "opening_delta", "min_closing_previous", "closing_ratio"):
            value = getattr(self, name)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"band_opening.{name} musí být konečné nezáporné číslo")
        if not self.window_minutes or not self.max_read_gap_minutes or not self.min_closing_previous:
            raise ValueError("band_opening vyžaduje kladnou délku okna, limit výpadku a minimum pro zavírání")
        if self.min_reliability > 100 or self.closing_ratio > 1 or self.opening_ratio < 1:
            raise ValueError("band_opening má neplatnou Reliability nebo poměr změny")


@dataclass
class AppConfig:
    station: StationConfig = field(default_factory=StationConfig)
    rig: RigConfig = field(default_factory=RigConfig)
    bands: list[str] = field(default_factory=lambda: list(SUPPORTED_BANDS))
    modes: list[str] = field(default_factory=lambda: list(SUPPORTED_MODES))
    spot_max_age_minutes: float = 15.0
    autotune: AutoTuneConfig = field(default_factory=AutoTuneConfig)
    log4om: Log4OMConfig = field(default_factory=Log4OMConfig)
    log4om_lookup: Log4OMLookupConfig = field(default_factory=Log4OMLookupConfig)
    web: WebConfig = field(default_factory=WebConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    presets: dict[str, FilterPreset] = field(default_factory=lambda: dict(DEFAULT_PRESETS))
    propagation: PropagationConfig = field(default_factory=PropagationConfig)
    band_opening: BandOpeningConfig = field(default_factory=BandOpeningConfig)


def config_from_dict(raw: dict) -> AppConfig:
    raw = raw or {}

    station_raw = raw.get("station", {}) or {}
    station = StationConfig(
        callsign=station_raw.get("callsign"),
        qth_locator=station_raw.get("qth_locator"),
        latitude=station_raw.get("latitude"),
        longitude=station_raw.get("longitude"),
    )

    rig_raw = raw.get("rig", {}) or {}
    rig = RigConfig(
        mode=rig_raw.get("mode", "mock"),
        rigctld_host=rig_raw.get("rigctld_host", "127.0.0.1"),
        rigctld_port=int(rig_raw.get("rigctld_port", 4532)),
        model=rig_raw.get("model", "IC-7300"),
    )

    bands = list(raw.get("bands") or SUPPORTED_BANDS)
    modes = list(raw.get("modes") or SUPPORTED_MODES)

    legacy_scoring = raw.get("scoring", {}) or {}
    autotune_raw = raw.get("autotune", {}) or {}
    autotune = AutoTuneConfig(
        enabled=bool(autotune_raw.get("enabled", False)),
        hold=bool(autotune_raw.get("hold", False)),
        min_hold_seconds=float(autotune_raw.get("min_hold_seconds", 120.0)),
        min_reliability=int(autotune_raw.get("min_reliability", legacy_scoring.get("min_score", 60))),
        min_reliability_delta=float(
            autotune_raw.get("min_reliability_delta", autotune_raw.get("min_score_delta", 8.0))
        ),
    )

    log4om_raw = raw.get("log4om", {}) or {}
    log4om = Log4OMConfig(
        enabled=bool(log4om_raw.get("enabled", False)),
        host=log4om_raw.get("host", "127.0.0.1"),
        port=int(log4om_raw.get("port", 2333)),
    )

    log4om_lookup_raw = raw.get("log4om_lookup", {}) or {}
    log4om_lookup = Log4OMLookupConfig(
        enabled=bool(log4om_lookup_raw.get("enabled", False)),
        path=str(log4om_lookup_raw.get("path") or "").strip(),
        username=str(log4om_lookup_raw.get("username") or "").strip(),
        password=str(log4om_lookup_raw.get("password") or ""),
    )
    if log4om_lookup.enabled and not log4om_lookup.path:
        raise ValueError("log4om_lookup.path musí být vyplněná, když je lookup zapnutý")
    normalized_lookup_path = log4om_lookup.path.replace("\\", "/")
    unc_authority = normalized_lookup_path.removeprefix("//").split("/", 1)[0]
    if log4om_lookup.enabled and normalized_lookup_path.startswith("//") and "@" in unc_authority:
        raise ValueError(
            "Přihlašovací údaje nesmí být součástí log4om_lookup.path; "
            "UNC share připojte pod Windows identitou mimo Station Agent"
        )

    web_raw = raw.get("web", {}) or {}
    web = WebConfig(
        host=web_raw.get("host", "127.0.0.1"),
        port=int(web_raw.get("port", 8765)),
    )

    db_raw = raw.get("database", {}) or {}
    database = DatabaseConfig(path=db_raw.get("path", "station_agent.sqlite3"))

    presets_raw = raw.get("presets", {}) or {}
    if presets_raw:
        presets = {
            str(key): FilterPreset(
                label=str((val or {}).get("label", key)),
                bands=[b for b in ((val or {}).get("bands") or []) if b in SUPPORTED_BANDS] or list(SUPPORTED_BANDS),
                modes=[m for m in ((val or {}).get("modes") or []) if m in SUPPORTED_MODES] or list(SUPPORTED_MODES),
            )
            for key, val in presets_raw.items()
        }
    else:
        presets = dict(DEFAULT_PRESETS)

    propagation_raw = raw.get("propagation", {}) or {}
    propagation = PropagationConfig(
        # Keep an explicit opt-out, but enable the new propagation contract
        # for older user configs which predate this section.  Otherwise an
        # upgrade leaves the GUI permanently at "Kp: nedostupné" even though
        # the distributed example enables the feature.
        enabled=bool(propagation_raw.get("enabled", True)),
        refresh_seconds=float(propagation_raw.get("refresh_seconds", 3600.0)),
        kp_url=str(propagation_raw.get("kp_url", PropagationConfig().kp_url)),
        sfi_url=str(propagation_raw.get("sfi_url", PropagationConfig().sfi_url)),
    )

    return AppConfig(
        station=station,
        rig=rig,
        bands=bands,
        modes=modes,
        spot_max_age_minutes=float(
            raw.get("spot_max_age_minutes", legacy_scoring.get("spot_max_age_minutes", 15.0))
        ),
        autotune=autotune,
        log4om=log4om,
        log4om_lookup=log4om_lookup,
        web=web,
        database=database,
        presets=presets,
        propagation=propagation,
        band_opening=BandOpeningConfig(**(raw.get("band_opening") or {})),
    )


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path)
    if not config_path.is_file():
        if config_path.exists():
            # Existuje (adresář, pojmenovaná roura apod.), jen to není
            # čitelný soubor -- návod "zkopíruj příklad" by byl zavádějící,
            # protože cílová cesta už je obsazená něčím jiným.
            raise FileNotFoundError(
                f"Konfigurační cesta '{config_path}' existuje, ale není to "
                "soubor (je to pravděpodobně adresář). Zadej --config s "
                "cestou k platnému YAML souboru."
            )
        example_path = Path(__file__).resolve().parent.parent / "config.example.yaml"
        # README dokumentuje `copy` pro Windows (sekce "Instalace a spuštění
        # na Windows 11") a `cp` pro bash/PowerShell (sekce "Instalace").
        # `cp` v syrovém cmd.exe (na rozdíl od PowerShell, kde je aliasovaný
        # na Copy-Item) není vestavěný příkaz, proto na Windows nabídneme
        # rovnou funkční `copy`, aby šel navrhovaný příkaz spustit beze změny.
        copy_cmd = "copy" if os.name == "nt" else "cp"
        hint = (
            f"Konfigurační soubor '{config_path}' neexistuje. "
            f"Zkopíruj příklad a uprav ho: {copy_cmd} {example_path} {config_path} "
            "(viz README.md, sekce Instalace)."
        )
        if not config_path.parent.exists():
            # Bez tohoto upozornění by výše navržený copy/cp příkaz selhal
            # podruhé se zavádějící hláškou (cílový adresář neexistuje) --
            # uživatel by nevěděl, že musí nejdřív vytvořit adresář, ne znovu
            # opravovat cestu k souboru.
            hint += (
                f" Pozor, ani nadřazený adresář '{config_path.parent}' zatím "
                "neexistuje -- je potřeba ho nejdřív vytvořit."
            )
        raise FileNotFoundError(hint)
    text = config_path.read_text(encoding="utf-8")
    raw = _load_yaml_text(text)
    if raw is not None and not isinstance(raw, dict):
        # Validní YAML, ale ne mapování na nejvyšší úrovni (např. omylem
        # vložený seznam nebo holý skalár) -- bez téhle hlídky by
        # config_from_dict spadl na nezachyceném AttributeError z `raw.get(...)`,
        # stejná třída "Station Agent nejde spustit" jako u chybějícího
        # souboru nebo neplatného YAML zápisu (viz DIAGNOSIS_P5.md).
        raise ValueError(
            f"Konfigurace '{config_path}' musí být na nejvyšší úrovni YAML mapování "
            f"(klíč: hodnota), ne {type(raw).__name__}. Zkontroluj strukturu proti "
            f"config.example.yaml."
        )
    try:
        return config_from_dict(raw)
    except TypeError as exc:
        # Prázdná (explicitně `null`) hodnota u číselného pole -- např.
        # "rigctld_port:" bez hodnoty za dvojtečkou -- se z YAML naparsuje
        # jako None, na rozdíl od chybějícího klíče (ten by použil výchozí
        # hodnotu). config_from_dict pak volá int(None)/float(None), což
        # vyhazuje TypeError, ne ValueError -- bez tohoto převodu by to
        # cli.py::main() (odchytává jen FileNotFoundError/ValueError, viz
        # DIAGNOSIS_P5.md) nezachytil a spadl by na nezachyceném tracebacku
        # stejně jako dřív u ostatních neplatných hodnot v config.yaml.
        raise ValueError(
            f"Konfigurace '{config_path}' obsahuje prázdnou nebo neplatnou hodnotu "
            f"u číselného pole: {exc}. Zkontroluj, že za každým ':' u číselných "
            "políček (porty, intervaly, prahy) je vyplněná hodnota, nebo řádek "
            "z config.yaml úplně smaž, ať se použije výchozí hodnota."
        ) from exc
