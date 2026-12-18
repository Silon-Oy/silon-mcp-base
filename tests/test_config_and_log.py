"""Settings from the environment and the JSON log line."""

from __future__ import annotations

import io
import json
import logging

import pytest

from silon_mcp import log
from silon_mcp.config import CLAUDE_REDIRECT_URIS, ConfigError, load_settings

ENV = {
    "PUBLIC_URL": "https://connector.example.com/",
    "GOOGLE_CLIENT_ID": "id",
    "GOOGLE_CLIENT_SECRET": "secret-value",
    "ALLOWED_EMAILS": "Owner@Example.com",
    "ALLOWED_REDIRECT_URIS": ",".join(CLAUDE_REDIRECT_URIS),
}


def test_load_settings():
    settings = load_settings(ENV)
    assert settings.public_url == "https://connector.example.com"
    assert settings.public_hostname == "connector.example.com"
    assert settings.allowed_emails == ("owner@example.com",)
    assert settings.allowed_domains == ()
    assert settings.allowed_redirect_uris == CLAUDE_REDIRECT_URIS
    assert settings.permissions_file == ""
    assert "secret-value" not in repr(settings)


@pytest.mark.parametrize(
    "missing", ["PUBLIC_URL", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "ALLOWED_REDIRECT_URIS"]
)
def test_required_variables(missing):
    env = {k: v for k, v in ENV.items() if k != missing}
    with pytest.raises(ConfigError, match=missing):
        load_settings(env)


def test_someone_must_be_allowed():
    env = {k: v for k, v in ENV.items() if k != "ALLOWED_EMAILS"}
    with pytest.raises(ConfigError, match="ALLOWED_EMAILS or ALLOWED_DOMAINS"):
        load_settings(env)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PUBLIC_URL", "http://connector.example.com"),
        ("PUBLIC_URL", "https://connector.example.com/?x=1"),
        ("ALLOWED_EMAILS", "not-an-address"),
        ("ALLOWED_DOMAINS", "user@example.com"),
        ("ALLOWED_REDIRECT_URIS", "http://claude.example/cb"),
        ("TOOL_TIMEOUT_SECONDS", "0"),
        ("RATE_LIMIT_PER_MINUTE", "1.5"),
        ("PORT", "70000"),
        ("LOG_LEVEL", "LOUD"),
    ],
)
def test_invalid_values_name_the_variable_not_the_value(name, value):
    with pytest.raises(ConfigError, match=name) as error:
        load_settings({**ENV, name: value})
    assert value not in str(error.value) or value in ("0", "1.5")


def test_loopback_http_is_allowed_for_development():
    settings = load_settings({**ENV, "PUBLIC_URL": "http://localhost:8000"})
    assert settings.public_url == "http://localhost:8000"


def _line(record_fields: dict, *, extra_fields=(), message="event") -> dict:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(log.JsonFormatter(extra_fields))
    logger = logging.getLogger("test.log")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info(message, extra=record_fields)
    finally:
        logger.removeHandler(handler)
    return json.loads(stream.getvalue())


def test_log_line_fields():
    token = log.request_id.set("chain-1234")
    try:
        line = _line({"tool": "echo", "unlisted": "dropped", "outcome": "ok"})
    finally:
        log.request_id.reset(token)
    assert line["level"] == "INFO"
    assert line["message"] == "event"
    assert line["logger"] == "test.log"
    assert line["timestamp"].endswith("Z")
    assert line["request_id"] == "chain-1234"
    assert line["tool"] == "echo"
    assert line["outcome"] == "ok"
    assert "unlisted" not in line


def test_connector_fields_are_opt_in():
    assert _line({"company": "a"}, extra_fields=["company"])["company"] == "a"
    assert "company" not in _line({"company": "a"})


def test_redaction():
    log.register_secret("very-secret-key")
    try:
        line = _line(
            {"reason": "key very-secret-key"},
            message="hetu 131052-308T digest "
            + "a" * 64
            + " uuid cb749469-310d-4e2b-9d3e-0123456789ab",
        )
    finally:
        log.clear_secrets()
    assert "very-secret-key" not in json.dumps(line)
    assert "131052-308T" not in line["message"]
    assert "a" * 64 not in line["message"]
    assert "cb749469-310d-4e2b-9d3e-0123456789ab" in line["message"]


def test_hash_email_is_stable_and_short():
    assert log.hash_email(" User@Example.com ") == log.hash_email("user@example.com")
    assert len(log.hash_email("user@example.com")) == 16
