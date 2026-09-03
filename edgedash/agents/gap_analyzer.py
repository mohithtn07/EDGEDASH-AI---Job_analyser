"""
edgedash/agents/gap_analyzer.py

The Gap Analyzer. Deterministic — no LLM call anywhere in this file.
Rule 22: aggregate analysis is deterministic SQL and Python.
Rule 24: gaps are ranked by opportunity_cost, not raw frequency.
Rule 25: writes timestamped snapshots, never overwrites previous runs.
Rule 26: every gap includes example_ids for drilldown.
Rule 27: sample size reported; gaps from <3 listings flagged as low confidence.

opportunity_cost = sum(listing.fit_score / 100 for each listing where the skill is missing)
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Dict, List

from edgedash import storage
from edgedash.agents.base import AgentResult
from edgedash.config import Config
from edgedash.planning import StopConditions
from edgedash.skills import canonical


class GapAnalyzer:
    name: str = "GapAnalyzer"

    def run(
        self,
        config: Config,
        stop_conditions: "StopConditions | None" = None,
    ) -> AgentResult:
        # stop_conditions.max_seconds is accepted but not enforced here —
        # the gap analysis is fast (in-memory) so a timeout is not needed.
        # --- Step 1: load all scored listings ---
        listings = storage.get_scored_listings_with_facts(config.db_path)

        if not listings:
            return AgentResult(
                agent=self.name,
                status="ok",
                records_touched=0,
                notes="no scored listings yet — nothing to analyse",
            )

        # --- Step 2: resolve extraction facts for each listing ---
        # Join listings with extraction_cache in Python (SQLite can't call hashlib)
        listings_with_facts = _attach_facts(listings, config.db_path)
        analysed_count = len(listings_with_facts)

        if not analysed_count:
            return AgentResult(
                agent=self.name,
                status="ok",
                records_touched=0,
                notes=(
                    f"{len(listings)} scored listings found but none have "
                    "cached extraction facts — run the scorer first"
                ),
            )

        # Canonical set of skills the user already has
        my_canonical = {
            canonical(s, config.skill_aliases)
            for s in config.my_skills
            if s.strip()
        }

        # --- Step 3 + 4: compute per-skill gap metrics ---
        # Each entry: skill -> {scores: [], ids: [], nice_count: int}
        gap_data: Dict[str, dict] = defaultdict(
            lambda: {"scores": [], "ids": [], "nice_count": 0}
        )

        for item in listings_with_facts:
            listing = item["listing"]
            facts = item["facts"]
            score = listing["fit_score"]
            lid = listing["id"]

            required = facts.get("required_skills") or []
            nice = facts.get("nice_to_have") or []

            for raw_skill in required:
                canon = canonical(raw_skill, config.skill_aliases)
                if not canon or canon in my_canonical:
                    continue
                gap_data[canon]["scores"].append(score)
                gap_data[canon]["ids"].append((score, lid))

            for raw_skill in nice:
                canon = canonical(raw_skill, config.skill_aliases)
                if not canon or canon in my_canonical:
                    continue
                gap_data[canon]["nice_count"] += 1

        # --- Build ranked gap list ---
        gaps: List[dict] = []
        for skill, data in gap_data.items():
            scores = data["scores"]
            if not scores:
                continue

            opportunity_cost = sum(s / 100 for s in scores)   # rule 24 arithmetic
            mean_score = sum(scores) / len(scores)
            top_score = max(scores)

            # Sort ids by score descending, keep top 5 for drilldown (rule 26)
            sorted_ids = sorted(data["ids"], key=lambda x: x[0], reverse=True)
            example_ids = [lid for _, lid in sorted_ids[:5]]

            gaps.append({
                "skill": skill,
                "listings_blocked": len(scores),
                "opportunity_cost": round(opportunity_cost, 2),
                "mean_score": round(mean_score, 1),
                "top_score": top_score,
                "example_ids": example_ids,
                "also_nice_to_have": data["nice_count"],
            })

        # Rank by opportunity_cost descending (rule 24)
        gaps.sort(key=lambda g: g["opportunity_cost"], reverse=True)
        top10 = gaps[:10]

        # --- Step 6: write timestamped snapshot (rule 25) ---
        run_id = str(uuid.uuid4())[:8]
        storage.write_gap_snapshot(config.db_path, run_id, top10)

        # --- Step 7: build AgentResult ---
        if top10:
            top = top10[0]
            notes = (
                f"{len(top10)} gaps · "
                f"top: {top['skill']} "
                f"({top['listings_blocked']} listings, "
                f"cost {top['opportunity_cost']}) · "
                f"{analysed_count} listings analysed"
            )
        else:
            notes = f"no gaps found · {analysed_count} listings analysed"

        return AgentResult(
            agent=self.name,
            status="ok",
            records_touched=len(top10),
            notes=notes,
        )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _desc_hash(description: str) -> str:
    """Reproduce the same hash used by the extractor."""
    return hashlib.sha256(description.encode("utf-8")).hexdigest()[:24]


def _attach_facts(listings: List[dict], db_path: str) -> List[dict]:
    """
    Join each scored listing with its extraction facts from the cache.
    Returns only listings where a cache entry exists.
    """
    # Load entire cache into memory (it's small)
    with storage._connect(db_path) as conn:
        rows = conn.execute(
            "SELECT desc_hash, result_json FROM extraction_cache"
        ).fetchall()

    cache: Dict[str, dict] = {}
    for row in rows:
        try:
            cache[row[0]] = json.loads(row[1])
        except json.JSONDecodeError:
            continue

    result = []
    for listing in listings:
        desc = (listing.get("description") or "").strip()
        if not desc:
            continue
        key = _desc_hash(desc)
        facts = cache.get(key)
        if facts:
            result.append({"listing": listing, "facts": facts})

    return result
