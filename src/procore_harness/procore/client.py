"""A thin Procore REST client: bearer auth, company header, pagination, and rate-limit retries.

The public surface is get, post, patch, and get_all. There is deliberately no delete, put, or
generic request method: the agent may only find, open, and close tickets.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable, Mapping
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from procore_harness.config import Settings
from procore_harness.procore.auth import TokenProvider

DEFAULT_MAX_RETRIES = 3
DEFAULT_MAX_WAIT_SECONDS = 900.0
DEFAULT_PER_PAGE = 100
DEFAULT_MAX_PAGES = 1000
_BACKOFF_BASE_SECONDS = 1.0
_BACKOFF_MAX_SECONDS = 60.0
_SERVER_WAIT_JITTER_SECONDS = 1.0
_ERROR_BODY_LIMIT = 300
_RETRY_STATUSES = frozenset({429, 503})


class ProcoreAPIError(RuntimeError):
    """Procore answered with a non-2xx status. The message holds no token or secret."""

    def __init__(self, message: str, *, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


class RetriesExhaustedError(ProcoreAPIError):
    """A 429 or 503 kept coming back, or the required wait was longer than we allow."""


class ProcoreClient:
    """Wraps an injected `httpx.Client`; tests pass one built on `httpx.MockTransport`.

    Redirects are never followed, whatever client is injected: a 3xx is an error. `notify`, when
    given, receives a one-line message before each rate-limit wait.

    Request bodies passed to `post` and `patch` may be sent more than once when a retry
    happens, so give `files` as bytes, not as a file object that a first send would consume.
    The caller owns the `httpx.Client` and closes it.
    """

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client,
        tokens: TokenProvider,
        *,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], float] = time.time,
        jitter: Callable[[], float] = random.random,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        self._settings = settings
        self._http = http
        self._tokens = tokens
        self._sleep = sleep
        self._now = now
        self._jitter = jitter
        self._max_retries = max_retries
        self._max_wait = max_wait_seconds
        self._notify = notify

    def __repr__(self) -> str:
        return f"{type(self).__name__}(api_base={self._settings.api_base!r})"

    def get(self, path: str, *, params: Mapping[str, Any] | None = None) -> httpx.Response:
        return self._send("GET", self._url(path), params=params)

    def post(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Any = None,
    ) -> httpx.Response:
        return self._send("POST", self._url(path), params=params, json=json, data=data, files=files)

    def patch(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Any = None,
    ) -> httpx.Response:
        return self._send(
            "PATCH", self._url(path), params=params, json=json, data=data, files=files
        )

    def get_all(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        per_page: int = DEFAULT_PER_PAGE,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> list[Any]:
        """GET a list endpoint and follow its pages to the end.

        Follows the `Link: rel="next"` header. If the response has no Link header at all but has
        a `Total` header, it walks `page` and `per_page` until `Total` items are covered.
        """
        items: list[Any] = []
        page = 1
        response = self._send(
            "GET", self._url(path), params={**(params or {}), "page": page, "per_page": per_page}
        )
        for fetched in range(1, max_pages + 1):
            batch = response.json()
            if not isinstance(batch, list):
                raise ProcoreAPIError(
                    f"Expected a JSON list from GET {path}.", status_code=response.status_code
                )
            items.extend(batch)
            next_link = response.links.get("next")
            has_more = next_link is not None or (
                "link" not in response.headers and _has_more_by_total(response, page, per_page)
            )
            if not has_more:
                return items
            if fetched == max_pages:
                break
            if next_link is not None:
                response = self._send("GET", self._checked_next_url(next_link.get("url", "")))
            else:
                page += 1
                response = self._send(
                    "GET",
                    self._url(path),
                    params={**(params or {}), "page": page, "per_page": per_page},
                )
        raise ProcoreAPIError(
            f"GET {path} was still paging after {max_pages} pages.",
            status_code=response.status_code,
        )

    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            raise ValueError("path must start with '/' and is joined to the sandbox api_base.")
        return self._settings.api_base + path

    def _checked_next_url(self, url: str) -> str:
        """Follow a Link URL only if it stays on the API base, so the token never leaves it."""
        if not url.startswith(self._settings.api_base + "/"):
            raise ProcoreAPIError("Pagination Link points outside the API base.", status_code=0)
        return url

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        data: Mapping[str, Any] | None = None,
        files: Any = None,
    ) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            response = self._http.request(
                method,
                url,
                params=params,
                json=json,
                data=data,
                files=files,
                follow_redirects=False,  # a redirect must never carry the request off the sandbox
                headers={
                    "Authorization": f"Bearer {self._tokens.token()}",
                    "Procore-Company-Id": self._settings.company_id,
                    "Accept": "application/json",
                },
            )
            if response.status_code not in _RETRY_STATUSES:
                break
            if attempt == self._max_retries:
                raise RetriesExhaustedError(
                    f"{method} {_path_of(url)} still returned HTTP {response.status_code} "
                    f"after {self._max_retries} retries.",
                    status_code=response.status_code,
                )
            delay = self._retry_delay(response, attempt)
            if delay > self._max_wait:
                raise RetriesExhaustedError(
                    f"{method} {_path_of(url)} returned HTTP {response.status_code} and asked "
                    f"for a {delay:.0f}s wait, over the {self._max_wait:.0f}s limit.",
                    status_code=response.status_code,
                )
            if self._notify is not None:
                self._notify(
                    f"Procore asked us to slow down (HTTP {response.status_code}); waiting "
                    f"{delay:.0f}s before retry {attempt + 1} of {self._max_retries}."
                )
            self._sleep(delay)
        if not response.is_success:
            raise ProcoreAPIError(
                f"{method} {_path_of(url)} failed with HTTP {response.status_code}: "
                f"{response.text[:_ERROR_BODY_LIMIT]}",
                status_code=response.status_code,
            )
        return response

    def _retry_delay(self, response: httpx.Response, attempt: int) -> float:
        """Seconds to wait before retrying: the server's instruction if valid, else backoff."""
        if response.status_code == 429:
            server_wait = self._seconds_until_reset(response.headers.get("X-Rate-Limit-Reset"))
        else:
            server_wait = self._retry_after_seconds(response.headers.get("Retry-After"))
        if server_wait is not None:
            return server_wait + self._jitter() * _SERVER_WAIT_JITTER_SECONDS
        backoff = min(_BACKOFF_BASE_SECONDS * float(2**attempt), _BACKOFF_MAX_SECONDS)
        return backoff * (1 + self._jitter() * 0.5)

    def _seconds_until_reset(self, value: str | None) -> float | None:
        """X-Rate-Limit-Reset is a Unix timestamp in seconds."""
        if value is None:
            return None
        try:
            reset = float(value)
        except ValueError:
            return None
        if not math.isfinite(reset):
            return None
        return max(0.0, reset - self._now())

    def _retry_after_seconds(self, value: str | None) -> float | None:
        """Retry-After is either a number of seconds or an HTTP date."""
        if value is None:
            return None
        try:
            seconds = float(value)
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            return float(max(0.0, when.timestamp() - self._now()))
        if not math.isfinite(seconds):
            return None
        return max(0.0, seconds)


def _has_more_by_total(response: httpx.Response, page: int, per_page: int) -> bool:
    try:
        total = int(response.headers["Total"])
    except (KeyError, ValueError):
        return False
    try:
        size = int(response.headers["Per-Page"])
    except (KeyError, ValueError):
        size = per_page
    return size > 0 and page * size < total


def _path_of(url: str) -> str:
    """The URL without its query string, for error messages."""
    return httpx.URL(url).path
