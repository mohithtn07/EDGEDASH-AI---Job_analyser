"""
edgedash/agents/fetcher.py

The real Fetcher agent. Walks every enabled source, survives individual
source failures (steering rule 12), and writes via storage.upsert_listings.

To go back to offline/mock mode: set use_mock_fetcher: true in config.yaml.
"""

from __future__ import annotations

from datetime import datetime, timezone

from edgedash import storage
from edgedash.agents.base import Agent, AgentResult
from edgedash.config import Config
from edgedash.planning import StopConditions
from edgedash.sources.base import SOURCES
from edgedash.sources.http import SourceError

# Import all source modules so their @register decorators fire and populate SOURCES.
# Add new sources here — one import line per source.
import edgedash.sources.arbeitnow  # noqa: F401
import edgedash.sources.apify      # noqa: F401  (skips itself if APIFY_TOKEN absent)


class Fetcher:
    name: str = "Fetcher"

    def run(
        self,
        config: Config,
        stop_conditions: "StopConditions | None" = None,
    ) -> AgentResult:
        now = datetime.now(timezone.utc).isoformat()
        source_summaries: list[str] = []
        total_new = 0

        # Honour stop_conditions.max_pages if provided (rule 29)
        max_pages = (
            stop_conditions.max_pages
            if stop_conditions and stop_conditions.max_pages is not None
            else getattr(config, "fetch_max_pages", 5)
        )

        for source_name in config.sources:
            source_cls = SOURCES.get(source_name)
            if source_cls is None:
                msg = f"{source_name}: not found in registry — skipping"
                print(f"  [Fetcher] WARNING {msg}")
                source_summaries.append(f"{source_name}: UNKNOWN")
                storage.log_cycle(
                    db_path=config.db_path,
                    agent=f"Fetcher/{source_name}",
                    started_at=now,
                    finished_at=datetime.now(timezone.utc).isoformat(),
                    records_touched=0,
                    status="failed",
                    notes=msg,
                )
                continue

            started = datetime.now(timezone.utc).isoformat()
            try:
                rows = source_cls().fetch(config)

                # Compute stable listing id using storage's own function —
                # one id implementation, used everywhere (steering rule 2)
                for row in rows:
                    row["id"] = storage.make_listing_id(
                        row["source"], row["url"] or row["external_id"] or ""
                    )
                    row.setdefault("fit_score", None)
                    row.setdefault("fit_reason", None)
                    row["fetched_at"] = now

                new_count = storage.upsert_listings(config.db_path, rows)
                total_new += new_count

                finished = datetime.now(timezone.utc).isoformat()
                summary = f"{source_name}: {len(rows)} rows ({new_count} new)"
                source_summaries.append(summary)

                storage.log_cycle(
                    db_path=config.db_path,
                    agent=f"Fetcher/{source_name}",
                    started_at=started,
                    finished_at=finished,
                    records_touched=new_count,
                    status="ok",
                    notes=summary,
                )

            except (SourceError, Exception) as exc:  # noqa: BLE001
                finished = datetime.now(timezone.utc).isoformat()
                err_msg = f"{source_name}: FAILED ({type(exc).__name__}: {exc})"
                print(f"  [Fetcher] WARNING {err_msg}")
                source_summaries.append(f"{source_name}: FAILED ({type(exc).__name__})")

                storage.log_cycle(
                    db_path=config.db_path,
                    agent=f"Fetcher/{source_name}",
                    started_at=started,
                    finished_at=finished,
                    records_touched=0,
                    status="failed",
                    notes=err_msg,
                )
                # continue to next source — steering rule 12

        notes = " | ".join(source_summaries) if source_summaries else "no sources ran"
        return AgentResult(
            agent=self.name,
            status="ok",
            records_touched=total_new,
            notes=notes,
        )
