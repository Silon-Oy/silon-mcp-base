"""A minimal connector on the shared base: one read tool and one writing tool.

``whoami`` returns the signed-in user's own address, which proves the sign-in works end to
end. ``record_note`` stores a short note in ``DATA_DIR/notes.sqlite3``; it is marked as
writing, so every call shows up in the change log (``DATA_DIR/changes.sqlite3``) before it
runs. Start it with ``python connector.py``; the settings come from the environment
(``silon_mcp.config``).
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

from starlette.applications import Starlette

from silon_mcp import db
from silon_mcp.allowlist import SCALAR
from silon_mcp.app import create_app, serve
from silon_mcp.config import Settings
from silon_mcp.tools import Tool, ToolContext, ToolInputError

NAME = "silon-minimal-connector"
NOTES_DB_NAME = "notes.sqlite3"
NOTE_MAX_LENGTH = 500

_NOTES_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    text TEXT NOT NULL
);
"""


async def whoami(context: ToolContext) -> dict[str, object]:
    return {"email": context.user_email, "request_id": context.request_id}


def build_tools(data_dir: Path) -> list[Tool]:
    notes = data_dir / NOTES_DB_NAME
    db.initialize(notes, _NOTES_SCHEMA)

    async def record_note(context: ToolContext, text: str) -> dict[str, object]:
        if not isinstance(text, str) or not text.strip():
            raise ToolInputError("text must be a non-empty string")
        if len(text) > NOTE_MAX_LENGTH:
            raise ToolInputError(f"text must be at most {NOTE_MAX_LENGTH} characters")
        created_at = datetime.now(tz=UTC).isoformat()
        with db.transaction(notes) as conn:
            note_id = conn.execute(
                "INSERT INTO notes (created_at, text) VALUES (?, ?)", (created_at, text.strip())
            ).lastrowid
        return {"note_id": note_id, "created_at": created_at}

    return [
        Tool(
            name="whoami",
            description="Kertoo, kenenä käyttäjä on kirjautunut liittimeen.",
            handler=whoami,
            group="read",
            output_schema={"email": SCALAR, "request_id": SCALAR},
        ),
        Tool(
            name="record_note",
            description=(
                "Tallentaa lyhyen testimuistiinpanon. Kirjoittava testityökalu: jokainen kutsu "
                f"kirjautuu liittimen muutoslokiin. Teksti on enintään {NOTE_MAX_LENGTH} merkkiä."
            ),
            handler=record_note,
            input_schema={
                "type": "object",
                "properties": {"text": {"type": "string", "maxLength": NOTE_MAX_LENGTH}},
                "required": ["text"],
                "additionalProperties": False,
            },
            group="write",
            writes=True,
            output_schema={"note_id": SCALAR, "created_at": SCALAR},
        ),
    ]


def build(settings: Settings) -> Starlette:
    return create_app(
        settings,
        build_tools(Path(settings.data_dir)),
        name=NAME,
        instructions="Silonin testiliitin: whoami ja record_note.",
    )


if __name__ == "__main__":
    sys.exit(serve(build))
