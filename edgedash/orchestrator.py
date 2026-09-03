"""
edgedash/orchestrator.py

State-driven orchestrator. Reads system state, builds a plan, executes only
what the plan says to run, then verifies the output.

Rules upheld here:
  Rule 28: no fixed sequence — state drives every decision
  Rule 29: every task carries stop_conditions set here, passed to the agent
  Rule 30: no fetching, scoring, or analysis logic in this file
  Rule 31: plan printed before execution; skips shown with their reason
  Rule 32: one agent failing does not stop the remaining tasks
  Rule 33: exactly one cycle_summary row written per run
  Rule 36: verification retry capped at MAX_VERIFY_RETRIES = 1 (explicit constant)
  Rule 38: cycle outcome records the verdict; last_passing_cycle() is what the
           dashboard reads

To add a fourth agent:
  1. Add an entry to AGENT_REGISTRY mapping name -> class.
  2. Add a decision rule in edgedash/planning.py build_plan().
  That is all. This file does not change.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from edgedash import storage
from edgedash.agents.base import AgentResult
from edgedash.agents.fetcher import Fetcher
from edgedash.agents.gap_analyzer import GapAnalyzer
from edgedash.agents.mock_fetcher import MockFetcher
from edgedash.agents.scorer import Scorer
from edgedash.agents.verifier import Verifier
from edgedash.config import Config
from edgedash.planning import Plan, StopConditions, Task, build_plan
from edgedash.state import read_state

# ---------------------------------------------------------------------------
# Retry cap — rule 36: explicit constant, not a while loop you're hoping ends.
# ONE retry maximum. If it fails twice, the cycle is degraded and stops.
# ---------------------------------------------------------------------------
MAX_VERIFY_RETRIES: int = 1

# ---------------------------------------------------------------------------
# Agent registry — name -> class.
# Adding a new agent: one entry here + one rule in planning.build_plan().
# The Orchestrator resolves agents by name and knows nothing else about them.
# ---------------------------------------------------------------------------
AGENT_REGISTRY: Dict[str, type] = {
    "Fetcher":     Fetcher,
    "MockFetcher": MockFetcher,
    "Scorer":      Scorer,
    "GapAnalyzer": GapAnalyzer,
    "Verifier":    Verifier,   # registered — one line
}


def _resolve_agent(name: str, config: Config) -> object:
    """Return an instantiated agent for name. Fetcher respects use_mock_fetcher."""
    if name == "Fetcher" and config.use_mock_fetcher:
        return MockFetcher()
    cls = AGENT_REGISTRY.get(name)
    if cls is None:
        raise KeyError(
            f"Agent '{name}' not found in registry. "
            "Add it to AGENT_REGISTRY in orchestrator.py."
        )
    return cls()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _divider(char: str = "-", width: int = 60) -> None:
    print(char * width)


# ---------------------------------------------------------------------------
# Core cycle
# ---------------------------------------------------------------------------

def run_cycle(
    config: Config,
    dry_run: bool = False,
    force_agents: Optional[List[str]] = None,
) -> str:
    """
    Run one full orchestration cycle.

    Returns:
        "complete" | "partial" | "degraded" | "nothing_to_do" | "dry_run"
    """
    cycle_started = _now_iso()

    _divider("=")
    print("  EDGEDASH — cycle starting")
    if dry_run:
        print("  *** DRY RUN — no writes, no API calls ***")
    _divider("=")

    # ---- Init DB ----
    storage.init_db(config.db_path)

    # ---- Read state ----
    now   = datetime.now(timezone.utc)
    state = read_state(config, now)

    print()
    print("STATE")
    print(state.describe())

    # ---- Build plan ----
    plan = build_plan(state, config)

    # ---- Apply --force overrides ----
    if force_agents:
        print()
        print(f"  !! OPERATOR OVERRIDE — forcing: {', '.join(force_agents)}")
        plan = _apply_force(plan, force_agents, config)

    # ---- Print plan (rule 31) ----
    print()
    print("PLAN")
    print(plan.render())

    if dry_run:
        print()
        _divider("=")
        print("  dry run complete — nothing executed")
        _divider("=")
        print()
        return "dry_run"

    if plan.is_nothing_to_do():
        print()
        _divider("=")
        print("  nothing to do — cycle complete (exit 0)")
        _divider("=")
        print()
        _write_summary(config, cycle_started, plan, [], "nothing_to_do",
                       force_agents=force_agents)
        return "nothing_to_do"

    # ---- Execute active tasks (rule 32: failures don't stop the cycle) ----
    print()
    print("AGENTS")
    _divider()

    results: List[AgentResult] = []
    had_failure = False

    for task in plan.active_tasks():
        result, duration = _run_task(task, config)
        results.append(result)

        icon = "OK  " if result.status == "ok" else "FAIL"
        print(
            f"  [{icon}] {result.agent:<16}  "
            f"touched={result.records_touched:<4}  "
            f"{duration:.1f}s  {result.notes}"
        )

        storage.log_cycle(
            db_path=config.db_path,
            agent=result.agent,
            started_at=_now_iso(),
            finished_at=_now_iso(),
            records_touched=result.records_touched,
            status=result.status,
            notes=result.notes,
        )

        if result.status == "failed":
            had_failure = True

    # ---- Verify output, with capped retry (rules 36, 37, 38) ----
    _divider()
    outcome, verdict_notes, retry_count = _run_verification_with_retry(
        config, had_failure
    )

    # ---- Summary ----
    skipped_lines = [
        f"{t.agent_name} ({t.reason})" for t in plan.skipped_tasks()
    ]

    print()
    print("SUMMARY")
    print(f"  outcome   : {outcome}")
    print(f"  verdict   : {verdict_notes}")
    print(f"  retries   : {retry_count}")
    print(f"  ran       : {', '.join(t.agent_name for t in plan.active_tasks()) or 'none'}")
    if skipped_lines:
        print(f"  skipped   : {' | '.join(skipped_lines)}")
    print(f"  touched   : {sum(r.records_touched for r in results)}")
    print(f"  unscored  : {storage.count_unscored(config.db_path)}")
    print()
    _divider("=")
    print(f"  cycle {outcome}")
    _divider("=")
    print()

    _write_summary(
        config, cycle_started, plan, results, outcome,
        force_agents=force_agents,
        verdict_notes=verdict_notes,
        retry_count=retry_count,
    )
    return outcome


# ---------------------------------------------------------------------------
# Task execution helper
# ---------------------------------------------------------------------------

def _run_task(task: Task, config: Config):
    """Run one task, catch exceptions (rule 32). Returns (AgentResult, duration_s)."""
    agent     = _resolve_agent(task.agent_name, config)
    t0        = time.monotonic()
    try:
        result = agent.run(config, stop_conditions=task.stop_conditions)
    except Exception as exc:  # noqa: BLE001
        result = AgentResult(
            agent=task.agent_name,
            status="failed",
            records_touched=0,
            notes=f"{type(exc).__name__}: {exc}",
        )
    return result, time.monotonic() - t0


# ---------------------------------------------------------------------------
# Verification with capped retry (rule 36)
# ---------------------------------------------------------------------------

def _run_verification_with_retry(
    config: Config,
    had_prior_failure: bool,
) -> tuple[str, str, int]:
    """
    Run the Verifier. On fail, retry ONCE with adjusted context.
    Cap is MAX_VERIFY_RETRIES = 1 — explicit constant above.

    Returns: (outcome, verdict_notes, retry_count)
    """
    verifier = Verifier()
    retry_count = 0

    # ---- First verification attempt ----
    v_result, duration = _run_task(
        Task("Verifier", "verify output plausibility",
             StopConditions(), "post-cycle check"),
        config,
    )
    icon = "OK  " if v_result.status == "ok" else "FAIL"
    print(
        f"  [{icon}] {v_result.agent:<16}  "
        f"touched={v_result.records_touched:<4}  "
        f"{duration:.1f}s  {v_result.notes}"
    )
    storage.log_cycle(
        db_path=config.db_path,
        agent=v_result.agent,
        started_at=_now_iso(),
        finished_at=_now_iso(),
        records_touched=0,
        status=v_result.status,
        notes=v_result.notes,
    )

    if v_result.status == "ok":
        # Passed — outcome depends on whether other agents had failures
        outcome = "partial" if had_prior_failure else "complete"
        return outcome, v_result.notes, retry_count

    # ---- Verification failed — one retry with adjusted context ----
    # (rule 36: MAX_VERIFY_RETRIES = 1, not a while loop)
    retry_count = 1
    print()
    print(f"  VERIFICATION FAILED — retrying with adjusted context "
          f"(attempt {retry_count}/{MAX_VERIFY_RETRIES})")

    # Adjusted context for score_spread failure:
    # Re-run the Scorer with a larger batch (score_batch_size * 3).
    # WHY this produces more spread: a small batch scores listings from the
    # same recent fetch — similar companies, similar seniority. A larger
    # batch reaches older listings with different markets and seniority bands,
    # producing genuine variation in skill_match and seniority_fit components.
    failed_notes = v_result.notes.lower()
    if "score_spread" in failed_notes:
        wider_batch = config.score_batch_size * 3
        print(f"  score_spread failure — re-scoring with wider batch ({wider_batch})")
        retry_config = _config_with_wider_batch(config, wider_batch)
        scorer_task = Task(
            "Scorer",
            f"re-score with wider batch={wider_batch} to improve spread",
            StopConditions(max_items=wider_batch, max_seconds=config.score_max_seconds),
            "retry: adjusted context for score_spread failure",
        )
        retry_result, retry_dur = _run_task(scorer_task, retry_config)
        print(
            f"  [{'OK  ' if retry_result.status == 'ok' else 'FAIL'}] "
            f"{retry_result.agent:<16}  retry  {retry_dur:.1f}s  {retry_result.notes}"
        )
        storage.log_cycle(
            db_path=config.db_path,
            agent=f"{retry_result.agent}/retry",
            started_at=_now_iso(),
            finished_at=_now_iso(),
            records_touched=retry_result.records_touched,
            status=retry_result.status,
            notes=f"[retry] {retry_result.notes}",
        )

    # ---- Second (and final) verification attempt ----
    v_result2, dur2 = _run_task(
        Task("Verifier", "verify output plausibility (retry)",
             StopConditions(), "post-retry check"),
        config,
    )
    icon2 = "OK  " if v_result2.status == "ok" else "FAIL"
    print(
        f"  [{icon2}] {v_result2.agent:<16}  "
        f"retry  {dur2:.1f}s  {v_result2.notes}"
    )
    storage.log_cycle(
        db_path=config.db_path,
        agent=f"{v_result2.agent}/retry",
        started_at=_now_iso(),
        finished_at=_now_iso(),
        records_touched=0,
        status=v_result2.status,
        notes=f"[retry] {v_result2.notes}",
    )

    if v_result2.status == "ok":
        outcome = "partial" if had_prior_failure else "complete"
        return outcome, v_result2.notes, retry_count

    # ---- Both attempts failed — degraded, stop (rule 36: never retry again) ----
    print()
    print("  DEGRADED — verification failed after retry. Cycle stopped.")
    print(f"  {v_result2.notes}")
    return "degraded", v_result2.notes, retry_count


def _config_with_wider_batch(config: Config, wider_batch: int) -> Config:
    """Return a copy of config with a larger score_batch_size."""
    import copy
    c = copy.copy(config)
    c.score_batch_size = wider_batch
    return c


# ---------------------------------------------------------------------------
# Force override
# ---------------------------------------------------------------------------

def _apply_force(plan: Plan, force_agents: List[str], config: Config) -> Plan:
    """Re-enable any task that --force named. Does not alter build_plan's logic."""
    forced_names = set(force_agents)
    new_tasks = []

    for task in plan.tasks:
        if task.skipped and task.agent_name in forced_names:
            new_tasks.append(Task(
                agent_name=task.agent_name,
                goal=task.goal,
                stop_conditions=task.stop_conditions,
                reason="forced by operator",
                skipped=False,
            ))
            forced_names.discard(task.agent_name)
        else:
            new_tasks.append(task)

    for name in list(forced_names):
        new_tasks.append(Task(
            agent_name=name,
            goal=f"run {name}",
            stop_conditions=StopConditions(),
            reason="forced by operator (not in original plan)",
            skipped=False,
        ))

    return Plan(tasks=new_tasks)


# ---------------------------------------------------------------------------
# Cycle summary row (rule 33)
# ---------------------------------------------------------------------------

def _write_summary(
    config: Config,
    cycle_started: str,
    plan: Plan,
    results: List[AgentResult],
    outcome: str,
    force_agents: Optional[List[str]] = None,
    verdict_notes: str = "",
    retry_count: int = 0,
) -> None:
    """Write exactly one summary row to cycle_log (rule 33)."""
    ran_names  = [t.agent_name for t in plan.active_tasks()]
    skip_parts = [f"{t.agent_name}:{t.reason}" for t in plan.skipped_tasks()]

    override_note = f" | FORCED:{','.join(force_agents)}" if force_agents else ""

    notes = (
        f"outcome={outcome} | "
        f"verdict={verdict_notes[:120]} | "
        f"retries={retry_count} | "
        f"ran={','.join(ran_names) or 'none'} | "
        f"skipped={';'.join(skip_parts) or 'none'}"
        f"{override_note}"
    )

    storage.log_cycle(
        db_path=config.db_path,
        agent="cycle_summary",
        started_at=cycle_started,
        finished_at=_now_iso(),
        records_touched=sum(r.records_touched for r in results),
        status=outcome,
        notes=notes,
    )
