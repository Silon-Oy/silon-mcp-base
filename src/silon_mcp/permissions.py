"""The permission decision: which signed-in user may use which tool group.

Every tool belongs to one group (``tools.Tool.group``). A permissions file grants groups to
an email address or to an email domain; grants add up, and whatever no grant allows is
denied. ``Permissions.allows`` is the single rule: the tool router checks it before every
call, and the tool listing derives the visible tools from it, so the listing never has a
rule of its own.

The file is TOML and is read once at start-up (``load_permissions``)::

    [[grant]]
    domain = "example.com"
    groups = ["read"]

    [[grant]]
    email = "owner@example.com"
    groups = ["read", "write"]

A missing or invalid file or an unknown group raises ``ConfigError``, so the server never
starts with permissions it cannot read. The error names the file, the grant and the field,
never an email address. A domain matches exactly: ``example.com`` does not cover
``sub.example.com``.

Without a permissions file (``Permissions.everyone``) every signed-in user may use every
group: the allowlist of ``oauth.access`` is then the only gate, which suits a connector with
one user.
"""

from __future__ import annotations

import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from silon_mcp.config import ConfigError

_GRANT_KEYS = frozenset({"email", "domain", "groups"})


@dataclass(frozen=True)
class Grant:
    """Groups granted to one email address or to everyone in one domain."""

    email: str | None
    domain: str | None
    groups: frozenset[str]


@dataclass(frozen=True)
class Permissions:
    grants: tuple[Grant, ...] = ()
    # True only for Permissions.everyone(): no file, every group to every signed-in user.
    open_to_all: bool = False

    @classmethod
    def everyone(cls) -> Permissions:
        return cls(open_to_all=True)

    def allows(self, email: str | None, group: str) -> bool:
        """Return True when ``email`` may use the tools of ``group``; the single rule.

        Without an email address nothing is allowed.
        """
        if not email or "@" not in email:
            return False
        if self.open_to_all:
            return True
        address = email.strip().lower()
        domain = address.rsplit("@", 1)[1]
        return any(
            (grant.email == address or grant.domain == domain) and group in grant.groups
            for grant in self.grants
        )


def load_permissions(path: Path | str, groups: Collection[str]) -> Permissions:
    """Read and check the permissions file at ``path`` against the known tool ``groups``.

    An empty ``path`` gives ``Permissions.everyone()``. A file without grants is valid and
    denies everyone.
    """
    if not str(path):
        return Permissions.everyone()
    path = Path(path)
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise ConfigError(f"Permissions file {path} does not exist") from None
    except OSError as exc:
        raise ConfigError(
            f"Permissions file {path} cannot be read ({type(exc).__name__})"
        ) from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Permissions file {path} is not valid TOML: {exc}") from None
    unknown = set(data) - {"grant"}
    if unknown:
        raise ConfigError(
            f"Permissions file {path}: unknown key {', '.join(sorted(unknown))}; only [[grant]]"
        )
    raw_grants = data.get("grant", [])
    if not isinstance(raw_grants, list) or not all(isinstance(g, dict) for g in raw_grants):
        raise ConfigError(f"Permissions file {path}: grant must be a list of [[grant]] tables")
    known = frozenset(groups)
    return Permissions(
        tuple(
            _grant(raw, f"{path}: grant {index + 1}", known) for index, raw in enumerate(raw_grants)
        )
    )


def _grant(raw: Mapping[str, Any], where: str, known: frozenset[str]) -> Grant:
    unknown = set(raw) - _GRANT_KEYS
    if unknown:
        raise ConfigError(f"Permissions file {where}: unknown key {', '.join(sorted(unknown))}")
    email = raw.get("email")
    domain = raw.get("domain")
    if (email is None) == (domain is None):
        raise ConfigError(f"Permissions file {where}: give exactly one of email and domain")
    if email is not None:
        email = _text(email, where, "email")
        local, _, host = email.rpartition("@")
        if not local or not host or "@" in local:
            raise ConfigError(f"Permissions file {where}: email is not an email address")
    else:
        domain = _text(domain, where, "domain")
        if "@" in domain:
            raise ConfigError(f"Permissions file {where}: domain must not contain @")
    value = raw.get("groups")
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item for item in value)
    ):
        raise ConfigError(f"Permissions file {where}: groups must be a non-empty list of strings")
    granted = frozenset(value)
    unknown_groups = sorted(granted - known)
    if unknown_groups:
        raise ConfigError(
            f"Permissions file {where}: unknown group {unknown_groups[0]}; "
            f"groups are {', '.join(sorted(known))}"
        )
    return Grant(email=email, domain=domain, groups=granted)


def _text(value: object, where: str, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"Permissions file {where}: {key} must be a non-empty string")
    return value.strip().lower()
