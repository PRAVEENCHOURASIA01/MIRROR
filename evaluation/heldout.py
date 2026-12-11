"""Held-out evaluation set generator.

Independent of MIRROR by construction: it imports nothing from ``mirror``, uses its own
RNG stream (keyed on target, target seed and ``heldout_seed``), and never sees MIRROR's
experiments. It *does* read ground truth, but only as the grader would: to place
inputs on the real boundaries and to label each case with a stratum. The set is
stratified so a compatibility score can't be inflated by a set made mostly of easy
valid inputs (architecture decision P9); results must be reported per stratum.

Usage::

    uv run python -m evaluation.heldout --target pricing --seed 3 --out heldout.json
"""

from __future__ import annotations

import argparse
import json
import random
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from evaluation.ground_truth import ground_truth
from targets.common.jsonio import dumps

STRATA = ("valid_typical", "boundary", "invalid_single", "invalid_multi", "type_variant")
DEFAULT_PROPORTIONS: dict[str, float] = {
    "valid_typical": 0.35,
    "boundary": 0.25,
    "invalid_single": 0.15,
    "invalid_multi": 0.10,
    "type_variant": 0.15,
}
_MAX_ATTEMPTS_PER_CASE = 50

Request = dict[str, Any]
Generator = Callable[[random.Random, dict[str, Any]], Request]


@dataclass(frozen=True)
class HeldOutCase:
    case_id: str
    stratum: str
    method: str
    path: str
    request: Request

    def to_json(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "stratum": self.stratum,
            "method": self.method,
            "path": self.path,
            "request": self.request,
        }


# ----------------------------------------------------------------------------- helpers

_BAD_TYPES: tuple[Any, ...] = (None, True, "abc", "", [], {})


def _rand_decimal(rng: random.Random, lo: Decimal, hi: Decimal, places: int) -> Decimal:
    span = int((hi - lo) * 10**places)
    return lo + Decimal(rng.randint(0, max(span, 0))) / Decimal(10**places)


def _step(rng: random.Random) -> Decimal:
    return rng.choice((Decimal(1), Decimal("0.01"), Decimal("0.001")))


# -------------------------------------------------------------------------- calculator


def _calc_valid_operand(rng: random.Random, gt: dict[str, Any]) -> Decimal:
    r = gt["operand_range"]
    lo, hi = Decimal(r["min"]), Decimal(r["max"])
    # Mostly small, human-scale numbers; sometimes anywhere in the range.
    if rng.random() < 0.7:
        lo, hi = max(lo, Decimal(-1000)), min(hi, Decimal(1000))
    for _ in range(_MAX_ATTEMPTS_PER_CASE):
        value = _rand_decimal(rng, lo, hi, rng.choice((0, 0, 1, 2, 3)))
        if (value != lo or r["min_inclusive"]) and (value != hi or r["max_inclusive"]):
            return value
    return (lo + hi) / 2


def _calc_valid(rng: random.Random, gt: dict[str, Any]) -> Request:
    req: Request = {
        "a": _calc_valid_operand(rng, gt),
        "b": _calc_valid_operand(rng, gt),
        "op": rng.choice(gt["ops"]),
    }
    if gt["default_op"] is not None and rng.random() < 0.15:
        del req["op"]
    return req


def _calc_boundary(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _calc_valid(rng, gt)
    r = gt["operand_range"]
    kind = rng.choice(("range", "range", "zero_divisor", "rounding_tie"))
    if kind == "range":
        edge = Decimal(rng.choice((r["min"], r["max"])))
        req[rng.choice(("a", "b"))] = edge + rng.choice((-1, 0, 1)) * _step(rng)
    elif kind == "zero_divisor":
        req["b"] = Decimal(0)
        req["op"] = rng.choice([op for op in ("div", "mod") if op in gt["ops"]])
    else:
        places = gt["rounding"]["places"]
        # x.(places digits)5 lands exactly halfway between two representable results.
        tie = Decimal(rng.randint(-99, 99)) + Decimal(5) / Decimal(10 ** (places + 1))
        req.update({"a": tie, "b": Decimal(0), "op": "add"})
    return req


def _calc_invalidate(rng: random.Random, gt: dict[str, Any], req: Request, field: str) -> None:
    r = gt["operand_range"]
    if field == "op":
        choice = rng.choice(("missing", "unknown", "type"))
        if choice == "missing" and gt["default_op"] is None:
            req.pop("op", None)
        elif choice == "type":
            req["op"] = rng.choice((1, None, True, ["add"]))
        else:
            req["op"] = rng.choice(("pow", "ADD", "plus", "", "avg"))
        return
    choice = rng.choice(("missing", "type", "range"))
    if choice == "missing":
        req.pop(field, None)
    elif choice == "type":
        req[field] = rng.choice(_BAD_TYPES)
    else:
        req[field] = (
            Decimal(r["max"]) + rng.choice((1, 10, 1000))
            if rng.random() < 0.5
            else Decimal(r["min"]) - rng.choice((1, 10, 1000))
        )


def _calc_invalid_single(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _calc_valid(rng, gt)
    req.setdefault("op", rng.choice(gt["ops"]))
    _calc_invalidate(rng, gt, req, rng.choice(("a", "b", "op")))
    return req


def _calc_invalid_multi(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _calc_valid(rng, gt)
    req.setdefault("op", rng.choice(gt["ops"]))
    for field in rng.sample(("a", "b", "op"), rng.randint(2, 3)):
        _calc_invalidate(rng, gt, req, field)
    return req


def _calc_type_variant(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _calc_valid(rng, gt)
    field = rng.choice(("a", "b"))
    value = req[field]
    req[field] = rng.choice(
        (
            str(value),
            f" {value}",
            f"{value:E}" if isinstance(value, Decimal) else str(value),
            Decimal(f"{value}.0") if "." not in str(value) else value,
            int(value) if isinstance(value, Decimal) else value,
        )
    )
    return req


# ----------------------------------------------------------------------------- pricing


def _price_valid(rng: random.Random, gt: dict[str, Any]) -> Request:
    price_max = Decimal(gt["base_price_range"]["max"])
    qty_max = gt["quantity_range"]["max"]
    base = _rand_decimal(rng, Decimal("0.01"), min(price_max, Decimal(500)), 2)
    if base <= 0:
        base = Decimal("0.01")
    qty = min(qty_max, max(1, int(10 ** rng.uniform(0, 3))))
    req: Request = {"base_price": base, "quantity": qty}
    if rng.random() < 0.6:
        req["customer_tier"] = rng.choice(list(gt["tier_multipliers"]))
    if rng.random() < 0.5:
        req["coupon"] = _valid_coupon(rng, gt)
    return req


def _valid_coupon(rng: random.Random, gt: dict[str, Any]) -> str:
    kind = rng.choice(("SAVE", "FLAT"))
    lo, hi = gt["coupon"]["percent_range" if kind == "SAVE" else "flat_range"]
    return f"{kind}{rng.randint(lo, hi)}"


def _price_boundary(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _price_valid(rng, gt)
    kind = rng.choice(("qty_tier", "qty_max", "price_max", "coupon_edge", "coupon_case", "cap"))
    if kind == "qty_tier":
        edges = [t["min_quantity"] for t in gt["quantity_tiers"][1:]]
        req["quantity"] = rng.choice(edges) + rng.choice((-1, 0, 1))
    elif kind == "qty_max":
        req["quantity"] = gt["quantity_range"]["max"] + rng.choice((-1, 0, 1))
        req["base_price"] = Decimal("0.5")
    elif kind == "price_max":
        req["base_price"] = Decimal(gt["base_price_range"]["max"]) + rng.choice(
            (Decimal("-0.01"), Decimal(0), Decimal("0.01"))
        )
        req["quantity"] = 1
    elif kind == "coupon_edge":
        coupon_kind = rng.choice(("SAVE", "FLAT"))
        lo, hi = gt["coupon"]["percent_range" if coupon_kind == "SAVE" else "flat_range"]
        req["coupon"] = f"{coupon_kind}{rng.choice((lo - 1, lo, hi, hi + 1))}"
    elif kind == "coupon_case":
        req["coupon"] = _valid_coupon(rng, gt).lower()
    else:
        # Large quantity discount + big coupon: pushes toward the discount cap.
        req["quantity"] = gt["quantity_tiers"][-1]["min_quantity"]
        req["coupon"] = f"SAVE{gt['coupon']['percent_range'][1]}"
    return req


def _price_invalidate(rng: random.Random, gt: dict[str, Any], req: Request, field: str) -> None:
    if field == "base_price":
        req["base_price"] = rng.choice(
            (
                "missing",
                Decimal(0),
                Decimal("-5"),
                Decimal(gt["base_price_range"]["max"]) * 10,
                *_BAD_TYPES,
            )
        )
    elif field == "quantity":
        req["quantity"] = rng.choice(
            ("missing", 0, -3, gt["quantity_range"]["max"] + 50, Decimal("2.5"), *_BAD_TYPES)
        )
    elif field == "customer_tier":
        req["customer_tier"] = rng.choice(("diamond", "GOLD", "", 7, True))
    else:
        req["coupon"] = rng.choice(("SAVE", "SAVE999", "FREE10", "FLAT0", 10, True))
    if req.get(field) == "missing":
        del req[field]


def _price_invalid_single(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _price_valid(rng, gt)
    field = rng.choice(("base_price", "quantity", "customer_tier", "coupon"))
    _price_invalidate(rng, gt, req, field)
    return req


def _price_invalid_multi(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _price_valid(rng, gt)
    fields = ("base_price", "quantity", "customer_tier", "coupon")
    for field in rng.sample(fields, rng.randint(2, 4)):
        _price_invalidate(rng, gt, req, field)
    return req


def _price_type_variant(rng: random.Random, gt: dict[str, Any]) -> Request:
    req = _price_valid(rng, gt)
    choice = rng.choice(("qty_float", "qty_string", "price_string", "price_int", "null_optional"))
    if choice == "qty_float":
        req["quantity"] = Decimal(f"{req['quantity']}.0")
    elif choice == "qty_string":
        req["quantity"] = str(req["quantity"])
    elif choice == "price_string":
        req["base_price"] = str(req["base_price"])
    elif choice == "price_int":
        req["base_price"] = max(1, int(req["base_price"]))
    else:
        req[rng.choice(("customer_tier", "coupon"))] = None
    return req


# ------------------------------------------------------------------------------ driver

_GENERATORS: dict[str, tuple[str, str, dict[str, Generator]]] = {
    "calculator": (
        "POST",
        "/calculate",
        {
            "valid_typical": _calc_valid,
            "boundary": _calc_boundary,
            "invalid_single": _calc_invalid_single,
            "invalid_multi": _calc_invalid_multi,
            "type_variant": _calc_type_variant,
        },
    ),
    "pricing": (
        "POST",
        "/quote",
        {
            "valid_typical": _price_valid,
            "boundary": _price_boundary,
            "invalid_single": _price_invalid_single,
            "invalid_multi": _price_invalid_multi,
            "type_variant": _price_type_variant,
        },
    ),
}


def stratum_counts(n: int, proportions: dict[str, float]) -> dict[str, int]:
    """Largest-remainder apportionment so counts sum exactly to ``n``."""
    if set(proportions) != set(STRATA):
        raise ValueError(f"proportions must cover exactly {STRATA}")
    total = sum(proportions.values())
    raw = {s: n * proportions[s] / total for s in STRATA}
    counts = {s: int(raw[s]) for s in STRATA}
    leftovers = sorted(STRATA, key=lambda s: (raw[s] - counts[s], s), reverse=True)
    for s in leftovers[: n - sum(counts.values())]:
        counts[s] += 1
    return counts


def generate(
    target: str,
    target_seed: int,
    heldout_seed: int = 1000,
    n: int = 500,
    proportions: dict[str, float] | None = None,
) -> list[HeldOutCase]:
    method, path, gens = _GENERATORS[target]
    gt = ground_truth(target, target_seed)
    rng = random.Random(f"heldout:{target}:{target_seed}:{heldout_seed}")
    counts = stratum_counts(n, proportions or DEFAULT_PROPORTIONS)
    seen: set[str] = set()
    cases: list[HeldOutCase] = []
    for stratum in STRATA:
        made = 0
        attempts = 0
        while made < counts[stratum]:
            attempts += 1
            if attempts > counts[stratum] * _MAX_ATTEMPTS_PER_CASE:
                raise RuntimeError(f"could not generate enough distinct {stratum} cases")
            req = gens[stratum](rng, gt)
            key = dumps(req)
            if key in seen:
                continue
            seen.add(key)
            cases.append(HeldOutCase(f"{stratum}-{made:04d}", stratum, method, path, req))
            made += 1
    return cases


def write_cases(cases: list[HeldOutCase], out: Path) -> None:
    # Our own encoder keeps Decimals exact in the file.
    out.write_text("[\n" + ",\n".join(dumps(c.to_json()) for c in cases) + "\n]\n")


def read_cases(path: Path) -> list[HeldOutCase]:
    data = json.loads(path.read_text(), parse_float=Decimal)
    return [HeldOutCase(**item) for item in data]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target", choices=sorted(_GENERATORS), required=True)
    parser.add_argument("--seed", type=int, required=True, help="target seed")
    parser.add_argument("--heldout-seed", type=int, default=1000)
    parser.add_argument("-n", type=int, default=500)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    cases = generate(args.target, args.seed, args.heldout_seed, args.n)
    write_cases(cases, args.out)
    print(f"wrote {len(cases)} cases to {args.out}")


if __name__ == "__main__":
    main()
