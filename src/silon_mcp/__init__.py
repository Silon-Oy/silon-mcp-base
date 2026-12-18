"""Shared base of remote MCP connectors.

A connector built on this package gets, without code of its own:

- an OAuth 2.1 authorization server for Claude (dynamic client registration, PKCE, allowed
  redirect URIs) that signs the user in with Google (``silon_mcp.oauth``),
- an allowlist of users by email address or Google Workspace domain (``oauth.access``),
- per-user tools through tool groups granted in a permissions file (``permissions``),
- read and write tools told apart, every write call recorded in a change log before it runs
  (``tools``, ``changelog``),
- JSON line logs with a request id, hashed email addresses and masked secrets (``log``),
- a per-user request limit and a time limit on every tool call (``ratelimit``, ``tools``).

``app.create_app`` assembles these into a Starlette application; the connector supplies its
tools and settings.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("silon-mcp")
except PackageNotFoundError:  # pragma: no cover - only when run from an unbuilt tree
    __version__ = "0.0.0"
