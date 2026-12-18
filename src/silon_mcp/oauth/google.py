"""Google sign-in: authorization URL, code exchange and ID token verification.

Every request to Google goes through ``httpx.AsyncClient`` with an explicit timeout.
``GoogleAuthError`` messages are fixed strings: they never carry Google's response body,
tokens or codes, so they are safe to log.
"""

from __future__ import annotations

import hmac
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint, not a secret
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

_JWKS_CACHE_SECONDS = 300


class GoogleAuthError(Exception):
    """Sign-in with Google failed. ``str(error)`` is a short, fixed reason code."""


class GoogleClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        timeout: float,
        *,
        auth_url: str = GOOGLE_AUTH_URL,
        token_url: str = GOOGLE_TOKEN_URL,
        jwks_url: str = GOOGLE_JWKS_URL,
        issuers: Sequence[str] = GOOGLE_ISSUERS,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._timeout = timeout
        self._auth_url = auth_url
        self._token_url = token_url
        self._jwks_url = jwks_url
        self._issuers = list(issuers)
        self._transport = transport
        self._clock = clock
        self._jwks: dict[str, dict[str, Any]] = {}
        self._jwks_fetched_at: float | None = None

    def __repr__(self) -> str:  # keep the client secret out of any accidental repr
        return f"GoogleClient(client_id={self._client_id!r})"

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self._timeout, transport=self._transport)

    def build_authorize_url(
        self, state: str, nonce: str, redirect_uri: str, *, hd_hint: str | None = None
    ) -> str:
        """Return Google's consent URL. ``hd_hint`` only preselects an account in the UI."""
        params = {
            "client_id": self._client_id,
            "response_type": "code",
            "scope": "openid email",
            "redirect_uri": redirect_uri,
            "state": state,
            "nonce": nonce,
            "prompt": "select_account",
        }
        if hd_hint:
            params["hd"] = hd_hint
        return f"{self._auth_url}?{urlencode(params)}"

    async def exchange_code(self, code: str, redirect_uri: str) -> str:
        """Exchange Google's authorization code and return only the ID token."""
        data = {
            "code": code,
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        try:
            async with self._http() as http:
                response = await http.post(self._token_url, data=data)
        except httpx.TimeoutException:
            raise GoogleAuthError("token_timeout") from None
        except httpx.HTTPError:
            raise GoogleAuthError("token_request_failed") from None
        if response.status_code != 200:
            raise GoogleAuthError("token_rejected")
        try:
            id_token = response.json().get("id_token")
        except ValueError:
            raise GoogleAuthError("token_response_invalid") from None
        if not isinstance(id_token, str) or not id_token:
            raise GoogleAuthError("token_response_invalid")
        return id_token

    async def verify_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        """Verify signature, issuer, audience, expiry and nonce; return the claims."""
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
        except jwt.PyJWTError:
            raise GoogleAuthError("id_token_malformed") from None
        if not isinstance(kid, str):
            raise GoogleAuthError("id_token_malformed")
        jwk = await self._signing_key(kid)
        try:
            key = jwt.PyJWK(jwk).key
            claims = jwt.decode(
                id_token,
                key,
                algorithms=["RS256"],
                audience=self._client_id,
                issuer=self._issuers,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError:
            raise GoogleAuthError("id_token_invalid") from None
        claimed_nonce = claims.get("nonce")
        if not isinstance(claimed_nonce, str) or not hmac.compare_digest(claimed_nonce, nonce):
            raise GoogleAuthError("id_token_nonce_mismatch")
        return claims

    async def _signing_key(self, kid: str) -> dict[str, Any]:
        fresh = (
            self._jwks_fetched_at is not None
            and self._clock() - self._jwks_fetched_at < _JWKS_CACHE_SECONDS
        )
        if not fresh or kid not in self._jwks:
            await self._refresh_jwks()
        try:
            return self._jwks[kid]
        except KeyError:
            raise GoogleAuthError("id_token_unknown_key") from None

    async def _refresh_jwks(self) -> None:
        try:
            async with self._http() as http:
                response = await http.get(self._jwks_url)
        except httpx.TimeoutException:
            raise GoogleAuthError("jwks_timeout") from None
        except httpx.HTTPError:
            raise GoogleAuthError("jwks_request_failed") from None
        if response.status_code != 200:
            raise GoogleAuthError("jwks_rejected")
        try:
            keys = response.json().get("keys")
        except ValueError:
            raise GoogleAuthError("jwks_invalid") from None
        if not isinstance(keys, list):
            raise GoogleAuthError("jwks_invalid")
        self._jwks = {k["kid"]: k for k in keys if isinstance(k, dict) and "kid" in k}
        self._jwks_fetched_at = self._clock()
