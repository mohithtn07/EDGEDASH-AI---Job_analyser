-- migrate_pipeline_runs.sql
-- Creates the pipeline_runs table for EdgeDash run monitoring.
-- Safe to run multiple times (CREATE TABLE IF NOT EXISTS).
--
-- Apply to Supabase:
--   Supabase dashboard → SQL Editor → paste and run.
-- Apply to local SQLite:
--   python scripts/apply_migration.py
--
-- Fields that the GitHub Actions API CAN provide (via backfill script):
--   run_id, started_at, finished_at, duration_seconds, status
--
-- Fields that the API CANNOT provide (will be NULL for backfilled rows):
--   listings_fetched, duplicates_skipped, listings_scored,
--   gemini_calls, failures, error_message
--   These are only available for new runs instrumented after this migration.

CREATE TABLE IF NOT EXISTS pipeline_runs (
    -- Unique identifier for the GitHub Actions run (workflow run_id as text).
    -- For runs recorded directly by the pipeline, this is a UUID.
    run_id              TEXT PRIMARY KEY,

    -- Wall-clock timestamps (ISO 8601, UTC)
    started_at          TEXT NOT NULL,
    finished_at         TEXT,

    -- Duration in seconds. NULL if finished_at is absent or unparseable.
    duration_seconds    REAL,

    -- Pipeline counters — NULL for backfilled rows (API does not expose them)
    listings_fetched    INTEGER,
    duplicates_skipped  INTEGER,
    listings_scored     INTEGER,
    gemini_calls        INTEGER,
    failures            INTEGER,

    -- "complete" | "partial" | "degraded" | "nothing_to_do" | "failed" | "unknown"
    status              TEXT NOT NULL DEFAULT 'unknown',

    -- Non-null only when status = "failed" or "degraded"
    error_message       TEXT,

    -- Source of this row: "live" (written by run_cycle.py) or "backfill" (from GitHub API)
    source              TEXT NOT NULL DEFAULT 'live'
);

-- Index for the dashboard time-series charts
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started ON pipeline_runs (started_at);
CREATE INDEX IF NOT EXISTS idx_pipeline_runs_status  ON pipeline_runs (status);
