"""SQLite storage for OAuth clients, pending logins, authorization codes and tokens.

Codes, tokens and Google ``state`` values are stored only as SHA-256 digests, so a copy of
the database file does not hand out working credentials.

Connections and transactions come from ``silon_mcp.db``.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from silon_mcp import db
from silon_mcp.db import digest

ACCESS_TTL = 3600
REFRESH_TTL = 30 * 86400
AUTH_CODE_TTL = 300
PENDING_TTL = 600

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id TEXT PRIMARY KEY,
    info_json TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_authorizations (
    state_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    redirect_uri_explicit INTEGER NOT NULL,
    code_challenge TEXT NOT NULL,
    scopes TEXT NOT NULL,
    resource TEXT,
    client_state TEXT,
    nonce TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT NOT NULL,
    scopes TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    redirect_uri_explicit INTEGER NOT NULL,
    resource TEXT,
    expires_at REAL NOT NULL,
    consumed_at REAL
);
CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT NOT NULL,
    scopes TEXT NOT NULL,
    resource TEXT,
    refresh_hash TEXT,
    expires_at INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS access_tokens_refresh ON access_tokens (refresh_hash);
CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    email TEXT NOT NULL,
    scopes TEXT NOT NULL,
    resource TEXT,
    expires_at INTEGER NOT NULL,
    consumed_at REAL,
    revoked INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass(frozen=True)
class PendingAuthorization:
    client_id: str
    redirect_uri: str
    redirect_uri_explicit: bool
    code_challenge: str
    scopes: list[str]
    resource: str | None
    client_state: str | None
    nonce: str


@dataclass(frozen=True)
class Grant:
    """Who a code or token was issued to, and for what."""

    client_id: str
    subject: str
    email: str
    scopes: list[str]
    resource: str | None


@dataclass(frozen=True)
class StoredAuthCode:
    grant: Grant
    code_challenge: str
    redirect_uri: str
    redirect_uri_explicit: bool
    expires_at: float


@dataclass(frozen=True)
class StoredToken:
    grant: Grant
    expires_at: int


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    refresh_token: str
    access_expires_at: int


class TokenStore:
    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        db.initialize(path, _SCHEMA)

    def now(self) -> float:
        return self._clock()

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return db.connect(self._path)

    def _transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        return db.transaction(self._path)

    # Clients -----------------------------------------------------------------------------

    def save_client(self, client_id: str, info_json: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO clients (client_id, info_json, created_at)"
                " VALUES (?, ?, ?)",
                (client_id, info_json, self.now()),
            )

    def get_client(self, client_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT info_json FROM clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        return row["info_json"] if row else None

    # Pending Google logins ---------------------------------------------------------------

    def save_pending(self, state: str, pending: PendingAuthorization) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM pending_authorizations WHERE expires_at < ?", (self.now(),))
            conn.execute(
                "INSERT INTO pending_authorizations (state_hash, client_id, redirect_uri,"
                " redirect_uri_explicit, code_challenge, scopes, resource, client_state, nonce,"
                " expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(state),
                    pending.client_id,
                    pending.redirect_uri,
                    int(pending.redirect_uri_explicit),
                    pending.code_challenge,
                    json.dumps(pending.scopes),
                    pending.resource,
                    pending.client_state,
                    pending.nonce,
                    self.now() + PENDING_TTL,
                ),
            )

    def pop_pending(self, state: str) -> PendingAuthorization | None:
        """Remove and return the pending login for ``state``; each state works once."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM pending_authorizations WHERE state_hash = ?", (digest(state),)
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "DELETE FROM pending_authorizations WHERE state_hash = ?", (row["state_hash"],)
            )
        if row["expires_at"] < self.now():
            return None
        return PendingAuthorization(
            client_id=row["client_id"],
            redirect_uri=row["redirect_uri"],
            redirect_uri_explicit=bool(row["redirect_uri_explicit"]),
            code_challenge=row["code_challenge"],
            scopes=json.loads(row["scopes"]),
            resource=row["resource"],
            client_state=row["client_state"],
            nonce=row["nonce"],
        )

    # Authorization codes -----------------------------------------------------------------

    def save_auth_code(
        self, code: str, pending: PendingAuthorization, subject: str, email: str
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO auth_codes (code_hash, client_id, subject, email, scopes,"
                " code_challenge, redirect_uri, redirect_uri_explicit, resource, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(code),
                    pending.client_id,
                    subject,
                    email,
                    json.dumps(pending.scopes),
                    pending.code_challenge,
                    pending.redirect_uri,
                    int(pending.redirect_uri_explicit),
                    pending.resource,
                    self.now() + AUTH_CODE_TTL,
                ),
            )

    def load_auth_code(self, code: str) -> StoredAuthCode | None:
        """Return an unconsumed code; expiry is checked by the caller (the SDK)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM auth_codes WHERE code_hash = ? AND consumed_at IS NULL",
                (digest(code),),
            ).fetchone()
        if row is None:
            return None
        return StoredAuthCode(
            grant=_grant(row),
            code_challenge=row["code_challenge"],
            redirect_uri=row["redirect_uri"],
            redirect_uri_explicit=bool(row["redirect_uri_explicit"]),
            expires_at=row["expires_at"],
        )

    def consume_auth_code_and_issue(self, code: str) -> IssuedTokens | None:
        """Mark the code used and issue a token pair in one transaction.

        Returns ``None`` when the code is unknown, expired or already used, in which case
        nothing is written.
        """
        now = self.now()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM auth_codes WHERE code_hash = ?", (digest(code),)
            ).fetchone()
            if row is None:
                return None
            claimed = conn.execute(
                "UPDATE auth_codes SET consumed_at = ?"
                " WHERE code_hash = ? AND consumed_at IS NULL AND expires_at >= ?",
                (now, row["code_hash"], now),
            ).rowcount
            if claimed != 1:
                return None
            return _issue_pair(conn, _grant(row), now)

    # Tokens ------------------------------------------------------------------------------

    def load_access_token(self, token: str) -> StoredToken | None:
        """Return a valid access token: known, not revoked and not expired."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM access_tokens WHERE token_hash = ? AND revoked = 0",
                (digest(token),),
            ).fetchone()
        if row is None or row["expires_at"] <= self.now():
            return None
        return StoredToken(grant=_grant(row), expires_at=row["expires_at"])

    def load_refresh_token(self, token: str) -> StoredToken | None:
        """Return a usable refresh token: known, unused, not revoked and not expired."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM refresh_tokens"
                " WHERE token_hash = ? AND consumed_at IS NULL AND revoked = 0",
                (digest(token),),
            ).fetchone()
        if row is None or row["expires_at"] <= self.now():
            return None
        return StoredToken(grant=_grant(row), expires_at=row["expires_at"])

    def consume_refresh_and_issue(self, token: str, scopes: list[str]) -> IssuedTokens | None:
        """Use up a refresh token and issue a new pair in one transaction.

        The conditional update makes a second use of the same refresh token fail: only one
        caller can flip ``consumed_at``, and that caller alone gets new tokens. Access
        tokens issued from the old refresh token are revoked with it.

        The new refresh token keeps the expiry of the old one, so a refresh chain ends
        ``REFRESH_TTL`` after the Google sign-in that started it. The user then has to sign
        in again and pass ``AccessPolicy.is_allowed``, which a closed Workspace account cannot.
        """
        now = self.now()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM refresh_tokens WHERE token_hash = ?", (digest(token),)
            ).fetchone()
            if row is None:
                return None
            claimed = conn.execute(
                "UPDATE refresh_tokens SET consumed_at = ?"
                " WHERE token_hash = ? AND consumed_at IS NULL AND revoked = 0 AND expires_at > ?",
                (now, row["token_hash"], now),
            ).rowcount
            if claimed != 1:
                return None
            conn.execute(
                "UPDATE access_tokens SET revoked = 1 WHERE refresh_hash = ?", (row["token_hash"],)
            )
            old = _grant(row)
            grant = Grant(old.client_id, old.subject, old.email, scopes, old.resource)
            return _issue_pair(
                conn,
                grant,
                now,
                refresh_scopes=old.scopes,
                refresh_expires_at=row["expires_at"],
            )

    def revoke(self, token: str) -> None:
        """Revoke an access or refresh token together with its counterpart."""
        key = digest(token)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT refresh_hash FROM access_tokens WHERE token_hash = ?", (key,)
            ).fetchone()
            refresh_hash = row["refresh_hash"] if row else key
            conn.execute("UPDATE access_tokens SET revoked = 1 WHERE token_hash = ?", (key,))
            conn.execute(
                "UPDATE access_tokens SET revoked = 1 WHERE refresh_hash = ?", (refresh_hash,)
            )
            conn.execute(
                "UPDATE refresh_tokens SET revoked = 1 WHERE token_hash = ?", (refresh_hash,)
            )


def _grant(row: sqlite3.Row) -> Grant:
    return Grant(
        client_id=row["client_id"],
        subject=row["subject"],
        email=row["email"],
        scopes=json.loads(row["scopes"]),
        resource=row["resource"],
    )


def _new_secret() -> str:
    return secrets.token_urlsafe(32)


def _issue_pair(
    conn: sqlite3.Connection,
    grant: Grant,
    now: float,
    *,
    refresh_scopes: list[str] | None = None,
    refresh_expires_at: int | None = None,
) -> IssuedTokens:
    access, refresh = _new_secret(), _new_secret()
    access_expires_at = int(now) + ACCESS_TTL
    refresh_hash = digest(refresh)
    conn.execute(
        "INSERT INTO refresh_tokens (token_hash, client_id, subject, email, scopes, resource,"
        " expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            refresh_hash,
            grant.client_id,
            grant.subject,
            grant.email,
            json.dumps(grant.scopes if refresh_scopes is None else refresh_scopes),
            grant.resource,
            int(now) + REFRESH_TTL if refresh_expires_at is None else refresh_expires_at,
        ),
    )
    conn.execute(
        "INSERT INTO access_tokens (token_hash, client_id, subject, email, scopes, resource,"
        " refresh_hash, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            digest(access),
            grant.client_id,
            grant.subject,
            grant.email,
            json.dumps(grant.scopes),
            grant.resource,
            refresh_hash,
            access_expires_at,
        ),
    )
    return IssuedTokens(access, refresh, access_expires_at)
