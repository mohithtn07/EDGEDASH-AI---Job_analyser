"""
tests/test_verification.py

Unit tests for edgedash/verification.py.
All checks are pure functions — no network, no DB, no mocks needed.
One passing case + one failing case per check, plus edge cases.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

from edgedash.verification import (
    CheckResult,
    Verdict,
    check_extraction_sanity,
    check_freshness,
    check_gap_sample_size,
    check_score_spread,
    run_all_checks,
)


# ---------------------------------------------------------------------------
# Config stub — only the fields verification.py reads
# ---------------------------------------------------------------------------

def _cfg(
    min_score_spread: int = 10,
    min_score_stdev: float = 5.0,
    max_empty_extraction_pct: float = 20.0,
    max_skills_per_listing: int = 20,
    min_gap_sample: int = 3,
    max_data_age_days: int = 3,
):
    return SimpleNamespace(
        min_score_spread=min_score_spread,
        min_score_stdev=min_score_stdev,
        max_empty_extraction_pct=max_empty_extraction_pct,
        max_skills_per_listing=max_skills_per_listing,
        min_gap_sample=min_gap_sample,
        max_data_age_days=max_data_age_days,
    )


_NOW = datetime(2026, 9, 2, 12, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# check_score_spread
# ---------------------------------------------------------------------------

class TestScoreSpread:
    def test_passes_with_good_spread(self):
        scores = [20, 35, 50, 65, 89]     # spread=69, stdev>>5
        r = check_score_spread(scores, _cfg())
        assert r.passed
        assert r.name == "score_spread"

    def test_fails_when_spread_too_small(self):
        scores = [82, 83, 84, 85, 86]     # spread=4 < 10
        r = check_score_spread(scores, _cfg())
        assert not r.passed
        assert "spread" in r.observed
        assert "4" in r.observed

    def test_fails_when_stdev_too_small(self):
        # All identical — stdev=0
        scores = [50, 50, 50, 50, 50]
        r = check_score_spread(scores, _cfg())
        assert not r.passed
        assert "stdev" in r.message.lower()

    def test_trivial_pass_fewer_than_5(self):
        scores = [30, 80]                  # only 2 scores
        r = check_score_spread(scores, _cfg())
        assert r.passed
        assert "Trivial" in r.message
        assert "n=2" in r.observed

    def test_observed_value_present(self):
        """Rule 37: observed value must appear in the result."""
        scores = [82, 83, 84, 85, 86]
        r = check_score_spread(scores, _cfg())
        assert r.observed  # not empty
        assert not r.passed


# ---------------------------------------------------------------------------
# check_extraction_sanity
# ---------------------------------------------------------------------------

class TestExtractionSanity:
    def test_passes_with_healthy_extractions(self):
        facts = [
            {"required_skills": ["python", "sql", "excel"]},
            {"required_skills": ["aws", "docker"]},
            {"required_skills": ["tableau"]},
        ]
        r = check_extraction_sanity(facts, _cfg())
        assert r.passed

    def test_fails_when_too_many_empty(self):
        # 3 of 4 are empty = 75% > 20% threshold
        facts = [
            {"required_skills": ["python"]},
            {"required_skills": []},
            {"required_skills": []},
            {"required_skills": []},
        ]
        r = check_extraction_sanity(facts, _cfg())
        assert not r.passed
        assert "75" in r.observed or "75%" in r.message

    def test_fails_when_skill_list_too_long(self):
        # 25 skills > max 20 — looks like extractor returned sentences
        facts = [{"required_skills": [f"skill_{i}" for i in range(25)]}]
        r = check_extraction_sanity(facts, _cfg(max_skills_per_listing=20))
        assert not r.passed
        assert "25" in r.observed

    def test_trivial_pass_empty_input(self):
        r = check_extraction_sanity([], _cfg())
        assert r.passed
        assert "Trivial" in r.message


# ---------------------------------------------------------------------------
# check_gap_sample_size
# ---------------------------------------------------------------------------

class TestGapSampleSize:
    def test_passes_when_top_gap_has_enough_listings(self):
        gaps = [{"skill": "kubernetes", "listings_blocked": 10, "opportunity_cost": 7.5}]
        r = check_gap_sample_size(gaps, _cfg(min_gap_sample=3))
        assert r.passed
        assert "kubernetes" in r.observed

    def test_fails_when_top_gap_under_threshold(self):
        gaps = [{"skill": "terraform", "listings_blocked": 2, "opportunity_cost": 1.6}]
        r = check_gap_sample_size(gaps, _cfg(min_gap_sample=3))
        assert not r.passed
        assert "2" in r.observed
        assert "terraform" in r.observed

    def test_trivial_pass_no_gaps(self):
        r = check_gap_sample_size([], _cfg())
        assert r.passed
        assert "Trivial" in r.message

    def test_reads_first_gap_as_top(self):
        """Gaps must be pre-sorted by caller; check reads index 0 as top."""
        gaps = [
            {"skill": "spark", "listings_blocked": 1, "opportunity_cost": 0.8},
            {"skill": "python", "listings_blocked": 50, "opportunity_cost": 40.0},
        ]
        r = check_gap_sample_size(gaps, _cfg(min_gap_sample=3))
        assert not r.passed
        assert "spark" in r.observed


# ---------------------------------------------------------------------------
# check_freshness
# ---------------------------------------------------------------------------

class TestFreshness:
    def test_passes_with_recent_data(self):
        # 1 day old, max is 3
        ts = "2026-09-01T12:00:00+00:00"
        r = check_freshness(ts, _cfg(max_data_age_days=3), _NOW)
        assert r.passed
        assert "1.0" in r.observed

    def test_fails_when_data_too_old(self):
        # 10 days old, max is 3
        ts = "2026-08-23T12:00:00+00:00"
        r = check_freshness(ts, _cfg(max_data_age_days=3), _NOW)
        assert not r.passed
        assert "10.0" in r.observed

    def test_fails_with_no_listings(self):
        r = check_freshness(None, _cfg(), _NOW)
        assert not r.passed
        assert "no listings" in r.observed

    def test_exactly_at_threshold_passes(self):
        # Exactly 3 days ago
        ts = "2026-08-30T12:00:00+00:00"
        r = check_freshness(ts, _cfg(max_data_age_days=3), _NOW)
        assert r.passed

    def test_now_is_parameter(self):
        """now must be a parameter — future-dated now makes fresh data look stale."""
        ts = "2026-09-01T12:00:00+00:00"
        future_now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        r = check_freshness(ts, _cfg(max_data_age_days=3), future_now)
        assert not r.passed


# ---------------------------------------------------------------------------
# run_all_checks
# ---------------------------------------------------------------------------

class TestRunAllChecks:
    def test_passes_when_everything_healthy(self):
        scores = [20, 40, 60, 70, 89]
        facts = [{"required_skills": ["python", "sql"]}] * 5
        gaps = [{"skill": "kubernetes", "listings_blocked": 10, "opportunity_cost": 7.5}]
        ts = "2026-09-01T12:00:00+00:00"

        v = run_all_checks(scores, facts, gaps, ts, _cfg(), _NOW)
        assert v.passed
        assert len(v.failed_checks) == 0
        assert "PASS" in v.summary

    def test_fails_when_one_check_fails(self):
        scores = [82, 83, 84, 85, 86]   # bad spread
        facts = [{"required_skills": ["python"]}] * 5
        gaps = [{"skill": "kubernetes", "listings_blocked": 10, "opportunity_cost": 7.5}]
        ts = "2026-09-01T12:00:00+00:00"

        v = run_all_checks(scores, facts, gaps, ts, _cfg(), _NOW)
        assert not v.passed
        assert any(r.name == "score_spread" for r in v.failed_checks)
        assert "FAIL" in v.summary

    def test_summary_contains_observed_value(self):
        """Rule 37: summary must contain the observed value that failed."""
        scores = [82, 83, 84, 85, 86]
        facts = [{"required_skills": ["python"]}] * 5
        gaps = [{"skill": "k8s", "listings_blocked": 10, "opportunity_cost": 5.0}]
        ts = "2026-09-01T12:00:00+00:00"

        v = run_all_checks(scores, facts, gaps, ts, _cfg(), _NOW)
        assert not v.passed
        # observed value must appear in summary (rule 37)
        assert "observed" in v.summary
