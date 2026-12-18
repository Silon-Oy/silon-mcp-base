"""End-to-end sign-in tests against a fake Google; no network calls."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import TEST_TOOLS, seen
from helpers import (
    ALLOWED_DOMAIN,
    ALLOWED_EMAIL,
    DENIED_DOMAIN,
    FAKE_AUTH,
    GOOGLE_CLIENT_SECRET,
    PUBLIC_URL,
    REDIRECT_URI,
    FakeGoogle,
    OAuthFlow,
    bearer,
    rpc,
    settings,
    user_claims,
)
from starlette.testclient import TestClient

from silon_mcp.app import OAUTH_DB_NAME, create_app
from silon_mcp.log import hash_email
from silon_mcp.oauth.store import ACCESS_TTL, REFRESH_TTL


def _db(tmp_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(tmp_path / OAUTH_DB_NAME)


def _result(response: httpx.Response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _restart(tmp_path: Path, fake_google: FakeGoogle, **overrides) -> TestClient:
    app = create_app(
        settings(tmp_path, **overrides), TEST_TOOLS, name="test", google=fake_google.client()
    )
    return TestClient(app, base_url=PUBLIC_URL)


# Metadata and the 401 challenge -----------------------------------------------------------


def test_authorization_server_metadata(app_client):
    response = app_client.get("/.well-known/oauth-authorization-server")
    assert response.status_code == 200
    body = response.json()
    assert body["issuer"] == PUBLIC_URL
    assert body["authorization_endpoint"] == f"{PUBLIC_URL}/authorize"
    assert body["token_endpoint"] == f"{PUBLIC_URL}/token"
    assert body["registration_endpoint"] == f"{PUBLIC_URL}/register"
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert "refresh_token" in body["grant_types_supported"]


def test_protected_resource_metadata(app_client):
    response = app_client.get("/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    body = response.json()
    assert body["resource"] == f"{PUBLIC_URL}/mcp"
    assert body["authorization_servers"] == [PUBLIC_URL]


@pytest.mark.parametrize("headers", [{}, bearer("not-a-real-token")], ids=["none", "wrong"])
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_mcp_unauthorized_has_www_authenticate(app_client, headers, method):
    response = app_client.request(
        method,
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "echo"}},
    )
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert f'resource_metadata="{PUBLIC_URL}/.well-known/oauth-protected-resource/mcp"' in challenge
    assert seen == []


def test_health_stays_open(app_client):
    response = app_client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert set(response.json()) == {"status", "version"}


# Registration and PKCE --------------------------------------------------------------------


def test_register_rejects_unknown_redirect_uri(flow):
    response = flow.client.post(
        "/register",
        json={
            "redirect_uris": ["https://evil.example/callback"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


def test_register_rejects_mixed_redirect_uris(flow):
    response = flow.client.post(
        "/register",
        json={"redirect_uris": [REDIRECT_URI, "https://evil.example/cb"]},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


def test_authorize_rejects_unregistered_redirect_uri(flow):
    client_id = flow.register()["client_id"]
    response = flow.start(client_id, redirect_uri="https://evil.example/callback")
    assert response.status_code == 400
    assert "location" not in response.headers


@pytest.mark.parametrize("override", [{"code_challenge_method": "plain"}, {"code_challenge": None}])
def test_authorize_requires_pkce_s256(flow, override):
    client_id = flow.register()["client_id"]
    params = {k: v for k, v in override.items() if v is not None}
    if "code_challenge" in override:
        response = flow.client.get(
            "/authorize",
            params={"client_id": client_id, "response_type": "code", "redirect_uri": REDIRECT_URI},
            follow_redirects=False,
        )
    else:
        response = flow.start(client_id, **params)
    # The SDK reports the error back to the registered redirect URI, never to Google.
    location = response.headers.get("location", "")
    assert not location.startswith(FAKE_AUTH)
    assert response.status_code in (302, 400)
    if response.status_code == 302:
        assert parse_qs(urlsplit(location).query)["error"] == ["invalid_request"]


def test_wrong_pkce_verifier_is_rejected(flow):
    client_id = flow.register()["client_id"]
    code = flow.authorization_code(client_id)
    flow.verifier = "wrong-" + flow.verifier
    response = flow.exchange(client_id, code)
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


# Full flow --------------------------------------------------------------------------------


def test_pkce_flow_gives_a_token_that_lists_the_tools(flow):
    _, tokens = flow.login()
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == ACCESS_TTL
    assert tokens["refresh_token"]
    listed = _result(rpc(flow.client, "tools/list", token=tokens["access_token"]))
    assert {tool["name"] for tool in listed["tools"]} == {"echo", "store_value"}


def test_google_redirect_carries_nonce(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    assert params["scope"] == "openid email"
    assert params["nonce"]
    assert params["state"] != "client-state-xyz"
    assert params["redirect_uri"] == f"{PUBLIC_URL}/oauth/google/callback"


def test_code_reuse_twice_is_rejected(flow, tmp_path):
    client_id = flow.register()["client_id"]
    code = flow.authorization_code(client_id)
    assert flow.exchange(client_id, code).status_code == 200
    with _db(tmp_path) as conn:
        before = conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0]
    second = flow.exchange(client_id, code)
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"
    with _db(tmp_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0] == before


def test_callback_state_works_once(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    assert flow.callback(params, user_claims()).status_code == 302
    assert flow.callback(params, user_claims()).status_code == 400


def test_callback_unknown_state(flow):
    response = flow.client.get("/oauth/google/callback", params={"state": "nope", "code": "x"})
    assert response.status_code == 400


def test_google_error_returns_access_denied_to_client(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.client.get(
        "/oauth/google/callback",
        params={"state": params["state"], "error": "access_denied"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert query["error"] == ["access_denied"]
    assert query["state"] == ["client-state-xyz"]


# Access decision on the verified ID token -------------------------------------------------


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param(user_claims(f"user@{DENIED_DOMAIN}"), id="denied_domain"),
        pytest.param(user_claims(email_verified=False), id="email_verified_false"),
        pytest.param(user_claims(hd=None), id="hd_missing"),
        pytest.param(user_claims("user@gmail.com", hd=ALLOWED_DOMAIN), id="hd_email_mismatch"),
    ],
)
def test_login_denied(flow, claims):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.callback(params, claims)
    assert response.status_code == 403
    assert "location" not in response.headers


def test_request_hd_parameter_is_ignored(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.callback(params, user_claims(f"user@{DENIED_DOMAIN}"), hd=ALLOWED_DOMAIN)
    assert response.status_code == 403


def test_request_hd_parameter_does_not_deny_an_allowed_user(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.callback(params, user_claims(), hd=DENIED_DOMAIN)
    assert response.status_code == 302


def test_id_token_wrong_audience_is_rejected(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.callback(params, user_claims(aud="someone-elses-client"))
    assert response.status_code == 502


def test_id_token_wrong_nonce_is_rejected(flow, fake_google):
    params = flow.google_redirect(flow.register()["client_id"])
    code = fake_google.issue_code({**user_claims(), "nonce": "other"})
    response = flow.client.get(
        "/oauth/google/callback", params={"state": params["state"], "code": code}
    )
    assert response.status_code == 502


def test_id_token_bad_signature_is_rejected(flow, fake_google):
    params = flow.google_redirect(flow.register()["client_id"])
    forger = FakeGoogle()  # same kid, different key
    forged = forger.sign({**user_claims(), "nonce": params["nonce"]})
    fake_google.codes["forged"] = forged
    response = flow.client.get(
        "/oauth/google/callback", params={"state": params["state"], "code": "forged"}
    )
    assert response.status_code == 502


def test_id_token_expired_is_rejected(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.callback(params, user_claims(exp=1, iat=0))
    assert response.status_code == 502


# Timeouts on Google calls -----------------------------------------------------------------


def test_google_timeout_is_handled(flow, fake_google):
    params = flow.google_redirect(flow.register()["client_id"])
    fake_google.timeout_next = True
    response = flow.callback(params, user_claims())
    assert response.status_code == 502


def test_every_google_call_has_timeout(flow, fake_google):
    flow.login()
    assert len(fake_google.timeouts) >= 2  # token exchange and JWKS
    for timeout in fake_google.timeouts:
        assert timeout and all(value == 3.0 for value in timeout.values())


# Token lifetimes, expiry, refresh and revocation ------------------------------------------


def test_token_ttls(flow, tmp_path):
    flow.login()
    with _db(tmp_path) as conn:
        access_exp = conn.execute("SELECT expires_at FROM access_tokens").fetchone()[0]
        refresh_exp = conn.execute("SELECT expires_at FROM refresh_tokens").fetchone()[0]
    assert refresh_exp - access_exp == REFRESH_TTL - ACCESS_TTL


def test_expired_access_token_is_rejected(flow, tmp_path):
    _, tokens = flow.login()
    with _db(tmp_path) as conn:
        conn.execute("UPDATE access_tokens SET expires_at = 1")
    assert rpc(flow.client, "tools/list", token=tokens["access_token"]).status_code == 401


def test_expired_refresh_token_is_rejected(flow, tmp_path):
    client_id, tokens = flow.login()
    with _db(tmp_path) as conn:
        conn.execute("UPDATE refresh_tokens SET expires_at = 1")
    response = flow.refresh(client_id, tokens["refresh_token"])
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


def test_refresh_issues_new_token_pair(flow):
    client_id, tokens = flow.login()
    response = flow.refresh(client_id, tokens["refresh_token"])
    assert response.status_code == 200
    new = response.json()
    assert new["expires_in"] == ACCESS_TTL
    assert new["access_token"] != tokens["access_token"]
    assert new["refresh_token"] != tokens["refresh_token"]
    assert rpc(flow.client, "tools/list", token=new["access_token"]).status_code == 200
    # The access token issued with the consumed refresh token is retired with it.
    assert rpc(flow.client, "tools/list", token=tokens["access_token"]).status_code == 401


def test_refresh_reuse_twice_is_rejected(flow, tmp_path):
    client_id, tokens = flow.login()
    assert flow.refresh(client_id, tokens["refresh_token"]).status_code == 200
    with _db(tmp_path) as conn:
        before = conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0]
    second = flow.refresh(client_id, tokens["refresh_token"])
    assert second.status_code == 400
    assert second.json()["error"] == "invalid_grant"
    with _db(tmp_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM access_tokens").fetchone()[0] == before


def test_refresh_keeps_the_expiry_of_the_sign_in(flow, tmp_path):
    client_id, tokens = flow.login()
    with _db(tmp_path) as conn:
        first_exp = conn.execute("SELECT expires_at FROM refresh_tokens").fetchone()[0]
    new = flow.refresh(client_id, tokens["refresh_token"]).json()
    with _db(tmp_path) as conn:
        exps = {row[0] for row in conn.execute("SELECT expires_at FROM refresh_tokens")}
    # Rotation never extends the chain: a new Google sign-in is due REFRESH_TTL after the first.
    assert exps == {first_exp}
    assert new["refresh_token"] != tokens["refresh_token"]


def test_refresh_token_of_other_client_is_rejected(flow):
    _, tokens = flow.login()
    other_client = flow.register()["client_id"]
    response = flow.refresh(other_client, tokens["refresh_token"])
    assert response.status_code == 400


def test_revoked_token_is_rejected(flow):
    client_id, tokens = flow.login()
    response = flow.client.post(
        "/revoke",
        # The SDK's revocation request model requires the field even for public clients.
        data={"token": tokens["access_token"], "client_id": client_id, "client_secret": ""},
    )
    assert response.status_code == 200
    assert rpc(flow.client, "tools/list", token=tokens["access_token"]).status_code == 401
    assert flow.refresh(client_id, tokens["refresh_token"]).status_code == 400


# Persistence and digests ------------------------------------------------------------------


def test_no_plaintext_token_code_or_state_in_sqlite(flow, tmp_path):
    client_id = flow.register()["client_id"]
    google_params = flow.google_redirect(client_id)
    callback = flow.callback(google_params, user_claims())
    code = parse_qs(urlsplit(callback.headers["location"]).query)["code"][0]
    tokens = flow.exchange(client_id, code).json()
    refreshed = flow.refresh(client_id, tokens["refresh_token"]).json()
    # A pending login that never finished keeps its state in the database.
    pending = flow.google_redirect(client_id)
    raw = b"".join(path.read_bytes() for path in tmp_path.glob(f"{OAUTH_DB_NAME}*"))
    assert raw
    for value in (
        code,
        tokens["access_token"],
        tokens["refresh_token"],
        refreshed["access_token"],
        refreshed["refresh_token"],
        google_params["state"],
        pending["state"],
    ):
        assert value.encode() not in raw


def test_removed_user_loses_access_and_refresh(flow, tmp_path, fake_google):
    client_id, tokens = flow.login()
    with _restart(
        tmp_path, fake_google, allowed_domains=(DENIED_DOMAIN,), allowed_emails=()
    ) as client:
        assert rpc(client, "tools/list", token=tokens["access_token"]).status_code == 401
        response = OAuthFlow(client, fake_google).refresh(client_id, tokens["refresh_token"])
        assert response.status_code == 400
        assert response.json()["error"] == "invalid_grant"


def test_tokens_persist_across_restart(flow, tmp_path, fake_google):
    client_id, tokens = flow.login()
    with _restart(tmp_path, fake_google) as restarted:
        assert rpc(restarted, "tools/list", token=tokens["access_token"]).status_code == 200
        refreshed = OAuthFlow(restarted, fake_google).refresh(client_id, tokens["refresh_token"])
        assert refreshed.status_code == 200


# Allowlist by email address ----------------------------------------------------------------


def test_allowed_email_signs_in_without_workspace(flow):
    _, tokens = flow.login(user_claims(ALLOWED_EMAIL, hd=None))
    assert rpc(flow.client, "tools/list", token=tokens["access_token"]).status_code == 200


def test_unlisted_plain_account_is_denied(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    response = flow.callback(params, user_claims("other@personal.example", hd=None))
    assert response.status_code == 403


def test_google_hint_is_left_out_when_emails_are_allowed(flow):
    params = flow.google_redirect(flow.register()["client_id"])
    assert "hd" not in params


def test_google_hint_with_a_single_domain(tmp_path, fake_google):
    with _restart(tmp_path, fake_google, allowed_emails=()) as client:
        flow = OAuthFlow(client, fake_google)
        params = flow.google_redirect(flow.register()["client_id"])
    assert params["hd"] == ALLOWED_DOMAIN


# The signed-in user in the tool call and the log ------------------------------------------


def test_tool_call_receives_the_user_email(flow):
    email = f"Person.Name@{ALLOWED_DOMAIN}"
    _, tokens = flow.login(user_claims(email))
    seen.clear()
    result = _result(rpc(flow.client, "tools/call", {"name": "echo"}, token=tokens["access_token"]))
    assert result.get("isError") is not True
    assert [context.user_email for context in seen] == [email.lower()]
    assert seen[0].request_id


def test_response_carries_the_request_id(flow):
    _, tokens = flow.login()
    response = flow.client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": "2025-06-18",
            "x-request-id": "caller-chain-0001",
            **bearer(tokens["access_token"]),
        },
    )
    assert response.headers["x-request-id"] == "caller-chain-0001"
    unsafe = flow.client.get("/health", headers={"x-request-id": "user@example.com"})
    assert unsafe.headers["x-request-id"] != "user@example.com"


def test_log_has_user_digest_and_no_secret(flow, fake_google, captured_logs):
    email = f"Person.Name@{ALLOWED_DOMAIN}"
    client_id = flow.register()["client_id"]
    google_params = flow.google_redirect(client_id)
    callback = flow.callback(google_params, user_claims(email))
    our_code = parse_qs(urlsplit(callback.headers["location"]).query)["code"][0]
    tokens = flow.exchange(client_id, our_code).json()
    refreshed = flow.refresh(client_id, tokens["refresh_token"]).json()
    flow.refresh(client_id, tokens["refresh_token"])  # rejected reuse is logged too
    rpc(flow.client, "tools/call", {"name": "echo"}, token=refreshed["access_token"])
    denied = flow.google_redirect(client_id)
    flow.callback(denied, user_claims(f"someone@{DENIED_DOMAIN}"))

    output = captured_logs.getvalue()
    lines = [json.loads(line) for line in output.splitlines()]
    events = {line["message"] for line in lines}
    assert {"login_allowed", "login_denied", "tokens_issued", "token_rejected"} <= events
    assert "tool call ok" in events
    for line in lines:
        assert {"timestamp", "level", "message", "logger", "request_id"} <= set(line)

    digest = hash_email(email)
    tool_lines = [line for line in lines if line["message"] == "tool call ok"]
    assert [line["user"] for line in tool_lines] == [digest]
    login = next(line for line in lines if line["message"] == "login_allowed")
    assert login["user"] == digest
    assert login["domain"] == ALLOWED_DOMAIN
    assert login["client_id"] == client_id

    secrets_seen = [
        our_code,
        tokens["access_token"],
        tokens["refresh_token"],
        refreshed["access_token"],
        refreshed["refresh_token"],
        google_params["state"],
        google_params["nonce"],
        denied["state"],
        GOOGLE_CLIENT_SECRET,
        *fake_google.issued_values,
    ]
    for value in secrets_seen:
        assert value not in output
    assert "@" not in output
    for address in (email, email.lower(), "Person.Name", "someone"):
        assert address not in output


def test_other_host_names_are_refused(app_client):
    response = app_client.get(
        "/.well-known/oauth-authorization-server", headers={"host": "x.example"}
    )
    assert response.status_code == 400
    assert app_client.get("/health", headers={"host": "x.example"}).status_code == 200


def test_local_development_on_loopback(tmp_path, fake_google):
    local = "http://localhost:8000"
    app = create_app(
        settings(tmp_path, public_url=local),
        TEST_TOOLS,
        name="test",
        google=fake_google.client(),
    )
    with TestClient(app, base_url=local) as client:
        _, tokens = OAuthFlow(client, fake_google).login()
        assert rpc(client, "tools/list", token=tokens["access_token"]).status_code == 200
