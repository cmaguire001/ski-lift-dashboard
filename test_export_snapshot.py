#!/usr/bin/env python3
"""Unit tests for export_snapshot pure helpers (no database, no network)."""

import io
import json
import unittest
import urllib.error
from datetime import datetime
from unittest import mock

import export_snapshot
from export_snapshot import (
    build_snapshot,
    build_trends,
    cm_to_inches,
    fetch_weather,
    lift_row_to_dict,
    parse_lift_statuses,
    parse_weather,
    wait_bucket,
)

TS = datetime(2026, 12, 12, 15, 57, 42)


class WaitBucketTest(unittest.TestCase):
    def test_deer_valley_thresholds_on_raw_percentage(self):
        # 0.99 = 99% zone occupancy, still the lowest wait bucket.
        self.assertEqual(wait_bucket(0.99), "0 - 3 Minutes")
        self.assertEqual(wait_bucket(None), "0 - 3 Minutes")
        self.assertEqual(wait_bucket(2.99), "0 - 3 Minutes")
        self.assertEqual(wait_bucket(3), "4 - 6 Minutes")
        self.assertEqual(wait_bucket(5), "4 - 6 Minutes")
        self.assertEqual(wait_bucket(5.01), "7 - 9 Minutes")
        self.assertEqual(wait_bucket(9), "7 - 9 Minutes")
        self.assertEqual(wait_bucket(9.01), "10+ Minutes")


class LiftStatusTest(unittest.TestCase):
    def test_parse_lift_statuses(self):
        payload = {
            "MountainAreas": [
                {
                    "Lifts": [
                        {"Name": "Carpenter Express", "Status": "Open"},
                        {"Name": "Crown Point", "Status": "Closed"},
                        {"Name": "No Status"},
                    ]
                },
                {"Lifts": None},
            ]
        }
        self.assertEqual(
            parse_lift_statuses(payload),
            {"Carpenter Express": "Open", "Crown Point": "Closed"},
        )
        self.assertEqual(parse_lift_statuses({}), {})

    def test_wait_bucket_only_for_open_reporting_lift(self):
        statuses = {"Carpenter Express": "Open", "Crown Point": "Closed"}
        open_lift = lift_row_to_dict(
            ("Carpenter Express", 74, 0.99, True, TS), statuses
        )
        self.assertEqual(open_lift["status"], "Open")
        self.assertTrue(open_lift["sensor_reporting"])
        self.assertEqual(open_lift["wait_bucket"], "0 - 3 Minutes")

        closed = lift_row_to_dict(("Crown Point", 1, 0.1, True, TS), statuses)
        self.assertEqual(closed["status"], "Closed")
        self.assertTrue(closed["sensor_reporting"])
        self.assertIsNone(closed["wait_bucket"])

        offline = lift_row_to_dict(
            ("Carpenter Express", None, None, False, TS), statuses
        )
        self.assertFalse(offline["sensor_reporting"])
        self.assertIsNone(offline["wait_bucket"])

    def test_variant_matches_canonical_status(self):
        lift = lift_row_to_dict(
            ("Carpenter Express - Hub3", 0, 0.0, True, TS),
            {"Carpenter Express": "Open"},
        )
        self.assertEqual(lift["status"], "Open")


class BuildSnapshotTest(unittest.TestCase):
    def test_counts_and_sort_order(self):
        rows = [
            ("Crown Point", 1, 0.1, True, TS),       # closed, reporting
            ("Homestake Express", None, None, False, TS),  # sensor offline
            ("Sterling Express", 18, 0.9, True, TS),  # open
            ("Carpenter Express", 74, 0.99, True, TS),  # open, busier
        ]
        statuses = {
            "Carpenter Express": "Open",
            "Sterling Express": "Open",
            "Crown Point": "Closed",
            "Homestake Express": "Open",
        }
        snap = build_snapshot(rows, [], [], lift_statuses=statuses)
        self.assertEqual(
            [l["name"] for l in snap["lifts"]],
            [
                "Carpenter Express",
                "Sterling Express",
                "Crown Point",
                "Homestake Express",
            ],
        )
        meta = snap["meta"]
        self.assertEqual(meta["open_lift_count"], 3)
        self.assertEqual(meta["reporting_lift_count"], 3)
        self.assertEqual(meta["active_lift_count"], 3)
        self.assertEqual(meta["lift_status_source"], "mtnpowder")

    def test_status_feed_unavailable(self):
        snap = build_snapshot(
            [("Carpenter Express", 74, 0.99, True, TS)], [], []
        )
        self.assertIsNone(snap["lifts"][0]["status"])
        self.assertIsNone(snap["lifts"][0]["wait_bucket"])
        self.assertEqual(snap["meta"]["lift_status_source"], "unavailable")


class BuildTrendsTest(unittest.TestCase):
    def test_trend_payload_shapes(self):
        from datetime import date

        trends = build_trends(
            {
                "today_date": date(2026, 12, 29),
                "comparison_date": date(2026, 12, 22),
                "today": [
                    ("Carpenter Express", datetime(2026, 12, 12, 9, 15), 40, 0.99),
                    ("Carpenter Express", datetime(2026, 12, 12, 9, 30), 22, 0.99),
                ],
                "weekly_hourly": [
                    ("Carpenter Express", date(2026, 12, 28), 10, 31.5, 74, 4),
                    ("Carpenter Express", date(2026, 12, 29), 11, 40.0, 90, 4),
                ],
                "heatmap": [(date(2026, 12, 12), 9, 11.2, 36)],
                "summary": [
                    (
                        "Carpenter Express",
                        74,
                        datetime(2026, 12, 12, 9, 57),
                        31.4,
                        8,
                        0.0,
                    )
                ],
            }
        )
        self.assertEqual(
            trends["today_by_lift"]["Carpenter Express"][0],
            {"time": "09:15", "wait_count": 40, "percentage": 0.99},
        )
        self.assertEqual(trends["today_date"], "2026-12-29")
        self.assertEqual(trends["comparison_date"], "2026-12-22")
        self.assertEqual(
            trends["weekly_hourly_by_lift"]["Carpenter Express"],
            [
                {
                    "date": "2026-12-28",
                    "hour": 10,
                    "avg_wait_count": 31.5,
                    "peak_wait_count": 74,
                    "samples": 4,
                },
                {
                    "date": "2026-12-29",
                    "hour": 11,
                    "avg_wait_count": 40.0,
                    "peak_wait_count": 90,
                    "samples": 4,
                },
            ],
        )
        self.assertEqual(trends["heatmap_14d"][0]["date"], "2026-12-12")
        summary = trends["lift_summary_today"][0]
        self.assertEqual(summary["peak_wait_count"], 74)
        self.assertEqual(summary["peak_time"], "09:57")

    def test_empty_trends(self):
        trends = build_trends({})
        self.assertEqual(trends["today_by_lift"], {})
        self.assertEqual(trends["weekly_hourly_by_lift"], {})
        self.assertIsNone(trends["today_date"])
        self.assertIsNone(trends["comparison_date"])
        self.assertEqual(trends["heatmap_14d"], [])

    def test_weekly_hourly_sql_window(self):
        weekly = " ".join(export_snapshot.WEEKLY_HOURLY_SQL.split())
        self.assertIn(
            "local_ts::date > ((NOW() AT TIME ZONE 'America/Denver')::date - 7)",
            weekly,
        )
        self.assertIn(
            "local_ts::date <= (NOW() AT TIME ZONE 'America/Denver')::date",
            weekly,
        )


def sample_weather_payload():
    """Open-Meteo-shaped payload; snowfall values are cm, as the API
    returns them even with temperature_unit=fahrenheit."""
    return {
        "latitude": 40.63195,
        "longitude": -111.486176,
        "elevation": 2203.0,
        "timezone": "America/Denver",
        "current": {
            "time": "2026-12-28T10:00",
            "temperature_2m": 31.6,
            "apparent_temperature": 19.6,
            "weather_code": 73,
            "is_day": 1,
            "wind_speed_10m": 12.6,
            "wind_gusts_10m": 15.4,
            "snowfall": 1.27,
        },
        "hourly": {
            "time": [
                "2026-12-28T08:00",
                "2026-12-28T09:00",
                "2026-12-28T10:00",
                "2026-12-28T11:00",
                "2026-12-29T10:00",
            ],
            "temperature_2m": [26.0, 28.4, 31.6, 33.0, 30.0],
            # cm: 2.54 + 1.27 + 0 so far = 1.5 in; 11:00 is future
            # and must not count toward "so far"; next day excluded.
            "snowfall": [2.54, 1.27, 0.0, 25.4, 25.4],
            "weather_code": [71, 73, 73, 3, 3],
            "wind_speed_10m": [9.0, 14.4, 12.6, 11.0, 8.0],
        },
        "daily": {
            "time": ["2026-12-28", "2026-12-29"],
            "snowfall_sum": [7.62, 0.0],  # cm -> 3.0 in forecast today
            "temperature_2m_max": [36.3, 34.3],
            "temperature_2m_min": [18.5, 23.5],
        },
    }


class WeatherTest(unittest.TestCase):
    def test_cm_to_inches(self):
        self.assertEqual(cm_to_inches(2.54), 1.0)
        self.assertEqual(cm_to_inches(0), 0.0)
        self.assertIsNone(cm_to_inches(None))

    def test_parse_weather_converts_and_labels(self):
        weather = parse_weather(sample_weather_payload())
        self.assertEqual(weather["source"], "open-meteo")
        self.assertEqual(weather["elevation_ft"], 7228)
        current = weather["current"]
        self.assertEqual(current["temp_f"], 31.6)
        self.assertEqual(current["feels_like_f"], 19.6)
        self.assertEqual(current["condition"], "Snow")
        self.assertIs(current["is_day"], True)
        self.assertEqual(current["snowfall_in"], 0.5)  # 1.27 cm
        today = weather["today"]
        self.assertEqual(today["snowfall_so_far_in"], 1.5)
        self.assertEqual(today["snowfall_forecast_in"], 3.0)
        self.assertEqual(today["temp_high_f"], 36.3)
        # Only today's hours are kept for the trend annotation.
        self.assertEqual(
            [h["time"] for h in weather["hourly_today"]],
            ["08:00", "09:00", "10:00", "11:00"],
        )
        self.assertEqual(weather["hourly_today"][0]["snowfall_in"], 1.0)

    def test_parse_weather_malformed_returns_none(self):
        self.assertIsNone(parse_weather({}))
        self.assertIsNone(parse_weather({"current": {}}))
        self.assertIsNone(
            parse_weather(
                {"current": {"time": "2026-12-28T10:00",
                             "temperature_2m": None}}
            )
        )
        self.assertIsNone(parse_weather({"current": "nope"}))
        self.assertIsNone(parse_weather(None))

    def test_is_day_night_and_missing(self):
        payload = sample_weather_payload()
        payload["current"]["is_day"] = 0
        self.assertIs(parse_weather(payload)["current"]["is_day"], False)
        payload = sample_weather_payload()
        del payload["current"]["is_day"]
        self.assertIsNone(parse_weather(payload)["current"]["is_day"])

    def test_open_meteo_url_requests_is_day(self):
        self.assertIn("is_day", export_snapshot.OPEN_METEO_URL)

    def test_unknown_weather_code(self):
        payload = sample_weather_payload()
        payload["current"]["weather_code"] = 1234
        self.assertEqual(
            parse_weather(payload)["current"]["condition"], "Unknown"
        )

    def test_fetch_weather_fail_soft_on_network_error(self):
        with mock.patch.object(
            export_snapshot.urllib.request,
            "urlopen",
            side_effect=urllib.error.URLError("down"),
        ):
            self.assertIsNone(fetch_weather())
        with mock.patch.object(
            export_snapshot.urllib.request,
            "urlopen",
            side_effect=TimeoutError("slow"),
        ):
            self.assertIsNone(fetch_weather())

    def test_fetch_weather_fail_soft_on_malformed_json(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = io.BytesIO(b"not json")
        with mock.patch.object(
            export_snapshot.urllib.request, "urlopen", return_value=fake
        ):
            self.assertIsNone(fetch_weather())

    def test_fetch_weather_parses_live_shape(self):
        body = json.dumps(sample_weather_payload()).encode()
        fake = mock.MagicMock()
        fake.__enter__.return_value = io.BytesIO(body)
        with mock.patch.object(
            export_snapshot.urllib.request, "urlopen", return_value=fake
        ) as urlopen:
            weather = fetch_weather()
        self.assertEqual(weather["current"]["temp_f"], 31.6)
        # Short timeout so a hanging API cannot stall the loop.
        self.assertLessEqual(urlopen.call_args.kwargs["timeout"], 10)

    def test_snapshot_weather_block_and_meta(self):
        weather = parse_weather(sample_weather_payload())
        snap = build_snapshot([], [], [], weather=weather)
        self.assertEqual(snap["weather"]["current"]["temp_f"], 31.6)
        self.assertEqual(snap["meta"]["weather_source"], "open-meteo")
        snap = build_snapshot([], [], [])
        self.assertIsNone(snap["weather"])
        self.assertEqual(snap["meta"]["weather_source"], "unavailable")


if __name__ == "__main__":
    unittest.main()
