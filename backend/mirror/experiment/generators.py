"""Deterministic candidate-value generators (no randomness; same inputs, same outputs)."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from mirror.experiment.vocabulary import VOCABULARY
from mirror.hypotheses.core import MISSING
from mirror.jsonutil import canonical
from mirror.rules import JsonKind, classify
from mirror.rules.kinds import NUMERIC_KINDS

_MAGNITUDES = tuple(Decimal(10) ** k for k in range(0, 13))  # 1 .. 1e12
_NICE_DIGITS = (1, 2, 5)


def quantize_to(value: Decimal, r: Decimal) -> Decimal:
    if r == 1:
        return value.to_integral_value(rounding=ROUND_HALF_EVEN)
    return value.quantize(r, rounding=ROUND_HALF_EVEN)


def niceness(value: Decimal) -> int:
    """Significant digits: 0 -> 0, 1000 -> 1, 250 -> 2, 137 -> 3, 0.01 -> 1."""
    if value == 0:
        return 0
    return len(value.normalize().as_tuple().digits)


def ladder_values(edge: Decimal, side: str, r: Decimal) -> list[Decimal]:
    """Exploration values beyond ``edge`` on one side, nearest first."""
    base = {Decimal(0)} | {m for m in _MAGNITUDES} | {-m for m in _MAGNITUDES}
    if r < 1:
        base |= {Decimal("0.01"), Decimal("-0.01"), Decimal("0.5")}
    values = [v for v in base if (v < edge if side == "min" else v > edge)]
    return sorted(values, key=lambda v: abs(v - edge))


def nice_grid(lo: Decimal, hi: Decimal, r: Decimal) -> list[Decimal]:
    """Candidate bound positions in [lo, hi]: the ends, nice numbers, and the midpoint."""
    points = {lo, hi}
    for magnitude in (Decimal(10) ** k for k in range(-2, 13)):
        for d in _NICE_DIGITS:
            for sign in (1, -1):
                v = sign * d * magnitude
                if lo < v < hi:
                    points.add(v)
    if lo < 0 < hi:
        points.add(Decimal(0))
    mid = quantize_to((lo + hi) / 2, r)
    if lo < mid < hi:
        points.add(mid)
    out = {quantize_to(p, r) for p in points}
    return sorted(p for p in out if lo <= p <= hi)


def kind_examples(base: Any) -> dict[JsonKind, Any]:
    """One value per JSON kind, close to the baseline value so other rules stay quiet."""
    n = int(Decimal(base)) if base is not MISSING and classify(base) in NUMERIC_KINDS else 1
    examples = _kind_examples(n, base)
    if base is not MISSING and any(canonical(v) == canonical(base) for v in examples.values()):
        # Never re-send the baseline value: it would be a no-op experiment.
        examples = _kind_examples(n + 1, base)
    return examples


def _kind_examples(n: int, base: Any) -> dict[JsonKind, Any]:
    string = "abc" if base == "abc" else "xyz-unknown" if isinstance(base, str) else "abc"
    return {
        JsonKind.INTEGER: n,
        JsonKind.INTEGRAL_DECIMAL: Decimal(n).quantize(Decimal("0.0")),
        JsonKind.FRACTIONAL_DECIMAL: Decimal(n) + Decimal("0.5"),
        JsonKind.NUMERIC_STRING: str(n),
        JsonKind.STRING: string,
        JsonKind.NULL: None,
        JsonKind.BOOL: True,
        JsonKind.ARRAY: [],
        JsonKind.OBJECT: {},
    }


def string_pool(response_tokens: list[str], accepted: list[str]) -> list[str]:
    """Strings to try for an enum-like field, most promising first."""
    seen: dict[str, None] = {}
    for token in response_tokens:
        seen.setdefault(token, None)
    for value in accepted:
        for variant in (value.upper(), value.lower(), value.title()):
            seen.setdefault(variant, None)
    for word in VOCABULARY:
        seen.setdefault(word, None)
    for value in accepted:
        seen.pop(value, None)
    return list(seen)
