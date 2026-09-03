# EdgeDash

EdgeDash is an autonomous career intelligence agent that runs as a daily scheduled loop.
It fetches live job listings from configured sources, scores each one for fit against your
profile, identifies skill gaps between what you have and what the market wants, verifies
its own output for quality, and publishes everything to a Streamlit dashboard. The goal is
a single command that tells you what to apply for and what to learn next.

---

## Architecture

```
Trigger (scheduled)
    |
    v
Orchestrator
    |-- Fetcher      (fetches raw listings from job boards)
    |-- Scorer       (scores each listing 0-100 for fit)
    +-- GapAnalyzer  (surfaces skills you're missing)
    |
    v
Verifier             (checks output quality before storage)
    |
    v
Storage              (single SQLite interface — one file to swap for Postgres)
    |
    v
Dashboard            (Streamlit, read-only)
```

The Orchestrator reads state and delegates. It never fetches or scores directly.

---

## Current status

### Built (Week 1)
- [x] Steering file — project rules and architecture locked
- [x] `edgedash/config.py` — typed Config dataclass, loads from config.yaml
- [x] `edgedash/storage.py` — sole database interface, all three tables
- [x] `edgedash/agents/base.py` — Agent protocol and AgentResult dataclass
- [x] `edgedash/agents/mock_fetcher.py` — **temporary mock**, 12 fake listings, dedup proven
- [x] `edgedash/orchestrator.py` — full cycle loop with registry pattern and cycle_log
- [x] `run_cycle.py` — entry point

### Coming in Week 2
- [ ] Real Fetcher replacing the mock (live job board scraping)
- [ ] 50+ genuine listings in the database
- [ ] Scorer agent — fit scoring against your skills profile

### Coming in Week 3
- [ ] GapAnalyzer agent — skill gap surface and frequency tracking
- [ ] Verifier — output quality checks before storage

### Coming in Week 4
- [ ] Streamlit dashboard (read-only)
- [ ] Postgres swap — one-file change in storage.py
- [ ] Scheduled trigger (cron or cloud scheduler)

> The MockFetcher is a temporary stand-in. It produces realistic fake listings so the
> pipeline can be tested end-to-end before a real scraper exists. Replace it by swapping
> one line in `orchestrator.py`.

---

## Setup

**Python 3.11 or newer required.**

```bash
# 1. Clone the repo and enter it
git clone <your-repo-url>
cd edgedash

# 2. Install the one dependency (PyYAML for config loading)
pip install pyyaml

# 3. Edit config.yaml with your details
#    Set your target_role, target_city, my_skills, and experience_years
```

Edit `config.yaml`:

```yaml
target_role: "Data Analyst"
target_city: "Bengaluru"
my_skills:
  - "Python"
  - "SQL"
  - "Excel"
experience_years: 2
min_fit_score: 50
```

```bash
# 4. Verify your config loaded correctly
python -m edgedash.config

# 5. Run a cycle
python run_cycle.py
```

Run it twice — the second run should show 4 fewer new listings than the first.
That confirms deduplication is working.

---

## Design decisions

**Why is storage isolated behind one module?**
`edgedash/storage.py` is the only file that imports `sqlite3`. Every other module calls
named functions like `upsert_listings` or `log_cycle`. When we move to Postgres in week 4,
only `storage.py` changes — no other file knows or cares what database is underneath.

**Why are listing ids stable hashes?**
Each listing id is a SHA-256 hash of `source + url`. The same job posting always produces
the same id, so `INSERT OR IGNORE` silently skips it on subsequent runs. This makes
deduplication automatic and auditable — if the count of new rows is zero, nothing changed.

**Why does the Orchestrator delegate instead of doing the work itself?**
The Orchestrator's job is to read state and decide what to run. If it also fetched and
scored, a bug in one concern would contaminate the others, and swapping any one agent
would require touching the same file. The registry pattern means adding, replacing, or
disabling an agent is a one-line change in one place.

---

## File structure

```
edgedash/
    __init__.py
    config.py          # Config dataclass + YAML loader
    storage.py         # ONLY file that touches the database
    orchestrator.py    # Cycle loop and agent registry
    agents/
        __init__.py
        base.py        # Agent protocol + AgentResult
        mock_fetcher.py  # Temporary mock (replace Thursday)
config.yaml            # Your profile — edit this
run_cycle.py           # Entry point: python run_cycle.py
edgedash.db            # SQLite database (created on first run)
```
