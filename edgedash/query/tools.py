"""
edgedash/query/tools.py

The query tool registry. Every function here is:
  - read-only
  - parameterised (no model-composed queries)
  - validated and clamped before execution
  - reads from the last passing cycle (rule 46)

Rule 40: the model NEVER composes a query. It picks a function from this
         registry and provides typed parameters. That is its entire job.
Rule 41: every parameter is validated and clamped here — model output is
         untrusted input.
Rule 46: all reads use storage functions that access the last passing cycle.

Showing @tool decorator and companies_hiring first, as required.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone, timedelta
from typing import Any, Callable, Dict, List, Optional

# ---------------------------------------------------------------------------
# @tool decorator — registers a function in TOOLS with metadata
# ---------------------------------------------------------------------------

TOOLS: Dict[str, dict] = {}


def tool(
    *,
    description: str,
    params: Dict[str, dict],
) -> Callable:
    """
    Decorator that registers a function in the TOOLS registry.

    description: what the router model sees — must be specific about when
                 this tool applies vs adjacent tools.
    params:      JSON-schema-style spec of each parameter (type, description,
                 default, min, max). This is what the router uses to fill params.
    """
    def decorator(fn: Callable) -> Callable:
        TOOLS[fn.__name__] = {
            "fn": fn,
            "name": fn.__name__,
            "description": description,
            "params": params,
        }
        return fn
    return decorator


# ---------------------------------------------------------------------------
# Parameter validation helpers (rule 41)
# ---------------------------------------------------------------------------

def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    """Cast to int, clamp to [lo, hi]. Returns default on bad input."""
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _clamp_str(value: Any, default: str = "") -> str:
    """Cast to str and strip whitespace. Returns default on None."""
    if value is None:
        return default
    return str(value).strip()


# ---------------------------------------------------------------------------
# Storage import (deferred to avoid circular imports at module load)
# ---------------------------------------------------------------------------

def _storage():
    from edgedash import storage
    return storage


def _cfg():
    """Load config — used to get db_path and skill_aliases."""
    from edgedash.config import load_config
    return load_config()


# ---------------------------------------------------------------------------
# Tool 1: companies_hiring
# Showing this first as required — simple, readable, no edge cases.
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Lists companies that have posted job listings in the last N days, "
        "with the number of listings per company. Use this when the question "
        "is about which companies are currently hiring, which employers are "
        "most active, or who is posting the most roles. "
        "NOT for scoring or skills questions."
    ),
    params={
        "days": {
            "type": "int",
            "description": "How many days back to look (1–90)",
            "default": 7,
            "min": 1,
            "max": 90,
        }
    },
)
def companies_hiring(days: int = 7, db_path: str = "") -> dict:
    days = _clamp_int(days, 7, 1, 90)
    s = _storage()
    if not db_path:
        db_path = _cfg().db_path

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    with s._connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT company, COUNT(*) as listing_count
              FROM listings
             WHERE fetched_at >= ?
               AND company IS NOT NULL
             GROUP BY company
             ORDER BY listing_count DESC
             LIMIT 25
            """,
            (cutoff,),
        ).fetchall()

    result = [dict(r) for r in rows]
    return {
        "rows": result,
        "summary": f"{len(result)} companies found with listings in the last {days} days",
    }


# ---------------------------------------------------------------------------
# Tool 2: best_matches
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Returns the top N highest-scoring job listings with score, title, "
        "company, location, and fit reason. Use this when the question is about "
        "which jobs to apply to, which roles are the best fit, or what the "
        "top matches are. NOT for aggregate statistics or skill gap questions."
    ),
    params={
        "n": {
            "type": "int",
            "description": "How many listings to return (1–25)",
            "default": 10,
            "min": 1,
            "max": 25,
        }
    },
)
def best_matches(n: int = 10, db_path: str = "") -> dict:
    n = _clamp_int(n, 10, 1, 25)
    s = _storage()
    if not db_path:
        db_path = _cfg().db_path

    with s._connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT fit_score, title, company, location, fit_reason, url
              FROM listings
             WHERE fit_score IS NOT NULL
             ORDER BY fit_score DESC
             LIMIT ?
            """,
            (n,),
        ).fetchall()

    result = [dict(r) for r in rows]
    return {
        "rows": result,
        "summary": f"Top {len(result)} listings by fit score",
    }


# ---------------------------------------------------------------------------
# Tool 3: top_gaps
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Returns the top N skill gaps ranked by opportunity cost — the skills "
        "most worth learning to unlock high-scoring job listings. Use this when "
        "the question is about what skills to learn, what's missing from the "
        "profile, or what would unlock the most opportunities. "
        "NOT for individual listing questions."
    ),
    params={
        "n": {
            "type": "int",
            "description": "How many gaps to return (1–25)",
            "default": 5,
            "min": 1,
            "max": 25,
        }
    },
)
def top_gaps(n: int = 5, db_path: str = "") -> dict:
    n = _clamp_int(n, 5, 1, 25)
    s = _storage()
    if not db_path:
        db_path = _cfg().db_path

    gaps = s.get_latest_gap_snapshot(db_path, top_n=n)
    return {
        "rows": gaps,
        "summary": f"Top {len(gaps)} skill gaps by opportunity cost",
    }


# ---------------------------------------------------------------------------
# Tool 4: gap_detail
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Shows the specific job listings that are blocked by one named skill gap — "
        "the listings you cannot match because you don't have that skill. "
        "Use this when the question drills into a specific skill: "
        "'which jobs need kubernetes', 'show me listings that want python'. "
        "Requires a skill name. NOT for listing all gaps."
    ),
    params={
        "skill": {
            "type": "str",
            "description": "The skill name to look up (e.g. 'kubernetes', 'python')",
            "default": "",
        }
    },
)
def gap_detail(skill: str = "", db_path: str = "") -> dict:
    skill = _clamp_str(skill)
    s = _storage()
    cfg = _cfg()
    if not db_path:
        db_path = cfg.db_path

    if not skill:
        return {"rows": [], "summary": "No skill name provided"}

    # Canonicalise through the Class 4 function (rule 41 — sanitise skill param)
    from edgedash.skills import canonical
    canon_skill = canonical(skill, cfg.skill_aliases)

    # Get the gap snapshot to find example_ids for this skill
    with s._connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT skill, listings_blocked, opportunity_cost, mean_score,
                   top_score, example_ids
              FROM skill_gap_snapshots
             WHERE skill = ?
             ORDER BY computed_at DESC
             LIMIT 1
            """,
            (canon_skill,),
        ).fetchone()

    if not row:
        return {
            "rows": [],
            "summary": f"Skill '{canon_skill}' not found in gap snapshots",
        }

    gap = dict(row)
    try:
        example_ids = json.loads(gap.get("example_ids") or "[]")
    except (json.JSONDecodeError, TypeError):
        example_ids = []

    # Fetch the actual listings for drilldown (rule 26)
    listings = []
    if example_ids:
        placeholders = ",".join("?" * len(example_ids))
        with s._connect(db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT id, fit_score, title, company, location, url
                  FROM listings
                 WHERE id IN ({placeholders})
                 ORDER BY fit_score DESC
                """,
                example_ids,
            ).fetchall()
        listings = [dict(r) for r in rows]

    return {
        "rows": listings,
        "summary": (
            f"Skill '{canon_skill}': {gap['listings_blocked']} listings blocked, "
            f"opportunity_cost={gap['opportunity_cost']:.1f}, "
            f"showing {len(listings)} example listings"
        ),
    }


# ---------------------------------------------------------------------------
# Tool 5: trend
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Shows how skill gap opportunity costs have changed over the last N weeks, "
        "using historical snapshots. Use this when the question is about trends, "
        "whether things are getting better or worse, or how the market has shifted. "
        "NOT for current state — use top_gaps for that."
    ),
    params={
        "weeks": {
            "type": "int",
            "description": "How many weeks of history to look at (1–12)",
            "default": 3,
            "min": 1,
            "max": 12,
        }
    },
)
def trend(weeks: int = 3, db_path: str = "") -> dict:
    weeks = _clamp_int(weeks, 3, 1, 12)
    s = _storage()
    if not db_path:
        db_path = _cfg().db_path

    cutoff = (datetime.now(timezone.utc) - timedelta(weeks=weeks)).isoformat()

    with s._connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT skill,
                   MIN(opportunity_cost) as cost_earliest,
                   MAX(opportunity_cost) as cost_latest,
                   COUNT(DISTINCT run_id) as snapshot_count,
                   MIN(computed_at) as first_seen,
                   MAX(computed_at) as last_seen
              FROM skill_gap_snapshots
             WHERE computed_at >= ?
             GROUP BY skill
             ORDER BY cost_latest DESC
             LIMIT 10
            """,
            (cutoff,),
        ).fetchall()

    result = [dict(r) for r in rows]
    # Add a delta column for readability
    for r in result:
        r["delta"] = round(r["cost_latest"] - r["cost_earliest"], 2)

    run_count = s.count_gap_runs(db_path)
    return {
        "rows": result,
        "summary": (
            f"Trend over last {weeks} weeks "
            f"({run_count} total snapshot runs in database)"
        ),
    }


# ---------------------------------------------------------------------------
# Tool 6: listing_count
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Returns overall counts: total listings, how many are scored, how many "
        "are unscored, and the date of the newest listing. Use this for questions "
        "about how much data there is, database size, or when listings were last updated. "
        "NOT for individual scores or skills."
    ),
    params={},
)
def listing_count(db_path: str = "") -> dict:
    s = _storage()
    if not db_path:
        db_path = _cfg().db_path

    with s._connect(db_path) as conn:
        total    = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        scored   = conn.execute("SELECT COUNT(*) FROM listings WHERE fit_score IS NOT NULL").fetchone()[0]
        unscored = conn.execute("SELECT COUNT(*) FROM listings WHERE fit_score IS NULL").fetchone()[0]
        newest   = conn.execute("SELECT MAX(fetched_at) FROM listings").fetchone()[0]

    result = [{
        "total_listings": total,
        "scored": scored,
        "unscored": unscored,
        "newest_listing": (newest or "none")[:19],
    }]
    return {
        "rows": result,
        "summary": f"{total} listings total, {scored} scored, {unscored} unscored",
    }


# ---------------------------------------------------------------------------
# Tool 7: skill_demand
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Shows how often one specific skill appears as required vs nice-to-have "
        "across all job listings. Use this when the question is about how in-demand "
        "a skill is, how frequently it appears, or whether it's typically required "
        "or optional. Requires a skill name."
    ),
    params={
        "skill": {
            "type": "str",
            "description": "The skill name to look up (e.g. 'python', 'sql')",
            "default": "",
        }
    },
)
def skill_demand(skill: str = "", db_path: str = "") -> dict:
    skill = _clamp_str(skill)
    s = _storage()
    cfg = _cfg()
    if not db_path:
        db_path = cfg.db_path

    if not skill:
        return {"rows": [], "summary": "No skill name provided"}

    from edgedash.skills import canonical
    import hashlib

    canon_skill = canonical(skill, cfg.skill_aliases)

    # Scan the extraction cache to count required vs nice_to_have
    with s._connect(db_path) as conn:
        rows = conn.execute("SELECT result_json FROM extraction_cache").fetchall()

    required_count  = 0
    nice_count      = 0
    total_listings  = len(rows)

    for row in rows:
        try:
            facts = json.loads(row[0])
        except (json.JSONDecodeError, TypeError):
            continue
        req  = [canonical(x, cfg.skill_aliases) for x in (facts.get("required_skills") or [])]
        nice = [canonical(x, cfg.skill_aliases) for x in (facts.get("nice_to_have") or [])]
        if canon_skill in req:
            required_count += 1
        if canon_skill in nice:
            nice_count += 1

    result = [{
        "skill": canon_skill,
        "required_in": required_count,
        "nice_to_have_in": nice_count,
        "total_listings_checked": total_listings,
        "required_pct": round(required_count / total_listings * 100, 1) if total_listings else 0,
    }]
    return {
        "rows": result,
        "summary": (
            f"'{canon_skill}': required in {required_count}, "
            f"nice-to-have in {nice_count} "
            f"(across {total_listings} extracted listings)"
        ),
    }


# ---------------------------------------------------------------------------
# Tool 8 (user-defined): score_by_seniority
# Shows score distribution broken down by the seniority level extracted
# from each listing. Answers "how do my scores vary by seniority band?"
# ---------------------------------------------------------------------------

@tool(
    description=(
        "Shows the average fit score and listing count broken down by seniority "
        "level (junior, mid, senior, lead, unknown). Use this when the question "
        "is about which seniority band fits best, whether senior or junior roles "
        "score higher, or how experience level affects the match. "
        "NOT for individual listings or skill gaps."
    ),
    params={},
)
def score_by_seniority(db_path: str = "") -> dict:
    s = _storage()
    cfg = _cfg()
    if not db_path:
        db_path = cfg.db_path

    import hashlib

    # Join scored listings with their extracted seniority from the cache
    with s._connect(db_path) as conn:
        listings = conn.execute(
            "SELECT id, fit_score, description FROM listings WHERE fit_score IS NOT NULL"
        ).fetchall()
        cache_rows = conn.execute("SELECT desc_hash, result_json FROM extraction_cache").fetchall()

    cache = {}
    for row in cache_rows:
        try:
            cache[row[0]] = json.loads(row[1])
        except (json.JSONDecodeError, TypeError):
            continue

    from collections import defaultdict
    bands: dict = defaultdict(list)

    for listing in listings:
        desc = (listing[2] or "").strip()
        if not desc:
            continue
        key = hashlib.sha256(desc.encode()).hexdigest()[:24]
        facts = cache.get(key, {})
        seniority = (facts.get("seniority") or "unknown").lower()
        bands[seniority].append(listing[1])

    rows = []
    for seniority in ["junior", "mid", "senior", "lead", "unknown"]:
        scores = bands.get(seniority, [])
        if scores:
            rows.append({
                "seniority": seniority,
                "count": len(scores),
                "avg_score": round(sum(scores) / len(scores), 1),
                "max_score": max(scores),
                "min_score": min(scores),
            })

    rows.sort(key=lambda r: r["avg_score"], reverse=True)
    return {
        "rows": rows,
        "summary": (
            f"Score distribution across {sum(r['count'] for r in rows)} "
            f"listings by seniority band"
        ),
    }


# ---------------------------------------------------------------------------
# Public: tool descriptions for the router (no fn refs — safe to serialise)
# ---------------------------------------------------------------------------

def get_tool_descriptions() -> List[dict]:
    """Return tool metadata without the fn reference — safe to put in a prompt."""
    return [
        {
            "name": meta["name"],
            "description": meta["description"],
            "params": meta["params"],
        }
        for meta in TOOLS.values()
    ]
