"""Settings loaded from the environment, locked to the Procore Developer Sandbox."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_API_BASE = "https://sandbox.procore.com"
DEFAULT_AUTH_BASE = "https://login-sandbox.procore.com"
ALLOWED_API_HOST = "sandbox.procore.com"
ALLOWED_AUTH_HOST = "login-sandbox.procore.com"


class ConfigError(ValueError):
    """The environment is missing a value or points outside the sandbox."""


def _require(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is required but missing or empty.")
    return value


def _check_sandbox_url(name: str, value: str, allowed_host: str) -> str:
    """Return the URL if it is https on exactly the allowed host, else raise."""
    problem = f"{name} must be an https URL on host {allowed_host} (Procore Developer Sandbox only)"
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ConfigError(f"{problem}; the value is not a valid URL.") from None
    if parts.scheme != "https":
        raise ConfigError(f"{problem}; the scheme must be https.")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise ConfigError(f"{problem}; credentials in the URL are not allowed.")
    if parts.hostname != allowed_host or parts.netloc != allowed_host:
        raise ConfigError(f"{problem}; got host {parts.hostname or '(none)'}.")
    if port is not None:
        raise ConfigError(f"{problem}; a port is not allowed.")
    return value.rstrip("/")


@dataclass(frozen=True)
class Settings:
    """Immutable harness settings. Secrets are hidden from repr."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    company_id: str
    project_id: str
    api_base: str
    auth_base: str
    model: str


def load_settings(
    env: Mapping[str, str] | None = None,
    env_file: Path | None = None,
    *,
    project_id: str | None = None,
) -> Settings:
    """Build Settings from an explicit mapping, or from os.environ plus an optional .env file.

    Values already in the process environment win over the .env file.
    Pass `env` to skip both the process environment and any .env file.
    A `project_id` given here (the --project-id flag) replaces PROCORE_PROJECT_ID, which is then
    not required.
    """
    if env is None:
        file_values = {k: v for k, v in dotenv_values(env_file or ".env").items() if v is not None}
        env = {**file_values, **os.environ}
    return Settings(
        client_id=_require(env, "PROCORE_CLIENT_ID"),
        client_secret=_require(env, "PROCORE_CLIENT_SECRET"),
        company_id=_require(env, "PROCORE_COMPANY_ID"),
        project_id=project_id if project_id is not None else _require(env, "PROCORE_PROJECT_ID"),
        api_base=_check_sandbox_url(
            "PROCORE_API_BASE", _require(env, "PROCORE_API_BASE"), ALLOWED_API_HOST
        ),
        auth_base=_check_sandbox_url(
            "PROCORE_AUTH_BASE", _require(env, "PROCORE_AUTH_BASE"), ALLOWED_AUTH_HOST
        ),
        model=env.get("PROCORE_HARNESS_MODEL", "").strip() or DEFAULT_MODEL,
    )
