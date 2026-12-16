"""
Shared HTTP transport for every api_fetch module.

One place for retry, backoff and error capture, so each fetch module only
describes *what* it asks for and how to read the answer.

Differences from roster_stats.fetch_with_retry (the code this replaces):
  - Returns a FetchResult on every path, never a bare None, so the caller
    always knows *why* a fetch failed (status code, response body, attempts).
  - Keeps the response body on errors. requests' raise_for_status() drops it,
    which is why outside-service errors never reach the logs today.
  - Never puts query parameters, headers or request bodies in log lines or
    results, so API keys and email addresses cannot leak into logs.

Convention for every module: `result.data` holds the parsed answer when
`result.ok` is True, and is None when the fetch failed. An empty answer is
[] or {}, never None, so "the source said nothing" and "we couldn't reach the
source" can always be told apart.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional, Sequence
from urllib.parse import urlsplit

import requests

import settings

DEFAULT_TIMEOUT = settings.HTTP_TIMEOUT_SECONDS
DEFAULT_MAX_RETRIES = settings.HTTP_MAX_RETRIES
DEFAULT_BASE_DELAY = settings.HTTP_BASE_DELAY_SECONDS
MAX_BODY_CHARS = 2000         # cap on the error body kept, so a full HTML page isn't stored

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
}


@dataclass
class FetchResult:
    """Outcome of one fetch. `ok` is True only when the call succeeded and,
    where the module checks it, the answer had the expected shape."""
    ok: bool
    service: str
    endpoint: str                       # scheme + host + path only, no query string
    status_code: Optional[int] = None
    attempts: int = 0
    response: Optional[requests.Response] = None
    data: Any = None                    # parsed answer, set by the module
    error: Optional[str] = None         # short reason: "HTTP 503", "timeout", "bad JSON", ...
    error_body: Optional[str] = None    # first MAX_BODY_CHARS of the error response
    meta: dict = field(default_factory=dict)  # module extras: request_id, usage, stale_data
    fetched_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    @property
    def text(self) -> Optional[str]:
        return self.response.text if self.response is not None else None

    @property
    def headers(self) -> dict:
        return dict(self.response.headers) if self.response is not None else {}

    def json(self) -> Any:
        """Decoded JSON body. Raises ValueError if the body is not valid JSON."""
        if self.response is None:
            raise ValueError(f"{self.endpoint}: no response ({self.error})")
        return self.response.json()

    def fail(self, reason: str) -> "FetchResult":
        """Mark a fetch that got a response but an unusable answer
        (bad JSON, wrong shape, stale date) as failed, keeping the body."""
        self.ok = False
        self.data = None
        self.error = reason
        if self.error_body is None and self.response is not None:
            self.error_body = self.response.text[:MAX_BODY_CHARS]
        print(f"  {self.endpoint}: {reason}")
        return self

    def error_record(self) -> dict:
        """Row for the planned api_errors table (see the schema draft)."""
        return {
            "service": self.service,
            "endpoint": self.endpoint,
            "status_code": self.status_code,
            "response_body": self.error_body,
            "attempt": self.attempts,
            "occurred_at": self.fetched_at,
            "error": self.error,
        }


def _endpoint(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _delay(attempt: int, base_delay: float, retry_delays: Optional[Sequence[float]],
           response: Optional[requests.Response]) -> float:
    if retry_delays:
        delay = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
    else:
        delay = base_delay * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
    retry_after = response.headers.get("retry-after") if response is not None else None
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except ValueError:
            pass
    return delay


def request(
    method: str,
    url: str,
    *,
    service: str,
    params: Optional[dict] = None,
    headers: Optional[dict] = None,
    json_body: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
    base_delay: float = DEFAULT_BASE_DELAY,
    retry_delays: Optional[Sequence[float]] = None,
    label: Optional[str] = None,
    session: Optional[requests.Session] = None,
) -> FetchResult:
    """HTTP call with retry on connection errors, timeouts, HTTP 429 and 5xx.
    Any other 4xx is treated as permanent and returned at once.

    For calls that must not repeat (sending an email), pass max_retries=1."""
    endpoint = _endpoint(url)
    tag = label or endpoint
    http = session or requests
    merged_headers = {**DEFAULT_HEADERS, **(headers or {})}

    for attempt in range(1, max_retries + 1):
        r = None
        try:
            r = http.request(method, url, params=params, headers=merged_headers,
                             json=json_body, timeout=timeout)
        except requests.Timeout:
            reason = "timeout"
        except requests.ConnectionError as e:
            reason = f"connection error: {type(e).__name__}"
        except requests.RequestException as e:
            # Malformed request and similar - retrying won't help.
            print(f"  {tag}: request error {type(e).__name__} - giving up")
            return FetchResult(False, service, endpoint, attempts=attempt,
                               error=f"request error: {type(e).__name__}")

        if r is not None and r.ok:
            return FetchResult(True, service, endpoint, r.status_code, attempt, r)

        if r is not None:
            reason = f"HTTP {r.status_code}"
            transient = r.status_code == 429 or r.status_code >= 500
        else:
            transient = True

        if not transient or attempt == max_retries:
            print(f"  {tag}: {reason} after {attempt} attempt(s) - giving up")
            return FetchResult(
                False, service, endpoint,
                status_code=r.status_code if r is not None else None,
                attempts=attempt,
                response=r,
                error=reason,
                error_body=(r.text[:MAX_BODY_CHARS] if r is not None else None),
            )

        delay = _delay(attempt, base_delay, retry_delays, r)
        print(f"  {tag}: {reason} on attempt {attempt} - retrying in {delay:.1f}s")
        time.sleep(delay)

    raise AssertionError("unreachable")  # loop always returns


def get(url: str, **kwargs) -> FetchResult:
    return request("GET", url, **kwargs)


def post(url: str, **kwargs) -> FetchResult:
    return request("POST", url, **kwargs)


def get_json(url: str, **kwargs) -> FetchResult:
    """GET and decode JSON into result.data. A body that isn't valid JSON
    marks the result failed (roster_stats.fetch_json_with_retry crashes on it)."""
    result = get(url, **kwargs)
    if result.ok:
        try:
            result.data = result.json()
        except ValueError:
            result.fail("bad JSON in response")
    return result
