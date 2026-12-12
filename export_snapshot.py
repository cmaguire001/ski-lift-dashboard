#!/usr/bin/env python3
"""Export a public JSON snapshot of Deer Valley lift wait times from Neon.

Runs in the PRIVATE collector repo (cmaguire001/Ski_lift_data_analytics-)
via GitHub Actions. The snapshot is pushed to a separate PUBLIC dashboard
repo served by GitHub Pages, so database credentials never leave the
private repo and never reach the browser.

Environment:
    NEON_CONNECTION  Postgres connection string (required, no fallback).

Usage:
    NEON_CONNECTION=... python export_snapshot.py [output_path]

Default output path: data.json

Source table: lift_wait_times
    id, timestamp (naive, assumed UTC), lift_name, wait_count (nullable),
    percentage (numeric), is_active (bool)

Variant handling: the source contains "- Hub3" duplicates and
Summer/Winter name variants for some lifts. Rows are kept as-is (the
dashboard shows exactly what the collector recorded), but each lift is
flagged with "variant": "hub3" | "summer" | "winter" | null so the UI
can group/badge them. Inactive variants are rendered in the collapsed
inactive section by the dashboard, so duplicates do not clutter the
active list.
"""

import json
import os
import sys
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# Pure transform helpers (unit-tested without a database)
# ---------------------------------------------------------------------------


def variant_of(lift_name):
    """Classify a lift name variant, or None for the canonical name."""
    name = lift_name or ""
    if name.endswith("- Hub3"):
        return "hub3"
    if name.endswith("- Summer") or name.endswith(" Summer"):
        return "summer"
    if name.endswith("- Winter") or name.endswith(" Winter"):
        return "winter"
    if "Winter - Hub3" in name:
        return "hub3"
    return None


def base_name(lift_name):
    """Strip variant suffixes to get the canonical lift name."""
    name = lift_name or ""
    for suffix in (" Winter - Hub3", " - Hub3", " - Summer", " - Winter",
                   " Summer", " Winter"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _num(value):
    """Convert Decimal/int/float/None to float/None for JSON."""
    if value is None:
        return None
    return float(value)


def _int(value):
    if value is None:
        return None
    return int(value)


def lift_row_to_dict(row):
    """row: (lift_name, wait_count, percentage, is_active, timestamp)"""
    lift_name, wait_count, percentage, is_active, ts = row
    return {
        "name": lift_name,
        "base_name": base_name(lift_name),
        "variant": variant_of(lift_name),
        "wait_count": _int(wait_count),
        "percentage": _num(percentage),
        "is_active": bool(is_active),
        "timestamp": ts.isoformat() + "Z" if ts is not None else None,
    }


def sort_lifts(lifts):
    """Active first by percentage desc (NULLs last), then inactive by name."""
    def key(lift):
        pct = lift["percentage"]
        return (
            0 if lift["is_active"] else 1,
            -(pct if pct is not None else -1),
            lift["name"].lower(),
        )

    return sorted(lifts, key=key)


def hourly_row_to_dict(row):
    """row: (hour_bucket, avg_percentage, avg_wait, samples)"""
    bucket, avg_pct, avg_wait, samples = row
    return {
        "hour": bucket.isoformat() + "Z" if bucket is not None else None,
        "avg_percentage": _num(avg_pct),
        "avg_wait_count": _num(avg_wait),
        "samples": _int(samples),
    }


def busiest_row_to_dict(row):
    """row: (hour_of_day_utc, avg_percentage, avg_wait, samples)"""
    hour, avg_pct, avg_wait, samples = row
    return {
        "hour_utc": _int(hour),
        "avg_percentage": _num(avg_pct),
        "avg_wait_count": _num(avg_wait),
        "samples": _int(samples),
    }


def build_snapshot(latest_rows, hourly_rows, busiest_rows, generated_at=None):
    """Assemble the snapshot dict from raw query rows. Pure function."""
    lifts = sort_lifts([lift_row_to_dict(r) for r in latest_rows])
    timestamps = [r[4] for r in latest_rows if r[4] is not None]
    latest_ts = max(timestamps) if timestamps else None
    generated = generated_at or datetime.now(timezone.utc)
    return {
        "meta": {
            "resort": "Deer Valley",
            "generated_at": generated.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "latest_data_at": (
                latest_ts.isoformat() + "Z" if latest_ts is not None else None
            ),
            "timezone_assumption": "lift_wait_times.timestamp is naive; treated as UTC",
            "active_lift_count": sum(1 for l in lifts if l["is_active"]),
            "total_lift_count": len(lifts),
            "sample": False,
        },
        "lifts": lifts,
        "trend_7d_hourly": [hourly_row_to_dict(r) for r in hourly_rows],
        "busiest_hours": [busiest_row_to_dict(r) for r in busiest_rows],
    }


# ---------------------------------------------------------------------------
# Database queries (read-only)
# ---------------------------------------------------------------------------

LATEST_SQL = """
SELECT DISTINCT ON (lift_name)
    lift_name, wait_count, percentage, is_active, timestamp
FROM lift_wait_times
ORDER BY lift_name, timestamp DESC
"""

HOURLY_7D_SQL = """
SELECT
    date_trunc('hour', timestamp) AS hour_bucket,
    AVG(percentage) AS avg_percentage,
    AVG(wait_count) AS avg_wait_count,
    COUNT(*) AS samples
FROM lift_wait_times
WHERE timestamp >= NOW() - INTERVAL '7 days'
  AND is_active
GROUP BY hour_bucket
ORDER BY hour_bucket
"""

BUSIEST_SQL = """
SELECT
    EXTRACT(HOUR FROM timestamp)::int AS hour_utc,
    AVG(percentage) AS avg_percentage,
    AVG(wait_count) AS avg_wait_count,
    COUNT(*) AS samples
FROM lift_wait_times
WHERE timestamp >= NOW() - INTERVAL '30 days'
  AND is_active
GROUP BY hour_utc
ORDER BY avg_percentage DESC NULLS LAST
"""


def fetch_snapshot(conn):
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(LATEST_SQL)
        latest = cur.fetchall()
        cur.execute(HOURLY_7D_SQL)
        hourly = cur.fetchall()
        cur.execute(BUSIEST_SQL)
        busiest = cur.fetchall()
    return build_snapshot(latest, hourly, busiest)


def main(argv):
    output_path = argv[1] if len(argv) > 1 else "data.json"
    connection_string = os.environ.get("NEON_CONNECTION")
    if not connection_string:
        print(
            "ERROR: NEON_CONNECTION environment variable is not set. "
            "Refusing to run without it (no hardcoded fallback).",
            file=sys.stderr,
        )
        return 1

    import psycopg2  # imported lazily so unit tests don't need it

    conn = psycopg2.connect(connection_string)
    try:
        conn.set_session(readonly=True, autocommit=True)
        snapshot = fetch_snapshot(conn)
    finally:
        conn.close()

    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, indent=2)
        fh.write("\n")
    print(
        f"Wrote {output_path}: {snapshot['meta']['total_lift_count']} lifts "
        f"({snapshot['meta']['active_lift_count']} active), "
        f"latest data {snapshot['meta']['latest_data_at']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
