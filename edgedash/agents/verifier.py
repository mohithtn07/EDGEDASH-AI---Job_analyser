"""
edgedash/agents/verifier.py

The Verifier. Reads current cycle output from storage, runs all plausibility
checks, and returns a verdict.

Rule 34: judges only — writes NO data other than the verdict itself.
Rule 35: checks plausibility, never correctness.
Rule 37: every failed check includes the observed value in the log.
"""

from __future__ import annotations

from datetime import datetime, timezone

from edgedash import storage
from edgedash.agents.base import AgentResult
from edgedash.config import Config
from edgedash.verification import Verdict, run_all_checks


class Verifier:
    name: str = "Verifier"

    def run(
        self,
        config: Config,
        stop_conditions=None,
    ) -> AgentResult:
        now = datetime.now(timezone.utc)

        # Gather everything the checks need — cheap queries only
        scores      = storage.get_all_scores(config.db_path)
        facts_list  = storage.get_all_facts(config.db_path)
        gaps        = storage.get_latest_gap_snapshot(config.db_path, top_n=10)
        latest_fetch = storage.last_fetch_time(config.db_path)

        verdict = run_all_checks(
            scores=scores,
            facts_list=facts_list,
            gaps=gaps,
            latest_fetch_at=latest_fetch,
            config=config,
            now=now,
        )

        # Build notes — include check name AND observed value per rule 37
        if verdict.passed:
            notes = f"VERDICT: pass — {len(verdict.all_results)} checks passed"
        else:
            detail = "; ".join(
                f"{r.name} observed {r.observed} (threshold {r.threshold})"
                for r in verdict.failed_checks
            )
            notes = f"VERDICT: fail — {detail}"

        return AgentResult(
            agent=self.name,
            status="ok" if verdict.passed else "failed",
            records_touched=0,   # Verifier writes no data (rule 34)
            notes=notes,
        )
