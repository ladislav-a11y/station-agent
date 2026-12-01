"""Offline matrix through the Log4OM parser, visible list and both tuning paths."""

import json
import time
import unittest
from dataclasses import replace
from decimal import Decimal
from itertools import combinations, product
from unittest.mock import Mock

from station_agent.adapters.log4om_grid import Log4OMGridSource, parse_grid
from station_agent.app_state import AppState
from station_agent.bandplan import SUPPORTED_BANDS
from station_agent.config import AppConfig
from station_agent.db import Database
from station_agent.modes import SUPPORTED_MODES
from station_agent.rig.mock_rig import MockRig
from tests.test_log4om_grid import SAMPLE, payload


def subsets(values):
    return [selection for size in range(len(values) + 1) for selection in combinations(values, size)]


# Each row supplies valid spot frequencies in kHz for CW, SSB and the
# digital modes. SSB on 30 m has no valid frequency in the project band plan.
FREQUENCIES = {
    "160m": (1820, 1900, 1900),
    "80m": (3520, 3700, 3650),
    "60m": (5352, 5365.5, 5352),
    "40m": (7020, 7150, 7100),
    "30m": (10120, None, 10131),
    "20m": (14020, 14200, 14180),
    "17m": (18080, 18150, 18130),
    "15m": (21020, 21250, 21210),
    "12m": (24900, 24955, 24945),
    "10m": (28020, 28400, 28250),
    "6m": (50100, 50200, 50400),
}


class FilterMatrixTests(unittest.TestCase):
    def test_all_mode_and_band_subsets_and_cross_combinations(self):
        rows = json.loads(SAMPLE)["rows"]
        expected = {}
        for row in rows:
            mode = row["Spot Mode"] or row["Emission Type"]
            if mode == "PHONE":
                # The sample's YB2NFD phone spot sits in the FT8 window.
                mode = "FT8" if row["Callsign"] == "YB2NFD" else "SSB"
            hz = int(Decimal(row["Frequency"].replace(",", ".")) * 1000)
            expected[row["Callsign"], hz] = (mode, row["Band"])

        def add_row(band, khz, mode, spot, emission, modulation="", reported_band=None):
            callsign = f"OK1TEST{len(rows)}"
            rows.append({
                "Date": "20261126", "Time": "1059Z", "Callsign": callsign,
                "Frequency": str(khz), "Band": reported_band or band, "Reliability": "100",
                "Spot Mode": spot, "Emission Type": emission, "Modulation Type": modulation,
            })
            key = callsign, int(Decimal(str(khz)) * 1000)
            expected[key] = mode, band
            return key

        for band, (cw_khz, ssb_khz, digital_khz) in FREQUENCIES.items():
            add_row(band, cw_khz, "CW", "CW", "CW")
            if ssb_khz is not None:
                add_row(band, ssb_khz, "SSB", "SSB", "PHONE")
            for mode in ("FT8", "FT4", "FT2", "RTTY", "PSK31", "PSK63", "OTHER_DIGITAL"):
                add_row(band, digital_khz, mode, mode, "DIGITAL")

        for mode, alias in (
            ("FT2", "FT2"), ("RTTY", "RTTYM"), ("PSK31", "BPSK31"),
            ("PSK63", "BPSK63"), ("OTHER_DIGITAL", "JS8"),
        ):
            add_row("20m", 14180, mode, alias, "DIGITAL")
            add_row("20m", 14180, mode, "", alias)
            add_row("20m", 14180, mode, "DIGITAL", alias)

        lsb = add_row("40m", 7150, "SSB", "LSB", "PHONE", "USB")
        usb = add_row("20m", 14200, "SSB", "USB", "PHONE", "LSB")
        ssb = add_row("20m", 14200, "SSB", "SSB", "PHONE", "USB")
        corrected = {
            add_row("20m", 14080, "FT4", "SSB", "PHONE", reported_band="40m"): "SSB",
            add_row("40m", 7074, "FT8", "FT4", "DIGITAL"): "FT4",
            add_row("20m", 14084, "FT2", "USB", "PHONE"): "SSB",
            add_row("30m", 10120, "CW", "SSB", "PHONE"): "SSB",
        }

        grid = parse_grid(payload(*rows))
        by_key = {(c.callsign, c.freq_hz): c for c in grid.candidates}
        self.assertEqual({key: (c.mode, c.band) for key, c in by_key.items()}, expected)
        for key, sideband in ((lsb, "LSB"), (usb, "USB"), (ssb, "USB")):
            self.assertEqual(by_key[key].sideband, sideband)
        self.assertTrue(all(by_key[key].mode_corrected for key in corrected))

        now = time.time()
        grid = replace(grid, candidates=tuple(replace(c, last_seen=now) for c in grid.candidates))
        by_key = {(c.callsign, c.freq_hz): c for c in grid.candidates}
        source = Mock(spec=Log4OMGridSource, name="grid")
        source.fetch.return_value = grid
        db = Database()
        self.addCleanup(db.close)
        rig = MockRig()
        state = AppState(AppConfig(), db, rig, source)
        state.config.autotune.min_reliability = 0
        state.refresh_candidates(now)

        all_modes = tuple(SUPPORTED_MODES)
        all_bands = tuple(SUPPORTED_BANDS)
        self.assertEqual((len(all_modes), len(all_bands)), (9, 11))
        mode_sets = subsets(all_modes)
        band_sets = subsets(all_bands)
        selections = dict.fromkeys([
            *product(mode_sets, (all_bands,)),
            *product((all_modes,), band_sets),
            *product([(), *((m,) for m in all_modes)], [(), *((b,) for b in all_bands)]),
            *((modes, band_sets[(index * 5 + 13) % len(band_sets)])
              for index, modes in enumerate(mode_sets)),
        ])

        for modes, bands in selections:
            with self.subTest(modes=modes, bands=bands):
                state.config.modes = list(modes)
                state.config.bands = list(bands)
                state.config.autotune.enabled = True
                state.config.autotune.hold = False
                state.current_rig_state = None
                state.apply_candidate_filters(now)

                wanted = {
                    key for key, (mode, band) in expected.items() if mode in modes and band in bands
                }
                visible = state.visible_candidates(now)
                self.assertEqual({(c.callsign, c.freq_hz) for c in visible}, wanted)

                tuned = state.run_autotune_cycle(now)
                if wanted:
                    self.assertEqual(tuned.action, "TUNE")
                    self.assertIn((tuned.candidate.callsign, tuned.candidate.freq_hz), wanted)
                    self.assertEqual(
                        tuned.candidate.reliability_pct,
                        max(by_key[key].reliability_pct for key in wanted),
                    )
                else:
                    self.assertEqual((tuned.action, tuned.candidate), ("NONE", None))

                # Try stale manual selections excluded by mode alone, band
                # alone or both. Also reject every uncorrected mode request.
                excluded = {}
                for key, (mode, band) in expected.items():
                    membership = mode in modes, band in bands
                    if membership != (True, True):
                        excluded.setdefault(membership, (*key, mode))
                calls_before = len(rig.set_frequency_calls)
                for request in (*excluded.values(), *((*key, mode) for key, mode in corrected.items())):
                    self.assertEqual(state.manual_tune(*request).action, "NONE")
                self.assertEqual(len(rig.set_frequency_calls), calls_before)

                if len(modes) == len(bands) == 1:
                    manual_keys = wanted
                else:
                    manual_keys = [(visible[-1].callsign, visible[-1].freq_hz)] if wanted else []
                for key in manual_keys:
                    manual = state.manual_tune(*key, expected[key][0])
                    self.assertEqual(manual.action, "TUNE")
                    self.assertEqual(manual.candidate, by_key[key])
