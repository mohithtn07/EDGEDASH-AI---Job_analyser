"""
edgedash/planning.py

Pure planning logic — no I/O, no database, no clock.
build_plan() is a pure function of (state, config) → Plan.

That means the decision logic of the entire system is unit-testable:
inject any state, assert the exact plan that comes out.

Rule 29: every task carries explicit stop conditions set here.
Rule 31: skipped agents are in the plan with their reason — never silently absent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from edgedash.config import Config
from edgedash.state import SystemState


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class StopConditions:
    max_items: Optional[int] = None
    max_seconds: Optional[int] = None
    max_pages: Optional[int] = None


@dataclass
class Task:
    agent_name: str
    goal: str
    stop_conditions: StopConditions
    reason: str          # human-readable: what state value drove this decision
    skipped: bool = False


@dataclass
class Plan:
    tasks: List[Task] = field(default_factory=list)

    def active_tasks(self) -> List[Task]:
        """Tasks that will actually run."""
        return [t for t in self.tasks if not t.skipped]

    def skipped_tasks(self) -> List[Task]:
        return [t for t in self.tasks if t.skipped]

    def is_nothing_to_do(self) -> bool:
        return len(self.active_tasks()) == 0

    def render(self) -> str:
        """
        Compact printable plan, one line per agent.
        Shows goal, stop conditions, and the state value that drove the decision.
        """
        lines: List[str] = []
        for task in self.tasks:
            sc = task.stop_conditions
            limits: List[str] = []
            if sc.max_items is not None:
                limits.append(f"max_items={sc.max_items}")
            if sc.max_pages is not None:
                limits.append(f"max_pages={sc.max_pages}")
            if sc.max_seconds is not None:
                limits.append(f"max_seconds={sc.max_seconds}")
            limit_str = f"  [{', '.join(limits)}]" if limits else ""

            if task.skipped:
                lines.append(f"  SKIP  {task.agent_name:<14}  {task.reason}")
            else:
                lines.append(f"  RUN   {task.agent_name:<14}  {task.goal}{limit_str}  ({task.reason})")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Pure planning function
# ---------------------------------------------------------------------------


def build_plan(state: SystemState, config: Config) -> Plan:
    """
    Decide which agents to run based on current system state.

    Pure function — no I/O, no clock, no DB.
    All thresholds come from config so they can be changed without touching code.

    Decision rules:
      fetch   — if hours_since_fetch >= fetch_interval_hours (or never fetched)
      score   — if unscored_count > 0
      analyse — if gaps_stale is True, or gaps have never been computed
    """
    tasks: List[Task] = []

    # ---- Fetch decision ----
    never_fetched = state.hours_since_fetch is None
    stale_enough  = (
        state.hours_since_fetch is not None
        and state.hours_since_fetch >= config.fetch_interval_hours
    )

    if never_fetched or stale_enough:
        if never_fetched:
            reason = "never fetched"
        else:
            reason = f"hours_since_fetch={state.hours_since_fetch:.1f} >= {config.fetch_interval_hours}"

        tasks.append(Task(
            agent_name="Fetcher",
            goal="fetch new listings from all enabled sources",
            stop_conditions=StopConditions(
                max_pages=config.fetch_max_pages,
                max_items=config.fetch_max_listings,
            ),
            reason=reason,
            skipped=False,
        ))
    else:
        tasks.append(Task(
            agent_name="Fetcher",
            goal="fetch new listings",
            stop_conditions=StopConditions(),
            reason=f"skipped: hours_since_fetch={state.hours_since_fetch:.1f} < {config.fetch_interval_hours}",
            skipped=True,
        ))

    # ---- Score decision ----
    if state.unscored_count > 0:
        tasks.append(Task(
            agent_name="Scorer",
            goal=f"score up to {config.score_batch_size} unscored listings",
            stop_conditions=StopConditions(
                max_items=config.score_batch_size,
                max_seconds=config.score_max_seconds,
            ),
            reason=f"unscored_count={state.unscored_count}",
            skipped=False,
        ))
    else:
        tasks.append(Task(
            agent_name="Scorer",
            goal="score unscored listings",
            stop_conditions=StopConditions(),
            reason="skipped: unscored_count=0",
            skipped=True,
        ))

    # ---- Analyse decision ----
    if state.gaps_stale or state.gaps_computed_at is None:
        if state.gaps_computed_at is None:
            reason = "gaps never computed"
        else:
            reason = "gaps_stale=True (new scores since last snapshot)"
        tasks.append(Task(
            agent_name="GapAnalyzer",
            goal="compute skill gap snapshot from all scored listings",
            stop_conditions=StopConditions(
                max_seconds=config.analyse_max_seconds,
            ),
            reason=reason,
            skipped=False,
        ))
    else:
        tasks.append(Task(
            agent_name="GapAnalyzer",
            goal="compute gap snapshot",
            stop_conditions=StopConditions(),
            reason="skipped: gaps_stale=False",
            skipped=True,
        ))

    return Plan(tasks=tasks)
