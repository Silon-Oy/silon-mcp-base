"""``OAuthAuthorizationServerProvider`` backed by ``TokenStore`` and Google sign-in.

The connector is Claude's authorization server: Claude registers itself, the user signs in
with Google, and Claude gets this service's own access and refresh tokens. Google's own
tokens are never kept; only the verified email address and subject are.
"""

from __future__ import annotations

import logging
import secrets

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from silon_mcp.oauth.access import AccessPolicy
from silon_mcp.oauth.google import GoogleClient
from silon_mcp.oauth.store import (
    ACCESS_TTL,
    IssuedTokens,
    PendingAuthorization,
    TokenStore,
)

logger = logging.getLogger("silon_mcp.oauth")

GOOGLE_CALLBACK_PATH = "/oauth/google/callback"


class OAuthProvider:
    """Issues this service's own tokens after the user has signed in with Google.

    Implements ``mcp.server.auth.provider.OAuthAuthorizationServerProvider``.
    """

    def __init__(
        self,
        store: TokenStore,
        google: GoogleClient,
        access: AccessPolicy,
        *,
        public_url: str,
        allowed_redirect_uris: tuple[str, ...],
    ) -> None:
        self.store = store
        self.google = google
        self.access = access
        self.google_redirect_uri = public_url + GOOGLE_CALLBACK_PATH
        self._allowed_redirect_uris = frozenset(allowed_redirect_uris)

    # Clients -----------------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = self.store.get_client(client_id)
        return OAuthClientInformationFull.model_validate_json(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(uri) for uri in client_info.redirect_uris or []]
        if not uris or any(uri not in self._allowed_redirect_uris for uri in uris):
            logger.warning("client_registration_rejected", extra={"reason": "redirect_uri"})
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="redirect_uri is not allowed for this server",
            )
        assert client_info.client_id is not None  # noqa: S101 - set by the SDK handler
        self.store.save_client(client_info.client_id, client_info.model_dump_json())
        logger.info("client_registered", extra={"client_id": client_info.client_id})

    # Authorization -----------------------------------------------------------------------

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        assert client.client_id is not None  # noqa: S101 - registered clients always have one
        self.store.save_pending(
            state,
            PendingAuthorization(
                client_id=client.client_id,
                redirect_uri=str(params.redirect_uri),
                redirect_uri_explicit=params.redirect_uri_provided_explicitly,
                code_challenge=params.code_challenge,
                scopes=list(params.scopes or []),
                resource=params.resource,
                client_state=params.state,
                nonce=nonce,
            ),
        )
        return self.google.build_authorize_url(
            state, nonce, self.google_redirect_uri, hd_hint=self.access.domain_hint
        )

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        stored = self.store.load_auth_code(authorization_code)
        if stored is None or stored.grant.client_id != client.client_id:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=stored.grant.scopes,
            expires_at=stored.expires_at,
            client_id=stored.grant.client_id,
            code_challenge=stored.code_challenge,
            redirect_uri=stored.redirect_uri,
            redirect_uri_provided_explicitly=stored.redirect_uri_explicit,
            resource=stored.grant.resource,
            subject=stored.grant.subject,
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        issued = self.store.consume_auth_code_and_issue(authorization_code.code)
        if issued is None:
            logger.warning(
                "token_rejected",
                extra={"grant": "authorization_code", "reason": "code_used_or_expired"},
            )
            raise TokenError(
                error="invalid_grant", error_description="authorization code is invalid"
            )
        return self._token_response(client, issued, authorization_code.scopes, "authorization_code")

    # Refresh -----------------------------------------------------------------------------

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        stored = self.store.load_refresh_token(refresh_token)
        if stored is None or stored.grant.client_id != client.client_id:
            logger.warning(
                "token_rejected", extra={"grant": "refresh_token", "reason": "unknown_or_used"}
            )
            return None
        if not self.access.still_allowed(stored.grant.email):
            logger.warning(
                "token_rejected", extra={"grant": "refresh_token", "reason": "user_not_allowed"}
            )
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=stored.grant.client_id,
            scopes=stored.grant.scopes,
            expires_at=stored.expires_at,
            resource=stored.grant.resource,
            subject=stored.grant.subject,
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        issued = self.store.consume_refresh_and_issue(refresh_token.token, scopes)
        if issued is None:
            logger.warning(
                "token_rejected", extra={"grant": "refresh_token", "reason": "already_used"}
            )
            raise TokenError(error="invalid_grant", error_description="refresh token is invalid")
        return self._token_response(client, issued, scopes, "refresh_token")

    # Access tokens -----------------------------------------------------------------------

    async def load_access_token(self, token: str) -> AccessToken | None:
        stored = self.store.load_access_token(token)
        if stored is None:
            return None
        if not self.access.still_allowed(stored.grant.email):
            logger.warning(
                "token_rejected", extra={"grant": "access", "reason": "user_not_allowed"}
            )
            return None
        return AccessToken(
            token=token,
            client_id=stored.grant.client_id,
            scopes=stored.grant.scopes,
            expires_at=stored.expires_at,
            resource=stored.grant.resource,
            subject=stored.grant.subject,
            claims={"email": stored.grant.email},
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.store.revoke(token.token)
        logger.info("token_revoked", extra={"client_id": token.client_id})

    # Helpers -----------------------------------------------------------------------------

    @staticmethod
    def _token_response(
        client: OAuthClientInformationFull,
        issued: IssuedTokens,
        scopes: list[str],
        grant: str,
    ) -> OAuthToken:
        logger.info(
            "tokens_issued",
            extra={"client_id": client.client_id, "grant": grant, "expires_in": ACCESS_TTL},
        )
        return OAuthToken(
            access_token=issued.access_token,
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes) or None,
            refresh_token=issued.refresh_token,
        )
