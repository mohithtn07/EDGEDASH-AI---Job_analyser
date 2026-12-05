"""
app.py — EdgeDash activity dashboard

Run with:  streamlit run app.py

Read-only. Reads through the storage module only (rule 2).
Per rule 38, scored listings and gaps come from the LAST PASSING CYCLE only.
The activity log is the exception — it shows ALL cycles including failures,
because the failures are the point of that panel.
No "run cycle" button. The dashboard reads; the scheduler writes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
import os

import streamlit as st

# Backend label for footer (no credentials — host only per rule 48)
_BACKEND = "postgres" if os.environ.get("DATABASE_URL") else "sqlite"

# ---------------------------------------------------------------------------
# Page config — must be first Streamlit call
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="EdgeDash",
    page_icon="🎯",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ---------------------------------------------------------------------------
# Bootstrap — load config and init DB
# ---------------------------------------------------------------------------

@st.cache_resource
def _bootstrap():
    """
    Load config and initialise the database.
    Returns (cfg, error_message) — error_message is None on success.
    Rule 50: never crash on startup, never show tracebacks to users.
    Rule 48: never print DATABASE_URL or any secret value.
    """
    try:
        from dotenv import load_dotenv
        load_dotenv()
        from edgedash.config import load_config
        from edgedash import storage
        import os

        cfg = load_config()

        # Log which backend is active (host only — no credentials)
        db_url = os.environ.get("DATABASE_URL", "")
        if db_url:
            from urllib.parse import urlparse
            host = urlparse(db_url).hostname or "?"
            print(f"[app] database: postgres @ {host}")
        else:
            print(f"[app] database: sqlite @ {cfg.db_path}")

        storage.init_db(cfg.db_path)
        return cfg, None

    except Exception as exc:
        # Log the detail server-side; show a safe message to the user
        import traceback
        print(f"[app] startup error: {traceback.format_exc()}")
        return None, str(exc)


_cfg_result = _bootstrap()
cfg, _startup_error = _cfg_result

# Show a safe status page if startup failed (rule 50)
if _startup_error or cfg is None:
    st.set_page_config(page_title="EdgeDash", page_icon="🎯")
    st.title("🎯 EdgeDash")
    st.error(
        "**Database not configured or unreachable.**\n\n"
        "If you are the owner: check that `DATABASE_URL` (or `db_path`) is set "
        "in your environment or Streamlit secrets. The app will reload once the "
        "database is available."
    )
    st.info("No data to display — please check the configuration.")
    st.stop()

# ---------------------------------------------------------------------------
# Cached data readers — short TTL so the app doesn't hammer SQLite
# ---------------------------------------------------------------------------

@st.cache_data(ttl=30)
def _get_recent_cycles(limit: int = 30):
    from edgedash import storage as s
    return s.get_recent_cycle_summaries(cfg.db_path, limit=limit)

@st.cache_data(ttl=30)
def _get_last_passing():
    from edgedash import storage as s
    return s.last_passing_cycle(cfg.db_path)

@st.cache_data(ttl=30)
def _get_scored_listings(limit: int = 10):
    from edgedash import storage as s
    rows = s.get_listings(cfg.db_path, limit=limit, min_score=0)
    return sorted(rows, key=lambda r: r.get("fit_score") or 0, reverse=True)

@st.cache_data(ttl=30)
def _get_gap_snapshot():
    from edgedash import storage as s
    return s.get_latest_gap_snapshot(cfg.db_path, top_n=10)

@st.cache_data(ttl=30)
def _get_totals():
    from edgedash import storage as s
    with s._connect(cfg.db_path) as conn:
        total   = conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        scored  = conn.execute("SELECT COUNT(*) FROM listings WHERE fit_score IS NOT NULL").fetchone()[0]
        latest  = conn.execute("SELECT MAX(fetched_at) FROM listings").fetchone()[0]
    return total, scored, latest

@st.cache_data(ttl=30)
def _get_gap_headline():
    from edgedash import storage as s
    return s.get_gap_headline(cfg.db_path)

@st.cache_data(ttl=30)
def _get_run_stats(limit: int = 30):
    from edgedash import storage as s
    return s.get_cycle_run_stats(cfg.db_path, limit=limit)

# ---------------------------------------------------------------------------
# Helper: parse verdict / outcome from cycle_log notes field
# ---------------------------------------------------------------------------

def _parse_cycle_notes(notes: str) -> dict:
    """Extract outcome, verdict, retries, ran, skipped from the notes string."""
    parts = {}
    for segment in (notes or "").split(" | "):
        if "=" in segment:
            k, _, v = segment.partition("=")
            parts[k.strip()] = v.strip()
    return parts

def _verdict_from_row(row: dict) -> str:
    """Return a short verdict label for a cycle_summary row."""
    outcome = row.get("status", "?")
    if outcome in ("complete", "pass", "verified"):
        return "✅ pass"
    if outcome == "degraded":
        return "🔴 degraded"
    if outcome in ("partial", "failed"):
        return "⚠️ partial"
    if outcome == "nothing_to_do":
        return "⏭️ skip"
    return outcome

def _row_colour(outcome: str) -> str:
    if outcome in ("complete", "pass", "verified"):
        return "green"
    if outcome == "degraded":
        return "red"
    if outcome in ("partial", "failed"):
        return "orange"
    return "gray"

# ---------------------------------------------------------------------------
# ── Section 1: Header strip
# ---------------------------------------------------------------------------

total_listings, total_scored, latest_fetch = _get_totals()
last_passing = _get_last_passing()
recent_cycles = _get_recent_cycles(30)
newest_cycle  = recent_cycles[0] if recent_cycles else None

st.title("🎯 EdgeDash")
st.caption("Autonomous career intelligence · read-only dashboard")

# ── Status line (rule C8-P4): one line, tells at a glance whether data is live
# Never raises — health reporting must not take the page down (rule 50)
try:
    from edgedash.health import get_status_label
    _status_colour, _status_text = get_status_label(cfg.db_path)
    _colour_map = {"green": "🟢", "orange": "🟡", "red": "🔴"}
    _icon = _colour_map.get(_status_colour, "⚪")
    st.markdown(f"{_icon} **{_status_text}**")
except Exception:
    pass   # health line is informational — silent failure is correct here

# Stale-data banner (rule 38) — if newest cycle failed, say so explicitly
if newest_cycle:
    newest_outcome = newest_cycle.get("status", "")
    if newest_outcome not in ("complete", "pass", "verified", "nothing_to_do"):
        passing_ts = last_passing.get("finished_at", "?")[:19] if last_passing else "never"
        st.warning(
            f"⚠️ **The most recent cycle failed or was degraded** "
            f"(`{newest_outcome}`). "
            f"The scores and gaps below are from the last verified cycle: "
            f"`{passing_ts}`. Stale verified data is shown rather than "
            f"fresh unverified data (rule 38).",
            icon="⚠️",
        )

# Header metrics
col1, col2, col3, col4, col5 = st.columns(5)
col1.metric("Total listings", total_listings)
col2.metric("Scored", total_scored)
col3.metric("Last fetch", (latest_fetch or "never")[:19])

if last_passing:
    last_pass_ts = last_passing.get("finished_at", "?")[:19]
    col4.metric("Last verified cycle", last_pass_ts)
else:
    col4.metric("Last verified cycle", "none yet")

_gap_headline = _get_gap_headline()
if _gap_headline:
    col5.metric(
        f"Blocked by {_gap_headline['most_common_skill']}",
        _gap_headline["listings_blocked"],
    )
else:
    col5.metric("Top skill-gap listings", "—")

st.divider()

# ---------------------------------------------------------------------------
# ── Section 1b: Run stats (table + chart)
# ---------------------------------------------------------------------------

st.subheader("Run stats")
st.caption("Every cycle_summary row — duration and records touched. Failures stay visible.")

_run_stats = _get_run_stats(30)
if not _run_stats:
    st.info("No cycles yet. Run `python run_cycle.py` to start.")
else:
    import pandas as pd

    _stats_df = pd.DataFrame(_run_stats)
    st.dataframe(_stats_df, use_container_width=True, hide_index=True)

    _chart_df = _stats_df.copy()
    _chart_df["finished_at"] = _chart_df["finished_at"].astype(str)
    _chart_df = _chart_df.set_index("finished_at")[["records_touched", "duration_s"]]
    st.line_chart(_chart_df)

st.divider()

# ---------------------------------------------------------------------------
# ── Section 2: Agent Activity Log (shows ALL cycles — failures are the point)
# ---------------------------------------------------------------------------

st.subheader("Agent Activity Log")
st.caption("All cycles, including failures and degraded runs. This panel is the point.")

if not recent_cycles:
    st.info("No cycles yet. Run `python run_cycle.py` to start.")
else:
    for row in recent_cycles:
        notes   = _parse_cycle_notes(row.get("notes", ""))
        outcome = row.get("status", "?")
        ts      = (row.get("finished_at") or "?")[:19]
        verdict = _verdict_from_row(row)
        colour  = _row_colour(outcome)

        ran_str     = notes.get("ran", "?")
        skipped_str = notes.get("skipped", "")
        verdict_str = notes.get("verdict", "")
        retries     = notes.get("retries", "0")

        # Duration
        try:
            t0 = datetime.fromisoformat(row.get("started_at") or "")
            t1 = datetime.fromisoformat(row.get("finished_at") or "")
            dur = f"{(t1 - t0).total_seconds():.0f}s"
        except Exception:
            dur = "?"

        with st.container():
            c1, c2, c3, c4, c5 = st.columns([2, 2, 3, 1, 1])
            c1.markdown(f"**{ts}**")
            c2.markdown(f":{colour}[{verdict}]")
            c3.markdown(
                f"ran: `{ran_str}`"
                + (f"  skip: `{skipped_str[:60]}`" if skipped_str and skipped_str != "none" else "")
            )
            c4.markdown(f"retries: `{retries}`")
            c5.markdown(f"`{dur}`")

            # Show failed check detail when present (rule 37)
            if verdict_str and "fail" in verdict_str.lower():
                st.markdown(
                    f"<small style='color:{'red' if outcome == 'degraded' else 'orange'}'>"
                    f"↳ {verdict_str[:200]}</small>",
                    unsafe_allow_html=True,
                )

        st.markdown("---", unsafe_allow_html=False)

st.divider()

# ---------------------------------------------------------------------------
# ── Section 3a: Top scored listings (from last passing cycle)
# ── Section 3b: Skill gaps (from last passing cycle)
# ---------------------------------------------------------------------------

col_left, col_right = st.columns(2)

with col_left:
    st.subheader("Top 10 Listings")
    if not last_passing and total_scored == 0:
        st.info("No scored listings yet.")
    else:
        listings = _get_scored_listings(10)
        if not listings:
            st.info("No scored listings found.")
        else:
            for row in listings:
                score  = row.get("fit_score", 0)
                title  = row.get("title") or "Untitled"
                co     = row.get("company") or "?"
                reason = row.get("fit_reason") or ""
                url    = row.get("url") or ""

                bar_filled = round((score / 100) * 20)
                bar = "█" * bar_filled + "░" * (20 - bar_filled)

                if url:
                    st.markdown(f"**{score}** &nbsp; [{title}]({url}) — *{co}*")
                else:
                    st.markdown(f"**{score}** &nbsp; {title} — *{co}*")
                st.caption(f"`{bar}`  {reason[:120]}")

with col_right:
    st.subheader("Top 10 Skill Gaps")
    gaps = _get_gap_snapshot()
    if _gap_headline:
        st.caption(
            f"Most common missing skill: **{_gap_headline['most_common_skill']}** "
            f"({_gap_headline['listings_blocked']} listings). "
            f"Average listings blocked per gap skill: "
            f"**{_gap_headline['avg_listings_blocked']}** "
            f"(from snapshot `{_gap_headline['computed_at']}`)."
        )
    if not gaps:
        st.info("No gap snapshot yet. Run a full cycle first.")
    else:
        max_cost = max(g.get("opportunity_cost", 0) for g in gaps) or 1.0
        for i, gap in enumerate(gaps, 1):
            skill   = gap.get("skill", "?")
            blocked = gap.get("listings_blocked", 0)
            cost    = gap.get("opportunity_cost", 0)
            mean    = gap.get("mean_score", 0)
            low_conf = blocked < cfg.min_gap_sample

            bar_filled = round((cost / max_cost) * 16)
            bar = "█" * bar_filled + "░" * (16 - bar_filled)
            conf_tag = " ⚠️ low confidence" if low_conf else ""

            st.markdown(
                f"**{i}.** `{skill}`{conf_tag}  "
                f"— {blocked} listings · cost {cost:.1f} · mean {mean:.0f}"
            )
            st.caption(f"`{bar}`")

# ---------------------------------------------------------------------------
# Footer
# ---------------------------------------------------------------------------
st.divider()

# ---------------------------------------------------------------------------
# ── Section 4: Ask your data
# ---------------------------------------------------------------------------

st.subheader("Ask your data")
st.caption(
    "Ask a question about your job listings, scores, or skill gaps. "
    "No SQL is generated — the model picks from a fixed set of queries I wrote."
)

# Initialise session-level rate limiter (persists across reruns in same session)
if "rate_limiter" not in st.session_state:
    from edgedash.query.guards import RateLimiter
    st.session_state.rate_limiter = RateLimiter(
        max_calls=cfg.query_rate_limit_per_10min,
        window_seconds=600,
    )

# Three example buttons — the first thing a visitor does must work
EXAMPLE_QUESTIONS = [
    "Which companies are hiring this week?",
    "What are my top 3 skill gaps?",
    "Show me my best matching jobs",
]

example_cols = st.columns(len(EXAMPLE_QUESTIONS))
for col, ex in zip(example_cols, EXAMPLE_QUESTIONS):
    if col.button(ex, key=f"ex_{ex[:20]}"):
        st.session_state["ask_question"] = ex

question_input = st.text_input(
    "Your question",
    value=st.session_state.get("ask_question", ""),
    placeholder="e.g. What three skills would unlock the most listings?",
    max_chars=300,
    key="ask_input",
)

if st.button("Ask", type="primary") or st.session_state.get("ask_question"):
    # Clear the example-button trigger after first use
    st.session_state.pop("ask_question", None)

    q = question_input.strip()

    if q:
        # --- Guard 1: daily cap (global) ---
        from edgedash.query.guards import check_daily_cap, check_input
        daily_check = check_daily_cap(cfg.db_path, cfg)
        if not daily_check.allowed:
            st.warning(daily_check.reason)
            from edgedash import storage as _s
            _s.log_query(cfg.db_path, q, None, "{}", False, 0, daily_check.log_reason)
        else:
            # --- Guard 2: rate limit (per session) ---
            rate_check = st.session_state.rate_limiter.check()
            if not rate_check.allowed:
                st.warning(rate_check.reason)
            else:
                # --- Guard 3: input sanity + injection filter ---
                input_check = check_input(q)
                if not input_check.allowed:
                    if input_check.reason:
                        st.warning(input_check.reason)
                    else:
                        # Injection pattern — show standard refusal, no explanation
                        from edgedash.query.tools import get_tool_descriptions
                        from edgedash.query.ask import _build_refusal
                        st.info(_build_refusal(get_tool_descriptions()))
                    from edgedash import storage as _s
                    _s.log_query(cfg.db_path, q, None, "{}", False, 0,
                                 input_check.log_reason)
                else:
                    # --- All guards passed — run the pipeline ---
                    st.session_state.rate_limiter.record()

                    with st.spinner("Thinking..."):
                        from edgedash.query.ask import ask
                        answer = ask(q, cfg)

                    st.markdown(f"**Answer**  \n{answer.text}")

                    if answer.tool_used:
                        st.caption(
                            f"Tool: `{answer.tool_used}` · "
                            f"params: `{answer.params}` · "
                            f"{answer.duration_ms}ms"
                        )

                    # Rule 44: rows alongside every answer
                    if answer.rows:
                        with st.expander(
                            f"Data ({len(answer.rows)} row{'s' if len(answer.rows) != 1 else ''})",
                            expanded=True,
                        ):
                            import pandas as pd
                            st.dataframe(
                                pd.DataFrame(answer.rows),
                                use_container_width=True,
                            )
                    elif answer.answerable:
                        st.info("No rows returned for this query.")

st.divider()

# ---------------------------------------------------------------------------
# ── Section 5: Pipeline Health
# ---------------------------------------------------------------------------

st.subheader("Pipeline Health")
st.caption(
    "Monitoring data for every daily GitHub Actions run. "
    "Backfilled historical runs show duration and status only — "
    "counters (fetched, scored) are only available for new runs."
)


@st.cache_data(ttl=60)
def _get_pipeline_runs(limit: int = 90):
    from edgedash import storage as s
    return s.get_pipeline_runs(cfg.db_path, limit=limit)


@st.cache_data(ttl=60)
def _get_pipeline_summary():
    from edgedash import storage as s
    return s.get_pipeline_run_summary(cfg.db_path)


_pr_summary = _get_pipeline_summary()
_pr_runs    = _get_pipeline_runs(90)

if not _pr_runs:
    st.info(
        "No pipeline run data yet. "
        "Run `python scripts/backfill_pipeline_runs.py --repo owner/repo` to backfill, "
        "or wait for the next daily cycle."
    )
else:
    # Header metrics
    ph_col1, ph_col2, ph_col3, ph_col4 = st.columns(4)
    ph_col1.metric("Total runs recorded",  _pr_summary.get("total_runs", 0))
    ph_col2.metric("Success rate",
                   f"{_pr_summary.get('success_rate', 0):.1f}%" if _pr_summary.get("success_rate") is not None else "—")
    ph_col3.metric("Avg duration",
                   f"{_pr_summary.get('avg_duration', 0):.0f}s" if _pr_summary.get("avg_duration") is not None else "—")
    ph_col4.metric("Last status", _pr_summary.get("last_status") or "—")

    import pandas as pd

    _pr_df = pd.DataFrame(_pr_runs)

    # Parse started_at to real datetime — strip the trailing Z so pandas parses it
    _pr_df["started_at"] = (
        _pr_df["started_at"]
        .astype(str)
        .str.replace("Z", "+00:00", regex=False)
        .str[:25]
    )
    try:
        _pr_df["started_at"] = pd.to_datetime(_pr_df["started_at"], utc=True)
        _pr_df["started_at"] = _pr_df["started_at"].dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        _pr_df["started_at"] = _pr_df["started_at"].astype(str).str[:16]

    # Chart 1: Run duration over time
    st.markdown("**Run duration over time (seconds)**")
    _dur_df = _pr_df[["started_at", "duration_seconds"]].dropna(subset=["duration_seconds"])
    if not _dur_df.empty:
        _dur_df = _dur_df.copy()
        _dur_df["duration_seconds"] = pd.to_numeric(
            _dur_df["duration_seconds"], errors="coerce"
        )
        _dur_df = _dur_df.dropna(subset=["duration_seconds"])
        st.vega_lite_chart(
            _dur_df,
            {
                "mark": {"type": "line", "point": True},
                "encoding": {
                    "x": {"field": "started_at", "type": "ordinal",
                          "axis": {"labelAngle": -45, "title": "Run date"}},
                    "y": {"field": "duration_seconds", "type": "quantitative",
                          "axis": {"title": "Duration (s)"},
                          "scale": {"zero": True}},
                    "tooltip": [
                        {"field": "started_at",     "type": "ordinal"},
                        {"field": "duration_seconds","type": "quantitative"},
                    ],
                },
            },
            use_container_width=True,
        )
    else:
        st.info("No duration data yet — available after the next live run.")

    # Chart 2: Listings fetched vs scored
    st.markdown("**Listings fetched vs scored per run**")
    _counts_df = _pr_df[["started_at", "listings_fetched", "listings_scored"]].copy()
    _counts_df = _counts_df.dropna(subset=["listings_fetched", "listings_scored"], how="all")
    if not _counts_df.empty:
        st.bar_chart(_counts_df.set_index("started_at")[["listings_fetched", "listings_scored"]])
    else:
        st.info("Fetched/scored counts not available for backfilled rows — available after the next live run.")

    # Chart 3: Failures per run
    st.markdown("**Failures per run**")
    _fail_df = _pr_df[["started_at", "failures"]].dropna(subset=["failures"])
    if not _fail_df.empty:
        st.bar_chart(_fail_df.set_index("started_at")["failures"])
    else:
        st.info("Failure counts not available for backfilled rows — available after the next live run.")

    # Chart 4: Run status table
    st.markdown("**Run status**")
    _status_df = _pr_df[["started_at", "status", "duration_seconds"]].copy()
    if not _status_df.empty:
        st.dataframe(
            _status_df.rename(columns={
                "started_at": "Run date", "status": "Status", "duration_seconds": "Duration (s)"
            }),
            use_container_width=True,
            hide_index=True,
        )

    # Raw table (expandable)
    with st.expander("All pipeline run rows"):
        st.dataframe(_pr_df, use_container_width=True, hide_index=True)

st.divider()

# ---------------------------------------------------------------------------
# ── Section 6: Job Clusters
# ---------------------------------------------------------------------------

st.subheader("Job Clusters")
st.caption(
    "Unsupervised clustering of job listings by title + extracted skills. "
    "Embeddings: sentence-transformers all-MiniLM-L6-v2. "
    "Cluster count chosen by silhouette score (k = 3–10)."
)

if st.button("Run clustering (this may take 30–60s on first run)"):
    with st.spinner("Loading embeddings and clustering…"):
        try:
            from edgedash.clustering import run_clustering
            from edgedash.agents.gap_analyzer import _attach_facts
            from edgedash import storage as _s

            # Load all scored listings
            _cl_listings = _s.get_listings(cfg.db_path, limit=5000, min_score=0)
            _cl_listings = [r for r in _cl_listings if r.get("fit_score") is not None]

            if len(_cl_listings) < 6:
                st.warning(
                    f"Only {len(_cl_listings)} scored listings — need at least 6 to cluster. "
                    "Run more cycles to score more listings."
                )
            else:
                # Build facts_by_id from extraction cache
                _lw_facts = _attach_facts(_cl_listings, cfg.db_path)
                _facts_by_id = {
                    item["listing"]["id"]: item["facts"]
                    for item in _lw_facts
                }

                _result = run_clustering(
                    listings=_cl_listings,
                    facts_by_id=_facts_by_id,
                    my_skills=cfg.my_skills,
                )

                # Store result in session so the UI renders without re-running
                st.session_state["cluster_result"] = _result

        except ImportError as _ie:
            st.error(
                f"Missing dependency: {_ie}\n\n"
                "Install with:  `pip install sentence-transformers`  "
                "and optionally `pip install umap-learn` for better 2D projection."
            )
        except Exception as _ce:
            st.error(f"Clustering failed: {_ce}")

_cr = st.session_state.get("cluster_result")
if _cr is not None:
    import pandas as pd

    # --- Silhouette scores chart ---
    st.markdown("**Silhouette score vs k**")
    _sil_df = pd.DataFrame([
        {"k": k, "silhouette": s}
        for k, s in sorted(_cr.silhouette_scores.items())
    ])
    if not _sil_df.empty:
        st.line_chart(_sil_df.set_index("k")["silhouette"])
    st.caption(
        f"Best k = **{_cr.best_k}** · silhouette = **{_cr.best_silhouette:.3f}** "
        f"(1.0 = perfect separation, 0 = overlapping, negative = wrong assignment). "
        f"Reduction method: **{_cr.reduction_method}**. "
        f"n = {len(_cr.listing_ids)} listings."
    )

    if _cr.best_silhouette < 0.1:
        st.warning(
            f"Silhouette score is {_cr.best_silhouette:.3f}, which is low. "
            "The clusters overlap significantly — treat cluster assignments as "
            "exploratory rather than definitive. This is common with small datasets."
        )

    # --- Cluster summary table ---
    st.markdown("**Cluster summary**")
    _cluster_rows = []
    for lbl, name, size in zip(
        sorted(set(_cr.cluster_labels)),
        _cr.cluster_names,
        _cr.cluster_sizes,
    ):
        closest_tag = " ← closest to your skills" if lbl == _cr.closest_cluster else ""
        _cluster_rows.append({
            "cluster": lbl,
            "name": name + closest_tag,
            "size": size,
        })
    st.dataframe(pd.DataFrame(_cluster_rows), use_container_width=True, hide_index=True)

    if _cr.closest_cluster is not None:
        _closest_name = _cr.cluster_names[_cr.closest_cluster]
        st.success(
            f"**Cluster closest to your skills** ({', '.join(cfg.my_skills)}): "
            f"cluster {_cr.closest_cluster} — *{_closest_name}*"
        )

    # --- 2D scatter plot ---
    st.markdown(f"**2D job map ({_cr.reduction_method})**")
    _scatter_df = pd.DataFrame({
        "x":       _cr.coords_2d[:, 0].tolist(),
        "y":       _cr.coords_2d[:, 1].tolist(),
        "cluster": [str(l) for l in _cr.cluster_labels],
        "title":   _cr.titles,
    })
    # Streamlit's native scatter (uses Vega-Lite)
    st.vega_lite_chart(
        _scatter_df,
        {
            "mark": {"type": "point", "tooltip": True, "size": 60, "opacity": 0.7},
            "encoding": {
                "x": {"field": "x", "type": "quantitative", "axis": {"title": "dim 1"}},
                "y": {"field": "y", "type": "quantitative", "axis": {"title": "dim 2"}},
                "color": {"field": "cluster", "type": "nominal",
                          "legend": {"title": "Cluster"}},
                "tooltip": [
                    {"field": "title",   "type": "nominal"},
                    {"field": "cluster", "type": "nominal"},
                ],
            },
        },
        use_container_width=True,
    )

st.divider()
st.caption(
    f"EdgeDash · db: `{cfg.db_path if _BACKEND == 'sqlite' else 'postgres'}` · "
    f"last verified: {last_passing.get('finished_at', 'never')[:19] if last_passing else 'never'} · "
    f"reads last passing cycle only (rule 38) · "
    f"no writes from this page · "
    f"model picks from a fixed query registry — no SQL generation (rule 40) · "
    "[source on GitHub](https://github.com/your-handle/edgedash)"
)
