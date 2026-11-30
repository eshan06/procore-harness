"""Client Credentials (DMSA) token provider for the Procore Developer Sandbox.

The token lives only in memory: it is never logged, never written to disk, and never shown in a
repr or an error message.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable

import httpx

from procore_harness.config import Settings

TOKEN_PATH = "/oauth/token"
# Procore access tokens last 5,400 seconds; refresh this long before they expire.
DEFAULT_REFRESH_MARGIN_SECONDS = 300.0
_OAUTH_ERROR_CODE = re.compile(r"[a-z_]{1,64}")


class AuthError(RuntimeError):
    """The token request failed. The message never contains the client secret or a token."""


class TokenProvider:
    """Requests a Client Credentials token, caches it in memory, and refreshes it before expiry.

    `clock` returns seconds on a monotonic scale; tests inject a fake one so nothing sleeps.
    """

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client,
        *,
        clock: Callable[[], float] = time.monotonic,
        refresh_margin_seconds: float = DEFAULT_REFRESH_MARGIN_SECONDS,
    ) -> None:
        self._settings = settings
        self._http = http
        self._clock = clock
        self._margin = refresh_margin_seconds
        self._lock = threading.Lock()
        self._token: str | None = None
        self._refresh_at = 0.0

    def __repr__(self) -> str:
        return f"{type(self).__name__}(cached={self._token is not None})"

    def token(self) -> str:
        """Return a valid access token, fetching a new one if none is cached or it is stale."""
        with self._lock:
            if self._token is None or self._clock() >= self._refresh_at:
                self._token, self._refresh_at = self._fetch()
            return self._token

    def _fetch(self) -> tuple[str, float]:
        try:
            response = self._http.post(
                self._settings.auth_base + TOKEN_PATH,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._settings.client_id,
                    "client_secret": self._settings.client_secret,
                },
                headers={"Accept": "application/json"},
                follow_redirects=False,  # a 307 would re-post the client secret to a new host
            )
        except httpx.HTTPError as exc:
            # Only the exception type is kept, so nothing from the request can leak.
            raise AuthError(f"Token request failed: {type(exc).__name__}.") from None
        if response.status_code != 200:
            raise AuthError(
                f"Token request was rejected with HTTP {response.status_code}"
                f"{_oauth_error_suffix(response)}."
            )
        try:
            body = response.json()
            token = body["access_token"]
            expires_in = float(body["expires_in"])
        except (ValueError, KeyError, TypeError):
            raise AuthError("Token response was not the expected JSON.") from None
        if not isinstance(token, str) or not token or not expires_in > 0:
            raise AuthError("Token response was not the expected JSON.")
        # Never refresh later than halfway through a short-lived token.
        refresh_after = expires_in - min(self._margin, expires_in / 2)
        return token, self._clock() + refresh_after


def _oauth_error_suffix(response: httpx.Response) -> str:
    """Return ' (error: invalid_client)' when the body has a plain OAuth error code, else ''."""
    try:
        code = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        return ""
    if isinstance(code, str) and _OAUTH_ERROR_CODE.fullmatch(code):
        return f" (error: {code})"
    return ""
