from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from station_agent.propagation import (
    PropagationContext,
    PropagationService,
    SOLAR_WIND_SPEED_URL,
    _latest_numeric,
    calculate_band_quality,
)


class PropagationTests(unittest.TestCase):
    def test_wind_payloads_and_failures_preserve_kp_sfi_and_band_quality(self):
        now = 1_700_000_000.0
        quality, _ = calculate_band_quality(0.7, 87.0, "JN79FG", now)
        for payload, expected in (
            ([{"proton_speed": 326, "time_tag": "2026-11-26T10:45:00Z"}], 326),
            ({"WindSpeed": "327.4"}, 327.4),
            ({"WindSpeed": "NaN"}, None),
            (OSError("offline"), None),
        ):
            with self.subTest(payload=payload):
                def urlopen(request, *, timeout):
                    result = {
                        "https://example.test/kp": [{"Kp": 0.7}],
                        "https://example.test/sfi": [{"flux": 87.0}],
                        SOLAR_WIND_SPEED_URL: payload,
                    }[request.full_url]
                    if isinstance(result, OSError):
                        raise result
                    return io.BytesIO(json.dumps(result).encode("utf-8"))

                service = PropagationService(
                    "JN79FG", kp_url="https://example.test/kp", sfi_url="https://example.test/sfi",
                )
                with patch("station_agent.propagation.urllib.request.urlopen", side_effect=urlopen):
                    context = service.refresh_if_due(now)
                self.assertTrue(service.verified)
                self.assertIsNone(service.last_error)
                self.assertEqual((context.kp, context.solar_flux), (0.7, 87.0))
                self.assertEqual(context.solar_wind_speed_km_s, expected)
                self.assertEqual(context.band_quality, quality)

    def test_current_noaa_dict_payload_accepts_capitalized_kp_key(self):
        rows = [
            {"time_tag": "2026-08-31T12:00:00", "Kp": 2.0},
            {"time_tag": "2026-08-31T15:00:00", "Kp": 1.67},
        ]

        self.assertEqual(_latest_numeric(rows, ("kp_index", "kp")), 1.67)

    def test_hourly_cache_calls_fetcher_only_once(self):
        calls = []

        def fetcher(**kwargs):
            calls.append(kwargs)
            quality, detail = calculate_band_quality(2.0, 150.0, "JN79FG", kwargs["now"])
            return PropagationContext(
                2.0, 150.0, kwargs["now"], "fixture", "JN79FG", quality, detail,
            )

        service = PropagationService("JN79FG", refresh_seconds=3600, fetcher=fetcher)
        first = service.refresh_if_due(1_700_000_000.0)
        second = service.refresh_if_due(1_700_003_599.0)
        self.assertIs(first, second)
        self.assertEqual(len(calls), 1)

    def test_outlook_is_band_specific_and_bounded(self):
        quality, detail = calculate_band_quality(2.0, 160.0, "JN79FG", 1_700_000_000.0)
        self.assertEqual(
            set(quality),
            {"160m", "80m", "60m", "40m", "30m", "20m", "17m", "15m", "12m", "10m", "6m"},
        )
        self.assertTrue(all(0.0 <= value <= 1.0 for value in quality.values()))
        self.assertGreater(len(set(quality.values())), 1)
        self.assertIn("QTH JN79FG", detail)

    def test_failed_fetch_is_not_retried_before_hour_expires(self):
        calls = []

        def failing_fetcher(**kwargs):
            calls.append(kwargs)
            raise OSError("offline")

        service = PropagationService("JN79FG", refresh_seconds=3600, fetcher=failing_fetcher)
        self.assertIsNone(service.refresh_if_due(1_700_000_000.0))
        self.assertIsNone(service.refresh_if_due(1_700_000_005.0))
        self.assertEqual(len(calls), 1)
        self.assertFalse(service.verified)
        self.assertIn("offline", service.last_error)

    def test_failed_refresh_discards_old_snapshot_and_marks_source_unverified(self):
        calls = 0

        def fetcher(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("offline")
            quality, detail = calculate_band_quality(2.0, 150.0, "JN79FG", kwargs["now"])
            return PropagationContext(
                2.0, 150.0, kwargs["now"], "fixture", "JN79FG", quality, detail,
            )

        service = PropagationService("JN79FG", refresh_seconds=3600, fetcher=fetcher)
        self.assertIsNotNone(service.refresh_if_due(1_700_000_000.0))
        self.assertTrue(service.verified)

        self.assertIsNone(service.refresh_if_due(1_700_003_600.0))
        self.assertIsNone(service.context)
        self.assertFalse(service.verified)
        self.assertIn("offline", service.last_error)

    def test_higher_kp_reduces_all_band_quality(self):
        quiet, _ = calculate_band_quality(1.0, 150.0, "JN79FG", 1_700_000_000.0)
        storm, _ = calculate_band_quality(8.0, 150.0, "JN79FG", 1_700_000_000.0)
        self.assertTrue(all(storm[band] < quiet[band] for band in quiet))


if __name__ == "__main__":
    unittest.main()
