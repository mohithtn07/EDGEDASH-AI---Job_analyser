# EdgeDash — Match Quality Report

Generated: 2026-12-05 15:16 UTC

> **n = 30 hand-labeled listings.** Small sample — treat as directional.

## Results

| Metric | Value |
|---|---|
| Labeled listings | 30 |
| Relevant (label=1) | 6 (20.0%) |
| Precision@8 | **0.375** (37.5%) |
| Random baseline P@8 | 0.200 (20.0%) |
| Lift over random | **1.88x** |
| ROC-AUC | **0.885** |
| Mean score (relevant) | 43.5 |
| Mean score (irrelevant) | 28.2 |
| Score separation | 15.3 pts |

## Top-8 by score

| Rank | Score | Relevant | Title |
|---|---|---|---|
| 1 | 68 | No | Auszubildender zum Steuerfachangestellten (m/w/d) |
| 2 | 66 | Yes | Team Lead Data Products & Analytics (gn) |
| 3 | 55 | Yes | Data Analyst (Live Chat Channel Analytics) |
| 4 | 50 | Yes | Werkstudent / Praktikant (m/w/d) | Development & AI Engineer |
| 5 | 49 | No | Working Student - Controlling (m/f/d) |
| 6 | 48 | No | Payroll Specialist (m/w/d) |
| 7 | 44 | No | Customer Success Manager (Remote, Portugal) |
| 8 | 43 | No | Fullstack Engineer- Typescript, AWS, React (m/f/d) |

## Limitations

- n=30 is a small sample; a difference of 0.05 in AUC is not statistically meaningful.
- Labels reflect one person's judgment for ML/Data Science/AI Engineer roles in Bengaluru.
- Scoring weights (skill 45%, seniority 25%, location 15%, recency 15%) may not match your actual priorities.
