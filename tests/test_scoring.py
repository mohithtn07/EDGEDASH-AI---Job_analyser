"""
tests/test_scoring.py

Unit tests for edgedash/scoring.py.
score_listing is a pure function — no mocks, no network, no LLM.
"""

import pytest
from types import SimpleNamespace

from edgedash.scoring import score_listing, build_reason


# ---------------------------------------------------------------------------
# Minimal config stub — only the fields scoring.py reads
# ---------------------------------------------------------------------------

def _config(
    my_skills=None,
    target_seniority="mid",
    target_city="Bengaluru",
    weight_skill_match=0.45,
    weight_seniority_fit=0.25,
    weight_location_fit=0.15,
    weight_recency=0.15,
):
    return SimpleNamespace(
        my_skills=my_skills or ["python", "sql", "excel"],
        target_seniority=target_seniority,
        target_city=target_city,
        weight_skill_match=weight_skill_match,
        weight_seniority_fit=weight_seniority_fit,
        weight_location_fit=weight_location_fit,
        weight_recency=weight_recency,
    )


def _listing(posted_at="2026-08-12"):
    return {"id": "test", "posted_at": posted_at, "location": "Bengaluru"}


def _facts(
    required_skills=None,
    nice_to_have=None,
    seniority="mid",
    years_required=None,
    remote_ok=None,
):
    return {
        "required_skills": required_skills or [],
        "nice_to_have": nice_to_have or [],
        "seniority": seniority,
        "years_required": years_required,
        "remote_ok": remote_ok,
    }


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


class TestPerfectMatch:
    """Candidate has every required skill, exact seniority, city match, posted today."""

    def test_score_near_100(self):
        cfg = _config(my_skills=["python", "sql", "excel"])
        listing = _listing(posted_at="2026-08-12")
        facts = _facts(
            required_skills=["python", "sql", "excel"],
            seniority="mid",
            remote_ok=None,
        )
        # Override location for city match
        listing["location"] = "Bengaluru"
        facts["location"] = "Bengaluru"

        result = score_listing(listing, facts, cfg)
        assert result["score"] >= 80, f"Perfect match should score high, got {result['score']}"
        assert result["reason"]
        assert "components" in result

    def test_components_all_high(self):
        cfg = _config(my_skills=["python", "sql"])
        listing = _listing()
        facts = _facts(required_skills=["python", "sql"], seniority="mid")
        result = score_listing(listing, facts, cfg)
        assert result["components"]["skill_match"] == 1.0
        assert result["components"]["seniority_fit"] == 1.0


class TestZeroMatch:
    """Candidate has none of the required skills."""

    def test_score_low(self):
        cfg = _config(my_skills=["excel"])
        listing = _listing(posted_at="2026-07-01")  # >30 days ago
        facts = _facts(
            required_skills=["kubernetes", "spark", "scala"],
            seniority="senior",  # two bands off "mid"
            remote_ok=False,
        )
        listing["location"] = "San Francisco"
        result = score_listing(listing, facts, cfg)
        assert result["score"] < 30, f"Zero match should score low, got {result['score']}"

    def test_skill_match_component_is_zero(self):
        cfg = _config(my_skills=["excel"])
        listing = _listing()
        facts = _facts(required_skills=["rust", "go", "terraform"])
        result = score_listing(listing, facts, cfg)
        assert result["components"]["skill_match"] == 0.0


class TestEmptyRequiredSkills:
    """required_skills is empty — must not divide by zero."""

    def test_no_crash(self):
        cfg = _config()
        listing = _listing()
        facts = _facts(required_skills=[], nice_to_have=[])
        result = score_listing(listing, facts, cfg)
        # skill_match with no required skills returns 0.5 (neutral)
        assert result["components"]["skill_match"] == 0.5
        assert isinstance(result["score"], int)

    def test_reason_says_no_skills_listed(self):
        cfg = _config()
        listing = _listing()
        facts = _facts(required_skills=[])
        result = score_listing(listing, facts, cfg)
        assert "no required skills listed" in result["reason"]


class TestNullPostedAt:
    """posted_at is None — recency must not crash and must return 0.5."""

    def test_no_crash(self):
        cfg = _config()
        listing = {"id": "x", "posted_at": None, "location": ""}
        facts = _facts()
        result = score_listing(listing, facts, cfg)
        assert result["components"]["recency"] == 0.5
        assert isinstance(result["score"], int)

    def test_missing_posted_at_key(self):
        cfg = _config()
        listing = {"id": "x"}  # no posted_at at all
        facts = _facts()
        result = score_listing(listing, facts, cfg)
        assert result["components"]["recency"] == 0.5


class TestNullRemoteOk:
    """remote_ok is None and location is empty — location_fit must return 0.5."""

    def test_unknown_location_neutral(self):
        cfg = _config()
        listing = {"id": "x", "posted_at": "2026-08-10", "location": ""}
        facts = _facts(remote_ok=None)
        facts["location"] = ""
        result = score_listing(listing, facts, cfg)
        assert result["components"]["location_fit"] == 0.5

    def test_remote_true_is_perfect(self):
        cfg = _config()
        listing = _listing()
        facts = _facts(remote_ok=True)
        result = score_listing(listing, facts, cfg)
        assert result["components"]["location_fit"] == 1.0


class TestSeniorityThreeBandsOff:
    """junior vs lead = 3 bands — seniority_fit must be 0.0."""

    def test_three_bands_is_zero(self):
        cfg = _config(target_seniority="lead")
        listing = _listing()
        facts = _facts(seniority="junior")
        result = score_listing(listing, facts, cfg)
        assert result["components"]["seniority_fit"] == 0.0

    def test_unknown_seniority_is_zero(self):
        """Unknown seniority also returns 0.0 (treated as max distance)."""
        cfg = _config(target_seniority="mid")
        listing = _listing()
        facts = _facts(seniority="unknown")
        result = score_listing(listing, facts, cfg)
        assert result["components"]["seniority_fit"] == 0.0


class TestReasonString:
    """build_reason must mention gaps by name when skills are missing."""

    def test_gap_names_in_reason(self):
        cfg = _config(my_skills=["python"])
        listing = _listing()
        facts = _facts(required_skills=["python", "kubernetes", "spark"])
        result = score_listing(listing, facts, cfg)
        assert "kubernetes" in result["reason"]
        assert "spark" in result["reason"]

    def test_no_gap_clause_when_all_matched(self):
        cfg = _config(my_skills=["python", "sql"])
        listing = _listing()
        facts = _facts(required_skills=["python", "sql"])
        result = score_listing(listing, facts, cfg)
        assert "gap:" not in result["reason"]

    def test_score_is_deterministic(self):
        """Same inputs always produce the same score — the whole point of the class."""
        cfg = _config()
        listing = _listing()
        facts = _facts(required_skills=["python", "sql"], seniority="mid")
        r1 = score_listing(listing, facts, cfg)
        r2 = score_listing(listing, facts, cfg)
        assert r1["score"] == r2["score"]
        assert r1["reason"] == r2["reason"]
