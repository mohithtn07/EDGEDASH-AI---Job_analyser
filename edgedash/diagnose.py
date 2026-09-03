"""
edgedash/diagnose.py

Read-only diagnostic report on the current database state.
No writes, no schema changes. Uses storage module only (steering rule 2).

Usage:
    python -m edgedash.diagnose
"""

from __future__ import annotations

import sys
from collections import defaultdict

from edgedash.config import load_config
from edgedash import storage


def _print_divider(char: str = "-", width: int = 60) -> None:
    print(char * width)


def run_diagnose(db_path: str) -> None:
    """Print a full diagnostic report from the existing database."""

    _print_divider("=")
    print("  EDGEDASH — database diagnostic (read-only)")
    _print_divider("=")

    # -----------------------------------------------------------------------
    # 1. Total listings and count per source
    # -----------------------------------------------------------------------
    all_listings = storage.get_listings(db_path, limit=10_000)
    total = len(all_listings)

    source_counts: dict[str, int] = defaultdict(int)
    for row in all_listings:
        source_counts[row["source"] or "unknown"] += 1

    print()
    print(f"TOTAL LISTINGS : {total}")
    if source_counts:
        print("BY SOURCE")
        for src, count in sorted(source_counts.items()):
            print(f"  {src:<20} {count}")

    # -----------------------------------------------------------------------
    # 2. Cross-source duplicates — same (title, company) from different sources
    # -----------------------------------------------------------------------
    print()
    print("CROSS-SOURCE DUPLICATES  (same title + company, different source)")
    _print_divider()

    # Group by normalised (title, company) -> list of sources
    pair_sources: dict[tuple, list[str]] = defaultdict(list)
    for row in all_listings:
        title   = (row["title"]   or "").strip().lower()
        company = (row["company"] or "").strip().lower()
        src     = row["source"] or "unknown"
        if title and company:
            pair_sources[(title, company)].append(src)

    cross_dupes = {
        pair: srcs
        for pair, srcs in pair_sources.items()
        if len(set(srcs)) > 1
    }

    if cross_dupes:
        print(f"  Found {len(cross_dupes)} probable cross-source duplicate(s):")
        for (title, company), srcs in sorted(cross_dupes.items()):
            unique_srcs = sorted(set(srcs))
            print(f"  '{title}' @ '{company}' — sources: {', '.join(unique_srcs)}")
        pct = len(cross_dupes) / total * 100 if total else 0
        print(f"  ({pct:.1f}% of total — note: known limitation, see README)")
    else:
        print("  None found.")

    # -----------------------------------------------------------------------
    # 3. Five most recent listings
    # -----------------------------------------------------------------------
    print()
    print("5 MOST RECENT LISTINGS")
    _print_divider()

    recent = storage.get_listings(db_path, limit=5)
    if recent:
        for row in recent:
            print(
                f"  {row['source'] or '?':<12}"
                f"  {(row['company'] or '?'):<22}"
                f"  {row['title'] or '?'}"
            )
    else:
        print("  No listings in database.")

    # -----------------------------------------------------------------------
    # 4. Data quality — NULL or empty url, title, or company
    # -----------------------------------------------------------------------
    print()
    print("DATA QUALITY  (NULL or blank url / title / company)")
    _print_divider()

    quality_issues: list[str] = []
    for row in all_listings:
        fields = {"url": row["url"], "title": row["title"], "company": row["company"]}
        bad = [f for f, v in fields.items() if not v or not str(v).strip()]
        if bad:
            quality_issues.append(
                f"  id={row['id']}  missing: {', '.join(bad)}"
            )

    if quality_issues:
        print(f"  {len(quality_issues)} row(s) with missing fields:")
        for issue in quality_issues[:20]:   # cap output at 20 lines
            print(issue)
        if len(quality_issues) > 20:
            print(f"  ... and {len(quality_issues) - 20} more")
    else:
        print("  All rows have url, title, and company. No issues.")

    print()
    _print_divider("=")
    print("  diagnostic complete")
    _print_divider("=")
    print()


if __name__ == "__main__":
    try:
        cfg = load_config()
        run_diagnose(cfg.db_path)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
