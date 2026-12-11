"""Decimal-exact JSON I/O shared by the reference targets.

The standard ``json`` module cannot emit a ``Decimal`` as a bare JSON number, and
FastAPI's default encoder turns ``Decimal`` into a float or a string. Both would
blur rounding behavior, which is one of the hidden rules MIRROR must discover, so
the targets render JSON themselves.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from fastapi import Response

JSONValue = Any


def parse_body(raw: bytes) -> JSONValue:
    """Parse a request body, keeping floats exact. Raises ``ValueError`` on bad JSON."""
    return json.loads(raw, parse_float=Decimal)


def dumps(value: JSONValue) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite Decimal cannot be encoded as JSON")
        # Plain notation; normalize -0 to 0 so the wire format is stable.
        if value.is_zero():
            value = abs(value)
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ",".join(dumps(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(str(k))}:{dumps(v)}" for k, v in value.items()) + "}"
    raise TypeError(f"cannot encode {type(value).__name__}")


def json_response(status: int, body: JSONValue) -> Response:
    return Response(content=dumps(body), status_code=status, media_type="application/json")
