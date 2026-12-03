"""
tests/test_storage.py

url_hash index, gap headline numbers, cycle run-stats shape.
Uses a temp SQLite file — no live Postgres required.
"""

from __future__ import annotations

import tempfile

from edgedash import storage


def _make_db() -> str:
    tmp = tempfile.mktemp(suffix=".db")
    storage.init_db(tmp)
    return tmp


def test_url_hash_index_created():
    db = _make_db()
    names = storage.list_indexes(db)
    assert "idx_listings_url_hash" in names


def test_upsert_writes_url_hash():
    db = _make_db()
    url = "https://example.com/jobs/hash-me"
    storage.upsert_listings(db, [{
        "id": "lid1",
        "title": "Analyst",
        "company": "Acme",
        "location": "Remote",
        "url": url,
        "description": "python",
        "source": "test",
        "posted_at": "2026-09-01",
        "fetched_at": "2026-09-01T10:00:00+00:00",
        "fit_score": 70,
        "fit_reason": "ok",
    }])
    with storage._connect(db) as conn:
        row = conn.execute("SELECT url_hash FROM listings WHERE id = ?", ("lid1",)).fetchone()
    assert row[0] == storage.make_url_hash(url)


def test_gap_headline_most_common_skill():
    db = _make_db()
    storage.upsert_listings(db, [{
        "id": "aaa1",
        "title": "Data Analyst",
        "company": "Acme",
        "location": "Bengaluru",
        "url": "https://example.com/1",
        "description": "python",
        "source": "test",
        "posted_at": "2026-09-01",
        "fetched_at": "2026-09-01T10:00:00+00:00",
        "fit_score": 72,
        "fit_reason": "ok",
    }])
    storage.write_gap_snapshot(db, "run001", [
        {
            "skill": "kubernetes",
            "listings_blocked": 5,
            "opportunity_cost": 3.5,
            "mean_score": 70.0,
            "top_score": 85,
            "example_ids": ["aaa1"],
            "also_nice_to_have": 1,
        },
        {
            "skill": "spark",
            "listings_blocked": 2,
            "opportunity_cost": 1.1,
            "mean_score": 55.0,
            "top_score": 60,
            "example_ids": ["aaa1"],
            "also_nice_to_have": 0,
        },
    ])
    headline = storage.get_gap_headline(db)
    assert headline is not None
    assert headline["most_common_skill"] == "kubernetes"
    assert headline["listings_blocked"] == 5
    assert headline["avg_listings_blocked"] == 3.5
    assert headline["scored_listings"] == 1


def test_cycle_run_stats_includes_duration():
    db = _make_db()
    storage.log_cycle(
        db,
        agent="cycle_summary",
        started_at="2026-09-01T10:00:00+00:00",
        finished_at="2026-09-01T10:00:12+00:00",
        records_touched=4,
        status="complete",
        notes="ran=Fetcher",
    )
    stats = storage.get_cycle_run_stats(db, limit=10)
    assert len(stats) == 1
    assert stats[0]["duration_s"] == 12.0
    assert stats[0]["records_touched"] == 4
    assert stats[0]["status"] == "complete"
