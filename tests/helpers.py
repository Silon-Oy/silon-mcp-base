"""Sign-in test helpers: settings, a fake Google, an OAuth flow driver and direct tokens.

No network is used; every value is invented and the domains are reserved example domains.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from silon_mcp.app import OAUTH_DB_NAME
from silon_mcp.config import CLAUDE_REDIRECT_URIS, Settings
from silon_mcp.oauth.google import GoogleClient
from silon_mcp.oauth.store import PendingAuthorization, TokenStore

PUBLIC_URL = "https://connector.example.com"
REDIRECT_URI = CLAUDE_REDIRECT_URIS[0]
ALLOWED_DOMAIN = "example.com"
DENIED_DOMAIN = "denied.example"
# A plain Google account let in by its address alone.
ALLOWED_EMAIL = "owner@personal.example"
GOOGLE_CLIENT_ID = "google-client-id"
GOOGLE_CLIENT_SECRET = "google-client-secret-value"
FAKE_AUTH = "https://google.fake/auth"
FAKE_TOKEN = "https://google.fake/token"
FAKE_JWKS = "https://google.fake/jwks"
FAKE_ISSUER = "https://accounts.google.com"
USER_EMAIL = f"user@{ALLOWED_DOMAIN}"
ACCEPT = "application/json, text/event-stream"
MCP_PROTOCOL_VERSION = "2025-06-18"


def settings(data_dir: Path, **overrides: Any) -> Settings:
    """Complete settings with the databases in ``data_dir``; public host, no permissions file."""
    values: dict[str, Any] = {
        "public_url": PUBLIC_URL,
        "google_client_id": GOOGLE_CLIENT_ID,
        "google_client_secret": GOOGLE_CLIENT_SECRET,
        "allowed_emails": (ALLOWED_EMAIL,),
        "allowed_domains": (ALLOWED_DOMAIN,),
        "allowed_redirect_uris": (REDIRECT_URI,),
        "data_dir": str(data_dir),
        "google_timeout_seconds": 3.0,
        "tool_timeout_seconds": 5.0,
        # Behind a reverse proxy the connector listens on the loopback address.
        "host": "127.0.0.1",
    }
    values.update(overrides)
    return replace(Settings(), **values)


def issue_access_token(data_dir: Path, email: str = USER_EMAIL) -> str:
    """Write a valid access token for ``email`` straight into the token store; return it.

    For tests of the MCP endpoint that are not about the sign-in flow.
    """
    store = TokenStore(Path(data_dir) / OAUTH_DB_NAME)
    code = secrets.token_urlsafe(16)
    pending = PendingAuthorization(
        client_id="test-client",
        redirect_uri=REDIRECT_URI,
        redirect_uri_explicit=True,
        code_challenge="unused",
        scopes=[],
        resource=None,
        client_state=None,
        nonce="unused",
    )
    store.save_auth_code(code, pending, subject="test-subject", email=email)
    issued = store.consume_auth_code_and_issue(code)
    assert issued is not None
    return issued.access_token


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def rpc(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    token: str,
    request_id: int = 1,
) -> httpx.Response:
    """POST one JSON-RPC request to ``/mcp`` with ``token``; return the HTTP response."""
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        headers={"accept": ACCEPT, "mcp-protocol-version": MCP_PROTOCOL_VERSION, **bearer(token)},
    )


@dataclass
class FakeGoogle:
    """Google's token and JWKS endpoints, served through ``httpx.MockTransport``."""

    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    kid: str = "fake-kid"
    codes: dict[str, str] = field(default_factory=dict)
    issued_values: list[str] = field(default_factory=list)
    timeouts: list[dict[str, Any]] = field(default_factory=list)
    timeout_next: bool = False

    def sign(self, claims: dict[str, Any]) -> str:
        now = int(time.time())
        payload = {"iss": FAKE_ISSUER, "aud": GOOGLE_CLIENT_ID, "iat": now, "exp": now + 3600}
        payload.update(claims)
        payload = {k: v for k, v in payload.items() if v is not None}
        return jwt.encode(payload, self.key, algorithm="RS256", headers={"kid": self.kid})

    def issue_code(self, claims: dict[str, Any]) -> str:
        """Simulate the user signing in at Google; return the code Google would send back."""
        code = "g-code-" + secrets.token_urlsafe(16)
        id_token = self.sign(claims)
        self.codes[code] = id_token
        self.issued_values += [code, id_token]
        return code

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update({"kid": self.kid, "alg": "RS256", "use": "sig"})
        return {"keys": [jwk]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.timeouts.append(request.extensions.get("timeout", {}))
        if self.timeout_next:
            raise httpx.ReadTimeout("simulated", request=request)
        url = str(request.url)
        if url == FAKE_JWKS:
            return httpx.Response(200, json=self.jwks())
        if url == FAKE_TOKEN:
            form = parse_qs(request.content.decode())
            id_token = self.codes.pop(form["code"][0], None)
            if id_token is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            access = "ya29.google-access-" + secrets.token_urlsafe(8)
            self.issued_values.append(access)
            return httpx.Response(200, json={"id_token": id_token, "access_token": access})
        return httpx.Response(404)

    def client(self, timeout: float = 3.0) -> GoogleClient:
        return GoogleClient(
            GOOGLE_CLIENT_ID,
            GOOGLE_CLIENT_SECRET,
            timeout,
            auth_url=FAKE_AUTH,
            token_url=FAKE_TOKEN,
            jwks_url=FAKE_JWKS,
            transport=httpx.MockTransport(self.handler),
        )


def user_claims(email: str = USER_EMAIL, **overrides: Any) -> dict[str, Any]:
    claims: dict[str, Any] = {
        "sub": "1234567890",
        "email": email,
        "email_verified": True,
        "hd": email.rsplit("@", 1)[1],
    }
    claims.update(overrides)
    return claims


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.decode().rstrip("=")


class OAuthFlow:
    """Drive the OAuth flow the way Claude and the user's browser would."""

    def __init__(self, client: TestClient, google: FakeGoogle) -> None:
        self.client = client
        self.google = google

    def register(self, redirect_uris: list[str] | None = None) -> dict[str, Any]:
        response = self.client.post(
            "/register",
            json={
                "redirect_uris": redirect_uris or [REDIRECT_URI],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "client_name": "test",
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    def start(self, client_id: str, **params: str) -> httpx.Response:
        verifier, challenge = pkce_pair()
        self.verifier = verifier
        query = {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "client-state-xyz",
        }
        query.update(params)
        return self.client.get("/authorize", params=query, follow_redirects=False)

    def google_redirect(self, client_id: str) -> dict[str, str]:
        response = self.start(client_id)
        assert response.status_code == 302, response.text
        location = response.headers["location"]
        assert location.startswith(FAKE_AUTH)
        return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}

    def callback(self, google_params: dict[str, str], claims: dict[str, Any], **extra: str):
        code = self.google.issue_code({**claims, "nonce": google_params["nonce"]})
        return self.client.get(
            "/oauth/google/callback",
            params={"state": google_params["state"], "code": code, **extra},
            follow_redirects=False,
        )

    def authorization_code(self, client_id: str, claims: dict[str, Any] | None = None) -> str:
        response = self.callback(self.google_redirect(client_id), claims or user_claims())
        assert response.status_code == 302, response.text
        location = urlsplit(response.headers["location"])
        assert f"{location.scheme}://{location.netloc}{location.path}" == REDIRECT_URI
        params = parse_qs(location.query)
        assert params["state"] == ["client-state-xyz"]
        return params["code"][0]

    def exchange(self, client_id: str, code: str) -> httpx.Response:
        return self.client.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": client_id,
                "code_verifier": self.verifier,
            },
        )

    def refresh(self, client_id: str, refresh_token: str) -> httpx.Response:
        return self.client.post(
            "/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
            },
        )

    def login(self, claims: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
        """Run the whole flow; return the client id and the token response."""
        client_id = self.register()["client_id"]
        code = self.authorization_code(client_id, claims)
        response = self.exchange(client_id, code)
        assert response.status_code == 200, response.text
        return client_id, response.json()
