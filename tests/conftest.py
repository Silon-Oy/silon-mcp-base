from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from helpers import PUBLIC_URL, FakeGoogle, OAuthFlow, settings
from starlette.testclient import TestClient

from silon_mcp.app import create_app
from silon_mcp.log import JsonFormatter, clear_secrets
from silon_mcp.tools import Tool, ToolContext

seen: list[ToolContext] = []


async def _echo(context: ToolContext) -> dict:
    seen.append(context)
    return {"ok": True}


async def _write(context: ToolContext, value: str) -> dict:
    seen.append(context)
    return {"stored": value}


TEST_TOOLS = [
    Tool(name="echo", description="Records the call.", handler=_echo, group="read"),
    Tool(
        name="store_value",
        description="Pretends to store a value.",
        handler=_write,
        input_schema={
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        },
        group="write",
        writes=True,
    ),
]


@pytest.fixture
def fake_google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def app_client(tmp_path: Path, fake_google: FakeGoogle) -> Iterator[TestClient]:
    seen.clear()
    app = create_app(settings(tmp_path), TEST_TOOLS, name="test", google=fake_google.client())
    # The context manager runs the application lifespan, which the MCP endpoint needs.
    with TestClient(app, base_url=PUBLIC_URL) as client:
        yield client
    clear_secrets()


@pytest.fixture
def flow(app_client: TestClient, fake_google: FakeGoogle) -> OAuthFlow:
    return OAuthFlow(app_client, fake_google)


@pytest.fixture
def captured_logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    # httpx2 is the test client's own transport (it logs the browser's URLs); it does not
    # run in the service. Everything else, including the httpx calls to Google, is kept.
    handler.addFilter(lambda record: not record.name.startswith("httpx2"))
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield stream
    root.removeHandler(handler)
    root.setLevel(old_level)
