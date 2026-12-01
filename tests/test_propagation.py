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
)


class PropagationTests(unittest.TestCase):
    def test_wind_payloads_and_failures_preserve_kp_sfi(self):
        now = 1_700_000_000.0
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
                    kp_url="https://example.test/kp", sfi_url="https://example.test/sfi",
                )
                with patch("station_agent.propagation.urllib.request.urlopen", side_effect=urlopen):
                    context = service.refresh_if_due(now)
                self.assertTrue(service.verified)
                self.assertIsNone(service.last_error)
                self.assertEqual((context.kp, context.solar_flux), (0.7, 87.0))
                self.assertEqual(context.solar_wind_speed_km_s, expected)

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
            return PropagationContext(
                2.0, 150.0, kwargs["now"], "fixture",
            )

        service = PropagationService(refresh_seconds=3600, fetcher=fetcher)
        first = service.refresh_if_due(1_700_000_000.0)
        second = service.refresh_if_due(1_700_003_599.0)
        self.assertIs(first, second)
        self.assertEqual(len(calls), 1)


    def test_failed_fetch_is_not_retried_before_hour_expires(self):
        calls = []

        def failing_fetcher(**kwargs):
            calls.append(kwargs)
            raise OSError("offline")

        service = PropagationService(refresh_seconds=3600, fetcher=failing_fetcher)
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
            return PropagationContext(
                2.0, 150.0, kwargs["now"], "fixture",
            )

        service = PropagationService(refresh_seconds=3600, fetcher=fetcher)
        self.assertIsNotNone(service.refresh_if_due(1_700_000_000.0))
        self.assertTrue(service.verified)

        self.assertIsNone(service.refresh_if_due(1_700_003_600.0))
        self.assertIsNone(service.context)
        self.assertFalse(service.verified)
        self.assertIn("offline", service.last_error)


if __name__ == "__main__":
    unittest.main()
