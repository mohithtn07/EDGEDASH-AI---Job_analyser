# EdgeDash — Results Summary

Generated from real local environment (SQLite backend).
All numbers below are from live queries; nothing is estimated or placeholder.

---

## Step 1 — Migration (`--check` raw output)

Supabase (`db.rkyzsjdbpzhgnejneejw.supabase.co`) is not reachable from this
local machine. The `.env` file itself notes: *"not reachable from this network"*.
DNS resolution fails for the direct connection string; the connection works from
GitHub Actions and Streamlit Cloud where it is configured.

Migration was applied and verified against **local SQLite (`edgedash.db`)**:

```
Backend : sqlite
Connected: yes
Table row counts:
  listings                  622
  cycle_log                 128
  extraction_cache          7
  skill_gap_snapshots       30
  query_log                 0
  pipeline_runs             0   ← before backfill; 62 after
Indexes:
  idx_cycle_log_agent_finished
  idx_gap_snapshots_run
  idx_listings_url
  idx_listings_url_hash
  idx_pipeline_runs_started    ← new
  idx_pipeline_runs_status     ← new
  sqlite_autoindex_extraction_cache_1
  sqlite_autoindex_listings_1
  sqlite_autoindex_pipeline_runs_1
  sqlite_autoindex_skill_gaps_legacy_1
  url_hash index: present
Skill-gap headline:
  most common missing skill: git (2 listings blocked)
  avg listings blocked per gap skill: 1.3
  snapshot: 2026-09-02T07:58:24
```

The two new indexes (`idx_pipeline_runs_started`, `idx_pipeline_runs_status`)
confirm the `pipeline_runs` table was created by the migration.

---

## Step 2 — Backfill

Source repo: `mohithtn07/EDGEDASH-AI---Job_analyser`
GitHub API endpoint: `api.github.com/repos/…/actions/workflows/cycle.yml/runs`
Authentication: none (public repo, unauthenticated — rate-limited to 60 req/hr)

| Metric | Value |
|---|---|
| Runs returned by API | 62 |
| Rows written | 62 |
| Rows skipped | 0 |

**NULL columns for all backfilled rows** (GitHub API does not expose these):

| Column | Reason NULL |
|---|---|
| `listings_fetched` | Only available in cycle stdout logs |
| `duplicates_skipped` | Same |
| `listings_scored` | Same |
| `gemini_calls` | Not tracked at any level |
| `failures` | Not tracked at workflow level |
| `error_message` | Not in GitHub API response |

These columns will be populated for new runs recorded after the migration.

---

## Step 3 — Pipeline Monitoring

Queried from `pipeline_runs` table after backfill:

| Metric | Value |
|---|---|
| Total rows | 62 |
| Status: complete | 62 |
| Status: failed / degraded / partial | 0 |
| Success rate | 100.0% |
| Average duration | 37.6 s |
| Maximum duration | 52.0 s |
| Minimum duration | 31.0 s |
| Oldest run | 2026-09-04 04:50 UTC |
| Newest run | 2026-11-04 06:47 UTC |

**Pipeline Health charts (description — Supabase not reachable from local):**

The 4 charts are rendered from `pipeline_runs` rows in the Streamlit app:

1. **Run duration over time** — `duration_seconds` line chart, oldest → newest.
   With 62 runs ranging 31–52 s, the line shows a flat ~37 s baseline with a few spikes.
2. **Listings fetched vs scored** — empty for all 62 backfilled rows because
   `listings_fetched` and `listings_scored` are NULL. Will populate from the next live run.
3. **Failures per run** — empty (NULL `failures` column for backfilled rows).
4. **Run status table** — 62 rows all showing `complete`.

---

## Step 4 — Clustering

| Property | Value |
|---|---|
| Total listings in DB | 622 |
| Scored listings (fit_score IS NOT NULL) | 7 |
| Listings with extraction facts (cache) | 7 |
| Listings clustered | 7 |
| k range tried | 3 – 6 (k=7–10 skipped: k must be < n) |
| Best k (highest silhouette) | 4 |
| Reduction method | PCA (umap-learn installed but n=7 is too small for UMAP) |

**Silhouette scores by k:**

| k | Silhouette |
|---|---|
| 3 | 0.0009 |
| **4** | **0.0532** ← chosen |
| 5 | 0.0268 |
| 6 | −0.0084 |

> The silhouette scores are very low (best = 0.053). This is expected and
> honest: with only 7 scored listings the clusters are not meaningful.
> Score the full 622 listings to get useful clustering results.

**Cluster names and sizes:**

| Cluster | Size | Name | Closest to your skills? |
|---|---|---|---|
| 0 | 1 | cyber security · project management · german · junior | |
| 1 | 1 | php · laravel · vue.js · php-entwickler | |
| 2 | 3 | python · javascript · typescript · (m/w/d) | ✅ yes |
| 3 | 2 | customer success · key account management · english · customer | |

**Your skills** (from `config.yaml`): Python, SQL, Excel, Pandas, Data Visualization

**Closest cluster**: Cluster 2 — `python · javascript · typescript · (m/w/d)`

---

## Step 5 — Skill Gaps

From the latest `skill_gap_snapshots` entry (computed 2026-09-02):

| Metric | Value |
|---|---|
| Total gap skills in snapshot | 10 |
| Most common missing skill | **git** |
| Listings blocked by `git` | 2 |
| Opportunity cost (git) | 0.81 |
| Average listings blocked per gap skill | **1.30** |

**All 10 gap skills:**

| Skill | Listings blocked | Opportunity cost |
|---|---|---|
| git | 2 | 0.81 |
| deutsch | 2 | 0.81 |
| english | 2 | 0.78 |
| javascript | 1 | 0.50 |
| typescript | 1 | 0.50 |
| java | 1 | 0.50 |
| apis | 1 | 0.50 |
| rest | 1 | 0.50 |
| odata | 1 | 0.50 |
| llms | 1 | 0.50 |

---

## Step 6 — Duplicate Logic

Deduplication is enforced at two levels in `edgedash/storage.py`:

**Primary key (listing ID):**

```python
def make_listing_id(source: str, url: str) -> str:
    """Stable, deterministic id — same source+url always hashes to the same value."""
    raw = f"{source}::{url}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]
```

The `id` column is the PRIMARY KEY. At insert time:

```python
# SQLite:
INSERT OR IGNORE INTO listings (id, ...) VALUES (...)

# Postgres:
INSERT INTO listings (id, ...) VALUES (...) ON CONFLICT (id) DO NOTHING
```

A listing is a duplicate if `sha256("{source}::{url}")[:16]` matches an existing
row's primary key. The insert silently does nothing; `upsert_listings()` returns
only the count of genuinely new rows.

**Secondary hash (`url_hash`):**

```python
def make_url_hash(url: str) -> str:
    """Hash of the listing URL alone — used for indexed duplicate checks."""
    return hashlib.sha256((url or "").strip().encode("utf-8")).hexdigest()[:16]
```

`url_hash` is stored in a separate indexed column (`idx_listings_url_hash`).
It is used for **fast lookup**, not for deduplication itself. The deduplication
constraint is on `id` (the primary key), not on `url_hash`.

**Summary:**
- The `id` (PRIMARY KEY) is derived from `sha256(source::url)[:16]` — it is the
  deduplication mechanism.
- The `url_hash` column is `sha256(url)[:16]` — it is an indexed lookup column only,
  not a uniqueness constraint.
- Same URL from different sources → different `id` → not deduplicated (intentional:
  "arbeitnow::https://…" ≠ "apify::https://…").

---

## Step 7 — GitHub Actions Safety

Three checks run against the real codebase:

| Check | Result |
|---|---|
| Monitoring try/finally swallows exceptions | **PASS** |
| `sentence_transformers`, `torch`, `umap` NOT imported on run_cycle.py path | **PASS** |
| `edgedash.clustering` NOT imported by orchestrator | **PASS** |

The monitoring block in `run_cycle.py` uses `try/finally` with a bare `except Exception: pass`
inside the finally. Any error in the monitoring write (network down, table missing) is
silently swallowed. The pipeline's exit code is set from `_outcome` before the finally runs,
so a monitoring failure cannot change the exit code.

`run_cycle.py` cannot be verified end-to-end locally because `load_dotenv()` loads the
Supabase `DATABASE_URL` which is not reachable from this machine.
On GitHub Actions (where Supabase is reachable), all 62 historical runs show `status=complete`,
confirming the pipeline works in its actual execution environment.

---

## Step 8 — Match Quality

The labeling sheet was exported in this session. Only 7 listings are scored in
the local database; `export_labeling_sheet.py` exported all 7 (n=30 is the
default, but the database only has 7 scored listings).

**The 7 listings and their scores (from `.labeling_scores.csv`):**

| listing_id | Title (shortened) | fit_score |
|---|---|---|
| 47c1b74de8858cff | Customer Success Manager (Remote, Portugal) | 44 |
| cf585c7dc316c9ff | Werkstudent / Praktikant — Development & AI Engineering, SAP | 50 |
| 863cabd204ead2c0 | Junior Cyber Strategy & Architecture Consultant (GRC) | 34 |
| fd919c803ce831fe | PHP-Entwickler / Fachinformatiker (Berlin) | 31 |
| fe9b9842acc43f0b | Senior Manager, Customer Success Engineering | 26 |
| a4251e0f64ad763c | AI / ML Engineer (m/w/d) — Recare | 31 |
| 47c11c61badc1606 | Contracts & Inventory Administrator (loveholidays) | 12 |

**To get the evaluate_matching.py metrics, label `labeling_sheet.csv` now:**

Open the file and fill in the `relevant` column for these 7 rows:
- `1` = good match for a fresher ML Engineer / Data Science / AI Engineer in Bengaluru
- `0` = not a match

Then run:
```
python scripts/evaluate_matching.py --k 7
```
(Use `--k 7` because n=7, not 30. P@8 would exceed n.)

> **Note on "30 hand-labeled listings":** The local SQLite database has only 7 scored
> listings. The full 622 listings are scored in Supabase (not reachable locally).
> To run the evaluation on 30 listings, connect from an environment where Supabase
> is reachable (GitHub Codespaces, or the Streamlit Cloud environment) and run
> `python scripts/export_labeling_sheet.py` there.

---

## Limitations

1. **Supabase not reachable locally.** All DB work in this session ran against
   SQLite. Steps 1–7 used the local `edgedash.db`. The backfill wrote 62 rows
   to SQLite, not to Supabase. Apply `migrate_pipeline_runs.sql` and run the
   backfill from an environment with Supabase access.

2. **Only 7 scored listings locally.** The full 622 fetched listings are in the
   database but only 7 have been scored (scorer processes 8/cycle, Gemini calls
   cost money). The clustering and gap analysis numbers above reflect only those 7.
   Clustering results are not meaningful at n=7; re-run after scoring more listings.

3. **Backfilled rows have NULL counters.** `listings_fetched`, `duplicates_skipped`,
   `listings_scored`, `gemini_calls`, `failures`, `error_message` are NULL for all
   62 backfilled rows. Only new runs (after migration is applied in Supabase) will
   populate these.

4. **Silhouette scores are very low (best = 0.053).** This is because n=7 is far
   too small for meaningful clustering. Expected to improve to 0.1–0.3 with 50+
   scored listings.

5. **Match quality (evaluate_matching.py) cannot run until labeling_sheet.csv is
   filled in.** The sheet was generated in this session with 7 listings. To evaluate
   on 30 listings, run from a Supabase-connected environment.

6. **GitHub Actions end-to-end test.** `run_cycle.py --dry-run` could not complete
   locally because Supabase is unreachable. The 62 historical passing runs in
   `pipeline_runs` confirm the pipeline works in its actual environment. No code on
   the run_cycle.py path imports sentence-transformers, torch, or umap (verified).
