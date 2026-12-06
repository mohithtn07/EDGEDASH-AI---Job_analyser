# EdgeDash — Fetch and Deduplication Statistics

Generated from live Supabase on 2026-12-06.
All numbers are from `cycle_log` and `listings` queries. Read-only. Nothing was estimated.

---

## 1. Fetching runs (from `cycle_log`)

Source: rows where `agent LIKE 'Fetcher/%'` and `status = 'ok'`.

| Metric | Value |
|---|---|
| Fetching runs recorded | 11 |
| Date range | 2026-08-12 → 2026-12-06 |
| Total rows fetched | 3,006 |
| Total new rows inserted | 1,410 |
| Duplicates skipped | 1,596 |
| Duplicate rate (dupes / fetched) | 53.1% |
| Average per fetching run | 273 |
| Maximum in a single run | 674 (2026-12-06) |
| Minimum in a single run | 154 (2026-08-12) |

**Run-by-run breakdown:**

| Date | Fetched | New | Dupes |
|---|---|---|---|
| 2026-08-12T07:31 | 155 | 153 | 2 |
| 2026-08-12T07:32 | 155 | 0 | 155 |
| 2026-08-12T07:36 | 155 | 0 | 155 |
| 2026-08-12T07:41 | 154 | 1 | 153 |
| 2026-08-12T07:45 | 154 | 0 | 154 |
| 2026-08-17T08:17 | 216 | 216 | 0 |
| 2026-08-17T08:23 | 216 | 0 | 216 |
| 2026-08-17T09:16 | 211 | 3 | 208 |
| 2026-09-02T07:07 | 253 | 249 | 4 |
| 2026-12-05T15:37 | 663 | 656 | 7 |
| 2026-12-06T06:07 | 674 | 132 | 542 |

**Note on run clustering:** The first 9 runs are clustered on three dates (2026-08-12, 2026-08-17, 2026-09-02). These were manual test runs and local development sessions, not GitHub Actions daily runs. The first GitHub Actions run with secrets correctly set was 2026-12-05.

---

## 2. Deduplication logic — before and after change

The pipeline uses two dedup keys applied in order:

**Key 1 (always active):** `id = sha256(source::url)[:16]` — primary key, enforced by `ON CONFLICT (id) DO NOTHING`. Catches the same URL from the same source.

**Key 2 (added 2026-12-05, commit `6bdc5e2`):** `title_company_hash = sha256(lower(title)::lower(company))[:16]` — in-memory check in `upsert_listings`. Catches the same job posted with different URL slugs (e.g. Arbeitnow re-posts with new slug on each fetch cycle).

| Period | Runs | Fetched | New | Dupes | Rate |
|---|---|---|---|---|---|
| Before title+company key (≤ 2026-12-04) | 9 | 1,669 | 622 | 1,047 | 62.7% |
| After title+company key (≥ 2026-12-05) | 2 | 1,337 | 788 | 549 | 41.1% |

The drop in duplicate rate (62.7% → 41.1%) is partly explained by the new key catching title+company duplicates at insert time, and partly by the Dec 2026 runs pulling genuinely new listings after a 3-month gap.

**What the before-period dupes represent:** Mostly re-fetching the same listings within the same day during development (runs 2–5 on 2026-08-12 all fetched 154–155 rows with 0 new each — the same listings re-fetched within minutes). The URL-hash key caught all of these correctly.

---

## 3. Remaining duplicates in `listings` table

After the one-time migration (which removed 93 rows, reducing 1,278 → 1,185):

> **No duplicate (title, company) groups remain.**

The `SELECT ... GROUP BY LOWER(TRIM(title)), LOWER(TRIM(company)) HAVING COUNT(*) > 1` query returned 0 groups.

---

## 4. Current `listings` table

| Metric | Value |
|---|---|
| Total listings | 1,317 |
| Scored (`fit_score IS NOT NULL`) | 87 |
| Unscored | 1,230 |
| Fetch date range | 2026-08-12 → 2026-12-06 |

---

## Limitations

1. **cycle_log only records Fetcher runs, not skipped runs.** The 63 GitHub Actions runs that showed `nothing_to_do` (before secrets were set) are not in this table. The 11 entries above are the only runs where the Fetcher actually executed.

2. **The "before" period is dominated by same-day re-runs.** 5 of the 9 pre-change runs happened on 2026-08-12 within 15 minutes of each other — they represent development testing, not daily production. The duplicate rate of 62.7% in that period is artificially high because of this.

3. **`records_touched` in `cycle_log` reflects new insertions, not fetched rows.** The `fetched` count is parsed from the `notes` text field (`"arbeitnow: N rows (M new)"`). If the notes format changed, the parse would miss entries — no such change occurred in this dataset.

4. **The title+company dedup runs in-memory at upsert time.** It is not enforced by a database uniqueness constraint, so a concurrent insert could bypass it. For a single-process daily pipeline this is not a practical concern.

5. **The duplicate rate is source-specific.** All 11 runs fetched from Arbeitnow only. The Apify/Indeed source (`apify.py`) was never enabled in production (no `APIFY_TOKEN` set), so its dedup behaviour is untested in production data.
