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
can group/badge them.

Field semantics (verified against Occuspace docs and Deer Valley's
wait-times widget, 2026-12-12):
    is_active   The Occuspace sensor is returning valid data. It does
                NOT mean the lift is open.
    wait_count  Estimated headcount in the sensor zone, not a counted
                queue.
    percentage  wait_count / sensor-zone capacity (a fraction, so
                0.99 = 99% zone occupancy). Deer Valley maps the raw
                value to wait buckets: <3 -> "0 - 3 Minutes",
                <=5 -> "4 - 6 Minutes", <=9 -> "7 - 9 Minutes",
                otherwise "10+ Minutes".

Lift open/closed status comes from the MtnPowder feed Deer Valley's
own widget cross-references, matched by canonical lift name. If that
feed is unreachable the snapshot is still written, with status null.

Weather comes from Open-Meteo (free, no API key, non-commercial use,
attribution required), fetched here at export time so each snapshot
carries the weather alongside the lift waits and page visitors never
hit the API themselves. It is model data for the resort area, not
Deer Valley's official snow report. Like lift status, it is
enrichment: if the fetch fails the snapshot is still written, with
weather null.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

MTNPOWDER_URL = "https://www.mtnpowder.com/feed?resortId=49"

# Deer Valley, Park City UT. Open-Meteo snaps this to its model grid
# (verified 2026-12-28: 40.632, -111.486, elevation 2203 m, roughly
# mid-mountain between the 6,570 ft base and 9,570 ft summit).
OPEN_METEO_PARAMS = {
    "latitude": 40.6374,
    "longitude": -111.4783,
    "current": (
        "temperature_2m,apparent_temperature,weather_code,is_day,"
        "wind_speed_10m,wind_gusts_10m,snowfall"
    ),
    "hourly": "temperature_2m,snowfall,weather_code,wind_speed_10m",
    "daily": "snowfall_sum,temperature_2m_max,temperature_2m_min",
    "temperature_unit": "fahrenheit",
    "wind_speed_unit": "mph",
    "timezone": "America/Denver",
    "forecast_days": 2,
}
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
    OPEN_METEO_PARAMS
)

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


def wait_bucket(percentage):
    """Deer Valley's wait bucket for a raw Occuspace percentage value.

    Mirrors the mapping in Deer Valley's wait-times widget JS. Note the
    thresholds compare against the raw fraction (0.99), not percent
    points (99), so a full sensor zone still reads "0 - 3 Minutes".
    """
    if percentage is None or percentage < 3:
        return "0 - 3 Minutes"
    if percentage <= 5:
        return "4 - 6 Minutes"
    if percentage <= 9:
        return "7 - 9 Minutes"
    return "10+ Minutes"


def parse_lift_statuses(payload):
    """Extract {lift name: status} from a MtnPowder feed payload."""
    statuses = {}
    for area in payload.get("MountainAreas") or []:
        for lift in area.get("Lifts") or []:
            name, status = lift.get("Name"), lift.get("Status")
            if name and status:
                statuses[name] = status
    return statuses


def fetch_lift_statuses(url=MTNPOWDER_URL, timeout=15):
    """Fetch MtnPowder lift statuses; {} (not an exception) on failure.

    Status is enrichment: a feed outage must not block publishing the
    Occuspace snapshot.
    """
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "ski-lift-dashboard-export"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"WARNING: lift status feed unavailable: {exc}", file=sys.stderr)
        return {}
    return parse_lift_statuses(payload)


# WMO weather codes as documented by Open-Meteo.
WEATHER_CONDITIONS = {
    0: "Clear",
    1: "Mostly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Rain showers",
    82: "Heavy rain showers",
    85: "Snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}


def cm_to_inches(cm):
    """Open-Meteo reports snowfall in cm even when other units are
    imperial (verified in current_units/hourly_units), so convert
    explicitly. None passes through."""
    if cm is None:
        return None
    return round(cm / 2.54, 2)


def parse_weather(payload):
    """Extract the dashboard weather block from an Open-Meteo payload.

    Returns None for a malformed payload (missing current conditions)
    so the caller can publish weather: null instead of failing.
    Snowfall figures are model estimates, not resort-reported totals:
    snowfall_so_far_in sums today's hourly model snowfall up to the
    current hour; snowfall_forecast_in is the model's full-day total.
    """
    try:
        current = payload["current"]
        temp_f = current["temperature_2m"]
        current_time = current["time"]  # local ISO, e.g. 2026-12-28T10:00
        if temp_f is None or not current_time:
            return None
        today = current_time[:10]
        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        hourly_today = []
        snowfall_so_far_cm = 0.0
        for i, ts in enumerate(times):
            if not ts.startswith(today):
                continue

            def at(key, i=i):
                values = hourly.get(key) or []
                return values[i] if i < len(values) else None

            snow_cm = at("snowfall")
            if ts <= current_time and snow_cm is not None:
                snowfall_so_far_cm += snow_cm
            hourly_today.append(
                {
                    "time": ts[11:16],
                    "hour": int(ts[11:13]),
                    "temp_f": _num(at("temperature_2m")),
                    "snowfall_in": cm_to_inches(snow_cm),
                    "weather_code": _int(at("weather_code")),
                    "wind_mph": _num(at("wind_speed_10m")),
                }
            )
        daily = payload.get("daily") or {}
        daily_dates = daily.get("time") or []
        day_idx = daily_dates.index(today) if today in daily_dates else None

        def daily_at(key):
            if day_idx is None:
                return None
            values = daily.get(key) or []
            return values[day_idx] if day_idx < len(values) else None

        code = _int(current.get("weather_code"))
        elevation_m = _num(payload.get("elevation"))
        return {
            "source": "open-meteo",
            "attribution": "Weather data by Open-Meteo.com",
            "note": (
                "Model weather for the Deer Valley area, "
                "not the resort's official snow report."
            ),
            "latitude": _num(payload.get("latitude")),
            "longitude": _num(payload.get("longitude")),
            "elevation_m": elevation_m,
            "elevation_ft": (
                round(elevation_m * 3.28084) if elevation_m else None
            ),
            "timezone": payload.get("timezone") or "America/Denver",
            "current_time_local": current_time,
            "current": {
                "temp_f": _num(temp_f),
                "feels_like_f": _num(current.get("apparent_temperature")),
                "weather_code": code,
                "condition": WEATHER_CONDITIONS.get(code, "Unknown"),
                # 1 = day, 0 = night; drives the sun/moon icon.
                # None when the feed omits it (UI defaults to day).
                "is_day": (
                    None
                    if current.get("is_day") is None
                    else bool(_int(current.get("is_day")))
                ),
                "wind_mph": _num(current.get("wind_speed_10m")),
                "gust_mph": _num(current.get("wind_gusts_10m")),
                "snowfall_in": cm_to_inches(current.get("snowfall")),
            },
            "today": {
                "date": today,
                "snowfall_so_far_in": cm_to_inches(snowfall_so_far_cm),
                "snowfall_forecast_in": cm_to_inches(
                    daily_at("snowfall_sum")
                ),
                "temp_high_f": _num(daily_at("temperature_2m_max")),
                "temp_low_f": _num(daily_at("temperature_2m_min")),
            },
            "hourly_today": hourly_today,
        }
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def fetch_weather(url=OPEN_METEO_URL, timeout=8):
    """Fetch Open-Meteo weather; None (not an exception) on failure.

    Weather is enrichment: an API outage, slowness, or malformed
    payload must not block publishing the lift snapshot. Short
    timeout, no retries, so a hanging API cannot stall the
    15-minute collection loop.
    """
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "ski-lift-dashboard-export"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        print(f"WARNING: weather feed unavailable: {exc}", file=sys.stderr)
        return None
    weather = parse_weather(payload)
    if weather is None:
        print("WARNING: weather feed returned malformed payload",
              file=sys.stderr)
    return weather


def lift_row_to_dict(row, lift_statuses=None):
    """row: (lift_name, wait_count, percentage, is_active, timestamp)"""
    lift_name, wait_count, percentage, is_active, ts = row
    canonical = base_name(lift_name)
    status = (lift_statuses or {}).get(canonical)
    reporting = bool(is_active)
    pct = _num(percentage)
    return {
        "name": lift_name,
        "base_name": canonical,
        "variant": variant_of(lift_name),
        "wait_count": _int(wait_count),
        "percentage": pct,
        # is_active = sensor returning valid data (Occuspace semantics),
        # kept for compatibility; sensor_reporting says what it means.
        "is_active": reporting,
        "sensor_reporting": reporting,
        "status": status,
        # A wait estimate only means something for an open lift whose
        # sensor is reporting, matching Deer Valley's widget.
        "wait_bucket": (
            wait_bucket(pct) if reporting and status == "Open" else None
        ),
        "timestamp": ts.isoformat() + "Z" if ts is not None else None,
    }


def sort_lifts(lifts):
    """Open+reporting first by percentage desc, then other reporting
    lifts, then sensor-offline lifts by name."""
    def key(lift):
        pct = lift["percentage"]
        if lift["sensor_reporting"] and lift["status"] == "Open":
            group = 0
        elif lift["sensor_reporting"]:
            group = 1
        else:
            group = 2
        return (group, -(pct if pct is not None else -1), lift["name"].lower())

    return sorted(lifts, key=key)


def hourly_row_to_dict(row):
    """row: (hour_bucket, avg_percentage, avg_wait, samples)"""
    bucket, avg_pct, avg_wait, samples = row
    return {
        # Mountain-local hour bucket (no offset; UI labels it as such)
        "hour": bucket.isoformat() if bucket is not None else None,
        "avg_percentage": _num(avg_pct),
        "avg_wait_count": _num(avg_wait),
        "samples": _int(samples),
    }


def busiest_row_to_dict(row):
    """row: (hour_of_day_mountain, avg_percentage, avg_wait, samples)"""
    hour, avg_pct, avg_wait, samples = row
    return {
        "hour_local": _int(hour),
        "hour_utc": _int(hour),  # legacy key; value is Mountain hour
        "avg_percentage": _num(avg_pct),
        "avg_wait_count": _num(avg_wait),
        "samples": _int(samples),
    }



def today_series_to_dict(rows):
    """rows: (lift_name, local_ts, wait_count, percentage) for today.

    Returns {lift: [{time, wait_count, percentage}, ...]} in time order.
    """
    series = {}
    for lift_name, local_ts, wait_count, percentage in rows:
        series.setdefault(lift_name, []).append(
            {
                "time": local_ts.strftime("%H:%M") if local_ts else None,
                "wait_count": _int(wait_count),
                "percentage": _num(percentage),
            }
        )
    return series



def weekly_hourly_series_to_dict(rows):
    """rows: (lift_name, local_date, hour_local, avg_wait, peak_wait,
    samples).

    Returns {lift: [{date, hour, avg_wait_count, peak_wait_count,
    samples}]} in date/hour order for the trailing seven days.
    """
    series = {}
    for lift_name, local_date, hour, avg_wait, peak_wait, samples in rows:
        series.setdefault(lift_name, []).append(
            {
                "date": local_date.isoformat() if local_date else None,
                "hour": _int(hour),
                "avg_wait_count": _num(avg_wait),
                "peak_wait_count": _int(peak_wait),
                "samples": _int(samples),
            }
        )
    return series


def heatmap_row_to_dict(row):
    """row: (local_date, hour_local, avg_wait, samples)"""
    local_date, hour, avg_wait, samples = row
    return {
        "date": local_date.isoformat() if local_date else None,
        "hour": _int(hour),
        "avg_wait_count": _num(avg_wait),
        "samples": _int(samples),
    }


def lift_summary_to_dict(row):
    """row: (lift_name, peak_wait, peak_local_ts, avg_wait, samples,
    share_wait_4plus) for today."""
    lift_name, peak_wait, peak_ts, avg_wait, samples, share = row
    return {
        "name": lift_name,
        "peak_wait_count": _int(peak_wait),
        "peak_time": peak_ts.strftime("%H:%M") if peak_ts else None,
        "avg_wait_count": _num(avg_wait),
        "samples": _int(samples),
        "share_wait_4plus": _num(share),
    }


def build_snapshot(
    latest_rows,
    hourly_rows,
    busiest_rows,
    generated_at=None,
    lift_statuses=None,
    trend_rows=None,
    weather=None,
):
    """Assemble the snapshot dict from raw query rows. Pure function."""
    lifts = sort_lifts(
        [lift_row_to_dict(r, lift_statuses) for r in latest_rows]
    )
    reporting = sum(1 for l in lifts if l["sensor_reporting"])
    open_count = sum(
        1 for l in lifts if l["status"] == "Open" and l["variant"] is None
    )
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
            # active_lift_count kept for compatibility; it counts
            # reporting sensors, not open lifts.
            "active_lift_count": reporting,
            "reporting_lift_count": reporting,
            "open_lift_count": open_count,
            "lift_status_source": (
                "mtnpowder" if lift_statuses else "unavailable"
            ),
            "weather_source": "open-meteo" if weather else "unavailable",
            "total_lift_count": len(lifts),
            "sample": False,
        },
        "lifts": lifts,
        "trend_7d_hourly": [hourly_row_to_dict(r) for r in hourly_rows],
        "busiest_hours": [busiest_row_to_dict(r) for r in busiest_rows],
        "trends": build_trends(trend_rows or {}),
        # null when the weather fetch failed; UI hides the card.
        "weather": weather,
    }


def build_trends(trend_rows):
    """Assemble trend payloads from raw query rows. Pure function.

    All trend aggregates cover canonical lifts only (no Hub3/Summer/
    Winter variants), reporting sensors, lift hours (08:30-16:30
    Mountain), and lifts known open; pre-status history (status NULL)
    is included and flagged via meta in the UI as approximate.
    """
    today_date = trend_rows.get("today_date")
    comparison_date = trend_rows.get("comparison_date")
    return {
        "timezone": "America/Denver",
        "today_date": today_date.isoformat() if today_date else None,
        # The comparison baseline is the same weekday one week ago
        # (for example, this Tuesday is compared with last Tuesday),
        # not an average across unlike weekdays.
        "comparison_date": (
            comparison_date.isoformat() if comparison_date else None
        ),
        "today_by_lift": today_series_to_dict(trend_rows.get("today", [])),
        "weekly_hourly_by_lift": weekly_hourly_series_to_dict(
            trend_rows.get("weekly_hourly", [])
        ),
        "heatmap_14d": [
            heatmap_row_to_dict(r) for r in trend_rows.get("heatmap", [])
        ],
        "lift_summary_today": [
            lift_summary_to_dict(r) for r in trend_rows.get("summary", [])
        ],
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

# Trend aggregates share one cleaned base: canonical lifts only,
# reporting sensors, lift hours in Mountain time, and lifts not known
# closed. {status_filter} is filled in once we know whether the
# collector has added the status column yet.
_TREND_BASE = """
WITH base AS (
    SELECT
        lift_name,
        wait_count,
        percentage,
        (timestamp AT TIME ZONE 'UTC'
            AT TIME ZONE 'America/Denver') AS local_ts
    FROM lift_wait_times
    WHERE is_active
      AND percentage IS NOT NULL
      AND lift_name NOT LIKE '%Hub3'
      AND lift_name NOT LIKE '%Summer'
      AND lift_name NOT LIKE '%Winter'
      {status_filter}
      AND (timestamp AT TIME ZONE 'UTC'
            AT TIME ZONE 'America/Denver')::time
            BETWEEN TIME '08:30' AND TIME '16:30'
)
"""

HOURLY_7D_SQL = _TREND_BASE + """
SELECT
    date_trunc('hour', local_ts) AS hour_bucket,
    AVG(percentage) AS avg_percentage,
    AVG(wait_count) AS avg_wait_count,
    COUNT(*) AS samples
FROM base
WHERE local_ts >= (NOW() AT TIME ZONE 'America/Denver') - INTERVAL '7 days'
GROUP BY hour_bucket
ORDER BY hour_bucket
"""

BUSIEST_SQL = _TREND_BASE + """
SELECT
    EXTRACT(HOUR FROM local_ts)::int AS hour_local,
    AVG(percentage) AS avg_percentage,
    AVG(wait_count) AS avg_wait_count,
    COUNT(*) AS samples
FROM base
WHERE local_ts >= (NOW() AT TIME ZONE 'America/Denver') - INTERVAL '30 days'
GROUP BY hour_local
ORDER BY avg_wait_count DESC NULLS LAST
"""

TODAY_SQL = _TREND_BASE + """
SELECT lift_name, local_ts, wait_count, percentage
FROM base
WHERE local_ts::date = (NOW() AT TIME ZONE 'America/Denver')::date
ORDER BY lift_name, local_ts
"""

TREND_DATES_SQL = """
SELECT
    (NOW() AT TIME ZONE 'America/Denver')::date AS today_date,
    ((NOW() AT TIME ZONE 'America/Denver')::date - 7) AS comparison_date
"""


# Trailing seven calendar days including today, at hourly granularity.
# The page derives each lift's daily average from these hourly values,
# so collection cadence does not weight one part of a day more heavily.
WEEKLY_HOURLY_SQL = _TREND_BASE + """
SELECT
    lift_name,
    local_ts::date AS local_date,
    EXTRACT(HOUR FROM local_ts)::int AS hour_local,
    AVG(wait_count) AS avg_wait_count,
    MAX(wait_count) AS peak_wait_count,
    COUNT(*) AS samples
FROM base
WHERE local_ts::date >
      ((NOW() AT TIME ZONE 'America/Denver')::date - 7)
  AND local_ts::date <=
      (NOW() AT TIME ZONE 'America/Denver')::date
GROUP BY lift_name, local_date, hour_local
ORDER BY lift_name, local_date, hour_local
"""

HEATMAP_SQL = _TREND_BASE + """
SELECT
    local_ts::date AS local_date,
    EXTRACT(HOUR FROM local_ts)::int AS hour_local,
    AVG(wait_count) AS avg_wait_count,
    COUNT(*) AS samples
FROM base
WHERE local_ts >= (NOW() AT TIME ZONE 'America/Denver') - INTERVAL '14 days'
GROUP BY local_date, hour_local
ORDER BY local_date, hour_local
"""

SUMMARY_SQL = _TREND_BASE + """
SELECT
    lift_name,
    MAX(wait_count) AS peak_wait_count,
    (ARRAY_AGG(local_ts ORDER BY wait_count DESC NULLS LAST))[1] AS peak_ts,
    AVG(wait_count) AS avg_wait_count,
    COUNT(*) AS samples,
    AVG(CASE WHEN percentage >= 3 THEN 1.0 ELSE 0.0 END)
        AS share_wait_4plus
FROM base
WHERE local_ts::date = (NOW() AT TIME ZONE 'America/Denver')::date
GROUP BY lift_name
ORDER BY peak_wait_count DESC NULLS LAST
"""


def fetch_snapshot(conn):
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(LATEST_SQL)
        latest = cur.fetchall()
        cur.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_name = 'lift_wait_times' AND column_name = 'status'"
        )
        has_status = cur.fetchone() is not None
        status_filter = (
            "AND (status IS NULL OR status = 'Open')" if has_status else ""
        )

        def run(sql):
            cur.execute(sql.format(status_filter=status_filter))
            return cur.fetchall()

        hourly = run(HOURLY_7D_SQL)
        busiest = run(BUSIEST_SQL)
        today_date, comparison_date = run(TREND_DATES_SQL)[0]
        trend_rows = {
            "today_date": today_date,
            "comparison_date": comparison_date,
            "today": run(TODAY_SQL),
            "weekly_hourly": run(WEEKLY_HOURLY_SQL),
            "heatmap": run(HEATMAP_SQL),
            "summary": run(SUMMARY_SQL),
        }
    return build_snapshot(
        latest,
        hourly,
        busiest,
        lift_statuses=fetch_lift_statuses(),
        trend_rows=trend_rows,
        weather=fetch_weather(),
    )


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
        f"({snapshot['meta']['open_lift_count']} open, "
        f"{snapshot['meta']['reporting_lift_count']} sensors reporting), "
        f"latest data {snapshot['meta']['latest_data_at']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
