"""
edgedash/verification.py

Four plausibility checks for cycle output. Pure functions only.
No LLM, no network, no database reads — all data is passed in.

Rule 34: checks judge, never repair. They return CheckResult; the Orchestrator acts.
Rule 35: plausibility only — no check asserts a score is "correct".
Rule 39: all thresholds come from config.

Showing check_score_spread and check_extraction_sanity first, as required.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class CheckResult:
    name: str
    passed: bool
    observed: str      # human-readable observed value — logged on failure (rule 37)
    threshold: str     # human-readable threshold for context
    message: str       # full sentence explaining what was checked and what happened


@dataclass
class Verdict:
    passed: bool
    failed_checks: List[CheckResult] = field(default_factory=list)
    all_results: List[CheckResult] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if self.passed:
            return f"PASS — {len(self.all_results)} checks passed"
        names = ", ".join(r.name for r in self.failed_checks)
        observed = "; ".join(
            f"{r.name} observed {r.observed} (min {r.threshold})"
            for r in self.failed_checks
        )
        return f"FAIL — {names} — {observed}"


# ---------------------------------------------------------------------------
# check_score_spread
# Catches: LLM score inflation — all scores landing in a narrow band.
# ---------------------------------------------------------------------------


def check_score_spread(scores: List[int], config: object) -> CheckResult:
    """
    FAILS if max - min < min_score_spread OR stdev < min_score_stdev.
    Passes trivially (with a message) if fewer than 5 scores.
    """
    name = "score_spread"
    min_spread = config.min_score_spread
    min_stdev  = config.min_score_stdev

    if len(scores) < 5:
        return CheckResult(
            name=name,
            passed=True,
            observed=f"n={len(scores)}",
            threshold=f"spread>={min_spread}, stdev>={min_stdev}",
            message=f"Trivial pass — only {len(scores)} scores, need 5+ to check distribution.",
        )

    spread = max(scores) - min(scores)
    stdev  = statistics.stdev(scores) if len(scores) > 1 else 0.0

    passed = spread >= min_spread and stdev >= min_stdev
    observed = f"spread={spread}, stdev={stdev:.1f}"

    if passed:
        msg = f"Score distribution OK: {observed} (thresholds: spread>={min_spread}, stdev>={min_stdev})."
    else:
        failing = []
        if spread < min_spread:
            failing.append(f"spread {spread} < {min_spread}")
        if stdev < min_stdev:
            failing.append(f"stdev {stdev:.1f} < {min_stdev}")
        msg = (
            f"Suspect score distribution — {'; '.join(failing)}. "
            "All scores may be inflated or the scorer returned near-identical values."
        )

    return CheckResult(
        name=name,
        passed=passed,
        observed=observed,
        threshold=f"spread>={min_spread}, stdev>={min_stdev}",
        message=msg,
    )


# ---------------------------------------------------------------------------
# check_extraction_sanity
# Catches: broken extractor (empty skills) or extractor returning sentences as skills.
# ---------------------------------------------------------------------------


def check_extraction_sanity(facts_list: List[dict], config: object) -> CheckResult:
    """
    FAILS if:
      - more than max_empty_extraction_pct% of listings have an empty required_skills
      - any listing has more required skills than max_skills_per_listing
    """
    name = "extraction_sanity"
    max_empty_pct  = config.max_empty_extraction_pct
    max_skills     = config.max_skills_per_listing

    if not facts_list:
        return CheckResult(
            name=name,
            passed=True,
            observed="n=0",
            threshold=f"empty<={max_empty_pct}%, max_skills<={max_skills}",
            message="Trivial pass — no extracted facts to check.",
        )

    empty_count  = sum(1 for f in facts_list if not (f.get("required_skills") or []))
    empty_pct    = (empty_count / len(facts_list)) * 100
    max_seen     = max(len(f.get("required_skills") or []) for f in facts_list)

    pct_ok    = empty_pct <= max_empty_pct
    skills_ok = max_seen <= max_skills
    passed    = pct_ok and skills_ok

    observed  = f"empty={empty_pct:.0f}%, max_skills_seen={max_seen}"

    if passed:
        msg = f"Extraction looks healthy: {observed}."
    else:
        issues = []
        if not pct_ok:
            issues.append(
                f"{empty_pct:.0f}% of listings have empty required_skills "
                f"(max allowed {max_empty_pct}%)"
            )
        if not skills_ok:
            issues.append(
                f"one listing has {max_seen} required skills "
                f"(max allowed {max_skills} — likely a sentence returned as skills)"
            )
        msg = "Extraction sanity FAILED: " + "; ".join(issues) + "."

    return CheckResult(
        name=name,
        passed=passed,
        observed=observed,
        threshold=f"empty<={max_empty_pct}%, max_skills<={max_skills}",
        message=msg,
    )


# ---------------------------------------------------------------------------
# check_gap_sample_size
# Catches: ranking a gap computed from only 1-2 listings (a rumour, not a signal).
# ---------------------------------------------------------------------------


def check_gap_sample_size(gaps: List[dict], config: object) -> CheckResult:
    """
    FAILS if the top-ranked gap (by opportunity_cost) was computed from fewer
    than min_gap_sample listings.
    """
    name = "gap_sample_size"
    min_sample = config.min_gap_sample

    if not gaps:
        return CheckResult(
            name=name,
            passed=True,
            observed="n=0 gaps",
            threshold=f"top_gap_sample>={min_sample}",
            message="Trivial pass — no gaps to check.",
        )

    top_gap = gaps[0]
    blocked = top_gap.get("listings_blocked", 0)
    skill   = top_gap.get("skill", "?")
    passed  = blocked >= min_sample
    observed = f"top_gap='{skill}' listings_blocked={blocked}"

    if passed:
        msg = f"Top gap '{skill}' has {blocked} listings — sample size OK (min {min_sample})."
    else:
        msg = (
            f"Top gap '{skill}' is computed from only {blocked} listing(s) "
            f"(min {min_sample} required). This gap may not be a real signal."
        )

    return CheckResult(
        name=name,
        passed=passed,
        observed=observed,
        threshold=f"top_gap_sample>={min_sample}",
        message=msg,
    )


# ---------------------------------------------------------------------------
# check_freshness
# Catches: fetcher silently broken — dashboard showing history, not live data.
# `now` is a PARAMETER — never datetime.now() inside this function (testable).
# ---------------------------------------------------------------------------


def check_freshness(
    latest_fetch_at: Optional[str],
    config: object,
    now: datetime,
) -> CheckResult:
    """
    FAILS if the newest listing is older than max_data_age_days.
    `now` must be passed in — never call datetime.now() inside.
    """
    name = "freshness"
    max_age = config.max_data_age_days

    if not latest_fetch_at:
        return CheckResult(
            name=name,
            passed=False,
            observed="no listings in database",
            threshold=f"age<={max_age} days",
            message="No listings found — the fetcher may never have run.",
        )

    try:
        dt = datetime.fromisoformat(latest_fetch_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        age_days = (now - dt).total_seconds() / 86400.0
    except (ValueError, TypeError) as exc:
        return CheckResult(
            name=name,
            passed=False,
            observed=f"unparseable timestamp: {latest_fetch_at!r}",
            threshold=f"age<={max_age} days",
            message=f"Could not parse latest_fetch_at: {exc}",
        )

    passed   = age_days <= max_age
    observed = f"age={age_days:.1f} days"

    if passed:
        msg = f"Data is fresh: newest listing is {age_days:.1f} days old (max {max_age})."
    else:
        msg = (
            f"Data is stale: newest listing is {age_days:.1f} days old "
            f"(max allowed {max_age}). The fetcher may be broken."
        )

    return CheckResult(
        name=name,
        passed=passed,
        observed=observed,
        threshold=f"age<={max_age} days",
        message=msg,
    )


# ---------------------------------------------------------------------------
# run_all_checks — collects all results, passes only if all pass
# ---------------------------------------------------------------------------


def run_all_checks(
    scores: List[int],
    facts_list: List[dict],
    gaps: List[dict],
    latest_fetch_at: Optional[str],
    config: object,
    now: datetime,
) -> Verdict:
    """
    Run every check and return a Verdict.
    Passes only if ALL checks pass.
    """
    results = [
        check_score_spread(scores, config),
        check_extraction_sanity(facts_list, config),
        check_gap_sample_size(gaps, config),
        check_freshness(latest_fetch_at, config, now),
    ]

    failed = [r for r in results if not r.passed]
    return Verdict(
        passed=len(failed) == 0,
        failed_checks=failed,
        all_results=results,
    )
