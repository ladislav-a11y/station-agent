import tempfile
import time
import unittest
from pathlib import Path

from station_agent.db import Database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")

    def tearDown(self):
        self.db.close()

    def test_filter_preferences_round_trip_and_replace_previous_choice(self):
        self.assertIsNone(self.db.load_filter_preferences())
        self.db.save_filter_preferences(["20m", "15m"], ["SSB", "FT8"])
        self.assertEqual(
            self.db.load_filter_preferences(),
            (["20m", "15m"], ["SSB", "FT8"]),
        )
        self.db.save_filter_preferences(["40m"], ["CW"])
        self.assertEqual(self.db.load_filter_preferences(), (["40m"], ["CW"]))

    def test_autotune_preferences_round_trip_and_replace_previous_choice(self):
        self.assertIsNone(self.db.load_autotune_preferences())
        self.db.save_autotune_preferences(True, False, 30.0, 5.0, 50)
        self.assertEqual(
            self.db.load_autotune_preferences(),
            {"enabled": True, "hold": False, "min_hold_seconds": 30.0, "min_reliability_delta": 5.0, "min_reliability": 50},
        )
        self.db.save_autotune_preferences(False, True, 60.0, 8.0, 70)
        self.assertEqual(
            self.db.load_autotune_preferences(),
            {"enabled": False, "hold": True, "min_hold_seconds": 60.0, "min_reliability_delta": 8.0, "min_reliability": 70},
        )

    def test_exclude_worked_qsos_preference_round_trip_and_replace_previous_choice(self):
        self.assertIsNone(self.db.load_exclude_worked_qsos_preference())
        self.db.save_exclude_worked_qsos_preference(True)
        self.assertTrue(self.db.load_exclude_worked_qsos_preference())
        self.db.save_exclude_worked_qsos_preference(False)
        self.assertFalse(self.db.load_exclude_worked_qsos_preference())


    def test_autotune_log(self):
        self.db.log_autotune("OK1ABC", 14_195_000, "SSB", "test reason")
        history = self.db.autotune_history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["callsign"], "OK1ABC")
        self.assertEqual(history[0]["reason"], "test reason")


    def test_qso_history_is_explicit_and_newest_first(self):
        self.assertEqual(self.db.recent_qsos(), [])
        self.db.log_qso("OK1ABC", 14_195_000, "SSB", "20m", 123.4, "první", ts=10)
        self.db.log_qso("W1AW", 7_030_000, "CW", "40m", None, ts=20)
        history = self.db.recent_qsos()
        self.assertEqual([row["callsign"] for row in history], ["W1AW", "OK1ABC"])
        self.assertEqual(history[1]["bearing_deg"], 123.4)


class ClearAllDataTests(unittest.TestCase):
    def setUp(self):
        self.db = Database(":memory:")

    def tearDown(self):
        self.db.close()

    def _seed(self, db: Database, now: float) -> None:
        db.log_autotune("OK1ABC", 14_195_000, "SSB", "test reason", ts=now)
        db.log_qso("OK1ABC", 14_195_000, "SSB", "20m", 123.4, "test", ts=now)
        db.save_filter_preferences(["20m"], ["SSB"])
        db.save_autotune_preferences(True, False, 30.0, 5.0, 50)
        db.save_exclude_worked_qsos_preference(True)

    def test_clear_all_data_empties_every_data_table_but_keeps_schema(self):
        now = time.time()
        self._seed(self.db, now)

        removed = self.db.clear_all_data()

        self.assertEqual(self.db.autotune_history(), [])
        self.assertEqual(self.db.recent_qsos(), [])
        self.assertIsNone(self.db.load_filter_preferences())
        self.assertIsNone(self.db.load_autotune_preferences())
        self.assertIsNone(self.db.load_exclude_worked_qsos_preference())
        self.assertEqual(
            removed,
            {
                "autotune_log": 1,
                "qso_history": 1,
                "filter_preferences": 1,
                "autotune_preferences": 1,
                "log4om_filter_preference": 1,
            },
        )

    def test_clear_all_data_on_empty_database_is_a_noop_success(self):
        removed = self.db.clear_all_data()
        self.assertEqual(
            removed,
            {
                "autotune_log": 0,
                "qso_history": 0,
                "filter_preferences": 0,
                "autotune_preferences": 0,
                "log4om_filter_preference": 0,
            },
        )

    def test_clear_all_data_reclaims_disk_space_on_file_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "station.sqlite3"
            with Database(str(db_path)) as db:
                now = time.time()
                for i in range(500):
                    db.log_qso(f"OK1AA{i:03d}", 14_195_000, "SSB", "20m", note="x" * 500, ts=now)
                size_before = db_path.stat().st_size
                db.clear_all_data()
                freelist_count = db._conn.execute("PRAGMA freelist_count").fetchone()[0]
                size_after = db_path.stat().st_size
            self.assertEqual(freelist_count, 0)
            self.assertLess(size_after, size_before)

    def test_clear_all_data_failure_rolls_back_and_raises_instead_of_partial_state(self):
        """Selhání uprostřed čištění (např. DB zavřená/nedostupná jiným
        procesem) nesmí nechat volajícího pokračovat s domněnkou, že je
        databáze čistá -- musí dostat výjimku, ne tichý částečný úspěch."""
        now = time.time()
        self._seed(self.db, now)
        self.db._conn.close()

        with self.assertRaises(RuntimeError):
            self.db.clear_all_data()


class DatabaseFileGrowthTests(unittest.TestCase):
    """Regrese pro nestandardní chování odhalené live testem 03.09.2026:
    soubor `.sqlite3` rostl na disku i přes pravidelné `purge_older_than`,
    protože SQLite bez `auto_vacuum` nevrací uvolněné stránky OS (viz
    Database._enable_incremental_vacuum)."""

    def test_new_file_database_enables_incremental_auto_vacuum(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "station.sqlite3"
            with Database(str(db_path)) as db:
                mode = db._conn.execute("PRAGMA auto_vacuum").fetchone()[0]
                self.assertEqual(mode, 2)  # INCREMENTAL


class DatabaseConstructionFailureTests(unittest.TestCase):
    def test_invalid_sqlite_file_closes_connection_instead_of_leaking_lock(self):
        """Regrese: kdyz `path` miri na existujici soubor, ktery neni platna
        SQLite databaze, `sqlite3.connect()` uspeje (soubor jen otevre), ale
        nasledne `executescript(SCHEMA)` vyhodi sqlite3.DatabaseError. Puvodne
        se `self._conn` v tomto pripade nikdy nezavrelo -- konstruktor selhal
        a instance se nikdy nevratila volajicimu, takze zadny kod nemel
        referenci, kterou by zavrel. Na Windows to drzi OS zamek na souboru,
        ktery pak brani i uklidu docasneho adresare (viz DIAGNOSIS_P5.md)."""
        with tempfile.TemporaryDirectory() as temp_dir:
            bad_path = Path(temp_dir) / "not_a_database.sqlite3"
            bad_path.write_text("not a real sqlite file", encoding="utf-8")
            with self.assertRaises(Exception):
                Database(str(bad_path))
        # Kdyby `self._conn` zustalo otevrene, `TemporaryDirectory.__exit__`
        # (ktery na Windows maze soubory primo) by vyhodil PermissionError
        # misto tichého uklidu -- pokud jsme se dostali sem bez vyjimky,
        # zamek byl uvolnen.


if __name__ == "__main__":
    unittest.main()
