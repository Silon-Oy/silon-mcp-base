"""HTTP routes of the authorization server.

Metadata, registration, ``/authorize``, ``/token`` and ``/revoke`` come from the MCP SDK.
This module adds Google's return endpoint and assembles the route list.
"""

from __future__ import annotations

import logging
import secrets

from mcp.server.auth.provider import construct_redirect_uri
from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from silon_mcp.log import hash_email
from silon_mcp.oauth.google import GoogleAuthError
from silon_mcp.oauth.provider import GOOGLE_CALLBACK_PATH, OAuthProvider
from silon_mcp.pages import NO_STORE, message_page

logger = logging.getLogger("silon_mcp.oauth")

MCP_PATH = "/mcp"


class GoogleCallback:
    """Finish a Google sign-in and send the user back to the OAuth client with a code."""

    def __init__(self, provider: OAuthProvider) -> None:
        self._provider = provider

    async def handle(self, request: Request) -> Response:
        store = self._provider.store
        state = request.query_params.get("state")
        pending = store.pop_pending(state) if state else None
        if pending is None:
            logger.warning("login_failed", extra={"reason": "unknown_state"})
            return message_page(
                400, "Kirjautuminen vanheni", "Aloita kirjautuminen uudelleen Claudesta."
            )

        def back_to_client(**params: str | None) -> RedirectResponse:
            url = construct_redirect_uri(pending.redirect_uri, **params, state=pending.client_state)
            return RedirectResponse(url, status_code=302, headers=NO_STORE)

        code = request.query_params.get("code")
        if not code:
            logger.info("login_failed", extra={"reason": "google_returned_no_code"})
            return back_to_client(error="access_denied")

        try:
            id_token = await self._provider.google.exchange_code(
                code, self._provider.google_redirect_uri
            )
            claims = await self._provider.google.verify_id_token(id_token, pending.nonce)
        except GoogleAuthError as exc:
            logger.warning("login_failed", extra={"reason": str(exc)})
            return message_page(
                502, "Kirjautuminen epäonnistui", "Googlen tunnistus ei onnistunut."
            )

        email = claims.get("email") if isinstance(claims.get("email"), str) else ""
        user = hash_email(email) if email else None
        if not self._provider.access.is_allowed(claims):
            logger.warning("login_denied", extra={"user": user, "client_id": pending.client_id})
            return message_page(403, "Pääsy estetty", "Tällä tilillä ei ole pääsyä palveluun.")

        auth_code = secrets.token_urlsafe(32)
        store.save_auth_code(auth_code, pending, subject=str(claims["sub"]), email=email.lower())
        logger.info(
            "login_allowed",
            extra={
                "user": user,
                "domain": email.rsplit("@", 1)[1].lower(),
                "client_id": pending.client_id,
            },
        )
        return back_to_client(code=auth_code)


def auth_settings(public_url: str) -> AuthSettings:
    """Issuer and resource URLs, parsed the way the SDK expects (no trailing slash added)."""
    return AuthSettings.model_validate(
        {
            "issuer_url": public_url,
            "resource_server_url": public_url + MCP_PATH,
            "validate_token_resource": False,
        }
    )


def build_oauth_routes(provider: OAuthProvider, public_url: str) -> list[Route]:
    urls = auth_settings(public_url)
    assert urls.resource_server_url is not None  # noqa: S101 - set just above
    return [
        *create_auth_routes(
            provider,
            issuer_url=urls.issuer_url,
            client_registration_options=ClientRegistrationOptions(enabled=True),
            revocation_options=RevocationOptions(enabled=True),
        ),
        *create_protected_resource_routes(
            resource_url=urls.resource_server_url,
            authorization_servers=[urls.issuer_url],
        ),
        Route(GOOGLE_CALLBACK_PATH, GoogleCallback(provider).handle, methods=["GET"]),
    ]
