"""
edgedash/scoring.py

Deterministic scoring. No model calls. No network. No imports from llm.py.
Pure functions — every output is a function of its inputs only.

Rule 16: the model never sees the weights or the candidate. This file
         never calls the model.
Rule 19: build_reason() generates the human-readable reason from numbers,
         never from model-produced text.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

# ---------------------------------------------------------------------------
# Seniority ordering for band-distance calculation
# ---------------------------------------------------------------------------

_SENIORITY_ORDER = ["junior", "mid", "senior", "lead"]


def _seniority_distance(a: str, b: str) -> int:
    """Number of bands separating two seniority levels. Unknown = 3 (worst case)."""
    if a == "unknown" or b == "unknown":
        return 3
    try:
        return abs(_SENIORITY_ORDER.index(a) - _SENIORITY_ORDER.index(b))
    except ValueError:
        return 3


# ---------------------------------------------------------------------------
# Component calculators — each returns a float 0.0–1.0
# ---------------------------------------------------------------------------


def _skill_match(facts: dict, my_skills: list[str]) -> float:
    """
    Fraction of required skills the candidate has, with nice-to-have at 1/3 weight.

    Returns 0.0 when there are no required skills — a vague listing with no
    stated requirements must not outscore listings where the candidate matched
    real skills.  Nice-to-have alone is not counted.
    """
    required = facts.get("required_skills") or []
    nice = facts.get("nice_to_have") or []

    # Normalise both sides to lowercase for comparison
    my_lower = {s.lower().strip() for s in my_skills}

    if not required:
        # No required skills extracted.  Could be a genuinely vague listing
        # or an extraction gap.  Either way, return 0.0 so listings with real
        # skill data rank above it.  Nice-to-have alone does not count.
        return 0.0

    req_matched = sum(1 for s in required if s in my_lower)
    nice_matched = sum(1 for s in nice if s in my_lower)

    req_score = req_matched / len(required)
    nice_score = (nice_matched / len(nice)) * (1 / 3) if nice else 0.0

    # Weight required heavily; nice-to-have is additive bonus capped at 1.0
    combined = req_score + (nice_score * (1 - req_score))
    return min(combined, 1.0)


def _seniority_fit(facts: dict, target_seniority: str) -> float:
    """Band-distance scoring: exact=1.0, one off=0.6, two off=0.25, three+=0.0."""
    dist = _seniority_distance(
        facts.get("seniority", "unknown"),
        target_seniority.lower(),
    )
    return {0: 1.0, 1: 0.6, 2: 0.25}.get(dist, 0.0)


def _location_fit(facts: dict, target_city: str) -> float:
    """Remote → 1.0, city match → 1.0, unknown → 0.5, clearly elsewhere → 0.1."""
    remote_ok = facts.get("remote_ok")
    location = (facts.get("location") or "").lower()

    if remote_ok is True:
        return 1.0
    if target_city.lower() in location:
        return 1.0
    if remote_ok is None and not location:
        return 0.5   # no location info — don't penalise
    return 0.1


def _recency(posted_at: Optional[str]) -> float:
    """Linear decay from 1.0 (today) to 0.0 (30+ days ago). Null → 0.5."""
    if not posted_at:
        return 0.5
    try:
        # Accept both date and datetime strings
        posted_str = posted_at[:10]  # YYYY-MM-DD
        posted = date.fromisoformat(posted_str)
        today = datetime.now(timezone.utc).date()
        days_ago = (today - posted).days
        if days_ago < 0:
            return 1.0   # future date (timezone edge case) — treat as fresh
        return max(0.0, 1.0 - days_ago / 30.0)
    except (ValueError, TypeError):
        return 0.5


# ---------------------------------------------------------------------------
# Public: score a listing
# ---------------------------------------------------------------------------


def score_listing(listing: dict, facts: dict, config: object) -> dict:
    """
    Compute a 0–100 fit score from extracted facts and the user's config.

    Returns {"score": int, "reason": str, "components": dict}.
    Pure function — no side effects, no network, no randomness.
    """
    components = {
        "skill_match": _skill_match(facts, config.my_skills),
        "seniority_fit": _seniority_fit(facts, config.target_seniority),
        "location_fit": _location_fit(facts, config.target_city),
        "recency": _recency(listing.get("posted_at")),
    }

    weighted = (
        components["skill_match"]   * config.weight_skill_match
        + components["seniority_fit"] * config.weight_seniority_fit
        + components["location_fit"]  * config.weight_location_fit
        + components["recency"]       * config.weight_recency
    )

    score = round(weighted * 100)

    reason = build_reason(components, facts, config)

    return {"score": score, "reason": reason, "components": components}


# ---------------------------------------------------------------------------
# Public: build the human-readable reason from numbers (rule 19)
# ---------------------------------------------------------------------------


def build_reason(components: dict, facts: dict, config: object) -> str:
    """
    Assemble a compact reason string from the component values.
    Every clause traces back to a number — no free-text from the model.
    """
    parts: list[str] = []

    # Skill match clause
    required = facts.get("required_skills") or []
    my_lower = {s.lower().strip() for s in config.my_skills}
    matched_req = [s for s in required if s in my_lower]
    if required:
        parts.append(f"{len(matched_req)}/{len(required)} required skills")
    else:
        parts.append("no required skills listed")

    # Seniority clause
    seniority = facts.get("seniority", "unknown")
    dist = _seniority_distance(seniority, config.target_seniority.lower())
    if dist == 0:
        parts.append("seniority fits")
    elif dist == 1:
        parts.append(f"seniority {seniority} (1 band off)")
    else:
        parts.append(f"seniority {seniority} ({dist} bands off)")

    # Location/remote clause
    remote_ok = facts.get("remote_ok")
    if remote_ok is True:
        parts.append("remote")
    elif components["location_fit"] >= 1.0:
        parts.append("location matches")
    elif components["location_fit"] <= 0.1:
        parts.append("location mismatch")
    else:
        parts.append("location unknown")

    # Recency clause
    rec = components["recency"]
    posted_at = facts.get("posted_at") or ""
    if rec >= 0.97:
        parts.append("posted today")
    elif rec >= 0.5:
        days = round((1.0 - rec) * 30)
        parts.append(f"posted ~{days}d ago")
    elif rec > 0:
        parts.append("posted >15d ago")
    else:
        parts.append("posting date unknown")

    # Skill gaps — most actionable part
    missing = [s for s in required if s not in my_lower]
    if missing:
        gap_str = ", ".join(missing[:5])
        if len(missing) > 5:
            gap_str += f" +{len(missing) - 5} more"
        parts.append(f"gap: {gap_str}")

    return " · ".join(parts)
