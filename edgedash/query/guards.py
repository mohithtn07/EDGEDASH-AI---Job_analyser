"""
edgedash/query/guards.py

Abuse guards for the Ask endpoint (C7-P4).
These run BEFORE any model call — rule 41: validate first.

Guards:
  1. Rate limit: max N questions per 10 minutes per session
  2. Input sanity: length, whitespace, control characters
  3. Injection filter: obvious prompt-injection patterns
  4. Daily cap: global question budget from config

None of these change the routing or phrasing logic.
The dashboard data panels keep working under all conditions — only the ask
box degrades (rule 38 applied to the query layer).
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Deque, Optional


@dataclass
class GuardResult:
    allowed: bool
    reason: str = ""            # shown to user when blocked
    log_reason: str = ""        # logged (may include more detail)
    wait_seconds: Optional[int] = None   # filled on rate-limit blocks


# ---------------------------------------------------------------------------
# 1. Per-session rate limiter (stored in Streamlit session_state by app.py)
# ---------------------------------------------------------------------------

class RateLimiter:
    """Sliding window rate limiter — max N calls per window_seconds."""

    def __init__(self, max_calls: int = 10, window_seconds: int = 600):
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self._timestamps: Deque[float] = deque()

    def check(self) -> GuardResult:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        while self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps.popleft()

        if len(self._timestamps) >= self.max_calls:
            oldest = self._timestamps[0]
            wait = int(self.window_seconds - (now - oldest)) + 1
            return GuardResult(
                allowed=False,
                reason=(
                    f"Rate limit reached ({self.max_calls} questions per "
                    f"{self.window_seconds // 60} minutes). "
                    f"Please wait {wait} seconds."
                ),
                log_reason="rate_limit",
                wait_seconds=wait,
            )
        return GuardResult(allowed=True)

    def record(self) -> None:
        """Record a successful call. Call this AFTER check() returns allowed."""
        self._timestamps.append(time.monotonic())


# ---------------------------------------------------------------------------
# 2. Input sanity checks
# ---------------------------------------------------------------------------

_MAX_QUESTION_LEN = 300
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Injection patterns — cheap filter, not a security boundary.
# Actual security comes from rule 40 (no SQL generation) and rule 42 (model
# never touches the DB). This filter just avoids paying for a model call
# on obvious junk.
_INJECTION_PATTERNS = [
    r"ignore\s+(previous|prior|above|all)\s+instructions?",
    r"system\s+prompt",
    r"you\s+are\s+now\s+a",
    r"forget\s+(everything|all)\s+(you|above)",
    r"act\s+as\s+(if\s+you\s+are|a\s+)",
    r"jailbreak",
    r"dan\s+mode",
    r"override\s+your",
]
_INJECTION_RE = re.compile(
    "|".join(_INJECTION_PATTERNS),
    re.IGNORECASE,
)


def check_input(question: str) -> GuardResult:
    """Validate and sanitise user input before any model call."""
    if not question or not question.strip():
        return GuardResult(
            allowed=False,
            reason="Please enter a question.",
            log_reason="empty_input",
        )

    # Strip control characters first
    cleaned = _CONTROL_CHARS_RE.sub("", question).strip()

    if len(cleaned) > _MAX_QUESTION_LEN:
        return GuardResult(
            allowed=False,
            reason=(
                f"Question is too long ({len(cleaned)} chars, max {_MAX_QUESTION_LEN}). "
                "Please shorten your question."
            ),
            log_reason="too_long",
        )

    if _INJECTION_RE.search(cleaned):
        # Don't explain the filter — return the standard can't-answer message
        return GuardResult(
            allowed=False,
            reason=None,           # app.py will show the standard refusal
            log_reason="rejected: suspicious input",
        )

    return GuardResult(allowed=True)


# ---------------------------------------------------------------------------
# 3. Daily cap check (global, not per-session)
# ---------------------------------------------------------------------------

def check_daily_cap(db_path: str, config: object) -> GuardResult:
    """
    Rule: global daily question budget from config.query_max_daily.
    On exceed, the ask box is disabled but dashboard data panels keep working.
    """
    from edgedash import storage

    used_today = storage.count_queries_today(db_path)
    cap = getattr(config, "query_max_daily", 200)

    if used_today >= cap:
        return GuardResult(
            allowed=False,
            reason=(
                f"Daily question limit reached ({used_today}/{cap}). "
                "The ask feature will reset tomorrow. "
                "The data panels above are unaffected."
            ),
            log_reason=f"daily_cap_exceeded ({used_today}/{cap})",
        )
    return GuardResult(allowed=True)
