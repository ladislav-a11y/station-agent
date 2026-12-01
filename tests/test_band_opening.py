"""Offline tests with synthetic Log4OM2 reads and local DXCC files."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from station_agent.adapters.log4om_grid import GridSnapshot, parse_grid
from station_agent.app_state import AppState
from station_agent.band_opening import BandOpeningHistory
from station_agent.config import AppConfig, BandOpeningConfig, config_from_dict, load_config
from station_agent.db import Database
from station_agent.models import Candidate
from station_agent.rig.mock_rig import MockRig
from station_agent.web.server import _build_status


START = 1_800_000_000


def at(minute):
    return START + minute * 60


def spots(minute, count, band="20m"):
    return tuple(Candidate(f"DX{i}", 14_074_000, "FT8", band, at(minute), reliability_pct=90)
                 for i in range(count))


class BandOpeningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log4om = Path(temp.name) / "Log4OM2"
        self.log4om.mkdir()
        env = patch.dict(os.environ, APPDATA=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.history = BandOpeningHistory(BandOpeningConfig())

    def read(self, minute, candidates=(), status="ok"):
        self.history.record(GridSnapshot(candidates, status=status), at(minute))

    def summary(self, minute):
        return self.history.summarize(at(minute), ["FT8"])

    def band(self, minute, name="20m"):
        return next(band for band in self.summary(minute).bands if band.band == name)

    def test_distinct_counts_average_two_windows_and_all_five_states(self):
        self.read(0, spots(0, 3) + spots(0, 5, "40m") + spots(0, 5, "15m"))
        self.read(5, spots(5, 3))  # same three stations in the first previous window
        self.read(15)
        self.read(20, spots(20, 3) + spots(20, 5, "40m") + spots(20, 5, "15m"))
        self.read(30, spots(30, 5) + spots(30, 2, "40m") + spots(30, 5, "15m") + spots(30, 1, "6m"))
        self.read(40)
        self.assertEqual(self.summary(44).collecting_minutes, 40)
        self.assertEqual(self.band(44).state, "otevřené")
        self.read(45)
        self.assertIsNone(self.summary(45).collecting_minutes)
        expected = {
            "20m": (5, 3, "otevírá se"),
            "40m": (2, 5, "zavírá se"),
            "15m": (5, 5, "otevřené"),
            "6m": (1, 0, "slabé"),
            "160m": (0, 0, "zavřené"),
        }
        for band, state in expected.items():
            row = self.band(45, band)
            self.assertEqual((row.current, row.previous, row.state), state)

    def test_pause_error_and_long_gap_suspend_trend(self):
        for minute in range(0, 46, 5):
            self.read(minute, spots(minute, 5) if minute in (5, 20) else ())
        self.assertEqual(self.band(45).state, "zavírá se")
        for minute, status in ((46, "paused"), (47, "error")):
            self.read(minute, spots(minute, 6), status)
            self.assertIsNotNone(self.summary(minute).collecting_minutes)
            self.assertEqual(self.band(minute).state, "zavřené")
        self.read(55)
        self.assertIsNone(self.summary(55).collecting_minutes)
        self.assertEqual(self.summary(66).collecting_minutes, 0)
        self.assertEqual(self.band(66).state, "zavřené")
        self.read(66, spots(66, 5))
        self.assertEqual(self.band(66).state, "otevřené")
        self.assertEqual(self.summary(66).collecting_minutes, 0)

    def test_config_overrides(self):
        config = config_from_dict({"band_opening": {"window_minutes": 5, "min_open_stations": 1,
                                                    "min_reliability": 95}})
        self.history = BandOpeningHistory(config.band_opening)
        self.read(0, spots(0, 1))
        self.assertEqual(self.band(0).current, 0)
        self.assertEqual(load_config(Path(__file__).resolve().parents[1] / "config.example.yaml").band_opening,
                         BandOpeningConfig())

    def test_app_uses_raw_corrected_spots_and_current_modes_with_dxcc_files(self):
        (self.log4om / "arrl_dxcc.csv").write_text("339;JAPAN\n291;UNITED STATES\n", encoding="utf-8-sig")
        (self.log4om / "country.xml").write_text(
            '<Countries xmlns="urn:test"><Country><Dxcc>0339</Dxcc><Continent>AS</Continent></Country>'
            '<Country><Dxcc>291</Dxcc><Continent>NA</Continent></Country></Countries>', encoding="utf-8",
        )
        timestamp = datetime.fromtimestamp(at(0), timezone.utc)
        row = {"Callsign": "JA1TEST", "Date": timestamp.strftime("%Y%m%d"), "Time": timestamp.strftime("%H%MZ"),
               "Frequency": "14074", "Spot Mode": "USB", "Reliability": "50", "Country": "jApAn"}
        snapshot = parse_grid(json.dumps({"ok": True, "rows": [
            row,
            dict(row, Reliability="49"),  # duplicate below the threshold
            dict(row, Callsign="TEST2", Country="Missing"),
            dict(row, Callsign="TEST3", Reliability=None),
            dict(row, Callsign="TEST4", Country="United States", Frequency="14195"),
            dict(row, Callsign="TEST5", Country="United States", Frequency="21074"),
        ]}))
        config = AppConfig(bands=["40m"], modes=["FT8"], spot_max_age_minutes=1)
        source = Mock()
        source.name = "log4om"
        source.fetch.side_effect = [snapshot, GridSnapshot(status="ok")]
        db = Database(":memory:")
        self.addCleanup(db.close)
        app = AppState(config, db, MockRig(), source)
        self.assertEqual(app.refresh_candidates(now=at(0)), [])
        self.assertEqual(app.refresh_candidates(now=at(5)), [])
        with patch("station_agent.web.server.time.time", return_value=at(5)):
            activity = _build_status(app)["band_opening"]
            self.assertEqual(activity["collecting_minutes"], 5)
            bands = {band["band"]: band for band in activity["bands"]}
            self.assertEqual((bands["20m"]["current"], bands["20m"]["continents"]), (2, {"AS": 1, "?": 1}))
            self.assertEqual(bands["15m"]["continents"], {"NA": 1})
            app.config.modes = ["SSB"]
            bands = {band["band"]: band for band in _build_status(app)["band_opening"]["bands"]}
            self.assertEqual((bands["20m"]["current"], bands["20m"]["continents"]), (1, {"NA": 1}))
            self.assertEqual(bands["15m"]["current"], 0)

    def test_missing_country_files(self):
        self.read(0, spots(0, 1))
        self.assertEqual(self.band(0).continents, {"?": 1})
