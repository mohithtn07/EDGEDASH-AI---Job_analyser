"""
edgedash/verdicts.py

Read-only verification history in the terminal.
Works over SSH when you can't open a browser.

Usage:
    python -m edgedash.verdicts                # last 20 cycles
    python -m edgedash.verdicts --check score_spread   # filter to one check
"""

from __future__ import annotations

import sys
from collections import Counter
from typing import List, Optional


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_notes(notes: str) -> dict:
    """Parse the pipe-delimited key=value notes field from cycle_log."""
    parts = {}
    for seg in (notes or "").split(" | "):
        if "=" in seg:
            k, _, v = seg.partition("=")
            parts[k.strip()] = v.strip()
    return parts


def _verdict_label(outcome: str) -> str:
    if outcome in ("complete", "pass", "verified"):
        return "PASS    "
    if outcome == "degraded":
        return "DEGRADED"
    if outcome in ("partial", "failed"):
        return "FAIL    "
    if outcome == "nothing_to_do":
        return "SKIP    "
    return f"{outcome:<8}"


def _check_names_from_verdict(verdict_str: str) -> List[str]:
    """Extract failing check names from a verdict notes string."""
    if not verdict_str or "fail" not in verdict_str.lower():
        return []
    # Format: "VERDICT: fail — check_name observed X (threshold Y); ..."
    checks = []
    for part in verdict_str.split(";"):
        part = part.strip()
        for known in ("score_spread", "extraction_sanity", "gap_sample_size", "freshness"):
            if known in part:
                checks.append(known)
    return checks


# ---------------------------------------------------------------------------
# Main display
# ---------------------------------------------------------------------------

def run_verdicts(db_path: str, check_filter: Optional[str] = None, limit: int = 20) -> None:
    from edgedash import storage

    cycles = storage.get_recent_cycle_summaries(db_path, limit=100)

    if not cycles:
        print("No cycle summaries found. Run `python run_cycle.py` first.")
        return

    # Apply --check filter if provided
    if check_filter:
        cycles = [
            c for c in cycles
            if check_filter in (c.get("notes") or "")
        ]
        if not cycles:
            print(f"No cycles found where check '{check_filter}' failed.")
            return

    cycles = cycles[:limit]

    width = 80
    print("=" * width)
    print(f"  VERIFICATION HISTORY — last {len(cycles)} cycles")
    if check_filter:
        print(f"  Filtered to: --check {check_filter}")
    print("=" * width)
    print(f"  {'timestamp':<19}  {'verdict':<8}  {'retries'}  {'failed checks'}")
    print("-" * width)

    all_failed_checks: List[str] = []
    pass_count = 0

    for row in cycles:
        outcome  = row.get("status", "?")
        ts       = (row.get("finished_at") or "?")[:19]
        notes    = _parse_notes(row.get("notes") or "")
        verdict  = notes.get("verdict", "")
        retries  = notes.get("retries", "0")
        label    = _verdict_label(outcome)

        failed_checks = _check_names_from_verdict(verdict)
        all_failed_checks.extend(failed_checks)

        checks_str = ", ".join(failed_checks) if failed_checks else "-"

        if outcome in ("complete", "pass", "verified"):
            pass_count += 1
            print(f"  {ts}  {label}  {retries}        {checks_str}")
        elif outcome == "degraded":
            # Visually distinct: leading marker
            print(f"  {ts}  {label}  {retries}  !! {checks_str}")
        elif outcome in ("partial", "failed"):
            print(f"  {ts}  {label}  {retries}   > {checks_str}")
        else:
            print(f"  {ts}  {label}  {retries}        {checks_str}")

    print("-" * width)

    # Summary line
    total = len(cycles)
    pass_rate = (pass_count / total * 100) if total else 0.0

    print()
    print(f"  SUMMARY over {total} cycles:")
    print(f"    pass rate : {pass_rate:.0f}%  ({pass_count}/{total} passed)")

    if all_failed_checks:
        freq = Counter(all_failed_checks)
        most_common = freq.most_common(1)[0]
        print(f"    noisiest  : {most_common[0]}  (failed {most_common[1]} time(s))")
        print()
        print("  Failure frequency by check:")
        for check, count in freq.most_common():
            rate = count / total * 100
            print(f"    {check:<25}  {count:>3}x  ({rate:.0f}%)")
        print()
        print("  If a check fails most cycles, the threshold is probably wrong.")
        print("  Tune config.yaml or delete the check — an ignored check is worse than none.")
    else:
        print("    No failures in this window.")

    print()
    print("=" * width)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    from dotenv import load_dotenv

    load_dotenv()

    from edgedash.config import load_config
    from edgedash import storage

    parser = argparse.ArgumentParser(
        description="Read-only verification history from cycle_log."
    )
    parser.add_argument(
        "--check", metavar="NAME",
        help="Filter to cycles where this check failed "
             "(e.g. score_spread, extraction_sanity, gap_sample_size, freshness)",
    )
    parser.add_argument(
        "--limit", type=int, default=20,
        help="How many recent cycles to show (default: 20)",
    )
    args = parser.parse_args()

    cfg = load_config()
    storage.init_db(cfg.db_path)
    run_verdicts(cfg.db_path, check_filter=args.check, limit=args.limit)
