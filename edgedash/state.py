"""
edgedash/state.py

Reads cheap system state from storage — counts and max(timestamps) only,
no full table loads. Returns a SystemState dataclass.

`now` is a PARAMETER, never datetime.now() inside this module.
That keeps read_state testable: inject any timestamp, get deterministic output.

Rule 2: all DB access goes through the storage module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from edgedash import storage
from edgedash.config import Config


@dataclass
class SystemState:
    # Fetch state
    last_fetch_at: Optional[str]        # ISO timestamp or None
    hours_since_fetch: Optional[float]  # None if never fetched

    # Scoring state
    unscored_count: int

    # Gap analysis state
    gaps_computed_at: Optional[str]     # ISO timestamp of most recent snapshot
    gaps_stale: bool                    # True if any score is newer than the gap snapshot

    # Previous cycle
    last_cycle_verdict: Optional[str]   # "complete" | "partial" | "nothing_to_do" | None
    last_cycle_at: Optional[str]        # ISO timestamp or None

    def describe(self) -> str:
        """Human-readable state summary, one value per line."""
        lines = [
            f"  last_fetch_at       : {self.last_fetch_at or 'never'}",
            f"  hours_since_fetch   : {self.hours_since_fetch:.1f}" if self.hours_since_fetch is not None else "  hours_since_fetch   : n/a (never fetched)",
            f"  unscored_count      : {self.unscored_count}",
            f"  gaps_computed_at    : {self.gaps_computed_at or 'never'}",
            f"  gaps_stale          : {self.gaps_stale}",
            f"  last_cycle_verdict  : {self.last_cycle_verdict or 'none'}",
            f"  last_cycle_at       : {self.last_cycle_at or 'never'}",
        ]
        return "\n".join(lines)


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    """Parse an ISO timestamp string to an aware datetime, or return None."""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _hours_since(ts: Optional[str], now: datetime) -> Optional[float]:
    """Return hours between ts and now, or None if ts is absent."""
    dt = _parse_iso(ts)
    if dt is None:
        return None
    delta = now - dt
    return delta.total_seconds() / 3600.0


def _gaps_are_stale(gaps_computed_at: Optional[str], last_scored: Optional[str]) -> bool:
    """
    True if there are scored listings that postdate the last gap snapshot.
    Also true if gaps have never been computed but there are scored listings.
    """
    if last_scored is None:
        return False   # nothing scored yet — no stale gaps possible
    if gaps_computed_at is None:
        return True    # scored listings exist but gaps never computed

    gap_dt = _parse_iso(gaps_computed_at)
    score_dt = _parse_iso(last_scored)
    if gap_dt is None or score_dt is None:
        return True    # unparseable — treat as stale to be safe
    return score_dt > gap_dt


def read_state(config: Config, now: datetime) -> SystemState:
    """
    Read system state via cheap storage queries.

    `now` must be passed in — never call datetime.now() inside this function.
    This makes the function deterministic and unit-testable.
    """
    last_fetch = storage.last_fetch_time(config.db_path)
    unscored   = storage.count_unscored(config.db_path)
    gaps_at    = storage.last_gap_computed_at(config.db_path)
    last_score = storage.last_scored_at(config.db_path)
    last_cycle = storage.last_cycle_summary(config.db_path)

    return SystemState(
        last_fetch_at=last_fetch,
        hours_since_fetch=_hours_since(last_fetch, now),
        unscored_count=unscored,
        gaps_computed_at=gaps_at,
        gaps_stale=_gaps_are_stale(gaps_at, last_score),
        last_cycle_verdict=last_cycle.get("status") if last_cycle else None,
        last_cycle_at=last_cycle.get("finished_at") if last_cycle else None,
    )
