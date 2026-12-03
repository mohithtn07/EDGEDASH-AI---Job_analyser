"""
scripts/backfill_pipeline_runs.py

One-time script: backfills the pipeline_runs table using the GitHub Actions
workflow run history via the GitHub REST API.

What the API CAN provide (and this script records):
  run_id, started_at, finished_at, duration_seconds, status

What the API CANNOT provide (marked NULL in backfilled rows):
  listings_fetched, duplicates_skipped, listings_scored,
  gemini_calls, failures, error_message
  — these are only available in new runs after the monitoring migration.

Requirements:
  - GITHUB_TOKEN env var (or --token flag). A classic PAT with 'repo' scope,
    or the automatic GITHUB_TOKEN in a workflow.
  - GITHUB_REPO env var (or --repo flag) in the form "owner/repo".

Usage:
    python scripts/backfill_pipeline_runs.py --repo your-username/edgedash
    python scripts/backfill_pipeline_runs.py --repo owner/repo --max-pages 5
    python scripts/backfill_pipeline_runs.py --dry-run   # print rows, do not write
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

try:
    import requests
except ImportError:
    print("ERROR: 'requests' is not installed. Run: pip install requests")
    sys.exit(1)

from edgedash.config import load_config
from edgedash import storage

# GitHub Actions workflow filename to filter by
_WORKFLOW_FILE = "cycle.yml"

# GitHub API rate limit: 5000 requests/hour with a token; 60/hour without.
# Each page fetch = 1 request; we add a small delay to be polite.
_PAGE_DELAY = 0.3   # seconds between pages


# ---------------------------------------------------------------------------
# Status mapping: GitHub conclusion → EdgeDash status
# ---------------------------------------------------------------------------

def _map_status(conclusion: str | None, status: str | None) -> str:
    """
    Map a GitHub Actions run conclusion/status to our pipeline_runs status.
    GitHub conclusions: success | failure | cancelled | skipped | timed_out | ...
    """
    if status in ("in_progress", "queued", "waiting"):
        return "unknown"
    if conclusion == "success":
        return "complete"
    if conclusion == "failure":
        return "failed"
    if conclusion in ("cancelled", "skipped"):
        return "nothing_to_do"
    if conclusion == "timed_out":
        return "failed"
    return "unknown"


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

def _get_headers(token: str | None) -> dict:
    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _fetch_workflow_runs(
    repo: str,
    token: str | None,
    max_pages: int,
    workflow_file: str,
) -> list[dict]:
    """
    Fetch all workflow runs for the given workflow file from the GitHub API.
    Returns a list of raw run objects from the API.
    """
    base_url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow_file}/runs"
    headers = _get_headers(token)
    runs: list[dict] = []
    page = 1

    while page <= max_pages:
        url = f"{base_url}?per_page=100&page={page}"
        try:
            resp = requests.get(url, headers=headers, timeout=30)
        except requests.RequestException as exc:
            print(f"ERROR: GitHub API request failed: {exc}")
            break

        if resp.status_code == 404:
            print(f"ERROR 404: workflow '{workflow_file}' not found in repo '{repo}'.")
            print("Check that the workflow file name is correct and the repo is right.")
            break
        if resp.status_code == 401:
            print("ERROR 401: invalid or missing GITHUB_TOKEN.")
            break
        if resp.status_code == 403:
            remaining = resp.headers.get("X-RateLimit-Remaining", "?")
            print(f"ERROR 403: rate limited or forbidden. Remaining: {remaining}")
            break
        if not resp.ok:
            print(f"ERROR {resp.status_code}: {resp.text[:200]}")
            break

        data = resp.json()
        page_runs = data.get("workflow_runs", [])
        if not page_runs:
            break   # no more pages

        runs.extend(page_runs)
        total = data.get("total_count", "?")
        print(f"  Page {page}: fetched {len(page_runs)} runs (total in repo: {total})")

        # Stop if we got fewer than 100 — no more pages
        if len(page_runs) < 100:
            break

        page += 1
        if page <= max_pages:
            time.sleep(_PAGE_DELAY)

    return runs


def _run_to_pipeline_row(run: dict) -> dict:
    """Convert one GitHub API workflow run object to a pipeline_runs dict."""
    started_at  = run.get("run_started_at") or run.get("created_at")
    finished_at = run.get("updated_at")   # closest proxy; completion time not directly in API

    duration_seconds = None
    if started_at and finished_at:
        try:
            t0 = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(finished_at.replace("Z", "+00:00"))
            duration_seconds = round((t1 - t0).total_seconds(), 1)
            # Negative or zero duration means the job is still running or the
            # timestamps are the same (GitHub sometimes sets them equal).
            if duration_seconds <= 0:
                duration_seconds = None
        except (ValueError, TypeError):
            duration_seconds = None

    conclusion = run.get("conclusion")
    gha_status = run.get("status")
    status = _map_status(conclusion, gha_status)

    return {
        "run_id":            str(run.get("id")),
        "started_at":        started_at,
        "finished_at":       finished_at,
        "duration_seconds":  duration_seconds,
        # Fields the API does not expose — explicitly NULL
        "listings_fetched":   None,
        "duplicates_skipped": None,
        "listings_scored":    None,
        "gemini_calls":       None,
        "failures":           None,
        "status":             status,
        "error_message":      None,  # GitHub conclusion is in status; details not available
        "source":             "backfill",
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo",
                        default=os.environ.get("GITHUB_REPO", ""),
                        help="GitHub repo in owner/repo format (or set GITHUB_REPO env var)")
    parser.add_argument("--token",
                        default=os.environ.get("GITHUB_TOKEN", ""),
                        help="GitHub PAT (or set GITHUB_TOKEN env var)")
    parser.add_argument("--workflow",
                        default=_WORKFLOW_FILE,
                        help=f"Workflow filename (default: {_WORKFLOW_FILE})")
    parser.add_argument("--max-pages", type=int, default=10,
                        help="Max API pages to fetch (100 runs/page, default: 10)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print rows that would be written but do not write them")
    args = parser.parse_args()

    if not args.repo:
        print("ERROR: --repo is required (or set GITHUB_REPO env var).")
        print("Example:  python scripts/backfill_pipeline_runs.py --repo your-name/edgedash")
        sys.exit(1)

    cfg = load_config()

    print(f"Fetching workflow runs from {args.repo}/{args.workflow} …")
    runs = _fetch_workflow_runs(
        repo=args.repo,
        token=args.token or None,
        max_pages=args.max_pages,
        workflow_file=args.workflow,
    )

    if not runs:
        print("No runs returned. Check your --repo and --workflow arguments.")
        sys.exit(0)

    print(f"Found {len(runs)} total runs.")

    rows = [_run_to_pipeline_row(r) for r in runs]

    if args.dry_run:
        print()
        print("DRY RUN — rows that would be written:")
        print(f"{'run_id':<22} {'started_at':<26} {'duration_s':>10} {'status':<16} source")
        print("-" * 90)
        for row in rows:
            dur = f"{row['duration_seconds']:.0f}s" if row["duration_seconds"] else "null"
            print(
                f"{str(row['run_id']):<22} "
                f"{(row['started_at'] or '')[:25]:<26} "
                f"{dur:>10} "
                f"{row['status']:<16} "
                f"{row['source']}"
            )
        print()
        print(f"Would write {len(rows)} rows. Run without --dry-run to apply.")
        return

    # Ensure the table exists
    storage.init_db(cfg.db_path)

    written = 0
    skipped = 0
    for row in rows:
        try:
            storage.upsert_pipeline_run(cfg.db_path, row)
            written += 1
        except Exception as exc:
            print(f"  WARN: could not write run_id={row.get('run_id')}: {exc}")
            skipped += 1

    print()
    print(f"Backfill complete: {written} rows written, {skipped} skipped.")
    print()
    print("Fields left NULL (GitHub API does not provide them):")
    print("  listings_fetched, duplicates_skipped, listings_scored,")
    print("  gemini_calls, failures, error_message")
    print("These will be populated for new runs after this migration is applied.")


if __name__ == "__main__":
    main()
