"""Settings of the shared base, read from environment variables.

``load_settings`` reads and checks every variable the base uses and raises ``ConfigError``
naming the first invalid one, never its value. A connector reads its own variables
separately and passes both to ``app.create_app``.

Sign-in is required: the server never starts without ``PUBLIC_URL``, ``GOOGLE_CLIENT_ID``,
``GOOGLE_CLIENT_SECRET``, ``ALLOWED_REDIRECT_URIS`` and at least one of ``ALLOWED_EMAILS``
and ``ALLOWED_DOMAINS``.

======================== ==========================================================
Variable                 Meaning
======================== ==========================================================
PUBLIC_URL               Public base URL (https; http only on a loopback host)
GOOGLE_CLIENT_ID         OAuth client of the Google sign-in (Web application)
GOOGLE_CLIENT_SECRET     Secret of the same client
ALLOWED_EMAILS           Email addresses that may sign in, comma separated
ALLOWED_DOMAINS          Google Workspace domains whose users may sign in
ALLOWED_REDIRECT_URIS    Redirect URIs an OAuth client may register (Claude's)
PERMISSIONS_FILE         Tool groups per user (TOML); empty: every group to everyone
DATA_DIR                 Directory of the SQLite databases (default ``data``)
GOOGLE_TIMEOUT_SECONDS   Time limit of one call to Google (default 10)
TOOL_TIMEOUT_SECONDS     Time limit of one tool call (default 60)
RATE_LIMIT_PER_MINUTE    Tool calls one user may make per minute (default 60)
HOST, PORT               Listening address (default 127.0.0.1:8000)
LOG_LEVEL                DEBUG, INFO, WARNING, ERROR or CRITICAL (default INFO)
======================== ==========================================================
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit


class ConfigError(Exception):
    """The environment does not describe a valid configuration.

    The message names the offending variable but never includes its value, because values
    may be secrets.
    """


@dataclass(frozen=True)
class Settings:
    public_url: str = ""
    google_client_id: str = ""
    google_client_secret: str = field(default="", repr=False)
    # Lower case. A user is let in by an address in allowed_emails or by a signed Workspace
    # domain in allowed_domains (oauth.access).
    allowed_emails: tuple[str, ...] = ()
    allowed_domains: tuple[str, ...] = ()
    allowed_redirect_uris: tuple[str, ...] = ()
    permissions_file: str = ""
    data_dir: str = "data"
    google_timeout_seconds: float = 10.0
    tool_timeout_seconds: float = 60.0
    rate_limit_per_minute: int = 60
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    @property
    def public_hostname(self) -> str:
        return urlsplit(self.public_url).hostname or ""


CLAUDE_REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
)

_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_GOOGLE_TIMEOUT_SECONDS = 120.0
MAX_TOOL_TIMEOUT_SECONDS = 600.0
MAX_RATE_LIMIT_PER_MINUTE = 10_000
MAX_PORT = 65535


def _required(environ: Mapping[str, str], name: str) -> str:
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"Missing required environment variable: {name}")
    return value


def _optional(environ: Mapping[str, str], name: str, default: str) -> str:
    return environ.get(name, "").strip() or default


def _number(
    environ: Mapping[str, str], name: str, default: float, minimum: float, maximum: float
) -> float:
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"Invalid environment variable: {name} must be a number") from None
    if not minimum <= value <= maximum:
        raise ConfigError(
            f"Invalid environment variable: {name} must be between {minimum:g} and {maximum:g}"
        )
    return value


def _integer(
    environ: Mapping[str, str], name: str, default: int, minimum: int, maximum: int
) -> int:
    value = _number(environ, name, default, minimum, maximum)
    if value != int(value):
        raise ConfigError(f"Invalid environment variable: {name} must be an integer")
    return int(value)


def _csv(environ: Mapping[str, str], name: str, *, lower: bool = False) -> tuple[str, ...]:
    items = (item.strip() for item in environ.get(name, "").split(","))
    return tuple(item.lower() if lower else item for item in items if item)


def _public_url(environ: Mapping[str, str], name: str) -> str:
    """Return the public base URL without a trailing slash.

    HTTPS is required except for loopback hosts used in local development.
    """
    value = _required(environ, name).rstrip("/")
    parts = urlsplit(value)
    secure = parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
    )
    if not parts.hostname or not secure or parts.query or parts.fragment:
        raise ConfigError(
            f"Invalid environment variable: {name} must be an https URL without query or fragment"
        )
    return value


def _emails(environ: Mapping[str, str], name: str) -> tuple[str, ...]:
    emails = _csv(environ, name, lower=True)
    for email in emails:
        local, _, host = email.rpartition("@")
        if not local or not host or "@" in local:
            raise ConfigError(f"Invalid environment variable: {name} must list email addresses")
    return emails


def _domains(environ: Mapping[str, str], name: str) -> tuple[str, ...]:
    domains = _csv(environ, name, lower=True)
    if any("@" in domain for domain in domains):
        raise ConfigError(f"Invalid environment variable: {name} must list domains without @")
    return domains


def _redirect_uris(environ: Mapping[str, str], name: str) -> tuple[str, ...]:
    uris = _csv(environ, name)
    if not uris:
        raise ConfigError(f"Missing required environment variable: {name}")
    for uri in uris:
        parts = urlsplit(uri)
        secure = parts.scheme == "https" or (
            parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
        )
        if not secure or not parts.hostname or parts.fragment:
            raise ConfigError(f"Invalid environment variable: {name} must list https URLs")
    return uris


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Build ``Settings`` from ``environ`` (defaults to ``os.environ``)."""
    env = os.environ if environ is None else environ
    defaults = Settings()
    allowed_emails = _emails(env, "ALLOWED_EMAILS")
    allowed_domains = _domains(env, "ALLOWED_DOMAINS")
    if not allowed_emails and not allowed_domains:
        raise ConfigError(
            "Missing required environment variable: ALLOWED_EMAILS or ALLOWED_DOMAINS"
        )
    log_level = _optional(env, "LOG_LEVEL", defaults.log_level).upper()
    if log_level not in _LOG_LEVELS:
        levels = ", ".join(sorted(_LOG_LEVELS))
        raise ConfigError(f"Invalid environment variable: LOG_LEVEL must be one of {levels}")
    return Settings(
        public_url=_public_url(env, "PUBLIC_URL"),
        google_client_id=_required(env, "GOOGLE_CLIENT_ID"),
        google_client_secret=_required(env, "GOOGLE_CLIENT_SECRET"),
        allowed_emails=allowed_emails,
        allowed_domains=allowed_domains,
        allowed_redirect_uris=_redirect_uris(env, "ALLOWED_REDIRECT_URIS"),
        permissions_file=_optional(env, "PERMISSIONS_FILE", ""),
        data_dir=_optional(env, "DATA_DIR", defaults.data_dir),
        google_timeout_seconds=_number(
            env,
            "GOOGLE_TIMEOUT_SECONDS",
            defaults.google_timeout_seconds,
            1.0,
            MAX_GOOGLE_TIMEOUT_SECONDS,
        ),
        tool_timeout_seconds=_number(
            env,
            "TOOL_TIMEOUT_SECONDS",
            defaults.tool_timeout_seconds,
            1.0,
            MAX_TOOL_TIMEOUT_SECONDS,
        ),
        rate_limit_per_minute=_integer(
            env,
            "RATE_LIMIT_PER_MINUTE",
            defaults.rate_limit_per_minute,
            1,
            MAX_RATE_LIMIT_PER_MINUTE,
        ),
        host=_optional(env, "HOST", defaults.host),
        port=_integer(env, "PORT", defaults.port, 1, MAX_PORT),
        log_level=log_level,
    )
