"""The access decision (who may sign in) and the permission decision (which tool groups)."""

from __future__ import annotations

import pytest
from helpers import user_claims

from silon_mcp.config import ConfigError
from silon_mcp.oauth.access import AccessPolicy
from silon_mcp.permissions import Permissions, load_permissions

POLICY = AccessPolicy.of(emails=["Owner@Personal.example"], domains=["Example.com"])


@pytest.mark.parametrize(
    ("claims", "allowed"),
    [
        (user_claims("user@example.com"), True),
        (user_claims("owner@personal.example", hd=None), True),
        (user_claims("OWNER@personal.example", hd=None), True),
        (user_claims("other@personal.example", hd=None), False),
        (user_claims("user@example.com", hd=None), False),
        (user_claims("user@example.com", email_verified=False), False),
        (user_claims("owner@personal.example", hd=None, email_verified=False), False),
        (user_claims("user@gmail.com", hd="example.com"), False),
        (user_claims("user@sub.example.com"), False),
        ({"email_verified": True}, False),
    ],
)
def test_is_allowed(claims, allowed):
    assert POLICY.is_allowed(claims) is allowed


def test_still_allowed_follows_the_lists():
    assert POLICY.still_allowed("user@example.com")
    assert POLICY.still_allowed("owner@personal.example")
    assert not POLICY.still_allowed("other@personal.example")
    assert not POLICY.still_allowed("not-an-address")
    assert not AccessPolicy.of().still_allowed("user@example.com")


def test_domain_hint_only_when_one_domain_is_the_only_way_in():
    assert AccessPolicy.of(domains=["example.com"]).domain_hint == "example.com"
    assert POLICY.domain_hint is None
    assert AccessPolicy.of(domains=["a.example", "b.example"]).domain_hint is None


def _write(tmp_path, text: str) -> str:
    path = tmp_path / "permissions.toml"
    path.write_text(text)
    return str(path)


def test_permissions_file(tmp_path):
    path = _write(
        tmp_path,
        '[[grant]]\ndomain = "example.com"\ngroups = ["read"]\n\n'
        '[[grant]]\nemail = "Owner@Example.com"\ngroups = ["write"]\n',
    )
    permissions = load_permissions(path, {"read", "write"})
    assert permissions.allows("user@example.com", "read")
    assert not permissions.allows("user@example.com", "write")
    assert permissions.allows("owner@example.com", "write")
    assert permissions.allows("owner@example.com", "read")
    assert not permissions.allows("user@sub.example.com", "read")
    assert not permissions.allows(None, "read")


def test_no_file_opens_every_group_to_signed_in_users():
    permissions = load_permissions("", {"read"})
    assert permissions.allows("anyone@example.com", "anything")
    assert not permissions.allows(None, "read")
    assert not Permissions().allows("anyone@example.com", "read")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[[grant]]\ndomain = "example.com"\ngroups = ["admin"]\n', "unknown group admin"),
        ('[[grant]]\ngroups = ["read"]\n', "exactly one of email and domain"),
        ('[[grant]]\nemail = "x@y.example"\ndomain = "y.example"\ngroups = ["read"]\n', "exactly"),
        ('[[grant]]\nemail = "not-an-address"\ngroups = ["read"]\n', "not an email address"),
        ('[[grant]]\ndomain = "example.com"\ngroups = []\n', "non-empty list"),
        ('[[grant]]\ndomain = "example.com"\ngroups = ["read"]\nextra = 1\n', "unknown key"),
        ("[other]\n", "only [[grant]]"),
        ("not toml [", "not valid TOML"),
    ],
)
def test_invalid_permissions_file(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message.replace("[", r"\[")) as error:
        load_permissions(_write(tmp_path, text), {"read"})
    assert "x@y.example" not in str(error.value)


def test_missing_permissions_file(tmp_path):
    with pytest.raises(ConfigError, match="does not exist"):
        load_permissions(tmp_path / "missing.toml", {"read"})
