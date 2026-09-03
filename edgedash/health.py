"""
edgedash/health.py

Lightweight health reporting. Read-only. No new services.
Exits non-zero if any check fails — wired into GitHub Actions so failures
produce a notification.

Usage:
    python -m edgedash.health

Rule 50: if this module cannot run, the dashboard still renders.
         Health reporting must never take the page down.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone, timedelta
from typing import List, Tuple


# ---------------------------------------------------------------------------
# Check functions — each returns (passed: bool, message: str)
# ---------------------------------------------------------------------------

def check_freshness(db_path: str, max_age_days: int = 3) -> Tuple[bool, str]:
    """Newest listing must be younger than max_age_days."""
    try:
        from edgedash import storage
        ts = storage.last_fetch_time(db_path)
        if not ts:
            return False, "freshness: FAIL — no listings in database"
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds() / 86400
        if age > max_age_days:
            return False, f"freshness: FAIL — newest listing {age:.1f}d old (max {max_age_days}d)"
        return True, f"freshness: OK — newest listing {age:.1f}d old"
    except Exception as exc:
        return False, f"freshness: ERROR — {exc}"


def check_recent_cycle(db_path: str, max_hours: int = 48) -> Tuple[bool, str]:
    """A successful cycle must have run within max_hours."""
    try:
        from edgedash import storage
        cycle = storage.last_passing_cycle(db_path)
        if not cycle:
            return False, f"recent_cycle: FAIL — no successful cycle found"
        ts = cycle.get("finished_at") or ""
        dt = datetime.fromisoformat(ts) if ts else None
        if not dt:
            return False, "recent_cycle: FAIL — could not parse last cycle timestamp"
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_h = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
        if age_h > max_hours:
            return False, f"recent_cycle: FAIL — last success {age_h:.0f}h ago (max {max_hours}h)"
        return True, f"recent_cycle: OK — last success {age_h:.1f}h ago"
    except Exception as exc:
        return False, f"recent_cycle: ERROR — {exc}"


def check_last_three_cycles(db_path: str) -> Tuple[bool, str]:
    """At least one of the last 3 cycles must have passed verification."""
    try:
        from edgedash import storage
        summaries = storage.get_recent_cycle_summaries(db_path, limit=3)
        if not summaries:
            return False, "last_three: FAIL — no cycle summaries found"
        statuses = [r.get("status", "") for r in summaries]
        passing = [s for s in statuses if s in ("complete", "pass", "verified")]
        if not passing:
            return False, f"last_three: FAIL — last 3 cycles all failed: {statuses}"
        return True, f"last_three: OK — {len(passing)}/3 recent cycles passed"
    except Exception as exc:
        return False, f"last_three: ERROR — {exc}"


def check_database(db_path: str) -> Tuple[bool, str]:
    """Database must be reachable."""
    try:
        from edgedash import storage
        counts = storage.get_table_counts(db_path)
        return True, f"database: OK — {counts.get('listings', 0)} listings"
    except Exception as exc:
        return False, f"database: FAIL — {exc}"


# ---------------------------------------------------------------------------
# Run all checks, return overall health
# ---------------------------------------------------------------------------

def run_health_checks(db_path: str) -> Tuple[bool, List[str]]:
    """Run all checks. Returns (all_passed, list_of_messages)."""
    checks = [
        check_database(db_path),
        check_freshness(db_path),
        check_recent_cycle(db_path),
        check_last_three_cycles(db_path),
    ]
    messages = [msg for _, msg in checks]
    all_passed = all(ok for ok, _ in checks)
    return all_passed, messages


# ---------------------------------------------------------------------------
# Streamlit-safe status summary (never raises — rule 50)
# ---------------------------------------------------------------------------

def get_status_label(db_path: str) -> Tuple[str, str]:
    """
    Return (colour, label) for the one-line dashboard status indicator.
    colour: "green" | "orange" | "red"
    Never raises — if anything fails, returns amber with a safe message.
    """
    try:
        from edgedash import storage
        summaries = storage.get_recent_cycle_summaries(db_path, limit=3)

        if not summaries:
            return "orange", "No cycles yet"

        # Check if last cycle was within 24h
        latest = summaries[0]
        ts = latest.get("finished_at") or ""
        try:
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_h = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
        except Exception:
            age_h = 999

        statuses = [r.get("status", "") for r in summaries]
        passing = [s for s in statuses if s in ("complete", "pass", "verified")]
        all_failed = len(passing) == 0

        if all_failed:
            return "red", f"Last 3 cycles failed — data may be stale"
        if age_h > 24:
            return "orange", f"Last cycle {age_h:.0f}h ago — data may be stale"
        return "green", f"Live — last cycle {age_h:.1f}h ago"

    except Exception:
        return "orange", "Status unavailable"


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv()

    from edgedash.config import load_config
    from edgedash import storage

    try:
        cfg = load_config()
        storage.init_db(cfg.db_path)
    except Exception as exc:
        print(f"health: FAIL — could not load config or init db: {exc}")
        sys.exit(1)

    all_passed, messages = run_health_checks(cfg.db_path)

    print("EdgeDash health check")
    print("-" * 40)
    for msg in messages:
        ok_marker = "  " if msg.split(":")[1].strip().startswith("OK") else "!"
        print(f"{ok_marker} {msg}")
    print("-" * 40)

    if all_passed:
        print("Overall: HEALTHY")
        sys.exit(0)
    else:
        print("Overall: UNHEALTHY")
        sys.exit(1)
