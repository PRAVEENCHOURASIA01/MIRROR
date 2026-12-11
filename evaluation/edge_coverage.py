"""Edge-case coverage (architecture §9): the fraction of ground-truth boundaries with
observations within ``r`` on **both** sides.

A boundary is a value ``b`` of one request field where the target's behavior changes. It
is covered when the run sent at least one request whose value for that field lies within
``r`` of ``b`` on each side (sides as the ground truth defines them, inclusivity
included). Every observation counts, whatever the other fields were.

Boundaries counted (from ``evaluation.ground_truth``):

- calculator: the operand range's min and max, for ``a`` and ``b``, r = 0.01;
- pricing: ``base_price`` min and max (r = 0.01), ``quantity`` min and max (r = 1), and
  every quantity-tier breakpoint above 1 (r = 1).

Not counted: pricing's minimum order and maximum-discount cap. They're thresholds on a
*computed* price, not on a request field, so "both sides" has no single-field meaning.
The resolution r is a fixed choice, not something the targets publish.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from evaluation.ground_truth import ground_truth

R_DECIMAL = Decimal("0.01")
R_INTEGER = Decimal(1)


@dataclass(frozen=True)
class Boundary:
    name: str
    field: str
    value: Decimal
    r: Decimal
    strict: bool  # lower side is v < value if strict, else v <= value

    def below(self, v: Decimal) -> bool:
        return v < self.value if self.strict else v <= self.value


def _range_bounds(field: str, rng: dict[str, Any], r: Decimal) -> list[Boundary]:
    lo, hi = Decimal(str(rng["min"])), Decimal(str(rng["max"]))
    lo_inc, hi_inc = rng.get("min_inclusive", True), rng.get("max_inclusive", True)
    return [
        # min: an inclusive min is rejected below it (v < min); an exclusive one also at it.
        Boundary(f"{field} min", field, lo, r, strict=lo_inc),
        # max: an inclusive max is accepted at it (v <= max); an exclusive one is not.
        Boundary(f"{field} max", field, hi, r, strict=not hi_inc),
    ]


def boundaries(target: str, seed: int) -> list[Boundary]:
    gt = ground_truth(target, seed)
    if target == "calculator":
        rng = gt["operand_range"]
        return _range_bounds("a", rng, R_DECIMAL) + _range_bounds("b", rng, R_DECIMAL)
    out = _range_bounds("base_price", gt["base_price_range"], R_DECIMAL)
    out += _range_bounds("quantity", gt["quantity_range"], R_INTEGER)
    for tier in gt["quantity_tiers"]:
        b = Decimal(str(tier["min_quantity"]))
        if b > 1:
            out.append(Boundary(f"quantity tier at {b}", "quantity", b, R_INTEGER, strict=True))
    return out


def _number(v: Any) -> Decimal | None:
    if isinstance(v, bool) or not isinstance(v, (int, Decimal)):
        return None
    return Decimal(v)


def coverage(target: str, seed: int, requests: Iterable[Any]) -> dict[str, Any]:
    bounds = boundaries(target, seed)
    values: dict[str, list[Decimal]] = {}
    for req in requests:
        if not isinstance(req, dict):
            continue
        for field, raw in req.items():
            v = _number(raw)
            if v is not None:
                values.setdefault(field, []).append(v)
    covered = []
    for b in bounds:
        near = [v for v in values.get(b.field, []) if abs(v - b.value) <= b.r]
        if any(b.below(v) for v in near) and any(not b.below(v) for v in near):
            covered.append(b.name)
    return {
        "covered": len(covered),
        "total": len(bounds),
        "fraction": len(covered) / len(bounds) if bounds else None,
        "missed": [b.name for b in bounds if b.name not in covered],
    }
