"""Approval form: a person confirms a tool call in the client before the tool runs.

A tool with ``Tool.approval`` never runs on the model's word alone. The first call returns a
form instead of a result (``InputRequiredResult``, MCP 2026-07-28). The client shows the form to
the user and repeats the call with the answer, and only then does the tool run. A client that
cannot show a form, or an unattended run, gets a refusal.

What makes the answer trustworthy:

- The state between the rounds is sealed by the SDK's ``RequestStateBoundary`` (``tools.
  build_server`` installs it): it holds only for the same user, tool and arguments, and for
  ``APPROVAL_TTL_SECONDS``. The key lives in this process, so a restart voids open forms.
- Each form is good for one answer (``Approvals.answered``), so a repeated answer cannot run a
  tool twice.
- The form's text is built again when the answer arrives. If it differs, the thing the user
  approved is no longer what would happen, and the new form is shown instead.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import mcp_types as types

APPROVAL_TTL_SECONDS = 600.0
FORM_KEY = "approval"
FIELD = "decision"


@dataclass(frozen=True)
class ApprovalForm:
    """What the user is asked. The texts are shown as they are, so write them for the user."""

    message: str
    approve: str = "Approve"
    decline: str = "Do not approve"
    title: str = "Decision"

    def digest(self) -> str:
        return hashlib.sha256(self.message.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Round:
    """The approval part of one incoming call."""

    # True when the client can show a form and send the answer back.
    can_ask: bool = False
    responses: Mapping[str, Any] | None = None
    # The state this server sealed on the previous round, already verified and opened.
    state: str | None = None


class Approvals:
    """Builds the forms and judges the answers."""

    def __init__(self, ttl_seconds: float = APPROVAL_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._used: dict[str, float] = {}

    def ask(self, form: ApprovalForm, user_email: str) -> types.InputRequiredResult:
        schema = {
            "type": "object",
            "properties": {
                FIELD: {"type": "string", "title": form.title, "enum": [form.approve, form.decline]}
            },
            "required": [FIELD],
        }
        request = types.ElicitRequest(
            params=types.ElicitRequestFormParams(message=form.message, requested_schema=schema)
        )
        state = {"id": secrets.token_hex(16), "user": user_email, "form": form.digest()}
        return types.InputRequiredResult(
            input_requests={FORM_KEY: request}, request_state=json.dumps(state)
        )

    def answered(self, current: Round, user_email: str) -> str | None:
        """The digest of the form this call answers, or None when the call answers none.

        The form is used up by the call, whatever the answer was.
        """
        if current.state is None:
            return None
        try:
            state = json.loads(current.state)
            form_id, user, digest = state["id"], state["user"], state["form"]
        except (ValueError, KeyError, TypeError):
            return None
        now = time.monotonic()
        self._used = {key: end for key, end in self._used.items() if end > now}
        if user != user_email or form_id in self._used:
            return None
        self._used[form_id] = now + self._ttl
        return digest

    @staticmethod
    def approved(form: ApprovalForm, current: Round) -> bool:
        """True only for an explicit approval; a decline, a dismissal or no answer is False."""
        answer = (current.responses or {}).get(FORM_KEY)
        return (
            isinstance(answer, types.ElicitResult)
            and answer.action == "accept"
            and (answer.content or {}).get(FIELD) == form.approve
        )
