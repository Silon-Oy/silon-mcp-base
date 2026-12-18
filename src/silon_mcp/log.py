"""JSON line logging without secrets or personal data.

Every log line is one JSON object with ``timestamp``, ``level``, ``logger`` and ``message``
fields, and the request id (``request_id``) of the HTTP request it was written in. Further
context goes into fields of its own through ``extra=``, never into the message. Four guards
keep secrets and personal data out of the log:

1. Only the fields in ``BASE_FIELDS`` and the connector's own ``extra_fields``
   (``configure_logging``) are copied from a record; any other field is dropped, so a field
   added later never leaks by default.
2. Every string written (message, fields, exception text) passes through ``redact()``, the
   single masking rule: registered secrets, 64-character hex digests (the form in which
   tokens are stored) and Finnish personal identity codes.
3. The loggers in ``QUIET_LOGGERS`` are held at WARNING whatever the level, because their
   INFO lines carry full request URLs, and a sign-in URL carries Google's code and the state.
4. Email addresses are never logged as such: ``hash_email`` turns one into a short, stable
   identifier for the ``user`` field.

The request id is set by ``app.RequestIdMiddleware`` for each HTTP request (from the
``X-Request-Id`` header when the caller sends a sane one) and read here from a context
variable, so every line of one request carries the same id without the caller passing it.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import IO

# Fields of the library's own events. ``user`` is always a ``hash_email`` value.
BASE_FIELDS: tuple[str, ...] = (
    "request_id",
    "user",
    "client_id",
    "reason",
    "grant",
    "domain",
    "expires_in",
    "tool",
    "group",
    "writes",
    "outcome",
    "duration_ms",
    "change_id",
    "status",
    "field",
)

QUIET_LOGGERS: tuple[str, ...] = ("httpx", "httpcore", "uvicorn.access")

REDACTED = "[REDACTED]"
HETU_REDACTED = "[HETU]"

# Shorter values are ignored so that common short strings are not masked everywhere.
_MIN_SECRET_LENGTH = 4
# Lookarounds instead of \b: \b fails after "_" or before a letter.
_DIGEST_PATTERN = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
# Finnish personal identity code: DDMMYY, century sign, individual number, check character.
# A UUID can contain the same shape, so the UUID alternative is matched first and kept.
_HETU_PATTERN = re.compile(
    r"(?P<uuid>(?<![0-9A-F])[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}"
    r"(?![0-9A-F]))"
    r"|(?P<hetu>(?<!\d)\d{6}[-+A-FU-Y]\d{3}[0-9A-Y])",
    re.IGNORECASE,
)
# Short enough not to look like a token digest (64 hex characters), which redact() masks.
_EMAIL_HASH_LENGTH = 16

_secrets: set[str] = set()

request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "silon_mcp_request_id", default=None
)


def hash_email(email: str) -> str:
    """Return a stable, non-reversible identifier for an email address.

    The address is trimmed and lower-cased first so that the same mailbox always maps to the
    same value. This is the only way an email address reaches the log.
    """
    normalized = email.strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:_EMAIL_HASH_LENGTH]


def register_secret(value: str | None) -> None:
    """Mask ``value`` in every log line written from now on."""
    if value and len(value) >= _MIN_SECRET_LENGTH:
        _secrets.add(value)


def clear_secrets() -> None:
    """Forget every registered secret (for tests)."""
    _secrets.clear()


def redact(text: str) -> str:
    """Return ``text`` with secrets, hex digests and personal identity codes masked.

    This is the only redaction rule; every string the formatter writes goes through it.
    """
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    text = _DIGEST_PATTERN.sub(REDACTED, text)
    return _HETU_PATTERN.sub(_mask_hetu, text)


def _mask_hetu(match: re.Match[str]) -> str:
    return match.group() if match.group("uuid") else HETU_REDACTED


def _clean(value: object) -> object:
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact(str(value))


class JsonFormatter(logging.Formatter):
    """Format a record as one JSON object on one line, copying only allowed fields."""

    def __init__(self, extra_fields: Iterable[str] = ()) -> None:
        super().__init__()
        self._fields = tuple(dict.fromkeys((*BASE_FIELDS, *extra_fields)))

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=UTC)
        entry: dict[str, object] = {
            "timestamp": timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        current = request_id.get()
        if current is not None:
            entry["request_id"] = current
        for name in self._fields:
            if name in record.__dict__:
                entry[name] = _clean(record.__dict__[name])
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            entry["error"] = f"{type(exc).__name__}: {redact(str(exc))}"
        return json.dumps(entry, ensure_ascii=False, default=str)


def configure_logging(
    level: str = "INFO",
    *,
    extra_fields: Iterable[str] = (),
    stream: IO[str] | None = None,
) -> None:
    """Send every log record to ``stream`` (default stderr) as JSON lines.

    ``extra_fields`` names the connector's own ``extra=`` fields that may be written. The
    loggers in ``QUIET_LOGGERS`` stay at WARNING whatever ``level`` says.
    """
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter(extra_fields))
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
