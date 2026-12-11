"""Numeric helpers shared by the reference targets (Decimal only, never float)."""

from __future__ import annotations

import decimal
from decimal import Decimal
from typing import Literal

RoundingMode = Literal["half_up", "half_even", "floor", "ceil", "truncate"]
ROUNDING_MODES: tuple[RoundingMode, ...] = ("half_up", "half_even", "floor", "ceil", "truncate")

_DECIMAL_MODE: dict[RoundingMode, str] = {
    "half_up": decimal.ROUND_HALF_UP,
    "half_even": decimal.ROUND_HALF_EVEN,
    "floor": decimal.ROUND_FLOOR,
    "ceil": decimal.ROUND_CEILING,
    "truncate": decimal.ROUND_DOWN,
}

# Enough precision that intermediate results never lose digits before the final rounding.
CONTEXT = decimal.Context(prec=50, traps=[decimal.InvalidOperation, decimal.DivisionByZero])


def round_to(value: Decimal, places: int, mode: RoundingMode) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return value.quantize(quantum, rounding=_DECIMAL_MODE[mode], context=CONTEXT)


def as_number(value: object, *, coerce_strings: bool) -> Decimal | None:
    """Return the Decimal value of a JSON number (or numeric string if allowed), else None.

    Booleans are never numbers, even though ``bool`` subclasses ``int`` in Python.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if coerce_strings and isinstance(value, str):
        text = value.strip()
        if not text or text != value:
            return None
        try:
            parsed = Decimal(text)
        except decimal.InvalidOperation:
            return None
        return parsed if parsed.is_finite() else None
    return None


def is_integral(value: Decimal) -> bool:
    return value == value.to_integral_value()
