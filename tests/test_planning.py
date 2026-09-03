"""
tests/test_planning.py

Unit tests for edgedash/planning.py build_plan().
Pure function — no database, no clock, no network.
Inject state, assert the plan.
"""

from types import SimpleNamespace

from edgedash.planning import build_plan, Plan, Task
from edgedash.state import SystemState


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _config(
    fetch_interval_hours: float = 6.0,
    score_batch_size: int = 8,
    fetch_max_pages: int = 5,
    fetch_max_listings: int = 500,
    score_max_seconds: int = 300,
    analyse_max_seconds: int = 60,
):
    return SimpleNamespace(
        fetch_interval_hours=fetch_interval_hours,
        score_batch_size=score_batch_size,
        fetch_max_pages=fetch_max_pages,
        fetch_max_listings=fetch_max_listings,
        score_max_seconds=score_max_seconds,
        analyse_max_seconds=analyse_max_seconds,
    )


def _state(
    hours_since_fetch: float | None = 8.0,
    unscored_count: int = 0,
    gaps_computed_at: str | None = "2026-08-12T00:00:00+00:00",
    gaps_stale: bool = False,
    last_cycle_verdict: str | None = None,
    last_cycle_at: str | None = None,
    last_fetch_at: str | None = "2026-08-12T00:00:00+00:00",
):
    return SystemState(
        last_fetch_at=last_fetch_at,
        hours_since_fetch=hours_since_fetch,
        unscored_count=unscored_count,
        gaps_computed_at=gaps_computed_at,
        gaps_stale=gaps_stale,
        last_cycle_verdict=last_cycle_verdict,
        last_cycle_at=last_cycle_at,
    )


def _active(plan: Plan) -> list[str]:
    return [t.agent_name for t in plan.active_tasks()]


def _skipped(plan: Plan) -> list[str]:
    return [t.agent_name for t in plan.skipped_tasks()]


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------


class TestEverythingStale:
    """Never fetched, unscored listings exist, gaps never computed — all three run."""

    def test_all_three_run(self):
        state = _state(
            hours_since_fetch=None,
            last_fetch_at=None,
            unscored_count=42,
            gaps_computed_at=None,
            gaps_stale=True,
        )
        plan = build_plan(state, _config())
        assert _active(plan) == ["Fetcher", "Scorer", "GapAnalyzer"]
        assert _skipped(plan) == []

    def test_stop_conditions_populated(self):
        state = _state(
            hours_since_fetch=None,
            last_fetch_at=None,
            unscored_count=10,
            gaps_computed_at=None,
            gaps_stale=True,
        )
        cfg = _config(score_batch_size=5, fetch_max_pages=3, score_max_seconds=120)
        plan = build_plan(state, cfg)

        scorer_task = next(t for t in plan.tasks if t.agent_name == "Scorer")
        assert scorer_task.stop_conditions.max_items == 5
        assert scorer_task.stop_conditions.max_seconds == 120

        fetcher_task = next(t for t in plan.tasks if t.agent_name == "Fetcher")
        assert fetcher_task.stop_conditions.max_pages == 3


class TestNothingToDo:
    """Fetch recent, nothing unscored, gaps fresh — all three skip."""

    def test_all_three_skipped(self):
        state = _state(
            hours_since_fetch=1.0,    # well within 6h interval
            unscored_count=0,
            gaps_stale=False,
            gaps_computed_at="2026-08-12T10:00:00+00:00",
        )
        plan = build_plan(state, _config())
        assert _active(plan) == []
        assert _skipped(plan) == ["Fetcher", "Scorer", "GapAnalyzer"]

    def test_is_nothing_to_do(self):
        state = _state(hours_since_fetch=0.5, unscored_count=0, gaps_stale=False)
        plan = build_plan(state, _config())
        assert plan.is_nothing_to_do() is True

    def test_skipped_tasks_have_reasons(self):
        """Rule 31: skipped agents are never silently absent — they carry a reason."""
        state = _state(hours_since_fetch=0.5, unscored_count=0, gaps_stale=False)
        plan = build_plan(state, _config())
        for task in plan.skipped_tasks():
            assert task.reason, f"{task.agent_name} has no skip reason"
            assert "skipped:" in task.reason


class TestOnlyUnscored:
    """Fetch recent, unscored listings present, gaps stale — only Scorer + GapAnalyzer run."""

    def test_scorer_and_analyser_run(self):
        state = _state(
            hours_since_fetch=2.0,    # within interval → fetch skipped
            unscored_count=15,
            gaps_stale=True,
        )
        plan = build_plan(state, _config())
        assert _active(plan) == ["Scorer", "GapAnalyzer"]
        assert _skipped(plan) == ["Fetcher"]

    def test_fetch_reason_contains_hours(self):
        state = _state(hours_since_fetch=2.0, unscored_count=5, gaps_stale=False)
        plan = build_plan(state, _config())
        fetcher_task = next(t for t in plan.tasks if t.agent_name == "Fetcher")
        assert "2.0" in fetcher_task.reason


class TestGapsStaleNothingUnscored:
    """Fetch recent, nothing to score, but gaps are stale — only GapAnalyzer runs."""

    def test_only_analyser_runs(self):
        state = _state(
            hours_since_fetch=1.0,
            unscored_count=0,
            gaps_stale=True,
        )
        plan = build_plan(state, _config())
        assert _active(plan) == ["GapAnalyzer"]
        assert _skipped(plan) == ["Fetcher", "Scorer"]

    def test_analyse_stop_conditions(self):
        state = _state(
            hours_since_fetch=1.0,
            unscored_count=0,
            gaps_stale=True,
        )
        plan = build_plan(state, _config(analyse_max_seconds=45))
        analyser_task = next(t for t in plan.tasks if t.agent_name == "GapAnalyzer")
        assert analyser_task.stop_conditions.max_seconds == 45


class TestPlanRender:
    """render() produces non-empty output with one line per task."""

    def test_render_contains_all_agents(self):
        state = _state(hours_since_fetch=None, last_fetch_at=None, unscored_count=5,
                       gaps_computed_at=None, gaps_stale=True)
        plan = build_plan(state, _config())
        rendered = plan.render()
        assert "Fetcher" in rendered
        assert "Scorer" in rendered
        assert "GapAnalyzer" in rendered

    def test_render_shows_skip(self):
        state = _state(hours_since_fetch=0.5, unscored_count=0, gaps_stale=False)
        plan = build_plan(state, _config())
        rendered = plan.render()
        assert "SKIP" in rendered
        assert "RUN" not in rendered
