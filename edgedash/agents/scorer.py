"""
edgedash/agents/scorer.py

The Scorer agent: selects unscored listings, extracts facts, scores them,
writes results back to storage, logs the distribution.

Rules upheld here:
  Rule 17: per-listing try/except — one failure = one skipped listing
  Rule 18: only WHERE fit_score IS NULL; extraction cache prevents re-extraction
  Rule 20: logs score distribution; flags suspect run (spread < 10)
  Rule 21: batch size capped by config.score_batch_size
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from edgedash import storage
from edgedash.agents.base import AgentResult
from edgedash.agents.extractor import extract
from edgedash.config import Config
from edgedash.llm import LLMError
from edgedash.planning import StopConditions
from edgedash.scoring import score_listing


class Scorer:
    name: str = "Scorer"

    def run(
        self,
        config: Config,
        stop_conditions: "StopConditions | None" = None,
    ) -> AgentResult:
        # Orchestrator sets the limit; fall back to config default only when
        # called without stop_conditions (e.g. direct CLI invocation).
        if stop_conditions is not None and stop_conditions.max_items is not None:
            batch = stop_conditions.max_items
        else:
            batch = config.score_batch_size

        listings = storage.get_unscored_listings(config.db_path, limit=batch)

        if not listings:
            return AgentResult(
                agent=self.name,
                status="ok",
                records_touched=0,
                notes="no unscored listings — idempotent skip",
            )

        scored_count = 0
        failed_count = 0
        scores: list[int] = []

        for listing in listings:
            try:
                facts = extract(listing, config)
                result = score_listing(listing, facts, config)

                storage.update_listing_score(
                    db_path=config.db_path,
                    listing_id=listing["id"],
                    fit_score=result["score"],
                    fit_reason=result["reason"],
                    scored_at=datetime.now(timezone.utc).isoformat(),
                    components=json.dumps(result["components"]),
                )

                scores.append(result["score"])
                scored_count += 1

            except LLMError as exc:
                failed_count += 1
                storage.log_cycle(
                    db_path=config.db_path,
                    agent=f"Scorer/listing:{listing.get('id', '?')[:8]}",
                    started_at=datetime.now(timezone.utc).isoformat(),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                    records_touched=0,
                    status="failed",
                    notes=f"LLMError: {exc}",
                )
            except Exception as exc:  # noqa: BLE001
                failed_count += 1
                storage.log_cycle(
                    db_path=config.db_path,
                    agent=f"Scorer/listing:{listing.get('id', '?')[:8]}",
                    started_at=datetime.now(timezone.utc).isoformat(),
                    finished_at=datetime.now(timezone.utc).isoformat(),
                    records_touched=0,
                    status="failed",
                    notes=f"{type(exc).__name__}: {exc}",
                )

        # Rule 20: compute and log score distribution
        notes = _build_distribution_notes(scores, failed_count)
        return AgentResult(
            agent=self.name,
            status="ok",
            records_touched=scored_count,
            notes=notes,
        )


def _build_distribution_notes(scores: list[int], failed: int) -> str:
    """Build the AgentResult notes string with score distribution stats."""
    if not scores:
        failed_str = f" · {failed} failed" if failed else ""
        return f"scored 0{failed_str}"

    score_min = min(scores)
    score_max = max(scores)
    score_mean = round(sum(scores) / len(scores))
    spread = score_max - score_min

    suspect = spread < 10
    spread_label = f"spread {spread} SUSPECT (all within 10pts)" if suspect else f"spread {spread} OK"

    failed_str = f" · {failed} failed" if failed else ""
    return (
        f"scored {len(scores)}{failed_str} · "
        f"range {score_min}-{score_max} · "
        f"mean {score_mean} · "
        f"{spread_label}"
    )
