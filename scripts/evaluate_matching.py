"""
scripts/evaluate_matching.py

Evaluate the EdgeDash scoring model against human labels.

Requires:
  - labeling_sheet.csv (filled in by you — "relevant" column = 0 or 1)
  - .labeling_scores.csv (written by export_labeling_sheet.py)

Computes:
  1. Precision@8  — fraction of the top-8-scored listings that are relevant
  2. Random baseline P@8  — average over 1,000 random draws
  3. ROC-AUC  — overall discriminative power of the score vs your label
  4. Mean score of relevant vs not-relevant listings
  5. Summary verdict

Saves results to docs/MATCH_QUALITY.md.

Usage:
    python scripts/evaluate_matching.py
    python scripts/evaluate_matching.py --sheet labeling_sheet.csv
    python scripts/evaluate_matching.py --k 10          # Precision@10 instead of @8
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

# Allow running from repo root
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ---------------------------------------------------------------------------
# Metric helpers — no sklearn needed
# ---------------------------------------------------------------------------

def precision_at_k(ranked_labels: list[int], k: int) -> float:
    """
    Fraction of the top-k items that are relevant (label == 1).
    ranked_labels must already be sorted by score descending.
    """
    if k == 0 or not ranked_labels:
        return 0.0
    top_k = ranked_labels[:k]
    return sum(top_k) / k


def random_baseline_precision_at_k(
    labels: list[int],
    k: int,
    n_draws: int = 1_000,
    seed: int = 42,
) -> float:
    """
    Average P@k over n_draws random permutations of the labels.
    Equivalent to: prevalence (fraction of relevant items in the pool).
    """
    if not labels or k == 0:
        return 0.0
    rng = random.Random(seed)
    total = 0.0
    for _ in range(n_draws):
        shuffled = labels[:]
        rng.shuffle(shuffled)
        total += precision_at_k(shuffled, k)
    return total / n_draws


def roc_auc(scores: list[float], labels: list[int]) -> float:
    """
    Wilcoxon-Mann-Whitney AUC estimator.
    Fraction of (positive, negative) pairs where the positive has a higher score.
    Ties count as 0.5. Pure Python — no sklearn required.

    Returns float in [0.0, 1.0], or 0.5 if there is only one class.
    """
    pos = [s for s, l in zip(scores, labels) if l == 1]
    neg = [s for s, l in zip(scores, labels) if l == 0]

    if not pos or not neg:
        return 0.5   # only one class — AUC is undefined, return chance

    n_pairs = len(pos) * len(neg)
    wins = 0.0
    for p in pos:
        for n in neg:
            if p > n:
                wins += 1.0
            elif p == n:
                wins += 0.5
    return wins / n_pairs


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _load_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheet", default="labeling_sheet.csv",
                        help="Path to the filled-in labeling sheet")
    parser.add_argument("--scores", default=".labeling_scores.csv",
                        help="Path to the private score mapping")
    parser.add_argument("--k", type=int, default=8,
                        help="k for Precision@k (default: 8)")
    parser.add_argument("--out", default="docs/MATCH_QUALITY.md",
                        help="Output path for the markdown report")
    args = parser.parse_args()

    sheet_path  = Path(args.sheet)
    scores_path = Path(args.scores)

    if not sheet_path.exists():
        print(f"ERROR: labeling sheet not found at '{sheet_path}'")
        print("Run:  python scripts/export_labeling_sheet.py  first.")
        sys.exit(1)

    if not scores_path.exists():
        print(f"ERROR: score mapping not found at '{scores_path}'")
        print("Run:  python scripts/export_labeling_sheet.py  first.")
        sys.exit(1)

    # --- Load data ---
    sheet_rows  = _load_csv(sheet_path)
    scores_rows = _load_csv(scores_path)

    # Validate labels
    incomplete = [r for r in sheet_rows if r.get("relevant", "").strip() == ""]
    if incomplete:
        print(f"ERROR: {len(incomplete)} rows have an empty 'relevant' column.")
        print("Fill in every row with 0 or 1 before running this script.")
        ids = [r.get("listing_id", "?") for r in incomplete[:5]]
        print(f"First incomplete listing IDs: {ids}")
        sys.exit(1)

    invalid = [
        r for r in sheet_rows
        if r.get("relevant", "").strip() not in ("0", "1")
    ]
    if invalid:
        print(f"ERROR: {len(invalid)} rows have a 'relevant' value that is not 0 or 1.")
        for r in invalid[:3]:
            print(f"  id={r.get('listing_id')} relevant='{r.get('relevant')}'")
        sys.exit(1)

    # Build id → label and id → score dicts
    labels_by_id = {
        r["listing_id"]: int(r["relevant"])
        for r in sheet_rows
        if r.get("listing_id")
    }
    scores_by_id = {}
    for r in scores_rows:
        lid = r.get("listing_id", "")
        try:
            scores_by_id[lid] = float(r.get("fit_score") or 0)
        except (ValueError, TypeError):
            scores_by_id[lid] = 0.0

    # Align: only ids that appear in both
    common_ids = [lid for lid in labels_by_id if lid in scores_by_id]
    if len(common_ids) < len(labels_by_id):
        missing = len(labels_by_id) - len(common_ids)
        print(f"WARNING: {missing} labeled listings have no score entry. They will be skipped.")

    if not common_ids:
        print("ERROR: No listings appear in both the sheet and the score file.")
        sys.exit(1)

    n = len(common_ids)
    print(f"Evaluating {n} labeled listings…")

    # Sort by score descending to build ranked list
    ranked = sorted(common_ids, key=lambda lid: scores_by_id[lid], reverse=True)
    ranked_labels = [labels_by_id[lid] for lid in ranked]
    all_scores    = [scores_by_id[lid]  for lid in common_ids]
    all_labels    = [labels_by_id[lid]  for lid in common_ids]

    n_relevant   = sum(all_labels)
    n_irrelevant = n - n_relevant
    prevalence   = n_relevant / n if n > 0 else 0.0

    k = min(args.k, n)

    # --- Compute metrics ---
    p_at_k        = precision_at_k(ranked_labels, k)
    random_p_at_k = random_baseline_precision_at_k(all_labels, k)
    auc           = roc_auc(all_scores, all_labels)

    # Mean score per class
    rel_scores  = [scores_by_id[lid] for lid in common_ids if labels_by_id[lid] == 1]
    irrel_scores= [scores_by_id[lid] for lid in common_ids if labels_by_id[lid] == 0]
    mean_rel    = sum(rel_scores)  / len(rel_scores)   if rel_scores   else float("nan")
    mean_irrel  = sum(irrel_scores)/ len(irrel_scores) if irrel_scores else float("nan")

    # Score distribution for the report
    score_min = min(all_scores) if all_scores else 0
    score_max = max(all_scores) if all_scores else 0
    score_mean= sum(all_scores) / len(all_scores) if all_scores else 0

    # Verdict
    lift = (p_at_k / random_p_at_k) if random_p_at_k > 0 else float("inf")
    if auc >= 0.75 and p_at_k >= 0.6:
        verdict = "GOOD — scoring ranks relevant listings well above chance."
    elif auc >= 0.60 or p_at_k >= 0.5:
        verdict = "MODERATE — scoring shows signal but misses some relevant listings."
    elif auc <= 0.5:
        verdict = "POOR — scoring performs at or below chance. Review scoring weights."
    else:
        verdict = "WEAK — scoring is better than chance but needs tuning."

    # Print to console
    print()
    print("=" * 55)
    print("  MATCH QUALITY REPORT")
    print("=" * 55)
    print(f"  n                   : {n}  (labeled listings)")
    print(f"  relevant (label=1)  : {n_relevant}")
    print(f"  irrelevant (label=0): {n_irrelevant}")
    print(f"  prevalence          : {prevalence:.1%}")
    print()
    print(f"  Precision@{k}         : {p_at_k:.3f}  ({p_at_k:.1%})")
    print(f"  Random baseline P@{k} : {random_p_at_k:.3f}  ({random_p_at_k:.1%})")
    print(f"  Lift over random    : {lift:.2f}x")
    print()
    print(f"  ROC-AUC             : {auc:.3f}")
    print()
    print(f"  Mean score (relevant)    : {mean_rel:.1f}")
    print(f"  Mean score (irrelevant)  : {mean_irrel:.1f}")
    print(f"  Score range in sample   : {score_min:.0f} – {score_max:.0f}")
    print()
    print(f"  VERDICT: {verdict}")
    print("=" * 55)

    # --- Write markdown ---
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    top_k_ids  = ranked[:k]
    top_k_info = [(lid, scores_by_id[lid], labels_by_id[lid]) for lid in top_k_ids]

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    with out_path.open("w", encoding="utf-8") as fh:
        fh.write(f"# EdgeDash — Scoring Match Quality Report\n\n")
        fh.write(f"Generated: {now_iso}\n\n")
        fh.write(
            "> **Small-sample warning:** n = {n} is a small sample. "
            "All metrics should be interpreted as directional indicators only. "
            "Confidence intervals are wide; a difference of 0.05 in AUC or P@k "
            "is not meaningful at this sample size.\n\n".format(n=n)
        )

        fh.write("## Dataset\n\n")
        fh.write(f"| Property | Value |\n|---|---|\n")
        fh.write(f"| Labeled listings | {n} |\n")
        fh.write(f"| Relevant (label = 1) | {n_relevant} |\n")
        fh.write(f"| Irrelevant (label = 0) | {n_irrelevant} |\n")
        fh.write(f"| Prevalence | {prevalence:.1%} |\n")
        fh.write(f"| Score range in sample | {score_min:.0f} – {score_max:.0f} |\n")
        fh.write(f"| Mean score in sample | {score_mean:.1f} |\n\n")

        fh.write("## Metrics\n\n")
        fh.write(f"| Metric | Value | Notes |\n|---|---|---|\n")
        fh.write(f"| Precision@{k} | **{p_at_k:.3f}** ({p_at_k:.1%}) | "
                 f"Fraction of top {k} by score that are relevant |\n")
        fh.write(f"| Random baseline P@{k} | {random_p_at_k:.3f} ({random_p_at_k:.1%}) | "
                 f"Average over 1,000 random draws; equals prevalence |\n")
        fh.write(f"| Lift over random | **{lift:.2f}×** | P@{k} / random P@{k} |\n")
        fh.write(f"| ROC-AUC | **{auc:.3f}** | "
                 f"0.5 = chance, 1.0 = perfect; computed with Wilcoxon-Mann-Whitney |\n")
        fh.write(f"| Mean score (relevant) | {mean_rel:.1f} | |\n")
        fh.write(f"| Mean score (irrelevant) | {mean_irrel:.1f} | |\n")
        fh.write(f"| Score separation | {mean_rel - mean_irrel:.1f} pts | "
                 f"Positive means scorer ranks relevant higher |\n\n")

        fh.write("## Top-{k} Listings by Score\n\n".format(k=k))
        fh.write(f"These are the {k} listings the scorer ranked highest. "
                 f"The 'relevant' column is your label.\n\n")
        fh.write(f"| Rank | listing_id | score | relevant |\n|---|---|---|---|\n")
        for rank, (lid, score, label) in enumerate(top_k_info, 1):
            mark = "✅" if label == 1 else "❌"
            fh.write(f"| {rank} | `{lid}` | {score:.0f} | {mark} |\n")
        fh.write("\n")

        fh.write("## Verdict\n\n")
        fh.write(f"**{verdict}**\n\n")

        fh.write("## Limitations\n\n")
        fh.write(
            "- **n = {n}** is a small sample. P@k and AUC are noisy at this scale. "
            "Rerun with more labels for stable estimates.\n"
            "- Labels reflect one person's judgment for one target role "
            "(fresher ML Engineer / Data Science / AI Engineer in Bengaluru). "
            "They are not ground truth for a different role or city.\n"
            "- The scorer uses a fixed weighted formula "
            "(skill match 45%, seniority 25%, location 15%, recency 15%). "
            "If the formula's weights do not match your actual priorities, "
            "the labels will expose that.\n"
            "- Recency scores will drift as listings age; re-labeling "
            "after a few weeks may show lower scores for previously high-ranked listings.\n".format(n=n)
        )

        fh.write("\n## How to Interpret\n\n")
        fh.write(
            "- **P@8 > random baseline**: the scorer is selecting relevant jobs better than chance. "
            "A lift of 2× means the top-8 contains twice as many relevant jobs as random.\n"
            "- **AUC > 0.5**: the score is positively correlated with relevance. "
            "AUC = 0.7 means that in 70% of (relevant, irrelevant) pairs, "
            "the relevant listing has a higher score.\n"
            "- **Score separation (mean_rel – mean_irrel)**: a positive value "
            "means the model is pointing in the right direction, even if imperfectly.\n"
        )

    print(f"\nReport saved → {out_path.resolve()}")


if __name__ == "__main__":
    main()
