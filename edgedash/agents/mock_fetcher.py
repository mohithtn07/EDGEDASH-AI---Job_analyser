"""
edgedash/agents/mock_fetcher.py

Temporary stand-in for the real Fetcher (arrives Thursday).
Produces 12 realistic fake listings for the configured role and city.

DEDUP CONTRACT: listings 0–3 use fixed, stable ids so the second run
proves deduplication — those 4 are ignored, only 8 are new on run 2.
"""

from __future__ import annotations

from datetime import datetime, timezone

from edgedash import storage
from edgedash.agents.base import AgentResult
from edgedash.config import Config

# ---------------------------------------------------------------------------
# 4 fixed listings — identical ids across every run (dedup proof)
# ---------------------------------------------------------------------------
_FIXED_LISTINGS = [
    {
        "url": "https://jobs.example.com/data-analyst-infosys-blr",
        "source": "mock",
        "title": "Data Analyst",
        "company": "Infosys",
        "location": "Bengaluru",
        "description": (
            "Analyse business data using SQL and Python. Build dashboards in Tableau. "
            "Work with cross-functional teams to surface KPIs. 2+ years experience."
        ),
        "posted_at": "2026-08-10",
    },
    {
        "url": "https://jobs.example.com/senior-analyst-wipro-blr",
        "source": "mock",
        "title": "Senior Data Analyst",
        "company": "Wipro",
        "location": "Bengaluru",
        "description": (
            "Own end-to-end analytics for the retail vertical. "
            "Proficiency in SQL, Excel, and Power BI required. Python a plus."
        ),
        "posted_at": "2026-08-09",
    },
    {
        "url": "https://jobs.example.com/bi-analyst-accenture-blr",
        "source": "mock",
        "title": "BI Analyst",
        "company": "Accenture",
        "location": "Bengaluru",
        "description": (
            "Design and maintain Power BI reports. Write complex SQL queries. "
            "Collaborate with data engineers to shape pipelines. 3 years min."
        ),
        "posted_at": "2026-08-08",
    },
    {
        "url": "https://jobs.example.com/analytics-engineer-tcs-blr",
        "source": "mock",
        "title": "Analytics Engineer",
        "company": "TCS",
        "location": "Bengaluru",
        "description": (
            "Build dbt models on top of BigQuery. Strong SQL required. "
            "Python scripting for pipeline orchestration. Looker experience is a bonus."
        ),
        "posted_at": "2026-08-07",
    },
]

# ---------------------------------------------------------------------------
# 8 variable listings — new each run because their urls are time-stamped
# ---------------------------------------------------------------------------
_VARIABLE_TEMPLATES = [
    {
        "title": "Junior Data Analyst",
        "company": "Flipkart",
        "description": (
            "Support product analytics using SQL and Pandas. Build Excel reports. "
            "Freshers or 1 year experience welcome."
        ),
    },
    {
        "title": "Data Analyst — Growth",
        "company": "Swiggy",
        "description": (
            "Analyse funnel metrics with SQL and Python. Experience with A/B testing. "
            "Tableau or Looker dashboards. 2–4 years."
        ),
    },
    {
        "title": "Business Analyst",
        "company": "Razorpay",
        "description": (
            "Partner with product and engineering to define metrics. "
            "Strong SQL. Python for automation. Exposure to Metabase or Redash."
        ),
    },
    {
        "title": "Data Analyst — Operations",
        "company": "Ola",
        "description": (
            "Build real-time ops dashboards. SQL mandatory. "
            "Power BI or Tableau. Spark exposure helpful. 1–3 years."
        ),
    },
    {
        "title": "Product Analyst",
        "company": "PhonePe",
        "description": (
            "Drive product decisions through data. Deep SQL skills required. "
            "Python for analysis. Amplitude or Mixpanel experience a plus."
        ),
    },
    {
        "title": "Senior Analyst — Risk",
        "company": "CRED",
        "description": (
            "Model credit risk using Python and SQL. "
            "Statistical background required. Experience with scikit-learn a bonus."
        ),
    },
    {
        "title": "Data Analyst — Marketing",
        "company": "Myntra",
        "description": (
            "Attribution modelling and campaign analytics. "
            "SQL and Excel daily. Python scripts for automation. 2+ years."
        ),
    },
    {
        "title": "Analytics Consultant",
        "company": "Deloitte",
        "description": (
            "Deliver data-driven insights to BFSI clients. "
            "Strong SQL and Excel. Power BI or Tableau. 3–5 years."
        ),
    },
]


class MockFetcher:
    name: str = "MockFetcher"

    def run(self, config: Config, stop_conditions=None) -> AgentResult:
        now = datetime.now(timezone.utc).isoformat()

        rows: list[dict] = []

        # Fixed listings — stable ids, will be deduped on run 2
        for item in _FIXED_LISTINGS:
            listing_id = storage.make_listing_id(item["source"], item["url"])
            rows.append({
                "id": listing_id,
                "title": item["title"],
                "company": item["company"],
                "location": item["location"],
                "url": item["url"],
                "description": item["description"],
                "source": item["source"],
                "posted_at": item["posted_at"],
                "fetched_at": now,
                "fit_score": None,
                "fit_reason": None,
            })

        # Variable listings — unique urls per run (include full timestamp) so always new
        run_ts = now.replace(":", "").replace(".", "")[:19]  # e.g. 20260812T070502
        for i, tmpl in enumerate(_VARIABLE_TEMPLATES):
            url = (
                f"https://jobs.example.com/variable-{i}-"
                f"{config.target_role.lower().replace(' ', '-')}-"
                f"{config.target_city.lower()}-{run_ts}-slot{i}"
            )
            listing_id = storage.make_listing_id("mock", url)
            rows.append({
                "id": listing_id,
                "title": tmpl["title"],
                "company": tmpl["company"],
                "location": config.target_city,
                "url": url,
                "description": tmpl["description"],
                "source": "mock",
                "posted_at": now[:10],
                "fetched_at": now,
                "fit_score": None,
                "fit_reason": None,
            })

        new_count = storage.upsert_listings(config.db_path, rows)
        return AgentResult(
            agent=self.name,
            status="ok",
            records_touched=new_count,
            notes=f"{len(rows)} listings attempted, {new_count} new",
        )
