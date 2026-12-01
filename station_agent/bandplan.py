"""Mapování frekvence na amatérské KV pásmo.

Pokrývá pásma požadovaná v GUI filtru (80/40/30/20/17/15/12/10 m). Meze
odpovídají obecnému IARU pásmovému plánu (region 1); pro jiné regiony se
mohou lišit v jednotkách kHz, proto katalog používáme jako konzervativní kontrolu ladění.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from station_agent.modes import normalize_mode

# pásmo -> (dolní mez Hz, horní mez Hz)
BAND_LIMITS_HZ: dict[str, tuple[int, int]] = {
    "160m": (1_800_000, 2_000_000),
    "80m": (3_500_000, 3_800_000),
    "60m": (5_351_000, 5_366_000),
    "40m": (7_000_000, 7_200_000),
    "30m": (10_100_000, 10_150_000),
    "20m": (14_000_000, 14_350_000),
    "17m": (18_068_000, 18_168_000),
    "15m": (21_000_000, 21_450_000),
    "12m": (24_890_000, 24_990_000),
    "10m": (28_000_000, 29_700_000),
    # 50.000 MHz itself is kept outside the allocation as a guard edge;
    # normal 6 m amateur frequencies (50.1–54 MHz) are included.
    "6m": (50_000_001, 54_000_000),
}

# Pořadí odpovídá požadovanému pořadí filtrů v GUI.
SUPPORTED_BANDS: list[str] = [
    "160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"
]


@dataclass(frozen=True)
class ModeFrequencyRule:
    """Jeden nepřekrývající se úsek doporučení IARU Region 1."""

    rule_id: str
    lower_hz: int
    upper_hz: int
    allowed_families: frozenset[str]
    max_bandwidth_hz: int
    source_revision: str = "IARU-R1-HF-2020-10-16"


@dataclass(frozen=True)
class ModeFrequencyValidation:
    valid: bool
    band: str | None
    normalized_mode: str
    rule_id: str | None
    reason: str
    source: str


_CW = frozenset({"CW"})
_NARROW = frozenset({"CW", "DIGITAL"})
_ALL = frozenset({"CW", "DIGITAL", "SSB"})

# Intervaly jsou polootevřené; pouze poslední horní mez každého pásma je při
# vyhledání pravidla zahrnuta. Katalog je konzervativní provozní profil podle
# IARU Region 1, nikoli tvrzení o úplné právní způsobilosti operátora.
MODE_FREQUENCY_RULES: tuple[ModeFrequencyRule, ...] = (
    ModeFrequencyRule("iaru-r1-2020-160m-1800-1810-narrow", 1_800_000, 1_810_000, _NARROW, 500),
    ModeFrequencyRule("iaru-r1-2020-160m-1810-1838-cw", 1_810_000, 1_838_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-160m-1838-2000-all", 1_838_000, 2_000_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-80m-3500-3570-cw", 3_500_000, 3_570_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-80m-3570-3600-narrow", 3_570_000, 3_600_000, _NARROW, 500),
    ModeFrequencyRule("iaru-r1-2020-80m-3600-3800-all", 3_600_000, 3_800_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-60m-5351-5366-all", 5_351_000, 5_366_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-40m-7000-7040-cw", 7_000_000, 7_040_000, _CW, 500),
    ModeFrequencyRule("iaru-r1-2020-40m-7040-7050-narrow", 7_040_000, 7_050_000, _NARROW, 2700),
    ModeFrequencyRule("iaru-r1-2020-40m-7050-7200-all", 7_050_000, 7_200_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-30m-10100-10130-cw", 10_100_000, 10_130_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-30m-10130-10150-narrow", 10_130_000, 10_150_000, _NARROW, 500),
    ModeFrequencyRule("iaru-r1-2020-20m-14000-14070-cw", 14_000_000, 14_070_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-20m-14070-14100-narrow", 14_070_000, 14_100_000, _NARROW, 500),
    ModeFrequencyRule("iaru-r1-2020-20m-14100-14350-all", 14_100_000, 14_350_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-17m-18068-18095-cw", 18_068_000, 18_095_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-17m-18095-18111-narrow", 18_095_000, 18_111_000, _NARROW, 500),
    ModeFrequencyRule("iaru-r1-2020-17m-18111-18168-all", 18_111_000, 18_168_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-15m-21000-21070-cw", 21_000_000, 21_070_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-15m-21070-21151-narrow", 21_070_000, 21_151_000, _NARROW, 2700),
    ModeFrequencyRule("iaru-r1-2020-15m-21151-21450-all", 21_151_000, 21_450_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-12m-24890-24915-cw", 24_890_000, 24_915_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-12m-24915-24931-narrow", 24_915_000, 24_931_000, _NARROW, 500),
    ModeFrequencyRule("iaru-r1-2020-12m-24931-24990-all", 24_931_000, 24_990_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-10m-28000-28070-cw", 28_000_000, 28_070_000, _CW, 200),
    ModeFrequencyRule("iaru-r1-2020-10m-28070-28300-narrow", 28_070_000, 28_300_000, _NARROW, 2700),
    ModeFrequencyRule("iaru-r1-2020-10m-28300-29700-all", 28_300_000, 29_700_000, _ALL, 2700),
    ModeFrequencyRule("iaru-r1-2020-6m-50000-54000-all", 50_000_001, 54_000_000, _ALL, 2700),
)


def validate_mode_frequency(
    freq_hz: int, mode: str, *, sideband: str | None = None, region: str = "IARU-R1"
) -> ModeFrequencyValidation:
    """Ověří, zda se mód vejde do příslušného provozního segmentu."""
    normalized = normalize_mode(mode)
    source = "IARU-R1-HF-2020-10-16"
    if region != "IARU-R1":
        return ModeFrequencyValidation(False, None, normalized, None, f"nepodporovaný region {region}", source)
    if isinstance(freq_hz, bool) or not isinstance(freq_hz, int) or freq_hz <= 0:
        return ModeFrequencyValidation(False, None, normalized, None, "kmitočet musí být kladné celé číslo v Hz", source)

    band = freq_to_band(freq_hz)
    if band is None:
        return ModeFrequencyValidation(False, None, normalized, None, "kmitočet je mimo podporovanou amatérskou alokaci", source)

    band_upper = BAND_LIMITS_HZ[band][1]
    matches = [
        rule for rule in MODE_FREQUENCY_RULES
        if rule.lower_hz <= freq_hz < rule.upper_hz
        or (freq_hz == band_upper == rule.upper_hz)
    ]
    if len(matches) != 1:
        return ModeFrequencyValidation(False, band, normalized, None, "katalog nemá pro kmitočet právě jedno pravidlo", source)
    rule = matches[0]
    family = "SSB" if normalized == "SSB" else "CW" if normalized == "CW" else "DIGITAL"
    if family not in rule.allowed_families:
        return ModeFrequencyValidation(False, band, normalized, rule.rule_id, f"mód {normalized} není v tomto segmentu povolen", rule.source_revision)

    # Celý hlasový profil se musí vejít do jediného all-mode segmentu.
    if family == "SSB":
        lower_sideband = sideband == "LSB" if sideband else freq_hz < 10_000_000
        occupied_lower = freq_hz - rule.max_bandwidth_hz if lower_sideband else freq_hz
        occupied_upper = freq_hz if lower_sideband else freq_hz + rule.max_bandwidth_hz
        if occupied_lower < rule.lower_hz or occupied_upper > rule.upper_hz:
            return ModeFrequencyValidation(False, band, normalized, rule.rule_id, "obsazené spektrum SSB přesahuje hranici segmentu", rule.source_revision)
        for digital_mode, dial_hz in _digital_dials(band):
            if abs(freq_hz - dial_hz) <= SSB_DIGITAL_GUARD_HZ:
                return ModeFrequencyValidation(
                    False, band, normalized, rule.rule_id,
                    f"SSB je v ochranném okně ±5 kHz od {digital_mode} {dial_hz} Hz",
                    rule.source_revision,
                )

    return ModeFrequencyValidation(True, band, normalized, rule.rule_id, "kombinace odpovídá provoznímu segmentu", rule.source_revision)


def freq_to_band(freq_hz: int) -> str | None:
    """Vrátí název pásma pro danou frekvenci v Hz, nebo None mimo rozsah."""
    for band, (lo, hi) in BAND_LIMITS_HZ.items():
        if lo <= freq_hz <= hi:
            return band
    return None


def band_to_default_freq_hz(band: str) -> int | None:
    """Vrátí dolní mez pásma -- rozumný default pro přeladění na pásmo."""
    limits = BAND_LIMITS_HZ.get(band)
    return limits[0] if limits else None

# Pro SSB chráníme dial frekvence digitálních módů včetně obou hran ±5 kHz.
SSB_DIGITAL_GUARD_HZ = 5_000
DIGITAL_DIAL_FREQUENCIES_HZ: dict[str, dict[str, list[int]]] = {
    "FT8": {
        "160m": [1_840_000],
        "80m": [3_573_000],
        "60m": [5_357_000],
        "40m": [7_074_000],
        "30m": [10_136_000],
        "20m": [14_074_000, 14_090_000],
        "17m": [18_100_000],
        "15m": [21_074_000],
        "12m": [24_915_000],
        "10m": [28_074_000],
        "6m": [50_313_000],
    },
    "FT4": {
        # Dial body 3.575 a 7.0475 MHz podle výchozí tabulky WSJT-X.
        "160m": [1_840_000],
        "80m": [3_575_000, 3_595_000],
        "60m": [5_357_000],
        "40m": [7_047_500, 7_090_000],
        "30m": [10_140_000],
        "20m": [14_080_000, 14_140_000],
        "17m": [18_104_000],
        "15m": [21_140_000],
        "12m": [24_919_000],
        "10m": [28_180_000],
        "6m": [50_318_000],
    },
    # Veřejně uváděné testovací body FT2 (DXZone, 2026); pro 6 m není
    # doložený bod, proto jej nehádáme. Ochrana FT8/FT4 na 6 m zůstává.
    "FT2": {
        "160m": [1_843_000],
        "80m": [3_578_000],
        "60m": [5_360_000],
        "40m": [7_052_000],
        "30m": [10_144_000],
        "20m": [14_084_000],
        "17m": [18_108_000],
        "15m": [21_144_000],
        "12m": [24_923_000],
        "10m": [28_184_000],
    },
}

def _digital_dials(band: str) -> Iterator[tuple[str, int]]:
    for mode, bands in DIGITAL_DIAL_FREQUENCIES_HZ.items():
        for dial in bands.get(band, []):
            yield mode, dial


def resolve_spot_mode(freq_hz: int, mode: str, *, sideband: str | None = None) -> str:
    """Uprav hlášený mód podle segmentu a známých digitálních kmitočtů."""
    digital = validate_mode_frequency(freq_hz, "OTHER_DIGITAL")
    if digital.band is None:
        return mode
    if not digital.valid and validate_mode_frequency(freq_hz, "CW").valid:
        return "CW"

    offsets = [(name, freq_hz - dial) for name, dial in _digital_dials(digital.band)]
    offsets.sort(key=lambda match: abs(match[1]))
    # Přesná dial frekvence má přednost. V překryvu audio oken ponecháme
    # hlášený digitální mód, pokud odpovídá některému z nich.
    exact = [name for name, offset in offsets if offset == 0]
    expected = exact or [name for name, offset in offsets if 0 < offset <= 4_000]
    if expected:
        return mode if mode in expected else expected[0]

    if mode == "SSB" and not validate_mode_frequency(freq_hz, mode, sideband=sideband).valid:
        return next(
            (name for name, offset in offsets if abs(offset) <= SSB_DIGITAL_GUARD_HZ),
            "OTHER_DIGITAL",
        )
    return mode
