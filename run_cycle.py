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
from edgedash import storage as _storage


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

    # --- Monitoring: record run start ---
    import uuid as _uuid
    _run_id = str(_uuid.uuid4())
    _run_started = datetime.now(timezone.utc).isoformat()
    # Ensure the table exists before writing (safe if already exists)
    try:
        _storage.init_db(config.db_path)
    except Exception:
        pass

    _outcome = "unknown"
    _error_msg = None
    try:
        outcome = run_cycle(
            config,
            dry_run=args.dry_run,
            force_agents=args.force_agents or [],
        )
        _outcome = outcome
    except Exception as _exc:
        _outcome = "failed"
        _error_msg = f"{type(_exc).__name__}: {_exc}"
        raise
    finally:
        # --- Monitoring: record run finish ---
        # This block ALWAYS runs, even on failure.
        # Any exception here is swallowed so it never crashes the pipeline.
        try:
            _run_finished = datetime.now(timezone.utc).isoformat()
            from datetime import datetime as _dt
            _t0 = _dt.fromisoformat(_run_started)
            _t1 = _dt.fromisoformat(_run_finished)
            _dur = round((_t1 - _t0).total_seconds(), 1)

            # Read counters from the most recent cycle_log entries
            _fetcher_rows  = _storage.get_recent_cycle_summaries(config.db_path, limit=20)
            _fetch_touched = 0
            _score_touched = 0
            _fail_count    = 0
            _gemini_calls  = None   # not tracked at run_cycle level

            for _row in _fetcher_rows:
                _agent = (_row.get("agent") or "")
                _rt    = _row.get("records_touched") or 0
                _st    = _row.get("status") or ""
                # Only look at log entries from this run (started after _run_started)
                _row_ts = _row.get("started_at") or ""
                if _row_ts < _run_started:
                    break
                if "Fetcher" in _agent:
                    _fetch_touched += _rt
                if "Scorer" in _agent:
                    _score_touched += _rt
                if _st == "failed":
                    _fail_count += 1

            _storage.upsert_pipeline_run(config.db_path, {
                "run_id":            _run_id,
                "started_at":        _run_started,
                "finished_at":       _run_finished,
                "duration_seconds":  _dur,
                "listings_fetched":  _fetch_touched or None,
                "duplicates_skipped": None,   # not tracked at this level
                "listings_scored":   _score_touched or None,
                "gemini_calls":      _gemini_calls,
                "failures":          _fail_count or None,
                "status":            _outcome,
                "error_message":     _error_msg,
                "source":            "live",
            })
        except Exception:
            pass   # monitoring errors must never crash the pipeline

    # "nothing_to_do" is a success — exit 0, no warnings (rule 28)
    if _outcome == "partial":
        sys.exit(1)
    sys.exit(0)
