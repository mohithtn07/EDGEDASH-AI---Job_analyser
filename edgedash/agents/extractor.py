"""
edgedash/agents/extractor.py

Extracts structured facts from a job description using the LLM.
This is the ONLY part of the project that calls the model for job data.

What the model does:  reads text, returns facts
What it never does:   score, rank, evaluate a candidate, or know a candidate exists

Rule 16: no score field here, ever.
Rule 18: extraction results are cached by description hash — same text = zero API calls.
"""

from __future__ import annotations

import hashlib
import json

from edgedash import storage
from edgedash.config import Config
from edgedash.llm import LLMError, complete_json

# ---------------------------------------------------------------------------
# Schema: exactly these fields, nothing else. No score. No candidate mention.
# ---------------------------------------------------------------------------

EXTRACTION_SCHEMA = {
    "required_skills": list,
    "nice_to_have": list,
    "seniority": str,
    "years_required": (int, type(None)),
    "remote_ok": (bool, type(None)),
}

_VALID_SENIORITY = {"junior", "mid", "senior", "lead", "unknown"}

_EXTRACTION_PROMPT_TEMPLATE = """\
Read the job description below and extract structured information from it.

Return ONLY a JSON object with these fields:
  "required_skills"  — list of strings: skills the role explicitly requires
  "nice_to_have"     — list of strings: skills listed as preferred or a bonus
  "seniority"        — one of: "junior", "mid", "senior", "lead", "unknown"
  "years_required"   — integer if the listing states a specific number of years, otherwise null
  "remote_ok"        — true if the listing says remote is available, false if it says on-site only, null if not mentioned

Rules:
- Extract only what the listing actually states. Do not infer, guess, or evaluate.
- Do not mention or consider any candidate. There is no candidate — you are reading a document.
- Normalise all skill names to lowercase (e.g. "Python", "PYTHON" → "python").
- If a field is not stated in the listing, use null or an empty list — never "N/A".
- Do not add any explanation, prose, or markdown — JSON only.

Job description:
---
{description}
---
"""


def _desc_hash(description: str) -> str:
    """Stable hash of the description text, used as the cache key."""
    return hashlib.sha256(description.encode("utf-8")).hexdigest()[:24]


def _normalise_facts(facts: dict) -> dict:
    """Normalise skill names to lowercase; clamp seniority to known values."""
    facts["required_skills"] = [
        s.lower().strip() for s in (facts.get("required_skills") or []) if s
    ]
    facts["nice_to_have"] = [
        s.lower().strip() for s in (facts.get("nice_to_have") or []) if s
    ]
    seniority = (facts.get("seniority") or "unknown").lower().strip()
    facts["seniority"] = seniority if seniority in _VALID_SENIORITY else "unknown"
    return facts


def extract(listing: dict, config: Config) -> dict:
    """
    Extract structured facts from a listing dict.

    Returns a normalised facts dict matching EXTRACTION_SCHEMA.
    Checks the extraction cache first — no API call if already cached.
    Raises LLMError only if both the call and the retry fail; callers handle it.
    """
    description = (listing.get("description") or "").strip()
    if not description:
        # Nothing to extract — return safe empty facts
        return {
            "required_skills": [],
            "nice_to_have": [],
            "seniority": "unknown",
            "years_required": None,
            "remote_ok": None,
        }

    key = _desc_hash(description)

    # Cache hit — no API call
    cached = storage.get_cached_extraction(config.db_path, key)
    if cached:
        try:
            return json.loads(cached)
        except json.JSONDecodeError:
            pass  # corrupt cache entry — fall through to re-extract

    # Cache miss — call the model
    prompt = _EXTRACTION_PROMPT_TEMPLATE.format(description=description[:6000])
    facts = complete_json(prompt, EXTRACTION_SCHEMA, config=config)
    facts = _normalise_facts(facts)

    # Store in cache
    storage.set_cached_extraction(config.db_path, key, json.dumps(facts))

    return facts
