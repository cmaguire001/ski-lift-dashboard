"""Collect current ski lift wait times from Occuspace into Neon Postgres.

Only secret needed: NEON_CONNECTION (Postgres connection string).
The Occuspace token is extracted at runtime from Deer Valley's public
wait-times widget JS, exactly as a visitor's browser receives it, so
token rotation does not break collection. OCCUSPACE_TOKEN env, if set,
overrides extraction.

Fails loudly (nonzero exit) if either variable is missing, if the API
request fails, or if the database write fails. Inserts one row per lift
into lift_wait_times, unless the newest timestamp already in the
database is at or after the payload timestamp (dedupe).
"""

import os
import re
import sys
from datetime import datetime

import psycopg2
import requests

API_URL = "https://api.occuspace.io/v1/locations/944/now"
WIDGET_JS_URL = (
    "https://report.mtnfeed.com/dvLiftWaitTimes/public/js/deerValleyWinter.js"
)

INSERT_SQL = (
    "INSERT INTO lift_wait_times "
    "(timestamp, lift_name, wait_count, percentage, is_active) "
    "VALUES (%s, %s, %s, %s, %s)"
)


def require_env(name):
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"ERROR: {name} environment variable is not set.")
    return value


def fetch_widget_token():
    """Extract current Bearer token from Deer Valley's public widget JS."""
    resp = requests.get(WIDGET_JS_URL, timeout=30)
    resp.raise_for_status()
    match = re.search(r'"Authorization"\s*:\s*"Bearer\s+([^"]+)"', resp.text)
    if not match:
        match = re.search(r"Bearer\s+([A-Za-z0-9._-]{20,})", resp.text)
    if not match:
        raise SystemExit("ERROR: no Bearer token found in widget JS.")
    return match.group(1)


def main():
    token = os.environ.get("OCCUSPACE_TOKEN") or fetch_widget_token()
    conn_str = require_env("NEON_CONNECTION")

    headers = {"Authorization": f"Bearer {token}"}
    response = requests.get(API_URL, headers=headers, timeout=30)
    response.raise_for_status()
    data = response.json()

    timestamp = data["data"]["timestamp"]
    lifts = data["data"]["childCounts"]
    rows = [
        (timestamp, lift["name"], lift["count"], lift["percentage"], lift["isActive"])
        for lift in lifts
    ]

    conn = psycopg2.connect(conn_str)
    try:
        cur = conn.cursor()
        try:
            cur.execute("SELECT MAX(timestamp) FROM lift_wait_times")
            (max_timestamp,) = cur.fetchone()
            cur.execute("SELECT %s::timestamp", (timestamp,))
            (payload_timestamp,) = cur.fetchone()
            if max_timestamp is not None and max_timestamp >= payload_timestamp:
                print(
                    "Skipped insert: latest database timestamp "
                    f"{max_timestamp} >= payload timestamp "
                    f"{payload_timestamp}; inserted 0 rows."
                )
                return 0
            inserted = 0
            for row in rows:
                cur.execute(INSERT_SQL, row)
                inserted += cur.rowcount
        finally:
            cur.close()
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(
        f"Inserted {inserted} rows into lift_wait_times "
        f"at {datetime.now()} (payload timestamp: {timestamp})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
