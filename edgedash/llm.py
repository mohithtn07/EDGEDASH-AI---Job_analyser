"""
edgedash/llm.py

THE ONLY module that imports an LLM SDK (steering rule 15).
All model calls in the project go through complete_json().
Rate limiting, retry, and JSON validation are applied here — once, for everything.

Supported providers (selected via config.llm_provider):
  "gemini"  — Google Gemini API (key: GEMINI_API_KEY in .env)
  "ollama"  — Local Ollama HTTP server (no key, http://localhost:11434)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

# ---------------------------------------------------------------------------
# Rate-limit state (module-level — applies to every call in the process)
# ---------------------------------------------------------------------------

_CALL_TIMESTAMPS: deque[float] = deque()   # rolling window of call times
_LAST_CALL_TIME: float = 0.0
_MIN_INTERVAL: float = 8.0                  # seconds between calls — safe under 10 RPM free tier
_MAX_PER_MINUTE: int = 8                    # stay under Gemini free tier (10 RPM)


class LLMError(Exception):
    """Raised when a model call fails after all retries."""


# ---------------------------------------------------------------------------
# Rate limiter
# ---------------------------------------------------------------------------


def _wait_for_rate_limit() -> None:
    """Block until it is safe to make another call."""
    global _LAST_CALL_TIME

    now = time.monotonic()

    # Enforce minimum interval between consecutive calls
    elapsed = now - _LAST_CALL_TIME
    if elapsed < _MIN_INTERVAL:
        time.sleep(_MIN_INTERVAL - elapsed)
        now = time.monotonic()

    # Enforce rolling 15-per-minute cap
    cutoff = now - 60.0
    while _CALL_TIMESTAMPS and _CALL_TIMESTAMPS[0] < cutoff:
        _CALL_TIMESTAMPS.popleft()

    if len(_CALL_TIMESTAMPS) >= _MAX_PER_MINUTE:
        # Oldest call in the window; sleep until it falls outside the 60s window
        oldest = _CALL_TIMESTAMPS[0]
        sleep_for = (oldest + 60.0) - now + 0.1
        if sleep_for > 0:
            time.sleep(sleep_for)
        now = time.monotonic()

    _LAST_CALL_TIME = now
    _CALL_TIMESTAMPS.append(now)


# ---------------------------------------------------------------------------
# JSON extraction and validation
# ---------------------------------------------------------------------------


def _strip_fences(text: str) -> str:
    """Remove markdown code fences and leading/trailing prose."""
    # Remove ```json ... ``` or ``` ... ``` blocks
    text = re.sub(r"```(?:json)?\s*", "", text)
    text = re.sub(r"```", "", text)
    # Find the first { or [ and trim everything before it
    match = re.search(r"[{[]", text)
    if match:
        text = text[match.start():]
    # Trim everything after the last } or ]
    last = max(text.rfind("}"), text.rfind("]"))
    if last >= 0:
        text = text[: last + 1]
    return text.strip()


def _validate(data: dict, schema: dict) -> list[str]:
    """
    Lightweight schema validation. schema is a dict of {field: type_or_list_of_types}.
    Returns a list of error strings (empty = valid).
    """
    errors: list[str] = []
    for field, expected in schema.items():
        if field not in data:
            errors.append(f"missing required field '{field}'")
            continue
        value = data[field]
        # Accept None for any nullable field
        if value is None:
            continue
        allowed = expected if isinstance(expected, tuple) else (expected,)
        if not isinstance(value, allowed):
            errors.append(
                f"field '{field}' expected {expected}, got {type(value).__name__}"
            )
    return errors


# ---------------------------------------------------------------------------
# Provider backends
# ---------------------------------------------------------------------------


def _call_gemini(prompt: str, model: str) -> str:
    """Send prompt to Gemini, return raw response text."""
    import google.generativeai as genai  # imported here — only this module touches the SDK

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise LLMError(
            "GEMINI_API_KEY is not set. "
            "Add it to your .env file (see .env.example). "
            "Get a free key at https://aistudio.google.com/apikey"
        )

    genai.configure(api_key=api_key)
    generation_config = genai.GenerationConfig(
        response_mime_type="application/json",
        temperature=0.0,   # determinism — same input should produce same output
    )

    gmodel = genai.GenerativeModel(
        model_name=model,
        generation_config=generation_config,
    )

    backoff = 2.0
    last_exc: Exception = RuntimeError("no attempts made")
    for attempt in range(3):
        try:
            response = gmodel.generate_content(prompt)
            return response.text
        except Exception as exc:  # noqa: BLE001
            err_str = str(exc).lower()
            is_quota = "429" in err_str or "quota" in err_str or "rate" in err_str
            if is_quota and attempt < 2:
                time.sleep(backoff)
                backoff *= 2
                last_exc = exc
                continue
            last_exc = exc
            break

    raise LLMError(f"Gemini call failed: {last_exc}") from last_exc


def _call_ollama(prompt: str, model: str) -> str:
    """Send prompt to local Ollama server, return raw response text."""
    import requests  # already in requirements.txt

    url = "http://localhost:11434/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
    }
    try:
        resp = requests.post(url, json=payload, timeout=120)
        resp.raise_for_status()
        return resp.json().get("response", "")
    except Exception as exc:
        raise LLMError(f"Ollama call failed: {exc}") from exc


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def complete_json(
    prompt: str,
    schema: dict,
    *,
    config: Any,
    max_retries: int = 1,
) -> dict:
    """
    Send a prompt, parse the JSON response, validate against schema.

    On validation failure: retries once, telling the model exactly what was wrong.
    On second failure: raises LLMError (callers handle per rule 17).

    Args:
        prompt:      The full prompt text.
        schema:      {field_name: type_or_tuple_of_types} for validation.
        config:      Config object — provides llm_provider and llm_model.
        max_retries: How many times to retry on validation failure (default 1).
    """
    provider = config.llm_provider
    model = config.llm_model

    dispatch = {
        "gemini": _call_gemini,
        "ollama": _call_ollama,
    }
    if provider not in dispatch:
        raise LLMError(
            f"Unknown llm_provider '{provider}'. "
            "Set llm_provider to 'gemini' or 'ollama' in config.yaml."
        )

    call_fn = dispatch[provider]
    current_prompt = prompt
    last_errors: list[str] = []

    for attempt in range(max_retries + 1):
        _wait_for_rate_limit()

        raw_text = call_fn(current_prompt, model)
        stripped = _strip_fences(raw_text)

        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            parse_error = f"Response was not valid JSON: {exc}. Raw response started with: {stripped[:120]!r}"
            if attempt < max_retries:
                current_prompt = (
                    f"{prompt}\n\n"
                    f"Your previous response failed validation: {parse_error}\n"
                    "Reply with JSON only. No markdown fences, no prose, no explanation."
                )
                last_errors = [parse_error]
                continue
            raise LLMError(f"JSON parse failed after {attempt + 1} attempt(s): {parse_error}") from exc

        if not isinstance(data, dict):
            type_error = f"Expected a JSON object, got {type(data).__name__}"
            if attempt < max_retries:
                current_prompt = (
                    f"{prompt}\n\n"
                    f"Your previous response failed validation: {type_error}\n"
                    "Reply with a single JSON object only."
                )
                last_errors = [type_error]
                continue
            raise LLMError(f"Validation failed: {type_error}")

        errors = _validate(data, schema)
        if errors:
            error_summary = "; ".join(errors)
            if attempt < max_retries:
                current_prompt = (
                    f"{prompt}\n\n"
                    f"Your previous response failed validation: {error_summary}\n"
                    "Fix those fields and reply with JSON only. No markdown, no prose."
                )
                last_errors = errors
                continue
            raise LLMError(
                f"Schema validation failed after {attempt + 1} attempt(s): {error_summary}"
            )

        return data

    raise LLMError(f"complete_json exhausted retries. Last errors: {last_errors}")


# ---------------------------------------------------------------------------
# CLI check
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    import argparse
    from dotenv import load_dotenv
    from edgedash.config import load_config

    load_dotenv()
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Send a test prompt and verify connectivity")
    args = parser.parse_args()

    if not args.check:
        parser.print_help()
        sys.exit(0)

    cfg = load_config()
    print(f"  provider : {cfg.llm_provider}")
    print(f"  model    : {cfg.llm_model}")
    print("  sending test prompt...")

    test_prompt = (
        'Reply with this exact JSON and nothing else: {"status": "ok", "value": 42}'
    )
    test_schema = {"status": str, "value": int}

    try:
        result = complete_json(test_prompt, test_schema, config=cfg)
        print(f"  response : {result}")
        print("  LLM check PASSED")
    except LLMError as exc:
        print(f"  LLM check FAILED: {exc}", file=sys.stderr)
        sys.exit(1)
