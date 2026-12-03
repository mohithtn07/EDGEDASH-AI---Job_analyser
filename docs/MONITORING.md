# EdgeDash — Pipeline Monitoring

## Overview

Each daily GitHub Actions run writes one row to the `pipeline_runs` table in
Supabase (Postgres) or the local SQLite database.  The **Pipeline Health** page
in the Streamlit dashboard reads these rows and plots four charts.

---

## Table: `pipeline_runs`

```sql
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id              TEXT PRIMARY KEY,       -- UUID (live) or GHA run_id (backfill)
    started_at          TEXT NOT NULL,          -- ISO 8601 UTC
    finished_at         TEXT,                   -- ISO 8601 UTC; NULL if still running
    duration_seconds    REAL,                   -- wall-clock seconds; NULL if unfinished
    listings_fetched    INTEGER,                -- total new rows written by Fetcher
    duplicates_skipped  INTEGER,                -- NULL (not tracked at run level yet)
    listings_scored     INTEGER,                -- rows touched by Scorer
    gemini_calls        INTEGER,                -- NULL (Extractor does not count these yet)
    failures            INTEGER,                -- agents that returned status="failed"
    status              TEXT NOT NULL DEFAULT 'unknown',
    error_message       TEXT,                   -- non-null for status="failed" or "degraded"
    source              TEXT NOT NULL DEFAULT 'live'  -- "live" or "backfill"
);
```

**Status values:** `complete` | `partial` | `degraded` | `nothing_to_do` | `failed` | `unknown`

---

## Applying the migration

### Supabase (production)

1. Open your Supabase project → **SQL Editor**.
2. Paste the contents of `scripts/migrate_pipeline_runs.sql`.
3. Click **Run**.

### Local SQLite (development)

```
python scripts/apply_migration.py
```

---

## How monitoring is instrumented

`run_cycle.py` wraps the full `run_cycle()` call in a try/finally block:

- **Before the cycle:** a UUID `run_id` and `started_at` timestamp are recorded.
- **After the cycle (always, even on exception):** `upsert_pipeline_run()` writes the
  row with `finished_at`, `duration_seconds`, counters read from the most recent
  `cycle_log` entries, and the final `status`.
- Any exception inside the monitoring block is swallowed so it **never crashes the pipeline**.

---

## Backfilling historical runs

The `scripts/backfill_pipeline_runs.py` script reads the GitHub Actions API
(`api.github.com/repos/{owner}/{repo}/actions/workflows/cycle.yml/runs`)
and inserts one row per historical run.

### What the GitHub API **can** provide (and this script records)

| Field | Available |
|---|---|
| `run_id` | ✅ GHA workflow run ID |
| `started_at` | ✅ `run_started_at` |
| `finished_at` | ✅ `updated_at` (closest proxy) |
| `duration_seconds` | ✅ computed from above |
| `status` | ✅ mapped from GHA `conclusion` |

### What the API **cannot** provide (left NULL)

| Field | Why null |
|---|---|
| `listings_fetched` | Only in cycle stdout logs, not in API |
| `duplicates_skipped` | Same |
| `listings_scored` | Same |
| `gemini_calls` | Not tracked |
| `failures` | Not tracked at workflow level |
| `error_message` | Not in API response |

These fields will be populated for new runs after the migration is applied.

### Usage

```bash
# Set env vars (or use --token / --repo flags)
export GITHUB_TOKEN=ghp_your_token
export GITHUB_REPO=your-username/edgedash

python scripts/backfill_pipeline_runs.py

# Dry run (print rows without writing)
python scripts/backfill_pipeline_runs.py --dry-run

# Fetch up to 500 runs (5 pages × 100)
python scripts/backfill_pipeline_runs.py --max-pages 5
```

---

## Dashboard: Pipeline Health page

The **Pipeline Health** section in `app.py` reads from `pipeline_runs` and renders:

| Chart | What it shows |
|---|---|
| Run duration over time | `duration_seconds` line chart, oldest → newest |
| Listings fetched vs scored | Side-by-side bar chart per run |
| Failures per run | Bar chart of agent failure count |
| Run status table | All runs with status column |

Header metrics: total runs, success rate, average duration, last run status.

---

## Credentials and secrets

| Variable | Where to set | Purpose |
|---|---|---|
| `DATABASE_URL` | `.env` or Streamlit secrets or GitHub secret | Postgres connection (Supabase) |
| `GEMINI_API_KEY` | Same | LLM for extraction |
| `GITHUB_TOKEN` | `.env` or CLI flag | Backfill script only |

No credentials are printed or logged. `run_cycle.py` logs only the database host name, never the full URL.

---

## Notes

- The table uses `INSERT OR REPLACE` (SQLite) / `ON CONFLICT (run_id) DO UPDATE` (Postgres),
  so re-running the backfill script is idempotent.
- The `source` column distinguishes live runs from backfilled rows in queries and charts.
- The monitoring writes are in a `finally` block in `run_cycle.py` — a failure in the
  monitoring code will never affect the pipeline's exit code.
