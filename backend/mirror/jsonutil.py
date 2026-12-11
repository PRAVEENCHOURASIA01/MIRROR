"""Decimal-exact JSON for MIRROR.

Every JSON number MIRROR reads is parsed as ``Decimal`` (fractions) or ``int``
(integers), and written back unchanged, so ``9.000`` stays ``9.000``. Rounding behavior
is one of the things MIRROR must learn; floats would destroy that evidence.

Deliberately independent of ``targets.common.jsonio``: MIRROR may not import targets.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

JSON = Any  # None | bool | int | Decimal | str | list[JSON] | dict[str, JSON]


def loads(text: str | bytes) -> JSON:
    """Parse JSON. Raises ``ValueError`` on invalid input (incl. NaN/Infinity literals)."""

    def _reject(token: str) -> Any:
        raise ValueError(f"non-standard JSON constant {token}")

    return json.loads(text, parse_float=Decimal, parse_constant=_reject)


def dumps(value: JSON) -> str:
    """Serialize compactly. Dict key order is preserved (it is part of observed output)."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite Decimal cannot be encoded as JSON")
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(dumps(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(str(k))}:{dumps(v)}" for k, v in value.items()) + "}"
    raise TypeError(f"cannot JSON-encode {type(value).__name__}")


def canonical(value: JSON) -> str:
    """Key-order-independent form for equality checks; numbers keep their exact text."""
    if isinstance(value, dict):
        items = sorted(value.items())
        return "{" + ",".join(f"{json.dumps(k)}:{canonical(v)}" for k, v in items) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical(v) for v in value) + "]"
    return dumps(value)
