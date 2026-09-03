"""
edgedash/sources/apify.py

Fetches job listings via the Apify platform (run-sync-get-dataset-items).
Requires APIFY_TOKEN in .env (steering rule 13).

If APIFY_TOKEN is absent, this source logs a clear message and returns an
empty list — it does NOT raise and does NOT crash the cycle (rule 12 + 13).

Cap: 100 items per run to avoid burning free-tier credits.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import List, Optional

from edgedash.config import Config
from edgedash.sources.base import Source, register
from edgedash.sources.http import SourceError, get_json

# ---------------------------------------------------------------------------
# Apify actor to use — a public job-scraper that accepts role + location
# Using the "apify/indeed-scraper" style run-sync endpoint.
# Actor: borderline/google-jobs-scraper (free, no extra credits on small runs)
# ---------------------------------------------------------------------------
_ACTOR_ID = "misceres/indeed-scraper"
_BASE_URL = "https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"
_MAX_RESULTS = 100


def _to_iso_date(date_str: Optional[str]) -> Optional[str]:
    """Normalise various date strings to YYYY-MM-DD, or return None."""
    if not date_str:
        return None
    # Already ISO-ish
    if len(date_str) >= 10 and date_str[4] == "-":
        return date_str[:10]
    # Try to parse common formats
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _normalise(raw: dict) -> dict:
    """
    Map Apify/Indeed actor output onto our standard schema (steering rule 10).
    Field names differ from Arbeitnow — that mapping is the entire job of this file.
    """
    # Indeed scraper fields: positionName, company, location, url, id, description,
    #                        datePosted, externalApplyLink
    title   = raw.get("positionName") or raw.get("title") or None
    company = raw.get("company") or raw.get("companyName") or None
    loc     = raw.get("location") or None
    url     = raw.get("url") or raw.get("externalApplyLink") or None
    ext_id  = raw.get("id") or raw.get("jobId") or None
    desc    = raw.get("description") or raw.get("summary") or None
    posted  = _to_iso_date(raw.get("datePosted") or raw.get("date"))

    return {
        "source":      "apify",
        "external_id": str(ext_id) if ext_id else None,
        "title":       title,
        "company":     company,
        "location":    loc,
        "url":         url,
        "description": desc,
        "posted_at":   posted,
        "raw":         raw,
    }


@register
class ApifySource(Source):
    name = "apify"

    def fetch(self, config: Config) -> List[dict]:
        # Steering rule 13: missing token → skip, not crash
        token = os.environ.get("APIFY_TOKEN")
        if not token:
            print("  [apify] no APIFY_TOKEN in environment — skipping")
            return []

        url = _BASE_URL.format(actor=_ACTOR_ID)
        params = {
            "token": token,
            "country": "US",          # Indeed requires a country code
            "position": config.target_role,
            "location": config.target_city,
            "maxItems": _MAX_RESULTS,
        }

        try:
            raw_items = get_json(url, params=params)
        except SourceError as exc:
            # Let the Fetcher's per-source try/except handle this
            raise SourceError(f"apify fetch failed: {exc}") from exc

        if not isinstance(raw_items, list):
            raise SourceError(
                f"apify: unexpected response shape — got {type(raw_items).__name__}"
            )

        normalised = [_normalise(item) for item in raw_items]
        # Drop rows where url is None — they can't be deduped reliably
        valid = [r for r in normalised if r["url"]]
        print(f"  [apify] {len(raw_items)} raw items, {len(valid)} with valid url")
        return valid
