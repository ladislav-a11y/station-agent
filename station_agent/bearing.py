"""Přepočet směru pro zobrazení a podpora starší konfigurace QTH."""

from __future__ import annotations

import math

def validate_latlon(
    latitude: float, longitude: float, *, label: str = "Souřadnice"
) -> tuple[float, float]:
    """Vrátí konečné souřadnice v platném geografickém rozsahu.

    Chybějící souřadnice reprezentuje volající hodnotou ``None``. Pokud už
    dvojice existuje, její nečíselnost, nekonečno či překročení rozsahu je
    chyba dat a nesmí se tiše zaměnit za neznámou polohu.
    """
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        raise ValueError(f"{label} musí být číselné latitude/longitude")
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} musí být číselné latitude/longitude") from exc
    if not math.isfinite(lat) or not math.isfinite(lon):
        raise ValueError(f"{label} musí být konečné")
    if not -90.0 <= lat <= 90.0:
        raise ValueError(f"{label}: latitude {lat!r} je mimo rozsah -90 až 90")
    if not -180.0 <= lon <= 180.0:
        raise ValueError(f"{label}: longitude {lon!r} je mimo rozsah -180 až 180")
    return lat, lon


def maidenhead_to_latlon(locator: str) -> tuple[float, float]:
    """Převede Maidenhead locator (4, 6, 8 nebo 10 znaků) na (lat, lon) ve stupních.

    Podporuje i "extended" precision (8/10 znaků), kterou reálně vrací
    PSKReporter (senderLocator) pro část stanic -- viz LIVE_EVIDENCE.md
    ("live test v PowerShell"): každá další dvojice znaků za základními 4
    dál zpřesňuje pozici, typicky střídavě číslicemi (extended square,
    0-9) a písmeny (extended subsquare, A-X), stejně jako subsquare
    (5.-6. znak) zpřesňuje square. Typ páru (písmena vs. číslice) se ale
    určuje podle skutečného obsahu dvojice, ne podle pevné pozice -- někteří
    poskytovatelé vrací i na pozici extended square písmena místo číslic
    (reálný kandidát 'KN10LNPN'), přesto jde o formálně platné zpřesnění.
    Bez podpory těchto delších locatorů by se u ~10 % reálných PSKReporter
    kandidátů zahazoval platný bearing jako "neplatná délka"/"neplatný
    formát", ačkoliv jde o formálně správný, jen přesnější locator.

    Vrací souřadnice středu příslušného pole/čtverce/podčtverce.
    """
    if not isinstance(locator, str):
        raise ValueError(f"Maidenhead locator musí být text, ne {locator!r}")
    loc = locator.strip().upper()
    if len(loc) not in (4, 6, 8, 10):
        raise ValueError(f"Neplatná délka Maidenhead locatoru: {locator!r}")
    if not (
        "A" <= loc[0] <= "R"
        and "A" <= loc[1] <= "R"
        and "0" <= loc[2] <= "9"
        and "0" <= loc[3] <= "9"
    ):
        raise ValueError(f"Neplatný formát Maidenhead locatoru: {locator!r}")

    lon = (ord(loc[0]) - ord("A")) * 20.0 - 180.0 + int(loc[2]) * 2.0
    lat = (ord(loc[1]) - ord("A")) * 10.0 - 90.0 + int(loc[3]) * 1.0
    lon_size = 2.0
    lat_size = 1.0

    # Standardně 5.-6. znak (subsquare) jsou písmena, 7.-8. číslice (extended
    # square), 9.-10. zase písmena atd. Někteří poskytovatelé ale i pro
    # 7.-8. znak vrací písmena místo číslic (reálný kandidát 'KN10LNPN' z
    # PSKReporteru), přesto jde o formálně platné zpřesnění polohy -- proto
    # se typ páru (písmena vs. číslice) určuje podle skutečného obsahu
    # dvojice, ne podle pevné pozice. Pár musí být homogenní (obě písmena,
    # nebo obě číslice); smíšený pár zůstává neplatný.
    pos = 4
    while pos < len(loc):
        a, b = loc[pos], loc[pos + 1]
        if "A" <= a <= "X" and "A" <= b <= "X":
            divisions = 24.0
            idx_lon, idx_lat = ord(a) - ord("A"), ord(b) - ord("A")
        elif "0" <= a <= "9" and "0" <= b <= "9":
            divisions = 10.0
            idx_lon, idx_lat = int(a), int(b)
        else:
            raise ValueError(f"Neplatný formát Maidenhead locatoru: {locator!r}")
        lon_size /= divisions
        lat_size /= divisions
        lon += idx_lon * lon_size
        lat += idx_lat * lat_size
        pos += 2

    lon += lon_size / 2.0
    lat += lat_size / 2.0

    return validate_latlon(lat, lon, label=f"Maidenhead locator {locator!r}")


def rotator_bearing_deg(bearing: float) -> float:
    """Převede skutečný azimut 0-360° na stupnici rotátoru 90-270°.

    Rotátor má 0° na jihu a anténa má stejný vyzařovací diagram dopředu
    i dozadu, takže lze vždy použít ekvivalentní polohu o 180° a mechanicky
    zůstat pouze v rozsahu 90-270°.
    """
    value = float(bearing) % 360.0
    if value < 90.0:
        value += 180.0
    elif value > 270.0:
        value -= 180.0
    return value
