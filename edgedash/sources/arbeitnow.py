"""
edgedash/sources/arbeitnow.py

Fetches job listings from the Arbeitnow public API.
No API key, no signup required.

API: https://www.arbeitnow.com/api/job-board-api?page=N
Response fields used: slug, company_name, title, description,
                      location, url, tags, created_at, remote
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import List

from edgedash.config import Config
from edgedash.sources.base import Source, register
from edgedash.sources.http import get_json

_API_URL = "https://www.arbeitnow.com/api/job-board-api"
_MAX_PAGES = 5
_MIN_RESULTS = 5
_PAGE_DELAY = 1.0   # seconds between pages — steering rule 14


def _to_iso_date(ts: int | None) -> str | None:
    """Convert a Unix timestamp to an ISO date string, or return None."""
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _matches_keywords(listing: dict, keywords: list[str]) -> bool:
    """True if any keyword appears in title, description, or tags (case-insensitive)."""
    text = " ".join([
        listing.get("title") or "",
        listing.get("description") or "",
        " ".join(listing.get("tags") or []),
    ]).lower()
    return any(kw.lower() in text for kw in keywords)


def _matches_location(listing: dict, city: str) -> bool:
    """True if the listing location contains the target city, or is remote."""
    location = (listing.get("location") or "").lower()
    return listing.get("remote", False) or city.lower() in location


def _normalise(raw: dict) -> dict:
    """Map Arbeitnow fields onto our standard schema (steering rule 10)."""
    return {
        "source": "arbeitnow",
        "external_id": raw.get("slug") or None,
        "title": raw.get("title") or None,
        "company": raw.get("company_name") or None,
        "location": raw.get("location") or None,
        "url": raw.get("url") or None,
        "description": raw.get("description") or None,
        "posted_at": _to_iso_date(raw.get("created_at")),
        "raw": raw,
    }


@register
class ArbeitnowSource(Source):
    name = "arbeitnow"

    def fetch(self, config: Config) -> List[dict]:
        all_results: list[dict] = []
        location_relaxed = False

        for page in range(1, _MAX_PAGES + 1):
            data = get_json(_API_URL, params={"page": page})
            page_listings = data.get("data", [])

            if not page_listings:
                break  # no more results

            # Filter by keywords first
            keyword_matched = [
                r for r in page_listings
                if _matches_keywords(r, config.keywords)
            ]

            # Filter by location
            location_matched = [
                r for r in keyword_matched
                if _matches_location(r, config.target_city)
            ]

            # If location filter leaves fewer than MIN_RESULTS, relax it
            if len(location_matched) < _MIN_RESULTS and not location_relaxed:
                print(
                    f"  [arbeitnow] location filter left {len(location_matched)} results "
                    f"on page {page} — relaxing to keyword-match only"
                )
                location_relaxed = True

            page_kept = location_matched if not location_relaxed else keyword_matched

            print(
                f"  [arbeitnow] page {page}: "
                f"{len(page_listings)} raw, "
                f"{len(keyword_matched)} keyword-matched, "
                f"{len(page_kept)} kept"
            )

            all_results.extend(page_kept)

            # Stop paging if this page had no keyword matches at all
            if not keyword_matched:
                break

            if page < _MAX_PAGES:
                time.sleep(_PAGE_DELAY)

        normalised = [_normalise(r) for r in all_results]
        print(f"  [arbeitnow] total: {len(normalised)} listings kept")
        return normalised
