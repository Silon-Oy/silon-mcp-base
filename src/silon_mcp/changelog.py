"""Change log: a row for every call of a writing tool, saved before the write is made.

The tool router (``tools.ToolRouter``) writes the row for every tool marked ``writes=True``:

1. a row in state ``pending`` is committed in its own transaction, holding who called which
   tool with which arguments, and only then
2. the tool runs once — a write is never retried, because a lost answer may hide a write
   that went through — and
3. the outcome is recorded: ``succeeded``, ``failed`` (the tool refused before changing
   anything) or ``unknown`` (an error or a timeout that may hide a write).

If the row cannot be saved, the tool does not run. A tool that can read the old values of
what it changes stores them on the row with ``ChangeRecord.set_old_values`` before the
change, so the change can be undone by hand.

The rows live only in this database, never in the application log or an error message.
Binary-looking content (long strings) is stored as its length and digest.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from silon_mcp import db

logger = logging.getLogger("silon_mcp.changelog")

PENDING = "pending"
SUCCEEDED = "succeeded"
FAILED = "failed"
UNKNOWN = "unknown"
STATUSES = (PENDING, SUCCEEDED, FAILED, UNKNOWN)

# Strings at least this long are stored as their length and digest, not as data.
LONG_STRING = 4096

_SCHEMA = """
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    request_id TEXT,
    user_email TEXT NOT NULL,
    tool TEXT NOT NULL,
    arguments TEXT,
    old_values TEXT,
    status TEXT NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS changes_user ON changes (user_email, created_at);
CREATE INDEX IF NOT EXISTS changes_tool ON changes (tool, created_at);
"""


def _now() -> str:
    return datetime.now(tz=UTC).isoformat()


def summarize(value: Any) -> Any:
    """Replace long strings with their length and digest, recursively."""
    if isinstance(value, dict):
        return {key: summarize(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [summarize(item) for item in value]
    if isinstance(value, str) and len(value) >= LONG_STRING:
        return {
            "long_string": True,
            "length": len(value),
            "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
        }
    return value


def _dump(value: Any) -> str | None:
    return None if value is None else json.dumps(summarize(value), default=str, ensure_ascii=False)


class ChangeLog:
    """SQLite storage of the change rows."""

    def __init__(self, path: Path) -> None:
        self._path = path
        db.initialize(path, _SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def begin(
        self, *, user_email: str, tool: str, arguments: Any, request_id: str | None
    ) -> ChangeRecord:
        """Save a row in state ``pending``; it is committed when this returns."""
        with db.transaction(self._path) as conn:
            cursor = conn.execute(
                "INSERT INTO changes (created_at, request_id, user_email, tool, arguments, status)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (_now(), request_id, user_email, tool, _dump(arguments), PENDING),
            )
            row_id = cursor.lastrowid
        assert row_id is not None  # noqa: S101 - INSERT always sets it
        return ChangeRecord(self, row_id)

    def set_old_values(self, row_id: int, old_values: Any) -> None:
        with db.transaction(self._path) as conn:
            conn.execute(
                "UPDATE changes SET old_values = ? WHERE id = ? AND status = ?",
                (_dump(old_values), row_id, PENDING),
            )

    def finish(self, row_id: int, status: str, *, error: str | None = None) -> None:
        if status not in STATUSES or status == PENDING:
            raise ValueError(f"not a final status: {status}")
        with db.transaction(self._path) as conn:
            conn.execute(
                "UPDATE changes SET status = ?, finished_at = ?, error = ? WHERE id = ?",
                (status, _now(), error, row_id),
            )

    def rows(self) -> list[dict[str, Any]]:
        """All rows, oldest first, JSON fields decoded."""
        with db.connect(self._path) as conn:
            rows = conn.execute("SELECT * FROM changes ORDER BY id").fetchall()
        result = []
        for row in rows:
            entry = dict(row)
            for key in ("arguments", "old_values"):
                if entry[key] is not None:
                    entry[key] = json.loads(entry[key])
            result.append(entry)
        return result


class ChangeRecord:
    """The change row of one running write call, handed to the tool in its context."""

    def __init__(self, log: ChangeLog, row_id: int) -> None:
        self._log = log
        self.id = row_id

    def set_old_values(self, old_values: Any) -> None:
        """Store what the write is about to replace; call before making the change."""
        self._log.set_old_values(self.id, old_values)

    def finish(self, status: str, *, error: str | None = None) -> None:
        """Record the outcome; a failure here must not undo or hide a write already made."""
        try:
            self._log.finish(self.id, status, error=error)
        except Exception as exc:
            logger.error(
                "changelog_finish_failed",
                extra={"change_id": self.id, "status": status, "reason": type(exc).__name__},
            )
