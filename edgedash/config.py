"""
edgedash/config.py

Loads project configuration from config.yaml at the repo root.
This is the single place where user-specific values are read.
No other module should read config.yaml directly.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

import yaml


@dataclass
class Config:
    target_role: str
    target_city: str
    keywords: List[str]
    my_skills: List[str]
    experience_years: int
    db_path: str
    min_fit_score: int
    sources: List[str] = field(default_factory=lambda: ["arbeitnow"])
    use_mock_fetcher: bool = False
    # LLM settings
    llm_provider: str = "gemini"
    llm_model: str = "gemini-flash-latest"
    # Scoring weights (must sum to 1.0)
    weight_skill_match: float = 0.45
    weight_seniority_fit: float = 0.25
    weight_location_fit: float = 0.15
    weight_recency: float = 0.15
    # Seniority the user is targeting
    target_seniority: str = "mid"
    # Max listings scored per cycle (rule 21)
    score_batch_size: int = 8
    # Skill alias map — owned by the user, never auto-modified (rule 23)
    skill_aliases: Dict[str, str] = field(default_factory=dict)
    # Orchestration thresholds (rule 29 — Orchestrator sets all limits)
    fetch_interval_hours: float = 6.0
    fetch_max_pages: int = 5
    fetch_max_listings: int = 500
    score_max_seconds: int = 300
    analyse_max_seconds: int = 60
    # Verification thresholds (rule 39 — every threshold has a comment in config.yaml)
    min_score_spread: int = 10
    min_score_stdev: float = 5.0
    max_empty_extraction_pct: float = 20.0
    max_skills_per_listing: int = 20
    min_gap_sample: int = 3
    max_data_age_days: int = 3
    # Natural language query limits (rule 41 + C7-P4 abuse guards)
    query_max_daily: int = 200
    query_rate_limit_per_10min: int = 10


_DEFAULTS: dict = {
    "target_role": "Data Analyst",
    "target_city": "Bengaluru",
    "keywords": ["SQL", "Python", "data analysis"],
    "my_skills": ["Python", "SQL", "Excel"],
    "experience_years": 2,
    "db_path": "edgedash.db",
    "min_fit_score": 50,
    "sources": ["arbeitnow"],
    "use_mock_fetcher": False,
    "llm_provider": "gemini",
    "llm_model": "gemini-flash-latest",
    "weight_skill_match": 0.45,
    "weight_seniority_fit": 0.25,
    "weight_location_fit": 0.15,
    "weight_recency": 0.15,
    "target_seniority": "mid",
    "score_batch_size": 8,
    "skill_aliases": {},
    "fetch_interval_hours": 6.0,
    "fetch_max_pages": 5,
    "fetch_max_listings": 500,
    "score_max_seconds": 300,
    "analyse_max_seconds": 60,
    "min_score_spread": 10,
    "min_score_stdev": 5.0,
    "max_empty_extraction_pct": 20.0,
    "max_skills_per_listing": 20,
    "min_gap_sample": 3,
    "max_data_age_days": 3,
    "query_max_daily": 200,
    "query_rate_limit_per_10min": 10,
}


def load_config(config_path: str = "config.yaml") -> Config:
    """Load Config from YAML. Raises FileNotFoundError with a clear message if absent."""
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(
            f"config.yaml not found at '{path.resolve()}'.\n"
            "Copy config.yaml and fill in your target role, city, and skills."
        )

    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    merged = {**_DEFAULTS, **raw}

    # db_path can be overridden at runtime via environment variable
    merged["db_path"] = os.environ.get("EDGEDASH_DB_PATH", merged["db_path"])

    return Config(
        target_role=str(merged["target_role"]),
        target_city=str(merged["target_city"]),
        keywords=[str(k) for k in merged["keywords"]],
        my_skills=[str(s) for s in merged["my_skills"]],
        experience_years=int(merged["experience_years"]),
        db_path=str(merged["db_path"]),
        min_fit_score=int(merged["min_fit_score"]),
        sources=[str(s) for s in merged["sources"]],
        use_mock_fetcher=bool(merged["use_mock_fetcher"]),
        llm_provider=str(merged["llm_provider"]),
        llm_model=str(merged["llm_model"]),
        weight_skill_match=float(merged["weight_skill_match"]),
        weight_seniority_fit=float(merged["weight_seniority_fit"]),
        weight_location_fit=float(merged["weight_location_fit"]),
        weight_recency=float(merged["weight_recency"]),
        target_seniority=str(merged["target_seniority"]),
        score_batch_size=int(merged["score_batch_size"]),
        skill_aliases={str(k): str(v) for k, v in (merged.get("skill_aliases") or {}).items()},
        fetch_interval_hours=float(merged["fetch_interval_hours"]),
        fetch_max_pages=int(merged["fetch_max_pages"]),
        fetch_max_listings=int(merged["fetch_max_listings"]),
        score_max_seconds=int(merged["score_max_seconds"]),
        analyse_max_seconds=int(merged["analyse_max_seconds"]),
        min_score_spread=int(merged["min_score_spread"]),
        min_score_stdev=float(merged["min_score_stdev"]),
        max_empty_extraction_pct=float(merged["max_empty_extraction_pct"]),
        max_skills_per_listing=int(merged["max_skills_per_listing"]),
        min_gap_sample=int(merged["min_gap_sample"]),
        max_data_age_days=int(merged["max_data_age_days"]),
        query_max_daily=int(merged["query_max_daily"]),
        query_rate_limit_per_10min=int(merged["query_rate_limit_per_10min"]),
    )


if __name__ == "__main__":
    # python -m edgedash.config  — verify config loads without running a full cycle
    try:
        cfg = load_config()
        print("Config loaded successfully:")
        print(f"  target_role      : {cfg.target_role}")
        print(f"  target_city      : {cfg.target_city}")
        print(f"  keywords         : {cfg.keywords}")
        print(f"  my_skills        : {cfg.my_skills}")
        print(f"  experience_years : {cfg.experience_years}")
        print(f"  db_path          : {cfg.db_path}")
        print(f"  min_fit_score    : {cfg.min_fit_score}")
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
