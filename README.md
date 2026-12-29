# Deer Valley Lift Waits

A free live dashboard of Deer Valley ski lift wait times, served by
GitHub Pages: **https://cmaguire001.github.io/ski-lift-dashboard/**

## How it works

```
Occuspace API ──► private collector repo (GitHub Actions, ~every 15 min)
                      │  writes snapshots
                      ▼
                  Neon Postgres (lift_wait_times)
                      │  export_snapshot.py (private repo Action)
                      ▼
                  data.json ──► this public repo ──► GitHub Pages
                                                        index.html
```

- `index.html` — single-file static dashboard, no build step. Fetches
  `data.json` and leads with trends: insight cards (busiest lift, peak
  hour, today vs the same weekday last week), a Daily/Weekly graph
  dropdown (Daily by default; Weekly shows hourly lines plus a bold
  daily-average trend for the trailing seven days), a 14-day day×hour
  heatmap, lift peaks, then
  current open lifts with Deer Valley's wait buckets and closed /
  sensor-offline lifts collapsed.
- `collect_lift_data.py` records MtnPowder open/closed status with
  each snapshot (status column added idempotently), so trend
  aggregates can exclude closed-but-reporting lifts. Trend queries
  cover canonical lifts only, reporting sensors, and lift hours
  (08:30–16:30 Mountain); pre-status history is approximate.
- `data.json` — snapshot exported from Neon by a scheduled Action in the
  private collector repo. Contains no credentials.
- Database credentials live only in the private repo's Actions secrets.
  This public repo never sees them.

## Data notes

- 47 tracked lifts, including `- Hub3` sensor duplicates and
  Summer/Winter name variants; variants are flagged in the JSON and
  badged in the UI.
- `wait_count` is null for lifts whose sensor is not reporting; the
  UI handles that.
- Field semantics: `is_active` means the Occuspace sensor is
  returning valid data, not that the lift is open. `wait_count` is an
  estimated headcount in the sensor zone and `percentage` is that
  count divided by the zone capacity (0.99 = 99% zone occupancy).
  Deer Valley maps the raw percentage to wait buckets (<3 → 0–3 min,
  ≤5 → 4–6, ≤9 → 7–9, otherwise 10+); the dashboard mirrors that.
  Open/closed status comes from the MtnPowder feed Deer Valley's own
  widget cross-references, matched by lift name at export time.
- Weather in `data.json` comes from
  [Open-Meteo](https://open-meteo.com/) (free, no API key,
  non-commercial use; weather data by Open-Meteo.com), fetched by
  `export_snapshot.py` at export time so visitors never hit the API.
  It is forecast data for the Deer Valley area (grid elevation about
  7,228 ft), not the resort's official snow report, and the UI
  labels it that way. If the fetch fails, the snapshot still
  publishes with `weather: null` and the page hides the card.
- Timestamps in the source table are naive and treated as UTC.
- GitHub Actions schedules are best-effort and get throttled on
  inactive repos, so snapshots can lag. The page shows a staleness
  warning when data is over an hour old.

## Setup (one-time, for the repo owner)

1. **Create this public repo** named `ski-lift-dashboard` under
   `cmaguire001`, and add `index.html`, `data.json`, and this README
   to `main`.
2. **Enable GitHub Pages**: repo Settings → Pages → Source:
   "Deploy from a branch" → Branch: `main`, folder `/ (root)`.
3. **Create a fine-grained PAT**: GitHub Settings → Developer settings
   → Fine-grained tokens → Generate. Repository access: only
   `ski-lift-dashboard`. Permissions: Contents → Read and write.
   Set an expiry and calendar a reminder to rotate it.
4. **In the private collector repo**
   (`Ski_lift_data_analytics-`):
   - Add `export_snapshot.py` at the repo root.
   - Add `publish-dashboard.yml` at `.github/workflows/`.
   - Settings → Secrets and variables → Actions: confirm
     `NEON_CONNECTION` exists (collector already uses it) and add
     `DASHBOARD_PUSH_TOKEN` with the PAT from step 3.
5. **Test it**: private repo → Actions → "Publish lift dashboard
   snapshot" → Run workflow. Confirm a new commit lands here and the
   Pages site updates within a minute or two.

## Local preview

```bash
python3 -m http.server 8000
# open http://localhost:8000 — renders with the bundled sample data.json
```

The bundled `data.json` is sample data (marked `"sample": true`) until
the first real snapshot is published.

Not affiliated with Deer Valley Resort.
