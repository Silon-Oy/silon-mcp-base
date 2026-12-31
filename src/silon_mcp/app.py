"""The Starlette application of a connector: ``/mcp``, sign-in routes and ``/health``.

``create_app`` assembles the shared parts around the connector's tools:

- ``/mcp`` (Streamable HTTP, stateless) requires a valid access token of the connector's own
  authorization server (``oauth``). Without one the answer is 401 with a
  ``WWW-Authenticate`` header that points to the protected resource metadata.
- The sign-in routes come from ``oauth.routes``.
- ``/health`` answers without authentication with the status and version only.
- ``RequestIdMiddleware`` gives every request an id that every log line of the request
  carries (``log.request_id``) and that the response returns in ``X-Request-Id``.
- ``PublicHostMiddleware`` answers only to the host name of ``PUBLIC_URL``.

The databases live in ``DATA_DIR``: ``oauth.sqlite3`` (clients, digests of codes and
tokens) and ``changes.sqlite3`` (change log of writing tools). The transport is stateless,
so no session is lost on a restart; only an open approval form (``approval``) has to be asked
again.
"""

from __future__ import annotations

import re
import secrets
import sys
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from pathlib import Path

import uvicorn
from mcp.server.auth.middleware.auth_context import AuthContextMiddleware
from mcp.server.auth.middleware.bearer_auth import BearerAuthBackend, RequireAuthMiddleware
from mcp.server.auth.provider import ProviderTokenVerifier
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from silon_mcp import __version__, log
from silon_mcp.changelog import ChangeLog
from silon_mcp.config import ConfigError, Settings, load_settings
from silon_mcp.hosts import HEALTH_PATH, PublicHostMiddleware
from silon_mcp.oauth.access import AccessPolicy
from silon_mcp.oauth.google import GoogleClient
from silon_mcp.oauth.provider import OAuthProvider
from silon_mcp.oauth.routes import MCP_PATH, auth_settings, build_oauth_routes
from silon_mcp.oauth.store import TokenStore
from silon_mcp.permissions import load_permissions
from silon_mcp.ratelimit import RateLimiter
from silon_mcp.tools import Tool, ToolRouter, build_server

OAUTH_DB_NAME = "oauth.sqlite3"
CHANGES_DB_NAME = "changes.sqlite3"
REQUEST_ID_HEADER = "x-request-id"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# A caller's own request id is kept only when it is short and plain, so it cannot carry
# personal data or break a log line.
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,64}")

Lifespan = Callable[[Starlette], AbstractAsyncContextManager[None]]


class RequestIdMiddleware:
    """Set ``log.request_id`` for the request and return it in ``X-Request-Id``."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        given = (
            dict(scope.get("headers") or []).get(REQUEST_ID_HEADER.encode(), b"").decode("latin-1")
        )
        current = given if _REQUEST_ID_PATTERN.fullmatch(given) else secrets.token_hex(8)
        token = log.request_id.set(current)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = current
            await send(message)

        try:
            await self._app(scope, receive, send_with_id)
        finally:
            log.request_id.reset(token)


def transport_security(public_hostname: str) -> TransportSecuritySettings | None:
    """Return DNS rebinding protection when the public address is this machine itself.

    That is local development, where a web page in the user's browser could reach the
    server through a domain that resolves to 127.0.0.1. A public address is protected by
    authentication (``/mcp`` requires an access token) and by ``PublicHostMiddleware``. The
    decision follows ``PUBLIC_URL`` and not the listening address, because a connector behind
    a reverse proxy listens on 127.0.0.1 and still receives its public host name.
    """
    if public_hostname not in _LOOPBACK_HOSTS:
        return None
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"],
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"],
    )


def create_app(
    settings: Settings,
    tools: Iterable[Tool],
    *,
    name: str,
    version: str = __version__,
    instructions: str | None = None,
    google: GoogleClient | None = None,
    lifespan: Lifespan | None = None,
) -> Starlette:
    """Return the application serving ``tools``.

    ``name``, ``version`` and ``instructions`` describe the connector to Claude. ``google``
    replaces the real Google client in tests. ``lifespan`` is the connector's own start-up
    and shutdown (for example closing an HTTP client). Raises ``ConfigError`` when the
    permissions file is missing or invalid, so the server never starts with permissions it
    cannot read.
    """
    log.register_secret(settings.google_client_secret)
    data_dir = Path(settings.data_dir)
    if google is None:
        google = GoogleClient(
            settings.google_client_id,
            settings.google_client_secret,
            settings.google_timeout_seconds,
        )
    provider = OAuthProvider(
        TokenStore(data_dir / OAUTH_DB_NAME),
        google,
        AccessPolicy.of(settings.allowed_emails, settings.allowed_domains),
        public_url=settings.public_url,
        allowed_redirect_uris=settings.allowed_redirect_uris,
    )
    tools = list(tools)
    router = ToolRouter(
        tools,
        load_permissions(settings.permissions_file, {tool.group for tool in tools}),
        ChangeLog(data_dir / CHANGES_DB_NAME),
        timeout_seconds=settings.tool_timeout_seconds,
        rate_limiter=RateLimiter(settings.rate_limit_per_minute),
    )
    session_manager = StreamableHTTPSessionManager(
        app=build_server(router, name=name, version=version, instructions=instructions),
        stateless=True,
        json_response=True,
        security_settings=transport_security(settings.public_hostname),
    )

    @asynccontextmanager
    async def run(app: Starlette) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(session_manager.run())
            if lifespan is not None:
                await stack.enter_async_context(lifespan(app))
            yield

    async def health(_request: Request) -> JSONResponse:
        # Built from an explicit allowlist of fields; never serialize settings or state here.
        return JSONResponse({"status": "ok", "version": version})

    urls = auth_settings(settings.public_url)
    assert urls.resource_server_url is not None  # noqa: S101 - auth_settings always sets it
    mcp_endpoint = RequireAuthMiddleware(
        StreamableHTTPASGIApp(session_manager),
        required_scopes=[],
        resource_metadata_url=build_resource_metadata_url(urls.resource_server_url),
    )
    app = Starlette(
        routes=[
            Route(HEALTH_PATH, health, methods=["GET"]),
            *build_oauth_routes(provider, settings.public_url),
            Route(MCP_PATH, mcp_endpoint),
        ],
        lifespan=run,
        middleware=[
            Middleware(RequestIdMiddleware),
            Middleware(PublicHostMiddleware, hostname=settings.public_hostname),
            Middleware(
                AuthenticationMiddleware, backend=BearerAuthBackend(ProviderTokenVerifier(provider))
            ),
            Middleware(AuthContextMiddleware),
        ],
    )
    app.state.router = router
    return app


def serve(
    build: Callable[[Settings], Starlette],
    *,
    extra_log_fields: Iterable[str] = (),
    environ: Mapping[str, str] | None = None,
) -> int:
    """Start a connector: read the settings, build the application with ``build`` and serve it.

    A configuration error is written to stderr without values and gives exit status 2 (the
    connector's own ``build`` raises ``ConfigError`` for its own variables). Otherwise every
    log line is JSON (``log.configure_logging`` with ``extra_log_fields``) and the server
    listens on ``HOST``:``PORT``.
    """
    try:
        settings = load_settings(environ)
        app = build(settings)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    log.configure_logging(settings.log_level, extra_fields=extra_log_fields)
    uvicorn.run(app, host=settings.host, port=settings.port, log_config=None)
    return 0
