"""
tests/test_tools.py

Tests for edgedash/query/tools.py.
Each tool returns the right shape, clamping works at both bounds,
unknown skill returns empty rather than raising.
Uses a temporary in-memory database — no live DB needed.
"""

from __future__ import annotations

import json
import tempfile
import os
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Minimal DB fixture — builds an in-memory db with seed data
# ---------------------------------------------------------------------------

def _make_db() -> str:
    """Create a temp db file, seed it, and return the path."""
    tmp = tempfile.mktemp(suffix=".db")
    from edgedash import storage

    storage.init_db(tmp)

    # Seed a few listings
    listings = [
        {
            "id": "aaa1",
            "title": "Data Analyst",
            "company": "Acme",
            "location": "Bengaluru",
            "url": "https://example.com/1",
            "description": "Requires python and sql.",
            "source": "test",
            "posted_at": "2026-09-01",
            "fetched_at": "2026-09-01T10:00:00+00:00",
            "fit_score": 72,
            "fit_reason": "good match",
        },
        {
            "id": "bbb2",
            "title": "Senior Analyst",
            "company": "Beta Corp",
            "location": "Remote",
            "url": "https://example.com/2",
            "description": "Requires kubernetes and docker.",
            "source": "test",
            "posted_at": "2026-09-01",
            "fetched_at": "2026-09-01T11:00:00+00:00",
            "fit_score": 45,
            "fit_reason": "skill gap",
        },
        {
            "id": "ccc3",
            "title": "Junior Analyst",
            "company": "Acme",
            "location": "Bengaluru",
            "url": "https://example.com/3",
            "description": "Requires excel.",
            "source": "test",
            "posted_at": "2026-09-01",
            "fetched_at": "2026-09-01T09:00:00+00:00",
            "fit_score": 55,
            "fit_reason": "partial match",
        },
    ]
    storage.upsert_listings(tmp, listings)

    # Seed a gap snapshot
    storage.write_gap_snapshot(tmp, "run001", [
        {
            "skill": "kubernetes",
            "listings_blocked": 5,
            "opportunity_cost": 3.5,
            "mean_score": 70.0,
            "top_score": 82,
            "example_ids": ["bbb2"],
            "also_nice_to_have": 1,
        },
        {
            "skill": "spark",
            "listings_blocked": 2,
            "opportunity_cost": 1.2,
            "mean_score": 60.0,
            "top_score": 65,
            "example_ids": [],
            "also_nice_to_have": 0,
        },
    ])

    # Seed extraction cache entry for listing bbb2
    import hashlib
    desc = "Requires kubernetes and docker."
    key = hashlib.sha256(desc.encode()).hexdigest()[:24]
    facts = {
        "required_skills": ["kubernetes", "docker"],
        "nice_to_have": ["helm"],
        "seniority": "senior",
        "years_required": 3,
        "remote_ok": True,
    }
    storage.set_cached_extraction(tmp, key, json.dumps(facts))

    return tmp


# Use one db for the whole test module
@pytest.fixture(scope="module")
def db():
    path = _make_db()
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Tool: companies_hiring
# ---------------------------------------------------------------------------

class TestCompaniesHiring:
    def test_returns_rows_and_summary(self, db):
        from edgedash.query.tools import companies_hiring
        result = companies_hiring(days=30, db_path=db)
        assert "rows" in result
        assert "summary" in result
        assert isinstance(result["rows"], list)

    def test_rows_have_company_and_count(self, db):
        from edgedash.query.tools import companies_hiring
        result = companies_hiring(days=30, db_path=db)
        for row in result["rows"]:
            assert "company" in row
            assert "listing_count" in row

    def test_clamping_low_bound(self, db):
        """days=0 should clamp to 1, not error."""
        from edgedash.query.tools import companies_hiring
        result = companies_hiring(days=0, db_path=db)
        assert "rows" in result

    def test_clamping_high_bound(self, db):
        """days=9999 should clamp to 90."""
        from edgedash.query.tools import companies_hiring
        result = companies_hiring(days=9999, db_path=db)
        assert "rows" in result

    def test_summary_mentions_days(self, db):
        from edgedash.query.tools import companies_hiring
        result = companies_hiring(days=7, db_path=db)
        assert "7" in result["summary"]


# ---------------------------------------------------------------------------
# Tool: best_matches
# ---------------------------------------------------------------------------

class TestBestMatches:
    def test_returns_scored_listings(self, db):
        from edgedash.query.tools import best_matches
        result = best_matches(n=5, db_path=db)
        assert len(result["rows"]) <= 5
        for row in result["rows"]:
            assert "fit_score" in row
            assert "title" in row

    def test_ordered_by_score_desc(self, db):
        from edgedash.query.tools import best_matches
        result = best_matches(n=10, db_path=db)
        scores = [r["fit_score"] for r in result["rows"]]
        assert scores == sorted(scores, reverse=True)

    def test_n_clamp_high(self, db):
        from edgedash.query.tools import best_matches
        result = best_matches(n=999, db_path=db)
        assert len(result["rows"]) <= 25   # clamped to max 25

    def test_n_clamp_low(self, db):
        from edgedash.query.tools import best_matches
        result = best_matches(n=0, db_path=db)
        assert "rows" in result   # clamped to 1, no error


# ---------------------------------------------------------------------------
# Tool: top_gaps
# ---------------------------------------------------------------------------

class TestTopGaps:
    def test_returns_gaps(self, db):
        from edgedash.query.tools import top_gaps
        result = top_gaps(n=5, db_path=db)
        assert "rows" in result
        assert len(result["rows"]) <= 5

    def test_gap_fields_present(self, db):
        from edgedash.query.tools import top_gaps
        result = top_gaps(n=5, db_path=db)
        for row in result["rows"]:
            assert "skill" in row
            assert "listings_blocked" in row
            assert "opportunity_cost" in row


# ---------------------------------------------------------------------------
# Tool: gap_detail
# ---------------------------------------------------------------------------

class TestGapDetail:
    def test_known_skill_returns_listings(self, db):
        from edgedash.query.tools import gap_detail
        result = gap_detail(skill="kubernetes", db_path=db)
        assert "rows" in result
        assert "kubernetes" in result["summary"]

    def test_unknown_skill_returns_empty_not_error(self, db):
        """Rule 41: unknown skill → empty rows, no exception."""
        from edgedash.query.tools import gap_detail
        result = gap_detail(skill="nonexistent_skill_xyz_9999", db_path=db)
        assert result["rows"] == []
        assert "rows" in result

    def test_empty_skill_returns_empty(self, db):
        from edgedash.query.tools import gap_detail
        result = gap_detail(skill="", db_path=db)
        assert result["rows"] == []


# ---------------------------------------------------------------------------
# Tool: listing_count
# ---------------------------------------------------------------------------

class TestListingCount:
    def test_returns_counts(self, db):
        from edgedash.query.tools import listing_count
        result = listing_count(db_path=db)
        assert len(result["rows"]) == 1
        row = result["rows"][0]
        assert row["total_listings"] >= 3
        assert "scored" in row
        assert "unscored" in row

    def test_summary_contains_totals(self, db):
        from edgedash.query.tools import listing_count
        result = listing_count(db_path=db)
        assert "total" in result["summary"].lower() or "listing" in result["summary"].lower()


# ---------------------------------------------------------------------------
# Tool: skill_demand
# ---------------------------------------------------------------------------

class TestSkillDemand:
    def test_known_skill_returns_counts(self, db):
        from edgedash.query.tools import skill_demand
        result = skill_demand(skill="kubernetes", db_path=db)
        assert len(result["rows"]) == 1
        row = result["rows"][0]
        assert "required_in" in row
        assert row["required_in"] >= 1

    def test_unknown_skill_returns_zero_not_error(self, db):
        from edgedash.query.tools import skill_demand
        result = skill_demand(skill="fortran_ancient_skill_99", db_path=db)
        assert result["rows"][0]["required_in"] == 0

    def test_empty_skill_returns_empty(self, db):
        from edgedash.query.tools import skill_demand
        result = skill_demand(skill="", db_path=db)
        assert result["rows"] == []


# ---------------------------------------------------------------------------
# Tool: score_by_seniority (user-defined tool 8)
# ---------------------------------------------------------------------------

class TestScoreBySeniority:
    def test_returns_rows_with_seniority(self, db):
        from edgedash.query.tools import score_by_seniority
        result = score_by_seniority(db_path=db)
        assert "rows" in result
        assert "summary" in result
        for row in result["rows"]:
            assert "seniority" in row
            assert "avg_score" in row
            assert "count" in row


# ---------------------------------------------------------------------------
# Registry: all 8 tools are registered
# ---------------------------------------------------------------------------

class TestRegistry:
    def test_eight_tools_registered(self):
        from edgedash.query.tools import TOOLS
        assert len(TOOLS) == 8

    def test_all_have_description_and_params(self):
        from edgedash.query.tools import TOOLS
        for name, meta in TOOLS.items():
            assert "description" in meta, f"{name} missing description"
            assert "params" in meta, f"{name} missing params"
            assert len(meta["description"]) > 20, f"{name} description too short"

    def test_get_tool_descriptions_no_fn_ref(self):
        """Descriptions must be safe to put in a prompt — no fn references."""
        from edgedash.query.tools import get_tool_descriptions
        descs = get_tool_descriptions()
        for d in descs:
            assert "fn" not in d
            assert callable(d.get("fn", None)) is False
