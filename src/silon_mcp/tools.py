"""Tools of a connector and the one path every call takes (``ToolRouter``).

A connector describes each tool as a ``Tool``: name, description, JSON schema of the
arguments, an async handler, the group the permission file grants (``permissions``) and
whether the tool writes. The router turns them into MCP tools with one generic loop and runs
a call:

1. look up the tool and check the user's request limit (``ratelimit``),
2. check that the signed-in user may use the tool's group (``Permissions.allows``, the single
   rule; ``server-state-guard``). A denied call runs nothing, is logged as
   ``outcome=denied`` and returns a fixed text that tells nothing about other users,
3. reject unknown and missing arguments before the handler runs,
4. for a tool with ``approval``, show the user a form and stop, until the call comes back with
   the user's approval (``approval``),
5. for a writing tool, save a change row first (``changelog``); if that fails, stop,
6. run the handler once within ``timeout_seconds`` (``external-timeout``); a write is never
   retried,
7. pass the result through the tool's output allowlist when it has one (``allowlist-output``),
8. turn any error into an MCP tool error with ``tool_error_text``.

Listing: ``list_tools`` shows a user only the tools of the groups the user may use, and
marks each tool read-only or not (MCP tool annotations). The listing is a convenience derived
from the same rule; the check in ``call`` is the boundary.

The handler gets a ``ToolContext`` with the signed-in user's email address, the request id
and, for a writing tool, its change row. The address is for the tool's own decisions; it is
logged only as ``log.hash_email``.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import anyio
import mcp_types as types
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from silon_mcp import log
from silon_mcp.allowlist import Schema, enforce
from silon_mcp.approval import APPROVAL_TTL_SECONDS, ApprovalForm, Approvals, Round
from silon_mcp.changelog import FAILED, SUCCEEDED, UNKNOWN, ChangeLog, ChangeRecord
from silon_mcp.log import hash_email, redact
from silon_mcp.permissions import Permissions
from silon_mcp.ratelimit import RateLimiter

logger = logging.getLogger("silon_mcp.tools")

INTERNAL_ERROR = "Internal error in the connector; the details are in its log."
PERMISSION_DENIED = "You do not have access to this tool."
RATE_LIMITED = "Too many calls in a minute; wait a moment and try again."
TIMED_OUT = "The tool did not finish in time."
TIMED_OUT_WRITE = (
    "The tool did not finish in time. The change may or may not have been made; check before "
    "trying again."
)
CHANGELOG_FAILED = "The change could not be recorded, so it was not made."
NOT_APPROVED = "The user did not approve this in the form, so nothing was done."
FORM_UNSUPPORTED = (
    "This tool runs only after the user approves it in a form, and this client cannot show one. "
    "Nothing was done."
)


class ToolInputError(ValueError):
    """The arguments are invalid. The message is shown to the model as it is."""


class ToolRefusal(Exception):
    """The tool refused the call before changing anything.

    The message is shown to the model as it is, so it must hold fixed text and values the
    caller gave, never data of other users or secrets.
    """


class ToolPermissionError(PermissionError):
    """The user may not use this tool. Shown as a fixed text."""


class RateLimitedError(Exception):
    """The user went over the request limit."""


class ChangeLogUnavailableError(Exception):
    """The change row could not be saved; the write was not made."""


@dataclass(frozen=True)
class ToolContext:
    user_email: str
    request_id: str | None
    # The change row of a writing tool's call; None for a read.
    change: ChangeRecord | None = None


Handler = Callable[..., Awaitable[Any]]
Approval = Callable[..., Awaitable[ApprovalForm]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    handler: Handler
    input_schema: Mapping[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    # The permission group (permissions.Permissions); every tool belongs to one.
    group: str = "default"
    # True when the tool changes anything outside this connector; such calls are logged in
    # the change log before they run.
    writes: bool = False
    # Builds the form the user must approve before the handler runs (approval). Gets the same
    # arguments as the handler and must not change anything: it runs again when the answer comes.
    approval: Approval | None = None
    # Allowlist of the result (allowlist.enforce); None returns the handler's result as is.
    output_schema: Schema | None = None


def tool_error_text(exc: BaseException, *, writes: bool = False) -> str:
    """Return the text of an MCP tool error for ``exc``; the single rule for every error."""
    if isinstance(exc, ToolPermissionError):
        text = PERMISSION_DENIED
    elif isinstance(exc, RateLimitedError):
        text = RATE_LIMITED
    elif isinstance(exc, TimeoutError):
        text = TIMED_OUT_WRITE if writes else TIMED_OUT
    elif isinstance(exc, ChangeLogUnavailableError):
        text = CHANGELOG_FAILED
    elif isinstance(exc, ToolInputError | ToolRefusal):
        text = str(exc)
    else:
        text = INTERNAL_ERROR
    return redact(text)


def write_status(exc: BaseException) -> str:
    """The change log status of a write call that ended in ``exc``."""
    if isinstance(exc, ToolInputError | ToolRefusal):
        return FAILED
    return UNKNOWN


class ToolRouter:
    """Lists the tools a user may use and runs a call through the steps above."""

    def __init__(
        self,
        tools: Iterable[Tool],
        permissions: Permissions,
        changelog: ChangeLog,
        *,
        timeout_seconds: float,
        rate_limiter: RateLimiter,
    ) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"duplicate tool name: {tool.name}")
            self._tools[tool.name] = tool
        self._permissions = permissions
        self._changelog = changelog
        self._timeout = timeout_seconds
        self._limiter = rate_limiter
        self._approvals = Approvals()

    @property
    def groups(self) -> frozenset[str]:
        return frozenset(tool.group for tool in self._tools.values())

    def input_schema(self, name: str) -> Mapping[str, Any] | None:
        tool = self._tools.get(name)
        return tool.input_schema if tool else None

    def list_tools(self, user_email: str | None) -> list[types.Tool]:
        return [
            types.Tool(
                name=tool.name,
                description=tool.description,
                input_schema=dict(tool.input_schema),
                annotations=types.ToolAnnotations(
                    read_only_hint=not tool.writes, destructive_hint=tool.writes
                ),
            )
            for tool in self._tools.values()
            if self._permissions.allows(user_email, tool.group)
        ]

    @staticmethod
    def _check_arguments(tool: Tool, arguments: Mapping[str, Any]) -> None:
        allowed = tool.input_schema.get("properties", {})
        if any(name not in allowed for name in arguments):
            raise ToolInputError(
                f"unknown argument; {tool.name} takes: {', '.join(allowed) or 'no arguments'}"
            )
        for name in tool.input_schema.get("required", []):
            if name not in arguments:
                raise ToolInputError(f"{name} is required")

    async def call(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        user_email: str | None,
        approval_round: Round | None = None,
    ) -> types.CallToolResult | types.InputRequiredResult:
        """Run tool ``name`` for ``user_email``; the result or error comes back as a result.

        A tool that needs approval answers with a form until the user has approved the call.
        """
        start = time.monotonic()
        fields: dict[str, object] = {"tool": name}
        if user_email:
            fields["user"] = hash_email(user_email)
        tool = self._tools.get(name)
        change: ChangeRecord | None = None
        try:
            if tool is None:
                raise ToolInputError("unknown tool; list the tools for the valid names")
            fields.update(group=tool.group, writes=tool.writes)
            if not user_email or not self._permissions.allows(user_email, tool.group):
                raise ToolPermissionError
            if not self._limiter.allow(user_email):
                raise RateLimitedError
            rest = dict(arguments or {})
            self._check_arguments(tool, rest)
            if tool.approval is not None:
                form = await self._form_to_show(tool, rest, user_email, approval_round or Round())
                if form is not None:
                    logger.info(
                        "tool call waits for approval",
                        extra={
                            **fields,
                            "outcome": "approval_asked",
                            "duration_ms": _elapsed_ms(start),
                        },
                    )
                    return self._approvals.ask(form, user_email)
            if tool.writes:
                change = self._begin_change(tool, rest, user_email)
                fields["change_id"] = change.id
            context = ToolContext(user_email, log.request_id.get(), change)
            with anyio.fail_after(self._timeout):
                result = await tool.handler(context, **rest)
            if tool.output_schema is not None:
                result = enforce(result, tool.output_schema, tool=tool.name)
        except Exception as exc:
            return self._failed(exc, tool, change, fields, start)
        if change is not None:
            change.finish(SUCCEEDED)
        logger.info(
            "tool call ok", extra={**fields, "outcome": "ok", "duration_ms": _elapsed_ms(start)}
        )
        text = json.dumps(result, ensure_ascii=False, default=str)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)])

    async def _form_to_show(
        self, tool: Tool, arguments: Mapping[str, Any], email: str, current: Round
    ) -> ApprovalForm | None:
        """The form the user still has to answer; None when this call carries the approval."""
        assert tool.approval is not None  # noqa: S101 - the caller checked it
        if not current.can_ask:
            raise ToolRefusal(FORM_UNSUPPORTED)
        answered = self._approvals.answered(current, email)
        with anyio.fail_after(self._timeout):
            form = await tool.approval(ToolContext(email, log.request_id.get()), **arguments)
        if answered is None:
            return form
        if not self._approvals.approved(form, current):
            raise ToolRefusal(NOT_APPROVED)
        return None if answered == form.digest() else form

    def _begin_change(self, tool: Tool, arguments: Mapping[str, Any], email: str) -> ChangeRecord:
        try:
            return self._changelog.begin(
                user_email=email,
                tool=tool.name,
                arguments=dict(arguments),
                request_id=log.request_id.get(),
            )
        except Exception as exc:
            logger.error(
                "changelog_blocked_write", extra={"tool": tool.name, "reason": type(exc).__name__}
            )
            raise ChangeLogUnavailableError from None

    def _failed(
        self,
        exc: Exception,
        tool: Tool | None,
        change: ChangeRecord | None,
        fields: dict[str, object],
        start: float,
    ) -> types.CallToolResult:
        writes = tool is not None and tool.writes
        if change is not None:
            status = write_status(exc)
            change.finish(status, error=type(exc).__name__)
            fields["status"] = status
        if isinstance(exc, ToolPermissionError):
            outcome, level = "denied", logging.WARNING
        elif isinstance(exc, RateLimitedError):
            outcome, level = "rate_limited", logging.WARNING
        elif isinstance(exc, ToolInputError | ToolRefusal | TimeoutError):
            outcome, level = "error", logging.WARNING
        else:
            outcome, level = "error", logging.ERROR
        fields.update(outcome=outcome, duration_ms=_elapsed_ms(start), reason=type(exc).__name__)
        logger.log(level, "tool call failed", exc_info=level >= logging.ERROR, extra=fields)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=tool_error_text(exc, writes=writes))],
            is_error=True,
        )


def _elapsed_ms(start: float) -> float:
    return round((time.monotonic() - start) * 1000, 1)


def signed_in_email() -> str | None:
    """Return the email address of the user whose access token authorised this request."""
    token = get_access_token()
    email = (token.claims or {}).get("email") if token is not None else None
    return email if isinstance(email, str) and email else None


def can_show_form(ctx: ServerRequestContext[Any]) -> bool:
    """True when the client declared that it can show a form and answer it with a new call."""
    if ctx.protocol_version not in MODERN_PROTOCOL_VERSIONS:
        return False
    capabilities = ctx.session.client_capabilities
    return bool(
        capabilities and capabilities.elicitation and capabilities.elicitation.form is not None
    )


def build_server(
    router: ToolRouter, *, name: str, version: str, instructions: str | None
) -> Server[Any]:
    """Return the low-level MCP server that lists and calls the router's tools."""

    async def on_list_tools(
        _ctx: ServerRequestContext[Any], _params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=router.list_tools(signed_in_email()))

    async def on_call_tool(
        ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult | types.InputRequiredResult:
        return await router.call(
            params.name,
            params.arguments,
            signed_in_email(),
            Round(can_show_form(ctx), params.input_responses, params.request_state),
        )

    server = Server(
        name,
        version=version,
        instructions=instructions,
        get_tool_input_schema=router.input_schema,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )
    # The state of an open form comes back through the client, so it is sealed on the way out and
    # verified on the way in: same user, same tool, same arguments, not expired.
    security = RequestStateSecurity.ephemeral(ttl=APPROVAL_TTL_SECONDS)
    server.middleware.append(RequestStateBoundary(security, default_audience=name))
    return server
