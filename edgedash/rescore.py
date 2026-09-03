"""
edgedash/rescore.py

Manual score-clearing tool (rule 18 escape hatch).
Rule 18 says never re-score automatically — this command is intentional.

Clears: fit_score, fit_reason, components, scored_at.
Does NOT clear the extraction cache — re-scoring makes zero API calls.

Usage:
    python -m edgedash.rescore --all          clear every score (asks to confirm)
    python -m edgedash.rescore --id <id>      clear one listing's score
"""

from __future__ import annotations

import sys
from dotenv import load_dotenv

load_dotenv()

from edgedash import storage
from edgedash.config import load_config


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        description="Clear scores so the next cycle re-scores them. "
        "Extraction cache is KEPT — re-scoring costs zero API calls."
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="Clear every score")
    group.add_argument("--id", metavar="LISTING_ID", help="Clear one listing's score")
    args = parser.parse_args()

    cfg = load_config()
    storage.init_db(cfg.db_path)

    if args.all:
        answer = input(
            "This will clear ALL scores so the next cycle re-scores everything.\n"
            "Extraction cache is kept — no API calls will be used.\n"
            "Type 'yes' to confirm: "
        ).strip().lower()
        if answer != "yes":
            print("Aborted.")
            sys.exit(0)

        cleared = storage.clear_all_scores(cfg.db_path)
        print(f"Cleared {cleared} scores. Run `python run_cycle.py` to re-score.")

    elif args.id:
        cleared = storage.clear_listing_score(cfg.db_path, args.id)
        if cleared:
            print(f"Cleared score for listing {args.id}. Run `python run_cycle.py` to re-score.")
        else:
            print(f"No listing found with id '{args.id}'.")
            sys.exit(1)


if __name__ == "__main__":
    main()
