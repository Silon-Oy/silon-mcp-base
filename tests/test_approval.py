"""The approval form over the real transport: SDK client → /mcp → tool router."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

import httpx2
import mcp_types as types
import pytest
from helpers import PUBLIC_URL, FakeGoogle, bearer, issue_access_token, rpc, settings
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient

from silon_mcp.app import CHANGES_DB_NAME, create_app
from silon_mcp.approval import FIELD, FORM_KEY, ApprovalForm, Approvals, Round
from silon_mcp.changelog import SUCCEEDED, ChangeLog
from silon_mcp.tools import FORM_UNSUPPORTED, NOT_APPROVED, Tool, ToolContext

ALICE, BOB = "alice@example.com", "bob@example.com"
YES, NO = "Make the change", "Leave it"


class Budget:
    """A pretended service: the form shows its value, the write replaces it."""

    def __init__(self) -> None:
        self.value = 20
        self.writes: list[int] = []

    def tool(self) -> Tool:
        async def form(_context: ToolContext, value: int) -> ApprovalForm:
            return ApprovalForm(f"Budget {self.value} -> {value}", approve=YES, decline=NO)

        async def write(_context: ToolContext, value: int) -> dict:
            self.writes.append(value)
            self.value = value
            return {"value": value}

        return Tool(
            name="set_budget",
            description="",
            handler=write,
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "integer"}},
                "required": ["value"],
            },
            writes=True,
            approval=form,
        )


@pytest.fixture
def budget() -> Budget:
    return Budget()


@contextlib.asynccontextmanager
async def connected(app, token: str, answer=None, **options: Any):
    transport = httpx2.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(transport=transport, headers=bearer(token)) as http,
        Client(
            streamable_http_client(f"{PUBLIC_URL}/mcp", http_client=http),
            elicitation_callback=answer,
            **options,
        ) as client,
    ):
        yield client


def answering(
    action: str, decision: str | None = None, asked: list[str] | None = None, before=None
):
    async def callback(_context, params) -> types.ElicitResult:
        if asked is not None:
            asked.append(params.message)
        if before is not None:
            before()
        content = None if decision is None else {FIELD: decision}
        return types.ElicitResult(action=action, content=content)

    return callback


def run(tmp_path: Path, budget: Budget, answer=None, value: int = 24, **options: Any):
    app = create_app(settings(tmp_path), [budget.tool()], name="test", google=FakeGoogle().client())
    token = issue_access_token(tmp_path, ALICE)

    async def call():
        async with connected(app, token, answer, **options) as client:
            return await client.call_tool("set_budget", {"value": value})

    return asyncio.run(call())


def changes(tmp_path: Path) -> list[dict]:
    return ChangeLog(tmp_path / CHANGES_DB_NAME).rows()


def test_approval_runs_the_tool_once(tmp_path, budget):
    asked: list[str] = []
    result = run(tmp_path, budget, answering("accept", YES, asked))
    assert not result.is_error
    assert asked == ["Budget 20 -> 24"]
    assert budget.writes == [24]
    assert [(row["user_email"], row["status"]) for row in changes(tmp_path)] == [(ALICE, SUCCEEDED)]


@pytest.mark.parametrize(
    ("action", "decision"),
    [("accept", NO), ("accept", None), ("accept", "yes"), ("decline", None), ("cancel", None)],
)
def test_anything_but_approval_changes_nothing(tmp_path, budget, action, decision):
    result = run(tmp_path, budget, answering(action, decision))
    assert result.is_error
    assert result.content[0].text == NOT_APPROVED
    assert budget.writes == []
    assert changes(tmp_path) == []


def test_client_without_forms_is_refused(tmp_path, budget):
    result = run(tmp_path, budget)
    assert result.is_error
    assert result.content[0].text == FORM_UNSUPPORTED
    assert budget.writes == []


def test_older_protocol_is_refused(tmp_path, budget):
    result = run(tmp_path, budget, answering("accept", YES), mode="legacy")
    assert result.content[0].text == FORM_UNSUPPORTED
    assert budget.writes == []


def test_changed_situation_is_asked_again(tmp_path, budget):
    asked: list[str] = []

    def someone_else_changes_it() -> None:
        budget.value = 30

    run(tmp_path, budget, answering("accept", YES, asked, someone_else_changes_it))
    assert asked == ["Budget 20 -> 24", "Budget 30 -> 24"]
    assert budget.writes == [24]


def test_state_holds_only_for_its_own_call(tmp_path, budget):
    """The model repeats the call itself, with an answer it made up or a state it saw earlier."""
    app = create_app(settings(tmp_path), [budget.tool()], name="test", google=FakeGoogle().client())
    alice, bob = (issue_access_token(tmp_path, email) for email in (ALICE, BOB))
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
    }
    approval = {FORM_KEY: {"action": "accept", "content": {FIELD: YES}}}

    with TestClient(app, base_url=PUBLIC_URL) as client:

        def call(value: int, token: str, **extra: Any) -> dict:
            params = {"name": "set_budget", "arguments": {"value": value}, "_meta": meta, **extra}
            response = client.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
                headers={
                    "accept": "application/json, text/event-stream",
                    "mcp-protocol-version": "2026-07-28",
                    "mcp-method": "tools/call",
                    "mcp-name": "set_budget",
                    **bearer(token),
                },
            )
            return response.json()

        first = call(24, alice)["result"]
        assert first["resultType"] == "input_required"
        state = first["requestState"]
        assert ALICE not in state

        # An answer without a state is an answer to nothing: the form is shown again.
        made_up = call(24, alice, inputResponses=approval)["result"]
        assert made_up["resultType"] == "input_required"
        for other in (
            call(99, alice, inputResponses=approval, requestState=state),
            call(24, bob, inputResponses=approval, requestState=state),
            call(24, alice, inputResponses=approval, requestState=state[:-2] + "xx"),
        ):
            # Refused outright, or treated as unanswered: the form is shown again.
            assert "error" in other or other["result"]["resultType"] == "input_required"
        assert budget.writes == []

        done = call(24, alice, inputResponses=approval, requestState=state)["result"]
        assert not done.get("isError")
        assert budget.writes == [24]
        # The same answer again does not run the tool again.
        call(24, alice, inputResponses=approval, requestState=state)
        assert budget.writes == [24]


def test_state_of_another_user_is_not_an_answer():
    approvals = Approvals()
    asked = approvals.ask(ApprovalForm("m"), ALICE)
    assert approvals.answered(Round(state=asked.request_state), BOB) is None
    assert approvals.answered(Round(state=asked.request_state), ALICE) == ApprovalForm("m").digest()
    assert approvals.answered(Round(state="not json"), ALICE) is None


def test_tools_without_approval_are_unchanged(app_client, tmp_path):
    token = issue_access_token(tmp_path)
    answer = rpc(app_client, "tools/call", {"name": "echo", "arguments": {}}, token=token).json()
    assert not answer["result"].get("isError")
