"""
edgedash/gaps.py

CLI for reading gap snapshots from the database.
Read-only — no writes, no model calls, deterministic.

Usage:
    python -m edgedash.gaps              # latest snapshot as a table
    python -m edgedash.gaps --trend      # trend across all snapshots
    python -m edgedash.gaps --by-count   # same table, ranked by raw count
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from typing import List


def _bar(value: float, max_value: float, width: int = 20) -> str:
    """Text progress bar."""
    if max_value <= 0:
        return " " * width
    filled = round((value / max_value) * width)
    return "█" * filled + "░" * (width - filled)


def _print_gap_table(gaps: List[dict], title: str, rank_key: str) -> None:
    """Print a formatted gap table to stdout."""
    if not gaps:
        print(f"\n  {title}")
        print("  No gaps found. Score more listings and run the cycle again.")
        return

    # Determine max values for bar scaling
    max_cost = max(g["opportunity_cost"] for g in gaps) or 1.0
    max_count = max(g["listings_blocked"] for g in gaps) or 1

    scale_val = max_cost if rank_key == "opportunity_cost" else max_count

    print()
    print("=" * 80)
    print(f"  {title}")
    print("=" * 80)
    print(
        f"  {'#':>2}  {'skill':<26}  {'blocked':>7}  {'cost':>6}  "
        f"{'mean':>5}  {'top':>4}  bar"
    )
    print("-" * 80)

    for i, gap in enumerate(gaps, 1):
        skill = gap["skill"]
        if len(skill) > 25:
            skill = skill[:22] + "..."

        blocked = gap["listings_blocked"]
        cost = gap["opportunity_cost"]
        mean = gap["mean_score"]
        top = gap["top_score"]

        bar_val = cost if rank_key == "opportunity_cost" else blocked
        bar = _bar(bar_val, scale_val)

        # Low-confidence flag (rule 27)
        conf = " *" if blocked < 3 else "  "

        print(
            f"  {i:>2}{conf} {skill:<26}  {blocked:>7}  {cost:>6.1f}  "
            f"{mean:>5.1f}  {top:>4}  {bar}"
        )

    print("-" * 80)
    print("  * = low confidence (fewer than 3 listings)")
    print()
    print(f"  Snapshot: {gaps[0]['computed_at'][:19] if gaps else 'n/a'}")
    print()


def print_latest(db_path: str, by_count: bool = False) -> None:
    """Print the most recent gap snapshot."""
    from edgedash import storage

    gaps = storage.get_latest_gap_snapshot(db_path, top_n=10)

    if by_count:
        gaps.sort(key=lambda g: g["listings_blocked"], reverse=True)
        title = "TOP 10 SKILL GAPS — ranked by raw frequency (listings blocked)"
        rank_key = "listings_blocked"
    else:
        title = "TOP 10 SKILL GAPS — ranked by opportunity cost (score-weighted)"
        rank_key = "opportunity_cost"

    _print_gap_table(gaps, title, rank_key)

    if not by_count and gaps:
        # Also show raw-count ranking so weighting is comparable (assignment requirement)
        gaps_by_count = sorted(gaps, key=lambda g: g["listings_blocked"], reverse=True)
        _print_gap_table(
            gaps_by_count,
            "SAME DATA — ranked by raw frequency (compare to see weighting effect)",
            "listings_blocked",
        )


def print_trend(db_path: str) -> None:
    """Print trend across all snapshots. Read-only, no model calls."""
    from edgedash import storage

    all_rows = storage.get_all_gap_snapshots(db_path)
    run_count = storage.count_gap_runs(db_path)

    print()
    print("=" * 70)
    print("  GAP TREND REPORT")
    print("=" * 70)

    if run_count == 0:
        print("  No gap snapshots yet. Run `python run_cycle.py` first.")
        return

    if run_count == 1:
        # Correct output for a single snapshot — per prompt spec
        dates = sorted({r["computed_at"][:10] for r in all_rows})
        print(f"  Only 1 snapshot so far (from {dates[0]}).")
        print(f"  Trend needs at least 2 snapshots.")
        print(f"  Run the cycle on {6 - run_count} more day(s) to see movement.")
        print()
        return

    # Group by run_id, get earliest and latest
    by_run: dict[str, list] = defaultdict(list)
    for row in all_rows:
        by_run[row["run_id"]].append(row)

    run_ids_ordered = list(dict.fromkeys(r["run_id"] for r in all_rows))
    earliest_id = run_ids_ordered[0]
    latest_id = run_ids_ordered[-1]

    earliest_rows = {r["skill"]: r for r in by_run[earliest_id]}
    latest_rows = {r["skill"]: r for r in by_run[latest_id]}

    earliest_date = by_run[earliest_id][0]["computed_at"][:10]
    latest_date = by_run[latest_id][0]["computed_at"][:10]

    print(f"  Comparing: {earliest_date}  →  {latest_date}  ({run_count} snapshots)")
    print()

    # Current top-10 skills
    latest_sorted = sorted(
        latest_rows.values(), key=lambda r: r["opportunity_cost"], reverse=True
    )[:10]

    print(
        f"  {'#':>2}  {'skill':<26}  {'cost_then':>9}  {'cost_now':>8}  "
        f"{'change':>8}  status"
    )
    print("-" * 70)

    for i, row in enumerate(latest_sorted, 1):
        skill = row["skill"]
        cost_now = row["opportunity_cost"]
        prev = earliest_rows.get(skill)

        if prev is None:
            cost_then_str = "     n/a"
            change_str = "      n/a"
            status = "NEW"
        else:
            cost_then = prev["opportunity_cost"]
            delta = cost_now - cost_then
            pct = (delta / cost_then * 100) if cost_then else 0
            cost_then_str = f"{cost_then:>9.1f}"
            sign = "+" if delta >= 0 else ""
            change_str = f"{sign}{delta:.1f} ({sign}{pct:.0f}%)"
            status = "▲" if delta > 0.05 else ("▼" if delta < -0.05 else "─")

        skill_display = skill[:25] if len(skill) > 25 else skill
        print(
            f"  {i:>2}  {skill_display:<26}  {cost_then_str}  {cost_now:>8.1f}  "
            f"{change_str:>8}  {status}"
        )

    # Dropped-out skills
    top_then_skills = {
        r["skill"]
        for r in sorted(
            earliest_rows.values(),
            key=lambda r: r["opportunity_cost"],
            reverse=True,
        )[:10]
    }
    current_skills = {r["skill"] for r in latest_sorted}
    dropped = top_then_skills - current_skills

    if dropped:
        print()
        print(f"  DROPPED OUT of top 10: {', '.join(sorted(dropped))}")

    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    import argparse
    from dotenv import load_dotenv

    load_dotenv()

    from edgedash.config import load_config

    parser = argparse.ArgumentParser(description="Gap analysis report")
    parser.add_argument("--trend", action="store_true",
                        help="Show trend across all snapshots")
    parser.add_argument("--by-count", action="store_true",
                        help="Rank by raw frequency instead of opportunity cost")
    args = parser.parse_args()

    cfg = load_config()
    from edgedash import storage
    storage.init_db(cfg.db_path)

    if args.trend:
        print_trend(cfg.db_path)
    else:
        print_latest(cfg.db_path, by_count=args.by_count)
