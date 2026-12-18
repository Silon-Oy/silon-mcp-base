"""The minimal example connector, signed in end to end against a fake Google."""

from __future__ import annotations

import json
from pathlib import Path

import connector
from helpers import PUBLIC_URL, FakeGoogle, OAuthFlow, rpc, settings, user_claims
from starlette.testclient import TestClient

from silon_mcp.app import CHANGES_DB_NAME, create_app
from silon_mcp.changelog import SUCCEEDED, ChangeLog
from silon_mcp.log import clear_secrets


def _client(tmp_path: Path, google: FakeGoogle) -> TestClient:
    app = create_app(
        settings(tmp_path),
        connector.build_tools(tmp_path),
        name=connector.NAME,
        google=google.client(),
    )
    return TestClient(app, base_url=PUBLIC_URL)


def _call(client: TestClient, token: str, name: str, arguments: dict | None = None) -> dict:
    params = {"name": name, "arguments": arguments or {}}
    response = rpc(client, "tools/call", params, token=token)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def test_whoami_and_record_note(tmp_path):
    google = FakeGoogle()
    with _client(tmp_path, google) as client:
        _, tokens = OAuthFlow(client, google).login(user_claims("person@example.com"))
        token = tokens["access_token"]

        listed = rpc(client, "tools/list", token=token).json()["result"]["tools"]
        annotations = {tool["name"]: tool["annotations"]["readOnlyHint"] for tool in listed}
        assert annotations == {"whoami": True, "record_note": False}

        me = json.loads(_call(client, token, "whoami")["content"][0]["text"])
        assert me["email"] == "person@example.com"
        assert me["request_id"]

        note = _call(client, token, "record_note", {"text": "Testi"})
        assert note.get("isError") is not True
        stored = json.loads(note["content"][0]["text"])

        too_long = _call(client, token, "record_note", {"text": "x" * 501})
        assert too_long["isError"] is True
    clear_secrets()

    rows = ChangeLog(tmp_path / CHANGES_DB_NAME).rows()
    assert [(row["tool"], row["status"]) for row in rows] == [
        ("record_note", SUCCEEDED),
        ("record_note", "failed"),
    ]
    assert rows[0]["arguments"] == {"text": "Testi"}
    assert rows[0]["user_email"] == "person@example.com"
    assert stored["note_id"] == 1


def test_example_build_reads_settings(tmp_path):
    app = connector.build(settings(tmp_path))
    with TestClient(app, base_url=PUBLIC_URL) as client:
        assert client.get("/health").json()["status"] == "ok"
    clear_secrets()
