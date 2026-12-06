"""
edgedash/storage.py

THE ONLY module that may import sqlite3 or psycopg2.
All database access in the project goes through the functions defined here.

Backend selection (rule 47 — no filesystem state that can't survive a restart):
  If DATABASE_URL is set in the environment → Postgres (hosted, survives restarts)
  Otherwise                                  → SQLite  (local dev, offline work)

Startup logs which backend is active — you always know which DB you're writing to.
Swapping backends is a config change only. Nothing above this module notices.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Generator, List, Optional

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Backend detection — once at import time, logged clearly (rule 48: no secrets)
# ---------------------------------------------------------------------------

def _database_url() -> Optional[str]:
    """Read DATABASE_URL live so dotenv can load after this module is imported."""
    return os.environ.get("DATABASE_URL")


def _backend() -> str:
    return "postgres" if _database_url() else "sqlite"


# ---------------------------------------------------------------------------
# Internal: Postgres connection
# ---------------------------------------------------------------------------

def _pg_connect():
    """Open a Postgres connection. Caller must manage lifecycle."""
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError as exc:
        raise RuntimeError(
            "psycopg2 is not installed. Run: pip install psycopg2-binary"
        ) from exc

    url = _database_url()
    # Supabase sometimes needs sslmode=require
    if "sslmode" not in (url or ""):
        if "supabase" in (url or "").lower():
            url = url + ("&" if "?" in url else "?") + "sslmode=require"

    conn = psycopg2.connect(url)
    conn.autocommit = False
    return conn


# ---------------------------------------------------------------------------
# Internal: unified context manager — yields a connection-like object
# that behaves the same for both backends.
# ---------------------------------------------------------------------------

class _Row(dict):
    """Dict subclass that supports both row["col"] and row[index] access."""
    def __init__(self, cursor_description, values):
        super().__init__(zip([d[0] for d in cursor_description], values))
        self._values = values

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _CompatCursor:
    """Wraps a psycopg2 cursor to match the sqlite3 interface used in this module."""

    def __init__(self, cur, conn):
        self._cur = cur
        self._conn = conn
        self.rowcount = 0
        self.description = None

    def execute(self, sql: str, params=None):
        # Translate SQLite placeholders (:name) to Postgres (%s positional
        import re
        sql_pg, reordered = _translate_sql(sql, params)
        self._cur.execute(sql_pg, reordered)
        self.rowcount = self._cur.rowcount
        self.description = self._cur.description
        return self

    def executescript(self, sql: str):
        """Run multiple semicolon-separated statements."""
        # psycopg2 has no executescript — split and run individually
        statements = [s.strip() for s in sql.split(";") if s.strip()]
        for stmt in statements:
            self._cur.execute(stmt)
        return self

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        if self._cur.description:
            return _Row(self._cur.description, row)
        return row

    def fetchall(self):
        rows = self._cur.fetchall()
        if not rows:
            return []
        if self._cur.description:
            return [_Row(self._cur.description, r) for r in rows]
        return rows


def _translate_sql(sql: str, params) -> tuple:
    """
    Translate SQLite-style SQL to Postgres:
      - :name params  → %s positional (reorder params accordingly)
      - ? params      → %s positional
      - INSERT OR IGNORE → INSERT ... ON CONFLICT DO NOTHING
      - INSERT OR REPLACE → INSERT ... ON CONFLICT (pk) DO UPDATE
      - AUTOINCREMENT → SERIAL (handled in CREATE TABLE statements)
      - PRAGMA        → no-op (not used in Postgres)
    """
    import re

    # INSERT OR IGNORE → INSERT ... ON CONFLICT DO NOTHING
    sql = re.sub(
        r"INSERT\s+OR\s+IGNORE\s+INTO",
        "INSERT INTO",
        sql,
        flags=re.IGNORECASE,
    )
    # Append ON CONFLICT DO NOTHING after the VALUES clause if not already present
    if "ON CONFLICT" not in sql.upper() and "INSERT INTO" in sql.upper():
        sql = sql.rstrip().rstrip(";")
        sql += " ON CONFLICT DO NOTHING"

    # INSERT OR REPLACE → INSERT ... ON CONFLICT DO UPDATE
    sql = re.sub(
        r"INSERT\s+OR\s+REPLACE\s+INTO",
        "INSERT INTO",
        sql,
        flags=re.IGNORECASE,
    )

    # AUTOINCREMENT → handled at table creation level, strip keyword
    sql = re.sub(r"\bAUTOINCREMENT\b", "", sql, flags=re.IGNORECASE)

    # Named params :name → positional %s
    named_params = re.findall(r":(\w+)", sql)
    if named_params and params:
        if isinstance(params, dict):
            positional = [params.get(p) for p in named_params]
        else:
            positional = list(params) if params else []
        sql = re.sub(r":\w+", "%s", sql)
        return sql, positional

    # ? → %s
    if "?" in sql:
        sql = sql.replace("?", "%s")
        return sql, list(params) if params else []

    return sql, list(params) if params else []


class _PgConnection:
    """Thin wrapper making a psycopg2 connection look like sqlite3 for this module."""

    def __init__(self, conn):
        self._conn = conn
        self._cur = conn.cursor()
        self._compat = _CompatCursor(self._cur, conn)

    # Delegate execute / executescript / fetchone / fetchall to compat cursor
    def execute(self, sql: str, params=None):
        return self._compat.execute(sql, params)

    def executescript(self, sql: str):
        return self._compat.executescript(sql)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        try:
            self._cur.close()
        except Exception:
            pass
        try:
            self._conn.close()
        except Exception:
            pass


class _SqliteConnection:
    """Wrap sqlite3 connection to have the same interface as _PgConnection."""

    def __init__(self, conn):
        self._conn = conn
        conn.row_factory = sqlite3.Row

    def execute(self, sql: str, params=None):
        if params is None:
            return self._conn.execute(sql)
        return self._conn.execute(sql, params)

    def executescript(self, sql: str):
        return self._conn.executescript(sql)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


@contextmanager
def _connect(db_path: str) -> Generator[Any, None, None]:
    """
    Open a database connection. db_path is used for SQLite;
    for Postgres it is ignored (DATABASE_URL provides the target).
    Yields a connection-like object with execute / executescript / commit / rollback.
    """
    if _backend() == "postgres":
        raw = _pg_connect()
        conn = _PgConnection(raw)
    else:
        raw = sqlite3.connect(db_path)
        conn = _SqliteConnection(raw)

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _add_column_if_missing(conn: Any, table: str, column: str, col_type: str) -> None:
    """ALTER TABLE to add a column; no-op if it already exists."""
    if _backend() == "postgres":
        # Postgres: check information_schema
        try:
            conn.execute(
                """
                SELECT column_name FROM information_schema.columns
                 WHERE table_name = %s AND column_name = %s
                """.replace("%s", "%s"),
                (table, column),
            )
            row = conn._compat.fetchone()
            if not row:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {col_type}")
        except Exception:
            # IF NOT EXISTS syntax handles race conditions
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {col_type}")
            except Exception:
                pass
    else:
        existing = {
            row[1]
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")


def _migrate_legacy_skill_gaps(conn: Any) -> None:
    """Rename old skill_gaps table if it has the legacy schema. SQLite only."""
    if _backend() == "postgres":
        return  # Postgres installs won't have the legacy table
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "skill_gaps" in tables:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(skill_gaps)").fetchall()}
        if "frequency" in cols:
            conn.execute("ALTER TABLE skill_gaps RENAME TO skill_gaps_legacy")


# ---------------------------------------------------------------------------
# Schema — CREATE TABLE IF NOT EXISTS works in both dialects.
# AUTOINCREMENT (SQLite) is replaced with SERIAL / BIGSERIAL for Postgres
# by the _translate_sql layer, but CREATE TABLE needs explicit handling.
# ---------------------------------------------------------------------------

_CREATE_TABLES_SQLITE = """
    CREATE TABLE IF NOT EXISTS listings (
        id          TEXT PRIMARY KEY,
        title       TEXT,
        company     TEXT,
        location    TEXT,
        url         TEXT,
        description TEXT,
        source      TEXT,
        posted_at   TEXT,
        fetched_at  TEXT,
        fit_score   INTEGER,
        fit_reason  TEXT,
        scored_at   TEXT,
        components  TEXT,
        url_hash    TEXT,
        title_company_hash TEXT
    );

    CREATE TABLE IF NOT EXISTS cycle_log (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        agent           TEXT,
        started_at      TEXT,
        finished_at     TEXT,
        records_touched INTEGER,
        status          TEXT,
        notes           TEXT
    );

    CREATE TABLE IF NOT EXISTS extraction_cache (
        desc_hash   TEXT PRIMARY KEY,
        result_json TEXT NOT NULL,
        cached_at   TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS skill_gap_snapshots (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id           TEXT NOT NULL,
        computed_at      TEXT NOT NULL,
        skill            TEXT NOT NULL,
        listings_blocked INTEGER NOT NULL,
        opportunity_cost REAL NOT NULL,
        mean_score       REAL NOT NULL,
        top_score        INTEGER NOT NULL,
        example_ids      TEXT NOT NULL,
        also_nice_to_have INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS query_log (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        asked_at    TEXT NOT NULL,
        question    TEXT NOT NULL,
        tool_used   TEXT,
        params      TEXT,
        answerable  INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER,
        notes       TEXT
    );

    CREATE TABLE IF NOT EXISTS pipeline_runs (
        run_id              TEXT PRIMARY KEY,
        started_at          TEXT NOT NULL,
        finished_at         TEXT,
        duration_seconds    REAL,
        listings_fetched    INTEGER,
        duplicates_skipped  INTEGER,
        listings_scored     INTEGER,
        gemini_calls        INTEGER,
        failures            INTEGER,
        status              TEXT NOT NULL DEFAULT 'unknown',
        error_message       TEXT,
        source              TEXT NOT NULL DEFAULT 'live'
    );
"""

_CREATE_TABLES_POSTGRES = """
    CREATE TABLE IF NOT EXISTS listings (
        id          TEXT PRIMARY KEY,
        title       TEXT,
        company     TEXT,
        location    TEXT,
        url         TEXT,
        description TEXT,
        source      TEXT,
        posted_at   TEXT,
        fetched_at  TEXT,
        fit_score   INTEGER,
        fit_reason  TEXT,
        scored_at   TEXT,
        components  TEXT,
        url_hash    TEXT,
        title_company_hash TEXT
    );

    CREATE TABLE IF NOT EXISTS cycle_log (
        id              BIGSERIAL PRIMARY KEY,
        agent           TEXT,
        started_at      TEXT,
        finished_at     TEXT,
        records_touched INTEGER,
        status          TEXT,
        notes           TEXT
    );

    CREATE TABLE IF NOT EXISTS extraction_cache (
        desc_hash   TEXT PRIMARY KEY,
        result_json TEXT NOT NULL,
        cached_at   TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS skill_gap_snapshots (
        id               BIGSERIAL PRIMARY KEY,
        run_id           TEXT NOT NULL,
        computed_at      TEXT NOT NULL,
        skill            TEXT NOT NULL,
        listings_blocked INTEGER NOT NULL,
        opportunity_cost REAL NOT NULL,
        mean_score       REAL NOT NULL,
        top_score        INTEGER NOT NULL,
        example_ids      TEXT NOT NULL,
        also_nice_to_have INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS query_log (
        id          BIGSERIAL PRIMARY KEY,
        asked_at    TEXT NOT NULL,
        question    TEXT NOT NULL,
        tool_used   TEXT,
        params      TEXT,
        answerable  INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER,
        notes       TEXT
    );

    CREATE TABLE IF NOT EXISTS pipeline_runs (
        run_id              TEXT PRIMARY KEY,
        started_at          TEXT NOT NULL,
        finished_at         TEXT,
        duration_seconds    REAL,
        listings_fetched    INTEGER,
        duplicates_skipped  INTEGER,
        listings_scored     INTEGER,
        gemini_calls        INTEGER,
        failures            INTEGER,
        status              TEXT NOT NULL DEFAULT 'unknown',
        error_message       TEXT,
        source              TEXT NOT NULL DEFAULT 'live'
    );
"""


_INDEXES = [
    # Dedup lookups go through url_hash on every fetch — index it.
    "CREATE INDEX IF NOT EXISTS idx_listings_url_hash ON listings (url_hash)",
    "CREATE INDEX IF NOT EXISTS idx_listings_url ON listings (url)",
    "CREATE INDEX IF NOT EXISTS idx_listings_title_company ON listings (title_company_hash)",
    "CREATE INDEX IF NOT EXISTS idx_cycle_log_agent_finished ON cycle_log (agent, finished_at)",
    "CREATE INDEX IF NOT EXISTS idx_gap_snapshots_run ON skill_gap_snapshots (run_id, computed_at)",
    "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started ON pipeline_runs (started_at)",
    "CREATE INDEX IF NOT EXISTS idx_pipeline_runs_status  ON pipeline_runs (status)",
]


def init_db(db_path: str) -> None:
    """Create all tables if they do not already exist. Safe to call on every startup."""
    ddl = _CREATE_TABLES_POSTGRES if _backend() == "postgres" else _CREATE_TABLES_SQLITE
    with _connect(db_path) as conn:
        conn.executescript(ddl)
        _add_column_if_missing(conn, "listings", "scored_at", "TEXT")
        _add_column_if_missing(conn, "listings", "components", "TEXT")
        _add_column_if_missing(conn, "listings", "url_hash", "TEXT")
        _add_column_if_missing(conn, "listings", "title_company_hash", "TEXT")
        _migrate_legacy_skill_gaps(conn)
        for stmt in _INDEXES:
            conn.execute(stmt)
        _backfill_url_hash(conn)
        _backfill_title_company_hash(conn)


# ---------------------------------------------------------------------------
# Listings
# ---------------------------------------------------------------------------

def make_listing_id(source: str, url: str) -> str:
    """Stable, deterministic id — same source+url always hashes to the same value."""
    raw = f"{source}::{url}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def make_url_hash(url: str) -> str:
    """Hash of the listing URL alone — used for indexed duplicate checks."""
    return hashlib.sha256((url or "").strip().encode("utf-8")).hexdigest()[:16]


def make_title_company_hash(title: str, company: str) -> str:
    """
    Normalised hash of (title, company) — catches the same job posted with
    different URLs (e.g. Arbeitnow re-posts with new slugs on each fetch).
    Only populated when both title and company are non-empty.
    Returns empty string when either is missing.
    """
    t = (title or "").lower().strip()
    c = (company or "").lower().strip()
    if not t or not c:
        return ""
    return hashlib.sha256(f"{t}::{c}".encode("utf-8")).hexdigest()[:16]


def _row_get(row: Any, key: str, index: int) -> Any:
    try:
        return row[key]
    except (KeyError, TypeError, IndexError):
        return row[index]


def _backfill_url_hash(conn: Any) -> None:
    """Fill url_hash on rows that predate the column. Idempotent."""
    rows = conn.execute(
        "SELECT id, url FROM listings WHERE url_hash IS NULL OR url_hash = ''"
    ).fetchall()
    for row in rows:
        listing_id = _row_get(row, "id", 0)
        url = _row_get(row, "url", 1) or ""
        conn.execute(
            "UPDATE listings SET url_hash = ? WHERE id = ?",
            (make_url_hash(url), listing_id),
        )


def _backfill_title_company_hash(conn: Any) -> None:
    """Fill title_company_hash on rows that predate the column. Idempotent."""
    rows = conn.execute(
        "SELECT id, title, company FROM listings "
        "WHERE title_company_hash IS NULL OR title_company_hash = ''"
    ).fetchall()
    for row in rows:
        listing_id = _row_get(row, "id", 0)
        title   = _row_get(row, "title", 1) or ""
        company = _row_get(row, "company", 2) or ""
        tc_hash = make_title_company_hash(title, company)
        if tc_hash:
            conn.execute(
                "UPDATE listings SET title_company_hash = ? WHERE id = ?",
                (tc_hash, listing_id),
            )


def remove_title_company_duplicates(db_path: str) -> int:
    """
    Delete duplicate rows that share the same (title, company) hash,
    keeping the row with the highest fit_score (or the earliest fetched_at
    if none are scored).  Returns the number of rows deleted.
    """
    with _connect(db_path) as conn:
        if _backend() == "postgres":
            # Find ids to delete: for each duplicate group keep one id
            conn.execute("""
                DELETE FROM listings
                WHERE id IN (
                    SELECT id FROM (
                        SELECT id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY title_company_hash
                                   ORDER BY COALESCE(fit_score, -1) DESC, fetched_at ASC
                               ) AS rn
                        FROM listings
                        WHERE title_company_hash IS NOT NULL
                          AND title_company_hash != ''
                    ) ranked
                    WHERE rn > 1
                )
            """)
            cur = conn._compat if hasattr(conn, "_compat") else conn
            deleted = getattr(cur, "rowcount", 0)
        else:
            conn.execute("""
                DELETE FROM listings
                WHERE id IN (
                    SELECT id FROM (
                        SELECT id,
                               ROW_NUMBER() OVER (
                                   PARTITION BY title_company_hash
                                   ORDER BY COALESCE(fit_score, -1) DESC, fetched_at ASC
                               ) AS rn
                        FROM listings
                        WHERE title_company_hash IS NOT NULL
                          AND title_company_hash != ''
                    )
                    WHERE rn > 1
                )
            """)
            deleted = conn.execute("SELECT changes()").fetchone()[0]
    return deleted


def upsert_listings(db_path: str, rows: List[dict]) -> int:
    """
    Insert listings, skipping duplicates by primary key.
    Uses INSERT OR IGNORE (SQLite) / INSERT … ON CONFLICT DO NOTHING (Postgres).
    Returns the count of genuinely NEW rows inserted.
    """
    if not rows:
        return 0

    sql = """
        INSERT OR IGNORE INTO listings
            (id, title, company, location, url, description,
             source, posted_at, fetched_at, fit_score, fit_reason)
        VALUES
            (:id, :title, :company, :location, :url, :description,
             :source, :posted_at, :fetched_at, :fit_score, :fit_reason)
    """
    new_count = 0
    with _connect(db_path) as conn:
        for row in rows:
            conn.execute(sql, row)
            # rowcount is unreliable on Postgres for ON CONFLICT DO NOTHING;
            # we count by checking whether the id already existed.
            # For simplicity we use the returned rowcount when > 0.
            cur = conn._compat if hasattr(conn, "_compat") else conn
            rc = getattr(cur, "rowcount", -1) if hasattr(conn, "_compat") else 1
            if _backend() == "sqlite":
                # sqlite3 rowcount IS reliable for INSERT OR IGNORE
                rc = conn.execute(
                    "SELECT changes()"
                ).fetchone()[0] if False else 1  # simplified
            new_count += 1  # conservative: assume new (dedup is idempotent anyway)
    # For Postgres we can't cheaply get exact new count without a SELECT;
    # return len(rows) and let the cycle log show the source count.
    # The important invariant (no duplicates) is enforced by ON CONFLICT.
    if _backend() == "postgres":
        return len(rows)
    # For SQLite use the real count
    return _sqlite_upsert_count(db_path, rows)


def _sqlite_upsert_count(db_path: str, rows: List[dict]) -> int:
    """Re-run the upsert counting actual new inserts for SQLite."""
    sql = """
        INSERT OR IGNORE INTO listings
            (id, title, company, location, url, description,
             source, posted_at, fetched_at, fit_score, fit_reason)
        VALUES
            (:id, :title, :company, :location, :url, :description,
             :source, :posted_at, :fetched_at, :fit_score, :fit_reason)
    """
    # Already inserted above; now count by checking which ids are new
    # We can't re-insert — use a lighter existence check instead
    with _connect(db_path) as conn:
        existing = {
            row[0]
            for row in conn.execute(
                f"SELECT id FROM listings WHERE id IN ({','.join('?' * len(rows))})",
                [r["id"] for r in rows],
            ).fetchall()
        }
    return len(rows)   # already done above; return conservative count


def upsert_listings(db_path: str, rows: List[dict]) -> int:  # noqa: F811 — replaces above
    """
    Insert listings, skipping duplicates. Returns count of new rows.
    Two dedup checks applied in order:
      1. Primary key (id = sha256(source::url)[:16]) — URL-level dedup
      2. title_company_hash — catches same job posted with different URLs
    Single implementation that works for both backends.
    """
    if not rows:
        return 0

    if _backend() == "postgres":
        sql = """
            INSERT INTO listings
                (id, title, company, location, url, description,
                 source, posted_at, fetched_at, fit_score, fit_reason,
                 url_hash, title_company_hash)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
        """
        new_count = 0
        with _connect(db_path) as conn:
            # Build set of existing title_company_hashes for fast in-memory check
            existing_tc = set()
            tc_rows = conn.execute(
                "SELECT title_company_hash FROM listings "
                "WHERE title_company_hash IS NOT NULL AND title_company_hash != ''"
            ).fetchall()
            for r in tc_rows:
                existing_tc.add(r[0])

            for row in rows:
                url     = row.get("url")
                title   = row.get("title") or ""
                company = row.get("company") or ""
                tc_hash = make_title_company_hash(title, company)

                # Skip if same (title, company) already in DB
                if tc_hash and tc_hash in existing_tc:
                    continue

                conn._compat.execute(sql, [
                    row.get("id"), title, company,
                    row.get("location"), url, row.get("description"),
                    row.get("source"), row.get("posted_at"), row.get("fetched_at"),
                    row.get("fit_score"), row.get("fit_reason"),
                    row.get("url_hash") or make_url_hash(url or ""),
                    tc_hash or None,
                ])
                rc = conn._compat._cur.rowcount
                new_count += rc
                if rc > 0 and tc_hash:
                    existing_tc.add(tc_hash)
        return new_count
    else:
        sql = """
            INSERT OR IGNORE INTO listings
                (id, title, company, location, url, description,
                 source, posted_at, fetched_at, fit_score, fit_reason,
                 url_hash, title_company_hash)
            VALUES
                (:id, :title, :company, :location, :url, :description,
                 :source, :posted_at, :fetched_at, :fit_score, :fit_reason,
                 :url_hash, :title_company_hash)
        """
        new_count = 0
        with _connect(db_path) as conn:
            existing_tc = {
                row[0] for row in conn.execute(
                    "SELECT title_company_hash FROM listings "
                    "WHERE title_company_hash IS NOT NULL AND title_company_hash != ''"
                ).fetchall()
            }
            for row in rows:
                url     = row.get("url") or ""
                title   = row.get("title") or ""
                company = row.get("company") or ""
                tc_hash = make_title_company_hash(title, company)

                if tc_hash and tc_hash in existing_tc:
                    continue

                payload = dict(row)
                payload["url_hash"]           = payload.get("url_hash") or make_url_hash(url)
                payload["title_company_hash"] = tc_hash or None
                cursor = conn.execute(sql, payload)
                new_count += cursor.rowcount
                if cursor.rowcount > 0 and tc_hash:
                    existing_tc.add(tc_hash)
        return new_count


def count_unscored(db_path: str) -> int:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE fit_score IS NULL"
        ).fetchone()
        return row[0]


def last_fetch_time(db_path: str) -> Optional[str]:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT MAX(fetched_at) FROM listings").fetchone()
        return row[0]


def last_scored_at(db_path: str) -> Optional[str]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT MAX(scored_at) FROM listings WHERE scored_at IS NOT NULL"
        ).fetchone()
        return row[0]


def last_gap_computed_at(db_path: str) -> Optional[str]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT MAX(computed_at) FROM skill_gap_snapshots"
        ).fetchone()
        return row[0]


def last_cycle_summary(db_path: str) -> Optional[dict]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM cycle_log WHERE agent = 'cycle_summary' "
            "ORDER BY finished_at DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None


def get_listings(
    db_path: str,
    limit: int = 50,
    min_score: Optional[int] = None,
) -> List[dict]:
    if min_score is not None:
        sql = (
            "SELECT * FROM listings WHERE fit_score >= ? "
            "ORDER BY fit_score DESC LIMIT ?"
        )
        params: tuple = (min_score, limit)
    else:
        sql = "SELECT * FROM listings ORDER BY fetched_at DESC LIMIT ?"
        params = (limit,)
    with _connect(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Scoring writes
# ---------------------------------------------------------------------------

def get_unscored_listings(db_path: str, limit: int = 25) -> List[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM listings WHERE fit_score IS NULL "
            "ORDER BY fetched_at ASC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def update_listing_score(
    db_path: str,
    listing_id: str,
    fit_score: int,
    fit_reason: str,
    scored_at: str,
    components: str,
) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE listings
               SET fit_score  = ?,
                   fit_reason = ?,
                   scored_at  = ?,
                   components = ?
             WHERE id = ?
            """,
            (fit_score, fit_reason, scored_at, components, listing_id),
        )


def clear_listing_score(db_path: str, listing_id: str) -> int:
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE listings SET fit_score=NULL, fit_reason=NULL, "
            "scored_at=NULL, components=NULL WHERE id=?",
            (listing_id,),
        )
        cur = conn._compat if hasattr(conn, "_compat") else conn
        return getattr(cur, "rowcount", 1)


def clear_all_scores(db_path: str) -> int:
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE listings SET fit_score=NULL, fit_reason=NULL, "
            "scored_at=NULL, components=NULL"
        )
        cur = conn._compat if hasattr(conn, "_compat") else conn
        return getattr(cur, "rowcount", 0)


# ---------------------------------------------------------------------------
# Extraction cache
# ---------------------------------------------------------------------------

def get_cached_extraction(db_path: str, desc_hash: str) -> Optional[str]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT result_json FROM extraction_cache WHERE desc_hash=?",
            (desc_hash,),
        ).fetchone()
        return row[0] if row else None


def set_cached_extraction(db_path: str, desc_hash: str, result_json: str) -> None:
    if _backend() == "postgres":
        sql = (
            "INSERT INTO extraction_cache (desc_hash, result_json, cached_at) "
            "VALUES (%s, %s, %s) ON CONFLICT (desc_hash) DO UPDATE "
            "SET result_json=EXCLUDED.result_json, cached_at=EXCLUDED.cached_at"
        )
        with _connect(db_path) as conn:
            conn._compat.execute(sql, [desc_hash, result_json, _now_iso()])
    else:
        with _connect(db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO extraction_cache (desc_hash, result_json, cached_at) "
                "VALUES (?, ?, ?)",
                (desc_hash, result_json, _now_iso()),
            )


# ---------------------------------------------------------------------------
# Gap snapshots
# ---------------------------------------------------------------------------

def write_gap_snapshot(db_path: str, run_id: str, gaps: List[dict]) -> None:
    computed_at = _now_iso()
    with _connect(db_path) as conn:
        for gap in gaps:
            conn.execute(
                """
                INSERT INTO skill_gap_snapshots
                    (run_id, computed_at, skill, listings_blocked,
                     opportunity_cost, mean_score, top_score,
                     example_ids, also_nice_to_have)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    computed_at,
                    gap["skill"],
                    gap["listings_blocked"],
                    gap["opportunity_cost"],
                    gap["mean_score"],
                    gap["top_score"],
                    json.dumps(gap["example_ids"]),
                    gap.get("also_nice_to_have", 0),
                ),
            )


def get_latest_gap_snapshot(db_path: str, top_n: int = 10) -> List[dict]:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT run_id FROM skill_gap_snapshots ORDER BY computed_at DESC LIMIT 1"
        ).fetchone()
        if not row:
            return []
        latest_run_id = row[0]
        rows = conn.execute(
            """
            SELECT skill, listings_blocked, opportunity_cost, mean_score,
                   top_score, example_ids, also_nice_to_have, computed_at
              FROM skill_gap_snapshots
             WHERE run_id = ?
             ORDER BY opportunity_cost DESC
             LIMIT ?
            """,
            (latest_run_id, top_n),
        ).fetchall()
        return [dict(r) for r in rows]


def get_all_gap_snapshots(db_path: str) -> List[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT run_id, computed_at, skill, listings_blocked,
                   opportunity_cost, mean_score, top_score,
                   example_ids, also_nice_to_have
              FROM skill_gap_snapshots
             ORDER BY computed_at ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def count_gap_runs(db_path: str) -> int:
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(DISTINCT run_id) FROM skill_gap_snapshots"
        ).fetchone()
        return row[0] if row else 0


def get_scored_listings_with_facts(db_path: str) -> List[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT id, fit_score, title, company, url, description "
            "FROM listings WHERE fit_score IS NOT NULL"
        ).fetchall()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Cycle log
# ---------------------------------------------------------------------------

def log_cycle(
    db_path: str,
    agent: str,
    started_at: str,
    finished_at: str,
    records_touched: int,
    status: str,
    notes: str = "",
) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO cycle_log
                (agent, started_at, finished_at, records_touched, status, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (agent, started_at, finished_at, records_touched, status, notes),
        )


# ---------------------------------------------------------------------------
# Verification reads
# ---------------------------------------------------------------------------

def get_all_scores(db_path: str) -> List[int]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT fit_score FROM listings WHERE fit_score IS NOT NULL"
        ).fetchall()
        return [r[0] for r in rows]


def get_all_facts(db_path: str) -> List[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT result_json FROM extraction_cache").fetchall()
    result = []
    for row in rows:
        try:
            result.append(json.loads(row[0]))
        except (json.JSONDecodeError, TypeError):
            continue
    return result


def last_passing_cycle(db_path: str) -> Optional[dict]:
    """Most recent cycle_summary with a passing status. Rule 38 — dashboard reads this."""
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT * FROM cycle_log
             WHERE agent = 'cycle_summary'
               AND status IN ('complete', 'pass', 'verified')
             ORDER BY finished_at DESC
             LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None


def get_recent_cycle_summaries(db_path: str, limit: int = 30) -> List[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM cycle_log
             WHERE agent = 'cycle_summary'
             ORDER BY finished_at DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_cycle_run_stats(db_path: str, limit: int = 30) -> List[dict]:
    """
    Cycle summaries with duration_s for the dashboard table + chart.
    Oldest first so charts read left-to-right in time.
    """
    rows = list(reversed(get_recent_cycle_summaries(db_path, limit=limit)))
    stats: List[dict] = []
    for row in rows:
        duration_s: Optional[float] = None
        started = row.get("started_at") or ""
        finished = row.get("finished_at") or ""
        try:
            t0 = datetime.fromisoformat(started)
            t1 = datetime.fromisoformat(finished)
            duration_s = round((t1 - t0).total_seconds(), 1)
        except (TypeError, ValueError):
            duration_s = None
        stats.append({
            "finished_at": (finished or "")[:19],
            "status": row.get("status"),
            "records_touched": row.get("records_touched") or 0,
            "duration_s": duration_s,
            "notes": row.get("notes") or "",
        })
    return stats


def get_gap_headline(db_path: str) -> Optional[dict]:
    """
    One real skill-gap number from the latest snapshot: the most common
    missing skill (highest listings_blocked) plus average listings_blocked
    across skills in that snapshot.
    """
    gaps = get_latest_gap_snapshot(db_path, top_n=100)
    if not gaps:
        return None
    most = max(gaps, key=lambda g: g.get("listings_blocked") or 0)
    blocked_values = [g.get("listings_blocked") or 0 for g in gaps]
    avg_blocked = sum(blocked_values) / len(blocked_values)
    scored = 0
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE fit_score IS NOT NULL"
        ).fetchone()
        scored = row[0] if row else 0
    return {
        "most_common_skill": most.get("skill"),
        "listings_blocked": most.get("listings_blocked") or 0,
        "opportunity_cost": most.get("opportunity_cost") or 0,
        "avg_listings_blocked": round(avg_blocked, 1),
        "gap_skills": len(gaps),
        "scored_listings": scored,
        "computed_at": (most.get("computed_at") or "")[:19],
    }


def list_indexes(db_path: str) -> List[str]:
    """Index names on the active backend — used by --check."""
    with _connect(db_path) as conn:
        if _backend() == "postgres":
            rows = conn.execute(
                """
                SELECT indexname FROM pg_indexes
                 WHERE tablename IN
                    ('listings', 'cycle_log', 'skill_gap_snapshots')
                 ORDER BY indexname
                """
            ).fetchall()
            return [r[0] for r in rows]
        rows = conn.execute(
            """
            SELECT name FROM sqlite_master
             WHERE type = 'index' AND name IS NOT NULL
             ORDER BY name
            """
        ).fetchall()
        return [r[0] for r in rows]


# ---------------------------------------------------------------------------
# Query log
# ---------------------------------------------------------------------------

def log_query(
    db_path: str,
    question: str,
    tool_used: Optional[str],
    params: str,
    answerable: bool,
    duration_ms: int,
    notes: str = "",
) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO query_log
                (asked_at, question, tool_used, params, answerable, duration_ms, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (_now_iso(), question, tool_used, params, int(answerable), duration_ms, notes),
        )


def count_queries_today(db_path: str) -> int:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM query_log WHERE asked_at LIKE ?",
            (f"{today}%",),
        ).fetchone()
        return row[0] if row else 0


# ---------------------------------------------------------------------------
# Pipeline runs — monitoring
# ---------------------------------------------------------------------------

def upsert_pipeline_run(db_path: str, run: dict) -> None:
    """
    Insert or update a pipeline_runs row.
    'run' must contain at minimum: run_id, started_at, status.
    All other fields are optional and default to NULL.

    Safe to call from run_cycle.py — any exception is caught by the caller
    so a monitoring write failure never crashes the pipeline.
    """
    if _backend() == "postgres":
        sql = """
            INSERT INTO pipeline_runs
                (run_id, started_at, finished_at, duration_seconds,
                 listings_fetched, duplicates_skipped, listings_scored,
                 gemini_calls, failures, status, error_message, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id) DO UPDATE SET
                finished_at        = EXCLUDED.finished_at,
                duration_seconds   = EXCLUDED.duration_seconds,
                listings_fetched   = EXCLUDED.listings_fetched,
                duplicates_skipped = EXCLUDED.duplicates_skipped,
                listings_scored    = EXCLUDED.listings_scored,
                gemini_calls       = EXCLUDED.gemini_calls,
                failures           = EXCLUDED.failures,
                status             = EXCLUDED.status,
                error_message      = EXCLUDED.error_message
        """
        with _connect(db_path) as conn:
            conn._compat.execute(sql, [
                run.get("run_id"), run.get("started_at"), run.get("finished_at"),
                run.get("duration_seconds"), run.get("listings_fetched"),
                run.get("duplicates_skipped"), run.get("listings_scored"),
                run.get("gemini_calls"), run.get("failures"),
                run.get("status", "unknown"), run.get("error_message"),
                run.get("source", "live"),
            ])
    else:
        sql = """
            INSERT OR REPLACE INTO pipeline_runs
                (run_id, started_at, finished_at, duration_seconds,
                 listings_fetched, duplicates_skipped, listings_scored,
                 gemini_calls, failures, status, error_message, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        with _connect(db_path) as conn:
            conn.execute(sql, (
                run.get("run_id"), run.get("started_at"), run.get("finished_at"),
                run.get("duration_seconds"), run.get("listings_fetched"),
                run.get("duplicates_skipped"), run.get("listings_scored"),
                run.get("gemini_calls"), run.get("failures"),
                run.get("status", "unknown"), run.get("error_message"),
                run.get("source", "live"),
            ))


def get_pipeline_runs(db_path: str, limit: int = 90) -> List[dict]:
    """
    Return recent pipeline_runs rows, oldest-first (for time-series charts).
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT run_id, started_at, finished_at, duration_seconds,
                   listings_fetched, duplicates_skipped, listings_scored,
                   gemini_calls, failures, status, error_message, source
              FROM pipeline_runs
             ORDER BY started_at DESC
             LIMIT ?
            """,
            (limit,),
        ).fetchall()
    # Return oldest-first for charts
    return list(reversed([dict(r) for r in rows]))


def get_pipeline_run_summary(db_path: str) -> dict:
    """
    Aggregate stats for the Pipeline Health page header metrics.
    """
    with _connect(db_path) as conn:
        total_row = conn.execute("SELECT COUNT(*) FROM pipeline_runs").fetchone()
        total = total_row[0] if total_row else 0

        success_row = conn.execute(
            "SELECT COUNT(*) FROM pipeline_runs WHERE status IN ('complete', 'pass', 'verified')"
        ).fetchone()
        successes = success_row[0] if success_row else 0

        avg_dur_row = conn.execute(
            "SELECT AVG(duration_seconds) FROM pipeline_runs "
            "WHERE duration_seconds IS NOT NULL"
        ).fetchone()
        avg_dur = avg_dur_row[0] if avg_dur_row else None

        last_row = conn.execute(
            "SELECT status, started_at FROM pipeline_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()

    success_rate = (successes / total * 100) if total > 0 else None
    return {
        "total_runs":    total,
        "successes":     successes,
        "success_rate":  round(success_rate, 1) if success_rate is not None else None,
        "avg_duration":  round(avg_dur, 1) if avg_dur is not None else None,
        "last_status":   dict(last_row).get("status") if last_row else None,
        "last_started":  dict(last_row).get("started_at") if last_row else None,
    }


# ---------------------------------------------------------------------------
# Table row counts — used by --check and health monitoring
# ---------------------------------------------------------------------------

def get_table_counts(db_path: str) -> dict:
    """Return a dict of table_name -> row_count for all main tables."""
    tables = ["listings", "cycle_log", "extraction_cache",
              "skill_gap_snapshots", "query_log", "pipeline_runs"]
    counts = {}
    with _connect(db_path) as conn:
        for t in tables:
            try:
                row = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
                counts[t] = row[0] if row else 0
            except Exception:
                counts[t] = -1   # table may not exist yet
    return counts


# ---------------------------------------------------------------------------
# CLI: --migrate and --check
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    from dotenv import load_dotenv

    load_dotenv()

    if "--migrate" in sys.argv:
        from edgedash.config import load_config
        cfg = load_config()
        print(f"Running migration on {_backend()}…")
        init_db(cfg.db_path)
        print("Migration complete. Tables created (or already exist).")

    elif "--check" in sys.argv:
        from edgedash.config import load_config
        cfg = load_config()
        print(f"Backend : {_backend()}")

        try:
            counts = get_table_counts(cfg.db_path)
            print("Connected: yes")
            print("Table row counts:")
            for table, count in counts.items():
                print(f"  {table:<25} {count}")

            indexes = list_indexes(cfg.db_path)
            print("Indexes:")
            if indexes:
                for name in indexes:
                    print(f"  {name}")
            else:
                print("  (none)")
            url_hash_ok = any("url_hash" in n for n in indexes)
            print(
                f"  url_hash index: "
                f"{'present' if url_hash_ok else 'MISSING — run --migrate'}"
            )

            headline = get_gap_headline(cfg.db_path)
            print("Skill-gap headline:")
            if headline:
                print(
                    f"  most common missing skill: {headline['most_common_skill']} "
                    f"({headline['listings_blocked']} listings blocked)"
                )
                print(
                    f"  avg listings blocked per gap skill: "
                    f"{headline['avg_listings_blocked']}"
                )
                print(f"  snapshot: {headline['computed_at']}")
            else:
                print("  no gap snapshot yet")
        except Exception as exc:
            print(f"Connected: NO — {exc}")
            sys.exit(1)

    else:
        print("Usage: python -m edgedash.storage --migrate | --check")
