"""SQLite helpers for the connector's local databases.

Every operation opens its own short-lived connection. The queries are a handful of indexed
lookups on a local file, so they run synchronously inside the event loop instead of being
moved to a worker thread; ``LOCK_TIMEOUT_SECONDS`` bounds how long a call waits for a lock.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_TIMEOUT_SECONDS = 5.0


def digest(value: str) -> str:
    """Return the storage key for a secret value (token, code or state)."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def initialize(path: Path, schema: str) -> None:
    """Create the database file and its tables if they do not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(schema)


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    """Open an autocommit connection with ``sqlite3.Row`` rows; always close it."""
    conn = sqlite3.connect(path, timeout=LOCK_TIMEOUT_SECONDS, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(path: Path) -> Iterator[sqlite3.Connection]:
    """Run the block in one write transaction; roll back on any exception."""
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
