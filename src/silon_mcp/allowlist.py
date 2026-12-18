"""Allowlist filter for tool results (``allowlist-output``).

A tool result should be built by picking named values, never by removing fields from an
object of the service behind it. ``enforce`` is the second layer: it copies only the keys a
tool's output schema names, at every nesting level, so a field that the service adds later
(or a handler adds by mistake) never reaches the model. A dropped key is logged by path,
never with its value.

Schema shapes:

- ``SCALAR``: a ``str``, ``int``, ``float``, ``bool``, ``Decimal`` (returned as ``str``) or
  ``None``.
- ``{"key": schema, ...}``: an object with exactly these allowed keys.
- ``ListOf(schema)``: a list whose every item matches ``schema``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

logger = logging.getLogger(__name__)


class _Scalar:
    def __repr__(self) -> str:
        return "SCALAR"


SCALAR = _Scalar()


@dataclass(frozen=True)
class ListOf:
    item: Schema


Schema = _Scalar | ListOf | Mapping[str, Any]


class AllowlistError(TypeError):
    """A value does not have the shape its schema allows. The message names the path only."""


def enforce(value: object, schema: Schema, *, tool: str = "", path: str = "") -> Any:
    """Return a copy of ``value`` with only the keys ``schema`` allows.

    Unknown keys are dropped and logged by path. A value whose shape contradicts the schema
    raises ``AllowlistError``, so a mismatch fails closed.
    """
    where = path or "<root>"
    if isinstance(schema, _Scalar):
        if isinstance(value, Decimal):
            return str(value)
        if value is None or isinstance(value, str | int | float | bool):
            return value
        raise AllowlistError(f"Value at {where} is not a scalar")
    if isinstance(schema, ListOf):
        if not isinstance(value, list | tuple):
            raise AllowlistError(f"Value at {where} is not a list")
        return [enforce(item, schema.item, tool=tool, path=f"{path}[]") for item in value]
    if isinstance(schema, Mapping):
        if not isinstance(value, Mapping):
            raise AllowlistError(f"Value at {where} is not an object")
        result: dict[str, Any] = {}
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if key not in schema:
                logger.warning(
                    "dropped field not in allowlist", extra={"tool": tool, "field": child}
                )
                continue
            result[key] = enforce(item, schema[key], tool=tool, path=child)
        return result
    raise AllowlistError(f"Invalid schema at {where}")
