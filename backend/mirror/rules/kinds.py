"""JSON value kinds: a *partition* of every JSON value into exactly one kind.

TypeConstraint rules are expressed as a set of accepted kinds. Making the kinds a
partition keeps the hypothesis space for "which types does this field accept?" finite
(2^9 at most, far fewer in practice) and every candidate input maps to one kind.
"""

from __future__ import annotations

import decimal
from decimal import Decimal
from enum import StrEnum
from typing import Any


class JsonKind(StrEnum):
    NULL = "null"
    BOOL = "bool"
    INTEGER = "integer"  # JSON integer literal: 3
    INTEGRAL_DECIMAL = "integral_decimal"  # JSON fraction literal with integral value: 3.0, 1e2
    FRACTIONAL_DECIMAL = "fractional_decimal"  # 2.5
    NUMERIC_STRING = "numeric_string"  # "12", "-0.5", "1e3": no surrounding whitespace
    STRING = "string"  # any other string, including ""
    ARRAY = "array"
    OBJECT = "object"


NUMERIC_KINDS = frozenset(
    {JsonKind.INTEGER, JsonKind.INTEGRAL_DECIMAL, JsonKind.FRACTIONAL_DECIMAL}
)


def parse_numeric_string(text: str) -> Decimal | None:
    if not text or text != text.strip():
        return None
    try:
        value = Decimal(text)
    except decimal.InvalidOperation:
        return None
    return value if value.is_finite() else None


def classify(value: Any) -> JsonKind:
    if value is None:
        return JsonKind.NULL
    if isinstance(value, bool):  # before int: bool subclasses int
        return JsonKind.BOOL
    if isinstance(value, int):
        return JsonKind.INTEGER
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite Decimal is not a JSON value")
        return (
            JsonKind.INTEGRAL_DECIMAL
            if value == value.to_integral_value()
            else JsonKind.FRACTIONAL_DECIMAL
        )
    if isinstance(value, str):
        return (
            JsonKind.NUMERIC_STRING if parse_numeric_string(value) is not None else JsonKind.STRING
        )
    if isinstance(value, list):
        return JsonKind.ARRAY
    if isinstance(value, dict):
        return JsonKind.OBJECT
    raise TypeError(f"not a JSON value: {type(value).__name__}")


def numeric_value(value: Any) -> Decimal | None:
    """Decimal value of a JSON number or numeric string, else None."""
    kind = classify(value)
    if kind in NUMERIC_KINDS:
        return Decimal(value)
    if kind is JsonKind.NUMERIC_STRING:
        return parse_numeric_string(value)
    return None
