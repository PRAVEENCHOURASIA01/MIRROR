"""Hidden rules of the pricing-engine target, built from a seed.

Nothing in here may be read by MIRROR. Only ``evaluation/`` may call ``ground_truth``.

Pipeline for a valid request::

    subtotal = base_price * quantity
    price    = subtotal * (1 - quantity_tier_discount)
    price    = apply tier multiplier and coupon, in the seeded order
    price    = max(price, subtotal * (1 - max_discount))      # discount cap
    price    = max(price, 0)
    reject if price < min_order (pre-rounding)
    final    = round(price)
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from targets.common.numeric import (
    CONTEXT,
    ROUNDING_MODES,
    RoundingMode,
    as_number,
    is_integral,
    round_to,
)

Field = Literal["base_price", "quantity", "customer_tier", "coupon"]
FIELDS: tuple[Field, ...] = ("base_price", "quantity", "customer_tier", "coupon")
TIER_NAMES = ("standard", "silver", "gold", "platinum")
CouponStage = Literal["before_multiplier", "after_multiplier"]
InvalidCoupon = Literal["error", "ignore"]
_COUPON_RE = re.compile(r"^(SAVE|FLAT)(\d{1,3})$")


@dataclass(frozen=True)
class QuantityTier:
    min_quantity: int  # inclusive lower bound
    discount: Decimal  # fraction, e.g. 0.05


@dataclass(frozen=True)
class PricingConfig:
    price_max: Decimal  # base_price must be in (0, price_max]
    quantity_max: int  # quantity must be an integer in [1, quantity_max]
    quantity_tiers: tuple[QuantityTier, ...]  # sorted; first has min_quantity 1, discount 0
    tier_multipliers: dict[str, Decimal]
    default_tier: str
    coupon_case_insensitive: bool
    coupon_percent_range: tuple[int, int]  # SAVE<n> valid for n in range (inclusive)
    coupon_flat_range: tuple[int, int]  # FLAT<n> valid for n in range (inclusive)
    coupon_stage: CouponStage
    invalid_coupon: InvalidCoupon
    max_discount: Decimal  # cap on total discount as fraction of subtotal
    min_order: Decimal
    rounding_mode: RoundingMode
    places: int
    validation_status: int
    min_order_status: int
    precedence: tuple[Field, ...]

    @classmethod
    def from_seed(cls, seed: int) -> PricingConfig:
        rng = random.Random(f"pricing:{seed}")
        n_breaks = rng.randint(2, 4)
        breaks = sorted(rng.sample(range(5, 501), n_breaks))
        discounts = sorted(rng.sample(range(2, 31), n_breaks))
        tiers = (
            QuantityTier(1, Decimal(0)),
            *(QuantityTier(q, Decimal(d) / 100) for q, d in zip(breaks, discounts, strict=True)),
        )
        n_names = rng.randint(2, 4)
        names = TIER_NAMES[:n_names]
        mult_pct = [100, *sorted(rng.sample(range(80, 100), n_names - 1), reverse=True)]
        multipliers = {n: Decimal(p) / 100 for n, p in zip(names, mult_pct, strict=True)}
        pct_lo = rng.choice((5, 10))
        flat_lo = rng.choice((1, 5))
        precedence = list(FIELDS)
        rng.shuffle(precedence)
        return cls(
            price_max=Decimal(rng.choice((1000, 10000, 100000))),
            quantity_max=rng.choice((100, 1000, 10000)),
            quantity_tiers=tiers,
            tier_multipliers=multipliers,
            default_tier=rng.choice(names),
            coupon_case_insensitive=rng.random() < 0.5,
            coupon_percent_range=(pct_lo, rng.choice((25, 40, 50))),
            coupon_flat_range=(flat_lo, rng.choice((20, 50, 100))),
            coupon_stage=rng.choice(("before_multiplier", "after_multiplier")),
            invalid_coupon=rng.choice(("error", "ignore")),
            max_discount=Decimal(rng.randint(30, 60)) / 100,
            min_order=Decimal(rng.choice((0, 5, 10, 25))),
            rounding_mode=rng.choice(ROUNDING_MODES),
            places=rng.choice((0, 2, 2, 2)),
            validation_status=rng.choice((400, 422)),
            min_order_status=rng.choice((400, 422)),
            precedence=tuple(precedence),
        )


@dataclass(frozen=True)
class Coupon:
    kind: Literal["SAVE", "FLAT"]
    amount: int
    code: str


@dataclass(frozen=True)
class Result:
    status: int
    body: dict[str, Any]


def _error(status: int, code: str, field: str | None, message: str) -> Result:
    return Result(status, {"error": {"code": code, "field": field, "message": message}})


def parse_coupon(cfg: PricingConfig, raw: str) -> Coupon | None:
    text = raw.upper() if cfg.coupon_case_insensitive else raw
    match = _COUPON_RE.match(text)
    if match is None:
        return None
    kind = match.group(1)
    amount = int(match.group(2))
    lo, hi = cfg.coupon_percent_range if kind == "SAVE" else cfg.coupon_flat_range
    if not lo <= amount <= hi:
        return None
    return Coupon(kind, amount, text)  # type: ignore[arg-type]


def _field_error(cfg: PricingConfig, field: Field, payload: dict[str, Any]) -> Result | None:
    status = cfg.validation_status
    if field == "base_price":
        if "base_price" not in payload:
            return _error(status, "missing_field", field, "base_price is required")
        price = as_number(payload[field], coerce_strings=False)
        if price is None:
            return _error(status, "invalid_type", field, "base_price must be a number")
        if not (Decimal(0) < price <= cfg.price_max):
            return _error(status, "out_of_range", field, "base_price is out of range")
        return None
    if field == "quantity":
        if "quantity" not in payload:
            return _error(status, "missing_field", field, "quantity is required")
        qty = as_number(payload[field], coerce_strings=False)
        if qty is None or not is_integral(qty):
            return _error(status, "invalid_type", field, "quantity must be an integer")
        if not (1 <= qty <= cfg.quantity_max):
            return _error(status, "out_of_range", field, "quantity is out of range")
        return None
    if field == "customer_tier":
        tier = payload.get("customer_tier")
        if tier is None:
            return None  # absent or null -> default tier
        if not isinstance(tier, str):
            return _error(status, "invalid_type", field, "customer_tier must be a string")
        if tier not in cfg.tier_multipliers:
            return _error(status, "unknown_tier", field, "unknown customer_tier")
        return None
    # coupon
    coupon = payload.get("coupon")
    if coupon is None:
        return None
    if not isinstance(coupon, str):
        return _error(status, "invalid_type", field, "coupon must be a string")
    if parse_coupon(cfg, coupon) is None and cfg.invalid_coupon == "error":
        return _error(status, "invalid_coupon", field, "coupon is not valid")
    return None


def quantity_discount(cfg: PricingConfig, quantity: int) -> Decimal:
    discount = Decimal(0)
    for tier in cfg.quantity_tiers:
        if quantity >= tier.min_quantity:
            discount = tier.discount
    return discount


def _apply_coupon(price: Decimal, coupon: Coupon | None) -> Decimal:
    if coupon is None:
        return price
    if coupon.kind == "SAVE":
        return CONTEXT.multiply(price, 1 - Decimal(coupon.amount) / 100)
    return CONTEXT.subtract(price, Decimal(coupon.amount))


def evaluate(cfg: PricingConfig, payload: Any) -> Result:
    if not isinstance(payload, dict):
        return _error(cfg.validation_status, "invalid_body", None, "body must be a JSON object")

    for field in cfg.precedence:
        err = _field_error(cfg, field, payload)
        if err is not None:
            return err

    base = as_number(payload["base_price"], coerce_strings=False)
    qty_dec = as_number(payload["quantity"], coerce_strings=False)
    assert base is not None and qty_dec is not None
    quantity = int(qty_dec)
    tier = payload.get("customer_tier") or cfg.default_tier
    raw_coupon = payload.get("coupon")
    coupon = parse_coupon(cfg, raw_coupon) if isinstance(raw_coupon, str) else None
    multiplier = cfg.tier_multipliers[tier]

    subtotal = CONTEXT.multiply(base, Decimal(quantity))
    price = CONTEXT.multiply(subtotal, 1 - quantity_discount(cfg, quantity))
    if cfg.coupon_stage == "before_multiplier":
        price = CONTEXT.multiply(_apply_coupon(price, coupon), multiplier)
    else:
        price = _apply_coupon(CONTEXT.multiply(price, multiplier), coupon)
    price = max(price, CONTEXT.multiply(subtotal, 1 - cfg.max_discount))
    price = max(price, Decimal(0))

    if price < cfg.min_order:
        return _error(cfg.min_order_status, "below_minimum", None, "order is below the minimum")

    return Result(
        200,
        {
            "subtotal": round_to(subtotal, cfg.places, cfg.rounding_mode),
            "final_price": round_to(price, cfg.places, cfg.rounding_mode),
            "customer_tier": tier,
            "applied_coupon": coupon.code if coupon else None,
        },
    )


def ground_truth(seed: int) -> dict[str, Any]:
    """Seeded hidden parameters as plain JSON-able data. Evaluation harness only."""
    cfg = PricingConfig.from_seed(seed)
    return {
        "target": "pricing",
        "seed": seed,
        "base_price_range": {"min": "0", "min_inclusive": False, "max": str(cfg.price_max)},
        "quantity_range": {"min": 1, "max": cfg.quantity_max, "integer": True},
        "quantity_tiers": [
            {"min_quantity": t.min_quantity, "discount": str(t.discount)}
            for t in cfg.quantity_tiers
        ],
        "tier_multipliers": {k: str(v) for k, v in cfg.tier_multipliers.items()},
        "default_tier": cfg.default_tier,
        "coupon": {
            "case_insensitive": cfg.coupon_case_insensitive,
            "percent_range": list(cfg.coupon_percent_range),
            "flat_range": list(cfg.coupon_flat_range),
            "stage": cfg.coupon_stage,
            "invalid_behavior": cfg.invalid_coupon,
        },
        "max_discount": str(cfg.max_discount),
        "min_order": {"value": str(cfg.min_order), "status": cfg.min_order_status},
        "rounding": {"mode": cfg.rounding_mode, "places": cfg.places},
        "validation_status": cfg.validation_status,
        "precedence": list(cfg.precedence),
    }
