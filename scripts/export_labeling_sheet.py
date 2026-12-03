"""
scripts/export_labeling_sheet.py

Pull 30 scored listings sampled across the full score range (not just the top).
Writes two files:

  labeling_sheet.csv       — for you to fill in. Columns:
                             listing_id | title | company | location |
                             short_description | relevant
                             Score is NOT included. Rows are shuffled.

  .labeling_scores.csv     — private mapping: listing_id | fit_score
                             Keep this hidden until after you label.
                             (Prefixed with dot so it is easy to gitignore.)

Usage:
    python scripts/export_labeling_sheet.py
    python scripts/export_labeling_sheet.py --n 50     # sample 50 instead of 30

After labeling:
    Fill in the "relevant" column:
      1 = good match for a fresher applying to ML Engineer / Data Science /
          AI Engineer roles in Bengaluru
      0 = not a good match
    Leave no row blank — the evaluator will reject incomplete sheets.
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import sys
import textwrap
from pathlib import Path

# Allow running from repo root without installing the package
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

from edgedash.config import load_config
from edgedash import storage


# ---------------------------------------------------------------------------
# Sampling strategy: divide the score range into equal buckets and pick
# evenly from each bucket so the sheet covers the full distribution.
# This prevents the labels from being clustered at the top.
# ---------------------------------------------------------------------------

def _stratified_sample(listings: list[dict], n: int, seed: int = 42) -> list[dict]:
    """
    Sample n listings stratified across the score range.

    Divides listings into n equal-sized score buckets and picks one listing
    per bucket round-robin until n are collected.  If n > len(listings),
    returns all listings (no duplicates).
    """
    if not listings:
        return []
    listings_sorted = sorted(listings, key=lambda r: r.get("fit_score") or 0)
    total = len(listings_sorted)
    n = min(n, total)

    # Divide into n buckets; each bucket may have different sizes
    bucket_size = total / n
    sampled: list[dict] = []
    rng = random.Random(seed)

    for i in range(n):
        lo = int(i * bucket_size)
        hi = int((i + 1) * bucket_size)
        hi = max(hi, lo + 1)   # guarantee at least one element per bucket
        bucket = listings_sorted[lo:hi]
        sampled.append(rng.choice(bucket))

    return sampled


def _short_description(text: str, max_chars: int = 300) -> str:
    """First max_chars chars of the description, cleaned of extra whitespace."""
    if not text:
        return ""
    cleaned = " ".join(text.split())
    return textwrap.shorten(cleaned, width=max_chars, placeholder="…")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--n", type=int, default=30,
                        help="Number of listings to sample (default: 30)")
    parser.add_argument("--seed", type=int, default=42,
                        help="Random seed for reproducibility (default: 42)")
    parser.add_argument("--out", default="labeling_sheet.csv",
                        help="Output path for the labeling sheet (default: labeling_sheet.csv)")
    parser.add_argument("--scores-out", default=".labeling_scores.csv",
                        help="Output path for the private score mapping (default: .labeling_scores.csv)")
    args = parser.parse_args()

    cfg = load_config()

    # Pull all scored listings
    all_scored = storage.get_listings(cfg.db_path, limit=10_000, min_score=0)
    all_scored = [r for r in all_scored if r.get("fit_score") is not None]

    if not all_scored:
        print("ERROR: No scored listings found. Run at least one full cycle first.")
        sys.exit(1)

    print(f"Found {len(all_scored)} scored listings.")

    sampled = _stratified_sample(all_scored, n=args.n, seed=args.seed)

    # Shuffle so the labeler cannot infer rank from row order
    rng = random.Random(args.seed + 1)
    rng.shuffle(sampled)

    print(f"Sampled {len(sampled)} listings for labeling (n={args.n}, seed={args.seed}).")

    # --- Write labeling sheet (no score) ---
    out_path = Path(args.out)
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=[
            "listing_id", "title", "company", "location",
            "short_description", "relevant",
        ])
        writer.writeheader()
        for row in sampled:
            writer.writerow({
                "listing_id":        row.get("id", ""),
                "title":             row.get("title") or "",
                "company":           row.get("company") or "",
                "location":          row.get("location") or "",
                "short_description": _short_description(row.get("description") or ""),
                "relevant":          "",   # YOU fill this in
            })
    print(f"Labeling sheet written → {out_path.resolve()}")

    # --- Write private score mapping ---
    scores_path = Path(args.scores_out)
    with scores_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["listing_id", "fit_score"])
        writer.writeheader()
        for row in sampled:
            writer.writerow({
                "listing_id": row.get("id", ""),
                "fit_score":  row.get("fit_score"),
            })
    print(f"Private score mapping written → {scores_path.resolve()}")
    print()
    print("Next steps:")
    print(f"  1. Open {out_path} in Excel / Google Sheets")
    print("  2. For each row, fill in the 'relevant' column:")
    print("       1 = good match for a fresher ML Engineer / Data Science /")
    print("           AI Engineer role in Bengaluru")
    print("       0 = not a match")
    print("  3. Leave no row blank.")
    print(f"  4. Run:  python scripts/evaluate_matching.py --sheet {out_path}")


if __name__ == "__main__":
    main()
