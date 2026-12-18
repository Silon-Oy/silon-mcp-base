"""The tool router: permissions, arguments, change log, time limit, request limit, allowlist."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from silon_mcp import changelog as changelog_module
from silon_mcp.allowlist import SCALAR
from silon_mcp.changelog import FAILED, SUCCEEDED, UNKNOWN, ChangeLog
from silon_mcp.permissions import Grant, Permissions
from silon_mcp.ratelimit import RateLimiter
from silon_mcp.tools import (
    CHANGELOG_FAILED,
    INTERNAL_ERROR,
    PERMISSION_DENIED,
    RATE_LIMITED,
    TIMED_OUT_WRITE,
    Tool,
    ToolContext,
    ToolInputError,
    ToolRefusal,
    ToolRouter,
)

USER = "user@example.com"
calls: list[str] = []


async def _read(context: ToolContext) -> dict:
    calls.append("read")
    return {"shown": 1, "hidden": "secret"}


async def _write(context: ToolContext, value: str) -> dict:
    calls.append(f"write:{value}")
    if value == "refuse":
        raise ToolRefusal("refused before changing anything")
    if value == "crash":
        raise RuntimeError("internal detail")
    if value == "slow":
        await asyncio.sleep(10)
    assert context.change is not None
    context.change.set_old_values({"previous": "old"})
    return {"stored": value}


READ = Tool(
    name="read", description="", handler=_read, group="read", output_schema={"shown": SCALAR}
)
WRITE = Tool(
    name="write",
    description="",
    handler=_write,
    input_schema={
        "type": "object",
        "properties": {"value": {"type": "string"}},
        "required": ["value"],
    },
    group="write",
    writes=True,
)


def _router(tmp_path: Path, permissions: Permissions | None = None, **kwargs) -> ToolRouter:
    calls.clear()
    return ToolRouter(
        [READ, WRITE],
        permissions or Permissions.everyone(),
        kwargs.pop("changelog", None) or ChangeLog(tmp_path / "changes.sqlite3"),
        timeout_seconds=kwargs.pop("timeout_seconds", 5.0),
        rate_limiter=kwargs.pop("rate_limiter", RateLimiter(100)),
    )


def _text(result) -> str:
    return result.content[0].text


def _call(router: ToolRouter, name: str, arguments=None, user=USER):
    return asyncio.run(router.call(name, arguments, user))


def test_listing_follows_permissions(tmp_path):
    readers = Permissions((Grant(None, "example.com", frozenset({"read"})),))
    router = _router(tmp_path, readers)
    listed = router.list_tools(USER)
    assert [tool.name for tool in listed] == ["read"]
    assert listed[0].annotations.read_only_hint is True
    assert router.list_tools("someone@other.example") == []
    assert router.list_tools(None) == []


def test_denied_call_runs_nothing(tmp_path):
    readers = Permissions((Grant(None, "example.com", frozenset({"read"})),))
    router = _router(tmp_path, readers)
    result = _call(router, "write", {"value": "x"})
    assert result.is_error and _text(result) == PERMISSION_DENIED
    assert calls == []
    assert ChangeLog(tmp_path / "changes.sqlite3").rows() == []


def test_call_without_user_is_denied(tmp_path):
    result = _call(_router(tmp_path), "read", user=None)
    assert result.is_error and _text(result) == PERMISSION_DENIED


def test_output_goes_through_the_allowlist(tmp_path):
    result = _call(_router(tmp_path), "read")
    assert json.loads(_text(result)) == {"shown": 1}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [({}, "value is required"), ({"value": "x", "extra": 1}, "unknown argument")],
)
def test_arguments_are_checked_before_the_handler(tmp_path, arguments, message):
    result = _call(_router(tmp_path), "write", arguments)
    assert result.is_error and message in _text(result)
    assert calls == []


def test_unknown_tool(tmp_path):
    result = _call(_router(tmp_path), "nope")
    assert result.is_error and "unknown tool" in _text(result)


def test_write_is_logged_before_and_after(tmp_path):
    router = _router(tmp_path)
    result = _call(router, "write", {"value": "hello"})
    assert not result.is_error
    rows = ChangeLog(tmp_path / "changes.sqlite3").rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == SUCCEEDED
    assert row["tool"] == "write"
    assert row["user_email"] == USER
    assert row["arguments"] == {"value": "hello"}
    assert row["old_values"] == {"previous": "old"}
    assert row["finished_at"]


def test_read_is_not_logged(tmp_path):
    _call(_router(tmp_path), "read")
    assert ChangeLog(tmp_path / "changes.sqlite3").rows() == []


@pytest.mark.parametrize(
    ("value", "status", "text"),
    [
        ("refuse", FAILED, "refused before changing anything"),
        ("crash", UNKNOWN, INTERNAL_ERROR),
    ],
)
def test_failed_write_status(tmp_path, value, status, text):
    result = _call(_router(tmp_path), "write", {"value": value})
    assert result.is_error and _text(result) == text
    assert "internal detail" not in _text(result)
    [row] = ChangeLog(tmp_path / "changes.sqlite3").rows()
    assert row["status"] == status


def test_write_over_the_time_limit_is_unknown(tmp_path):
    router = _router(tmp_path, timeout_seconds=0.1)
    result = _call(router, "write", {"value": "slow"})
    assert result.is_error and _text(result) == TIMED_OUT_WRITE
    [row] = ChangeLog(tmp_path / "changes.sqlite3").rows()
    assert row["status"] == UNKNOWN
    assert row["error"] == "TimeoutError"


def test_write_is_not_made_without_a_change_row(tmp_path):
    class BrokenLog(ChangeLog):
        def begin(self, **kwargs):
            raise OSError("disk full")

    router = _router(tmp_path, changelog=BrokenLog(tmp_path / "changes.sqlite3"))
    result = _call(router, "write", {"value": "x"})
    assert result.is_error and _text(result) == CHANGELOG_FAILED
    assert calls == []


def test_write_is_called_once(tmp_path):
    _call(_router(tmp_path), "write", {"value": "crash"})
    assert calls == ["write:crash"]


def test_rate_limit_per_user(tmp_path):
    router = _router(tmp_path, rate_limiter=RateLimiter(2))
    assert not _call(router, "read").is_error
    assert not _call(router, "read").is_error
    limited = _call(router, "read")
    assert limited.is_error and _text(limited) == RATE_LIMITED
    assert not _call(router, "read", user="other@example.com").is_error


def test_rate_limit_window_slides():
    now = [0.0]
    limiter = RateLimiter(1, clock=lambda: now[0])
    assert limiter.allow("a")
    assert not limiter.allow("a")
    now[0] = 60.0
    assert limiter.allow("a")


def test_long_strings_are_summarized_in_the_change_log(tmp_path):
    long_value = "x" * changelog_module.LONG_STRING
    _call(_router(tmp_path), "write", {"value": long_value})
    [row] = ChangeLog(tmp_path / "changes.sqlite3").rows()
    assert row["arguments"]["value"]["length"] == len(long_value)
    assert long_value not in json.dumps(row)


def test_duplicate_tool_names_are_rejected(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        ToolRouter(
            [READ, READ],
            Permissions.everyone(),
            ChangeLog(tmp_path / "c.sqlite3"),
            timeout_seconds=1,
            rate_limiter=RateLimiter(1),
        )


def test_input_error_message_is_shown(tmp_path):
    async def bad(context: ToolContext) -> None:
        raise ToolInputError("date must be ISO 8601")

    router = ToolRouter(
        [Tool(name="bad", description="", handler=bad)],
        Permissions.everyone(),
        ChangeLog(tmp_path / "c.sqlite3"),
        timeout_seconds=1,
        rate_limiter=RateLimiter(5),
    )
    result = _call(router, "bad")
    assert _text(result) == "date must be ISO 8601"
