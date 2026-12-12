#!/usr/bin/env python3
"""Unit tests for export_snapshot pure helpers (no database, no network)."""

import unittest
from datetime import datetime

from export_snapshot import (
    build_snapshot,
    build_trends,
    lift_row_to_dict,
    parse_lift_statuses,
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
                "today": [
                    ("Carpenter Express", datetime(2026, 12, 12, 9, 15), 40, 0.99),
                    ("Carpenter Express", datetime(2026, 12, 12, 9, 30), 22, 0.99),
                ],
                "typical": [("Carpenter Express", 9, 18.5, 0.8, 12)],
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
        self.assertEqual(
            trends["typical_by_lift"]["Carpenter Express"][0]["hour"], 9
        )
        self.assertEqual(trends["heatmap_14d"][0]["date"], "2026-12-12")
        summary = trends["lift_summary_today"][0]
        self.assertEqual(summary["peak_wait_count"], 74)
        self.assertEqual(summary["peak_time"], "09:57")

    def test_empty_trends(self):
        trends = build_trends({})
        self.assertEqual(trends["today_by_lift"], {})
        self.assertEqual(trends["heatmap_14d"], [])


if __name__ == "__main__":
    unittest.main()
