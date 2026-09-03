"""
edgedash/query/ask.py

Two-call query pipeline per rules 40-46.

Call 1 — ROUTE:  model picks a tool from the registry + fills params
Call 2 — PHRASE: model turns returned rows into 2-3 sentences

The model appears exactly twice and touches the database zero times (rule 42).
Rule 40: no SQL generation. Ever.
Rule 43: phrasing uses only numbers present in the rows.
Rule 44: every answer ships with its rows.
Rule 45: out-of-scope questions → explicit refusal + list of what CAN be asked.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# Answer type
# ---------------------------------------------------------------------------

@dataclass
class Answer:
    text: str
    rows: List[dict]
    tool_used: Optional[str]
    params: Dict[str, Any]
    answerable: bool
    duration_ms: int = 0


# ---------------------------------------------------------------------------
# Routing prompt — THIS IS THE PART TO READ CAREFULLY (prompt text first)
# ---------------------------------------------------------------------------

_ROUTING_PROMPT_TEMPLATE = """\
You are a query router for a career intelligence system.
Given a user question, choose the most appropriate tool from the list below.

TOOLS:
{tool_list}

RULES:
- Return a JSON object with exactly these fields:
    "tool":       string (the tool name) or null
    "params":     object with the tool's parameters (use defaults if not specified)
    "confidence": "high" or "low"
- If the question does not clearly match any tool, set "tool" to null.
  Do NOT pick the closest tool and answer something adjacent.
  Do NOT answer from general knowledge.
  Return null and the system will tell the user what CAN be asked.
- Return JSON only. No markdown, no prose, no explanation.

USER QUESTION: {question}
"""

_PHRASING_PROMPT_TEMPLATE = """\
You are summarising data from a career intelligence system.
Write 2-3 clear sentences answering the user's question using ONLY the data below.

RULES (strictly enforced):
- Use ONLY numbers and facts that appear in the provided rows.
- Do NOT estimate, extrapolate, or add outside context.
- Do NOT compare to industry averages or make market observations.
- If the rows are empty, say plainly: "The data does not contain an answer to this question."
- Include the summary line so the reader knows what data was examined.

USER QUESTION: {question}
DATA SUMMARY: {summary}
ROWS: {rows_json}

Write the 2-3 sentence answer now:
"""


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

def ask(question: str, config: object, db_path: str = "") -> Answer:
    """
    Route the question to a tool, execute it, phrase the result.
    Returns an Answer with .text, .rows, .tool_used, .params, .answerable.
    """
    from edgedash import storage
    from edgedash.llm import LLMError, complete_json
    from edgedash.query.tools import TOOLS, get_tool_descriptions

    if not db_path:
        db_path = config.db_path

    t0 = time.monotonic()

    # ---- ROUTE ----
    tool_list_text = _format_tool_list(get_tool_descriptions())
    routing_prompt = _ROUTING_PROMPT_TEMPLATE.format(
        tool_list=tool_list_text,
        question=question,
    )

    routing_schema = {
        "tool": (str, type(None)),
        "params": dict,
        "confidence": str,
    }

    try:
        routing = complete_json(routing_prompt, routing_schema, config=config)
    except LLMError as exc:
        duration = int((time.monotonic() - t0) * 1000)
        storage.log_query(db_path, question, None, "{}", False, duration,
                          f"routing LLMError: {exc}")
        return Answer(
            text=f"The query service is temporarily unavailable: {exc}",
            rows=[],
            tool_used=None,
            params={},
            answerable=False,
            duration_ms=duration,
        )

    tool_name = routing.get("tool")
    raw_params = routing.get("params") or {}

    # ---- Handle null tool (rule 45) ----
    if not tool_name:
        duration = int((time.monotonic() - t0) * 1000)
        refusal_text = _build_refusal(get_tool_descriptions())
        storage.log_query(db_path, question, None, "{}", False, duration,
                          "no tool matched — refusal returned")
        return Answer(
            text=refusal_text,
            rows=[],
            tool_used=None,
            params={},
            answerable=False,
            duration_ms=duration,
        )

    # Validate tool name is in registry — never getattr on model output
    if tool_name not in TOOLS:
        duration = int((time.monotonic() - t0) * 1000)
        refusal_text = _build_refusal(get_tool_descriptions())
        storage.log_query(db_path, question, tool_name, json.dumps(raw_params),
                          False, duration, f"invalid tool name: {tool_name!r}")
        return Answer(
            text=refusal_text,
            rows=[],
            tool_used=None,
            params={},
            answerable=False,
            duration_ms=duration,
        )

    # ---- EXECUTE — clamping happens inside each tool (rule 41) ----
    tool_meta = TOOLS[tool_name]
    tool_fn   = tool_meta["fn"]
    safe_params = _build_safe_params(raw_params, tool_meta["params"])
    safe_params["db_path"] = db_path

    try:
        result = tool_fn(**safe_params)
    except Exception as exc:  # noqa: BLE001
        duration = int((time.monotonic() - t0) * 1000)
        storage.log_query(db_path, question, tool_name, json.dumps(safe_params),
                          False, duration, f"tool error: {exc}")
        return Answer(
            text=f"The tool '{tool_name}' encountered an error: {exc}",
            rows=[],
            tool_used=tool_name,
            params=safe_params,
            answerable=False,
            duration_ms=duration,
        )

    rows    = result.get("rows", [])
    summary = result.get("summary", "")

    # Empty rows — skip the model call, return a fixed honest message (rule 43)
    if not rows:
        duration = int((time.monotonic() - t0) * 1000)
        text = (
            f"The data does not contain an answer to this question. "
            f"({summary})"
        )
        storage.log_query(db_path, question, tool_name, json.dumps(safe_params),
                          True, duration, "empty result")
        return Answer(
            text=text,
            rows=[],
            tool_used=tool_name,
            params=safe_params,
            answerable=True,
            duration_ms=duration,
        )

    # ---- PHRASE ----
    rows_preview = rows[:15]   # don't send huge payloads to the model
    phrasing_prompt = _PHRASING_PROMPT_TEMPLATE.format(
        question=question,
        summary=summary,
        rows_json=json.dumps(rows_preview, default=str),
    )

    phrasing_schema = {"answer": str}

    try:
        phrasing = complete_json(phrasing_prompt, phrasing_schema, config=config)
        text = phrasing.get("answer", "").strip()
    except LLMError:
        # Phrasing failure is non-fatal — return raw summary instead
        text = f"{summary}. ({len(rows)} results found.)"

    duration = int((time.monotonic() - t0) * 1000)
    storage.log_query(
        db_path, question, tool_name, json.dumps(safe_params),
        True, duration, f"confidence={routing.get('confidence', '?')}"
    )

    return Answer(
        text=text,
        rows=rows,
        tool_used=tool_name,
        params=safe_params,
        answerable=True,
        duration_ms=duration,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _format_tool_list(tool_descs: list) -> str:
    """Format tool descriptions for the routing prompt — no SQL, no schema."""
    lines = []
    for t in tool_descs:
        param_parts = []
        for pname, pspec in (t.get("params") or {}).items():
            default = pspec.get("default", "")
            lo = pspec.get("min", "")
            hi = pspec.get("max", "")
            range_str = f" ({lo}–{hi})" if lo != "" and hi != "" else ""
            param_parts.append(f"{pname}: {pspec['type']}{range_str} = {default!r}")
        params_str = f"  params: {', '.join(param_parts)}" if param_parts else "  params: none"
        lines.append(f"- {t['name']}: {t['description']}\n{params_str}")
    return "\n\n".join(lines)


def _build_refusal(tool_descs: list) -> str:
    """Rule 45 — explicit refusal listing what CAN be asked."""
    lines = [
        "I can't answer that question with the available data.",
        "Here is what I can answer:\n",
    ]
    for t in tool_descs:
        lines.append(f"  • {t['name']}: {t['description'][:120]}")
    lines.append(
        "\nTry rephrasing your question to match one of the topics above."
    )
    return "\n".join(lines)


def _build_safe_params(raw: dict, param_spec: dict) -> dict:
    """
    Build safe, typed params from model output.
    Clamping happens inside each tool, but we type-cast here as an extra layer.
    Rule 41: model output is untrusted input.
    """
    safe = {}
    for name, spec in param_spec.items():
        val = raw.get(name, spec.get("default"))
        if spec["type"] == "int":
            try:
                val = int(val)
            except (TypeError, ValueError):
                val = spec.get("default", 1)
        elif spec["type"] == "str":
            val = str(val).strip() if val is not None else ""
        safe[name] = val
    return safe
