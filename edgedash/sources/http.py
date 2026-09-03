"""
edgedash/sources/http.py

THE ONLY place in the project that performs HTTP requests (steering rule 11).
All sources call get_json() — timeout, retry, and User-Agent apply everywhere.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import requests


_USER_AGENT = (
    "EdgeDash/1.0 (autonomous career intelligence agent; "
    "github.com/your-handle/edgedash)"
)
_DEFAULT_TIMEOUT = 10       # seconds
_MAX_RETRIES = 2
_BACKOFF_BASE = 1.5         # seconds; retry 1 waits 1.5s, retry 2 waits 3s


class SourceError(Exception):
    """Raised when a source fetch fails after all retries."""


def get_json(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = _DEFAULT_TIMEOUT,
) -> Any:
    """
    Fetch a URL and return the parsed JSON body.

    Retries up to _MAX_RETRIES times with exponential backoff.
    Raises SourceError on final failure — never returns None silently.
    """
    merged_headers = {"User-Agent": _USER_AGENT}
    if headers:
        merged_headers.update(headers)

    last_exc: Exception = RuntimeError("no attempts made")

    for attempt in range(_MAX_RETRIES + 1):
        try:
            response = requests.get(
                url,
                params=params,
                headers=merged_headers,
                timeout=timeout,
            )
            response.raise_for_status()
            return response.json()

        except requests.exceptions.HTTPError as exc:
            # 429 — back off longer; other 4xx are not worth retrying
            if exc.response is not None and exc.response.status_code == 429:
                last_exc = exc
            elif exc.response is not None and exc.response.status_code < 500:
                raise SourceError(f"HTTP {exc.response.status_code} from {url}") from exc
            else:
                last_exc = exc

        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            last_exc = exc

        if attempt < _MAX_RETRIES:
            wait = _BACKOFF_BASE * (2 ** attempt)
            time.sleep(wait)

    raise SourceError(
        f"Failed to fetch {url} after {_MAX_RETRIES + 1} attempts: {last_exc}"
    ) from last_exc
