"""Decimal arithmetic context and rounding (never floats)."""

from __future__ import annotations

import decimal
from decimal import Decimal
from enum import StrEnum


class RoundingMode(StrEnum):
    HALF_UP = "half_up"  # ties away from zero
    HALF_EVEN = "half_even"  # banker's rounding
    FLOOR = "floor"  # toward -inf
    CEIL = "ceil"  # toward +inf
    TRUNCATE = "truncate"  # toward zero


_MODES = {
    RoundingMode.HALF_UP: decimal.ROUND_HALF_UP,
    RoundingMode.HALF_EVEN: decimal.ROUND_HALF_EVEN,
    RoundingMode.FLOOR: decimal.ROUND_FLOOR,
    RoundingMode.CEIL: decimal.ROUND_CEILING,
    RoundingMode.TRUNCATE: decimal.ROUND_DOWN,
}

# 50 significant digits: intermediate results never lose precision before the explicit
# Rounding rule, for any operands a JSON API plausibly accepts.
CONTEXT = decimal.Context(
    prec=50,
    traps=[decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
)


def round_decimal(value: Decimal, places: int, mode: RoundingMode) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=_MODES[mode], context=CONTEXT)
