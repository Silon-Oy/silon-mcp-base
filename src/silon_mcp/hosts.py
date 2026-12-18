"""Host header check: the service answers only to the host name of ``PUBLIC_URL``."""

from __future__ import annotations

from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

HEALTH_PATH = "/health"


class PublicHostMiddleware:
    """Reject requests whose ``Host`` is not the public host name with 400.

    ``/health`` is exempt: the platform's health check reaches the machine by its internal
    address, and the response holds only the status and version.
    """

    def __init__(self, app: ASGIApp, *, hostname: str) -> None:
        self._app = app
        self._checked = TrustedHostMiddleware(app, allowed_hosts=[hostname], www_redirect=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == HEALTH_PATH:
            await self._app(scope, receive, send)
        else:
            await self._checked(scope, receive, send)
