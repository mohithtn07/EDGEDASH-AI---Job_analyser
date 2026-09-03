"""
run_cycle.py — entry point

Usage:
    python run_cycle.py                       # normal run
    python run_cycle.py --dry-run             # print plan, exit, no writes
    python run_cycle.py --force Scorer        # force Scorer even if state says skip
    python run_cycle.py --force Fetcher --force Scorer   # force multiple
    python run_cycle.py --explain             # print full SystemState with decisions

Loads .env (if present), then config.yaml, then runs one full EdgeDash cycle.
Environment variables are loaded HERE — the single place per steering rule 4.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()  # reads .env at repo root; no-op if file is absent

# Write logs to cycle.log so GitHub Actions can upload it as an artifact
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("cycle.log", mode="w", encoding="utf-8"),
    ],
)

from edgedash.config import load_config
from edgedash.orchestrator import run_cycle


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python run_cycle.py",
        description="Run one EdgeDash orchestration cycle.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read state, print the plan, and exit without executing anything. "
             "No writes, no API calls, exit code 0.",
    )
    parser.add_argument(
        "--force",
        metavar="AGENT",
        action="append",
        dest="force_agents",
        help="Add AGENT to the plan even if state says it should be skipped. "
             "Repeatable: --force Fetcher --force Scorer. "
             "Records the override in the cycle summary row.",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="Print the full SystemState — every value read and the decision it drove — "
             "then run normally. Use this to debug 'why did it skip that?'",
    )
    return parser


def _print_explain(config) -> None:
    """Print full SystemState alongside the plan decisions, then return."""
    from edgedash import storage
    from edgedash.planning import build_plan
    from edgedash.state import read_state

    storage.init_db(config.db_path)
    now = datetime.now(timezone.utc)
    state = read_state(config, now)
    plan  = build_plan(state, config)

    width = 66
    print("=" * width)
    print("  --explain: full system state and planning decisions")
    print("=" * width)

    print()
    print("SYSTEM STATE")
    print(state.describe())

    print()
    print("THRESHOLDS (from config.yaml)")
    print(f"  fetch_interval_hours : {config.fetch_interval_hours}")
    print(f"  score_batch_size     : {config.score_batch_size}")
    print(f"  fetch_max_pages      : {config.fetch_max_pages}")
    print(f"  score_max_seconds    : {config.score_max_seconds}")
    print(f"  analyse_max_seconds  : {config.analyse_max_seconds}")

    print()
    print("DECISIONS")
    for task in plan.tasks:
        status = "SKIP" if task.skipped else "RUN "
        print(f"  {status}  {task.agent_name:<14}  {task.reason}")

    print()
    print("=" * width)
    print()


if __name__ == "__main__":
    parser = _build_parser()
    args = parser.parse_args()

    config = load_config()

    # --explain: print the full state diagnostic first, then run normally
    if args.explain:
        _print_explain(config)

    outcome = run_cycle(
        config,
        dry_run=args.dry_run,
        force_agents=args.force_agents or [],
    )

    # "nothing_to_do" is a success — exit 0, no warnings (rule 28)
    if outcome == "partial":
        sys.exit(1)
    sys.exit(0)
