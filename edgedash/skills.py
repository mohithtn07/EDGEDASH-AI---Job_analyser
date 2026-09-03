"""
edgedash/skills.py

Deterministic skill canonicalisation. No LLM, no network, no model.
Rule 22: aggregate analysis is deterministic Python.
Rule 23: alias map lives in config.yaml, owned by the user.

Usage:
    python -m edgedash.skills --audit           # see your raw skill data
    python -m edgedash.skills --suggest-aliases  # model suggestions (read-only)
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from typing import Dict


# ---------------------------------------------------------------------------
# Public: canonicalisation
# ---------------------------------------------------------------------------


def canonical(raw: str, aliases: Dict[str, str]) -> str:
    """
    Normalise a raw skill string to a canonical form.

    Steps (in order):
      1. Lowercase
      2. Strip leading/trailing whitespace and punctuation
      3. Drop parenthetical qualifiers  e.g. "kubernetes (eks)" -> "kubernetes"
      4. Collapse internal whitespace
      5. Apply alias map

    Pure function. Same input always produces the same output.
    No network, no model.
    """
    if not raw or not raw.strip():
        return ""

    s = raw.lower()
    s = s.strip()
    # Drop parenthetical qualifiers first (before punctuation strip removes the closing paren)
    # e.g. "kubernetes (eks)" -> "kubernetes"
    s = re.sub(r"\s*\(.*?\)\s*$", "", s).strip()
    # Strip surrounding punctuation (but not internal hyphens, dots, or slashes)
    s = s.strip(".,;:!?\"'()[]{}")
    # Collapse internal whitespace (tabs, multiple spaces)
    s = re.sub(r"\s+", " ", s).strip()
    # Apply alias map
    return aliases.get(s, s)


# ---------------------------------------------------------------------------
# Audit helpers — read-only, used by --audit CLI
# ---------------------------------------------------------------------------


def _load_all_raw_skills(db_path: str) -> list[str]:
    """
    Read every required_skills entry from the extraction cache.
    Returns a flat list of raw skill strings (not yet canonicalised).
    """
    from edgedash import storage  # local import keeps this module import-clean

    raw_skills: list[str] = []
    with storage._connect(db_path) as conn:
        rows = conn.execute("SELECT result_json FROM extraction_cache").fetchall()

    for row in rows:
        try:
            facts = json.loads(row[0])
            for skill in facts.get("required_skills") or []:
                if skill and skill.strip():
                    raw_skills.append(skill.strip())
        except (json.JSONDecodeError, AttributeError):
            continue

    return raw_skills


def run_audit(db_path: str, aliases: Dict[str, str]) -> None:
    """Print the skill audit report. Read-only."""
    raw_skills = _load_all_raw_skills(db_path)

    if not raw_skills:
        print("  No extracted skills found in cache.")
        print("  Run the cycle to score some listings first.")
        return

    counter = Counter(raw_skills)
    top40 = counter.most_common(40)
    singletons = sorted(s for s, c in counter.items() if c == 1)

    width = 60
    print("=" * width)
    print("  SKILL AUDIT — top 40 raw strings")
    print("=" * width)
    print(f"  {'count':>5}  {'raw string':<30}  canonical")
    print("-" * width)

    for raw, count in top40:
        canon = canonical(raw, aliases)
        marker = "  *aliased*" if canon != raw else ""
        print(f"  {count:>5}  {raw:<30}  {canon}{marker}")

    print()
    print("=" * width)
    print(f"  SINGLETONS ({len(singletons)} strings seen exactly once)")
    print("  These are typos, junk, or sentences the extractor mislabelled.")
    print("-" * width)

    if singletons:
        for s in singletons[:60]:   # cap output
            print(f"    {s}")
        if len(singletons) > 60:
            print(f"    ... and {len(singletons) - 60} more")
    else:
        print("  None.")

    print()
    print(f"  Total unique raw strings : {len(counter)}")
    print(f"  Total skill occurrences  : {sum(counter.values())}")
    print("=" * width)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    import argparse
    from dotenv import load_dotenv

    load_dotenv()

    from edgedash.config import load_config

    parser = argparse.ArgumentParser(description="Skill canonicalisation tools")
    parser.add_argument("--audit", action="store_true",
                        help="Print top-40 raw skills and singletons")
    parser.add_argument("--suggest-aliases", action="store_true",
                        help="Ask LLM to suggest alias groupings (read-only, prints YAML)")
    args = parser.parse_args()

    if not args.audit and not args.suggest_aliases:
        parser.print_help()
        sys.exit(0)

    cfg = load_config()

    if args.audit:
        run_audit(cfg.db_path, cfg.skill_aliases)

    if args.suggest_aliases:
        _run_suggest_aliases(cfg)


def _run_suggest_aliases(cfg: object) -> None:
    """
    ONE read-only LLM call that suggests alias groupings.
    Prints ready-to-paste YAML. Writes nothing. Rule 23.
    Defined here so --audit works without importing llm.
    """
    import json as _json
    from edgedash import storage as _storage
    from edgedash.llm import LLMError, complete_json
    from edgedash.skills import canonical, _load_all_raw_skills

    print()
    print("=" * 60)
    print("  *** ALIAS SUGGESTIONS — REVIEW REQUIRED ***")
    print("  These are model suggestions only. Nothing has been changed.")
    print("  Merging distinct skills is worse than leaving them separate.")
    print("  Copy only the lines you agree with into config.yaml.")
    print("=" * 60)
    print()

    raw_skills = _load_all_raw_skills(cfg.db_path)
    if not raw_skills:
        print("  No extracted skills in cache — run the cycle first.")
        return

    # Collect canonical strings NOT already in the alias map as values
    alias_values = set(cfg.skill_aliases.values())
    from collections import Counter
    counter = Counter(raw_skills)
    # Only skills with count >= 2 (singletons are usually noise)
    candidates = sorted(
        {canonical(s, cfg.skill_aliases) for s, c in counter.items() if c >= 2}
        - alias_values
    )

    if not candidates:
        print("  All skills are already covered by your alias map.")
        return

    prompt = (
        "You are reviewing a list of skill strings extracted from job postings.\n"
        "Propose groupings of strings that clearly refer to the same underlying skill.\n"
        "Be conservative: only group strings where the skill is genuinely identical.\n"
        "Do NOT group related but distinct skills (e.g. node and javascript are different).\n"
        "\n"
        "Return a JSON object with one key 'suggestions', whose value is a list of objects.\n"
        "Each object has:\n"
        "  canonical: str  — the preferred name to keep\n"
        "  variants:  list[str]  — other strings that mean the same thing\n"
        "  confidence: 'high' | 'low'\n"
        "\n"
        "Skill strings to review:\n"
        + "\n".join(f"  - {s}" for s in candidates[:120])
    )

    schema = {"suggestions": list}

    try:
        result = complete_json(prompt, schema, config=cfg)
    except LLMError as exc:
        print(f"  LLM call failed: {exc}")
        return

    suggestions = result.get("suggestions") or []
    if not suggestions:
        print("  Model returned no grouping suggestions.")
        return

    # Check for conflicts with existing alias map
    existing_map = cfg.skill_aliases
    existing_keys = set(existing_map.keys())

    print("  # --- Suggested aliases (review before adding to config.yaml) ---")
    print("  # skill_aliases:")
    conflict_found = False

    for item in suggestions:
        if not isinstance(item, dict):
            continue
        canon = item.get("canonical", "")
        variants = item.get("variants") or []
        confidence = item.get("confidence", "low")

        # Check for conflicts
        conflicts = [v for v in variants if v in existing_keys
                     and existing_map[v] != canon]
        if conflicts:
            conflict_found = True
            print(f"\n  # !! CONFLICT: you already map {conflicts} differently")
            print(f"  # !! Skipping this suggestion: {canon} <- {variants}")
            continue

        conf_marker = "" if confidence == "high" else "  # low confidence"
        print(f"  #   {canon}:")
        for v in variants:
            print(f"  #     {v}: {canon}{conf_marker}")

    if conflict_found:
        print()
        print("  # Some suggestions were skipped due to conflicts with your")
        print("  # existing alias map. See !! lines above.")

    print()
    print("  # --- End of suggestions ---")
    print("  # Nothing was written. Copy what you agree with into config.yaml.")
