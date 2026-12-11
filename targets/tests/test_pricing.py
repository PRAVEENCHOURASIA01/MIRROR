from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from targets.pricing.app import create_app
from targets.pricing.rules import PricingConfig, QuantityTier, evaluate, ground_truth

SEEDS = range(50)

BASE = PricingConfig(
    price_max=Decimal(1000),
    quantity_max=100,
    quantity_tiers=(
        QuantityTier(1, Decimal(0)),
        QuantityTier(10, Decimal("0.05")),
        QuantityTier(50, Decimal("0.10")),
    ),
    tier_multipliers={"standard": Decimal(1), "gold": Decimal("0.90")},
    default_tier="standard",
    coupon_case_insensitive=False,
    coupon_percent_range=(5, 25),
    coupon_flat_range=(1, 20),
    coupon_stage="after_multiplier",
    invalid_coupon="error",
    max_discount=Decimal("0.30"),
    min_order=Decimal(10),
    rounding_mode="half_up",
    places=2,
    validation_status=422,
    min_order_status=400,
    precedence=("base_price", "quantity", "customer_tier", "coupon"),
)


def run(cfg: PricingConfig, payload: Any) -> tuple[int, dict[str, Any]]:
    r = evaluate(cfg, payload)
    return r.status, r.body


def final(cfg: PricingConfig, payload: Any) -> Decimal:
    status, body = run(cfg, payload)
    assert status == 200, body
    value = body["final_price"]
    assert isinstance(value, Decimal)
    return value


# ------------------------------------------------------------------ hand-computed cases


def test_plain_quote() -> None:
    status, body = run(BASE, {"base_price": Decimal("20.00"), "quantity": 3})
    assert status == 200
    assert body == {
        "subtotal": Decimal("60.00"),
        "final_price": Decimal("60.00"),
        "customer_tier": "standard",
        "applied_coupon": None,
    }


@pytest.mark.parametrize(
    ("quantity", "expected"),
    [(9, "90.00"), (10, "95.00"), (49, "465.50"), (50, "450.00")],
)
def test_quantity_tiers(quantity: int, expected: str) -> None:
    assert final(BASE, {"base_price": 10, "quantity": quantity}) == Decimal(expected)


def test_tier_multiplier_and_percent_coupon() -> None:
    # 100 * 0.9 = 90; SAVE10 -> 81
    payload = {"base_price": 100, "quantity": 1, "customer_tier": "gold", "coupon": "SAVE10"}
    assert final(BASE, payload) == Decimal("81.00")


def test_flat_coupon_stage_matters() -> None:
    payload = {"base_price": 100, "quantity": 1, "customer_tier": "gold", "coupon": "FLAT10"}
    assert final(BASE, payload) == Decimal("80.00")  # 100*0.9 - 10
    before = replace(BASE, coupon_stage="before_multiplier")
    assert final(before, payload) == Decimal("81.00")  # (100-10)*0.9


def test_discount_cap() -> None:
    # 60 units of 10 = 600; qty discount 10% -> 540; gold -> 486; SAVE25 -> 364.5 (39% off)
    # cap 30% -> 420
    payload = {"base_price": 10, "quantity": 60, "customer_tier": "gold", "coupon": "SAVE25"}
    assert final(BASE, payload) == Decimal("420.00")


def test_minimum_order() -> None:
    status, body = run(BASE, {"base_price": Decimal("9.99"), "quantity": 1})
    assert status == 400 and body["error"]["code"] == "below_minimum"
    assert final(BASE, {"base_price": 10, "quantity": 1}) == Decimal("10.00")


def test_rounding_of_final_price() -> None:
    # 3 * 3.335 = 10.005 -> half_up 10.01, half_even 10.00, floor 10.00
    payload = {"base_price": Decimal("3.335"), "quantity": 3}
    assert final(BASE, payload) == Decimal("10.01")
    assert final(replace(BASE, rounding_mode="half_even"), payload) == Decimal("10.00")
    assert final(replace(BASE, rounding_mode="floor"), payload) == Decimal("10.00")
    assert final(replace(BASE, places=0), payload) == Decimal("10")


@pytest.mark.parametrize(
    ("payload", "code", "field"),
    [
        ({"quantity": 1}, "missing_field", "base_price"),
        ({"base_price": 0, "quantity": 1}, "out_of_range", "base_price"),
        ({"base_price": 1001, "quantity": 1}, "out_of_range", "base_price"),
        ({"base_price": "20", "quantity": 1}, "invalid_type", "base_price"),
        ({"base_price": 20, "quantity": Decimal("2.5")}, "invalid_type", "quantity"),
        ({"base_price": 20, "quantity": 101}, "out_of_range", "quantity"),
        ({"base_price": 20, "quantity": 1, "customer_tier": "GOLD"}, "unknown_tier", None),
        ({"base_price": 20, "quantity": 1, "coupon": "SAVE30"}, "invalid_coupon", None),
        ({"base_price": 20, "quantity": 1, "coupon": "save10"}, "invalid_coupon", None),
    ],
)
def test_validation_errors(payload: dict[str, Any], code: str, field: str | None) -> None:
    status, body = run(BASE, payload)
    assert status == 422
    assert body["error"]["code"] == code
    if field:
        assert body["error"]["field"] == field


def test_integral_float_quantity_is_accepted() -> None:
    assert final(BASE, {"base_price": 20, "quantity": Decimal("3.0")}) == Decimal("60.00")


def test_coupon_case_insensitive_and_ignore_mode() -> None:
    ci = replace(BASE, coupon_case_insensitive=True)
    status, body = run(ci, {"base_price": 100, "quantity": 1, "coupon": "save10"})
    assert status == 200 and body["applied_coupon"] == "SAVE10"
    ignore = replace(BASE, invalid_coupon="ignore")
    status, body = run(ignore, {"base_price": 100, "quantity": 1, "coupon": "BOGUS"})
    assert status == 200 and body["applied_coupon"] is None
    assert body["final_price"] == Decimal("100.00")


def test_null_optional_fields_use_defaults() -> None:
    payload = {"base_price": 20, "quantity": 1, "customer_tier": None, "coupon": None}
    assert run(BASE, payload)[1]["customer_tier"] == "standard"


def test_error_precedence() -> None:
    bad = {"base_price": -1, "quantity": "x", "coupon": "NOPE"}
    assert run(BASE, bad)[1]["error"]["field"] == "base_price"
    flipped = replace(BASE, precedence=("coupon", "quantity", "customer_tier", "base_price"))
    assert run(flipped, bad)[1]["error"]["field"] == "coupon"


# ------------------------------------------------------------------------ across seeds


@pytest.mark.parametrize("seed", SEEDS)
def test_seed_example_is_valid_for_every_seed(seed: int) -> None:
    cfg = PricingConfig.from_seed(seed)
    status, body = run(cfg, {"base_price": Decimal("20.0"), "quantity": 3})
    assert status == 200, body


@pytest.mark.parametrize("seed", SEEDS)
def test_config_invariants(seed: int) -> None:
    cfg = PricingConfig.from_seed(seed)
    mins = [t.min_quantity for t in cfg.quantity_tiers]
    discounts = [t.discount for t in cfg.quantity_tiers]
    assert mins[0] == 1 and mins == sorted(set(mins))
    assert discounts == sorted(discounts) and discounts[0] == 0
    assert cfg.default_tier in cfg.tier_multipliers
    assert all(Decimal("0.8") <= m <= 1 for m in cfg.tier_multipliers.values())
    assert 0 < cfg.max_discount < 1


@pytest.mark.parametrize("seed", SEEDS)
def test_ground_truth_tiers_match_behavior(seed: int) -> None:
    gt = ground_truth(seed)
    cfg = PricingConfig.from_seed(seed)
    cfg = replace(cfg, min_order=Decimal(0), max_discount=Decimal("0.99"), places=4)
    for tier in gt["quantity_tiers"]:
        q = tier["min_quantity"]
        if q > cfg.quantity_max:
            continue
        payload = {"base_price": 1, "quantity": q, "customer_tier": cfg.default_tier}
        mult = cfg.tier_multipliers[cfg.default_tier]
        expected = Decimal(q) * (1 - Decimal(tier["discount"])) * mult
        assert abs(final(cfg, payload) - expected) < Decimal("0.0001")


def test_seeds_are_varied() -> None:
    configs = [ground_truth(s) for s in SEEDS]
    for key in ("quantity_tiers", "default_tier", "coupon", "rounding", "precedence"):
        distinct = {json.dumps(c[key], sort_keys=True) for c in configs}
        assert len(distinct) > 1, f"{key} never varies across seeds"


def test_http_roundtrip() -> None:
    client = TestClient(create_app(seed=0))
    resp = client.post("/quote", content=b'{"base_price": 20.0, "quantity": 3}')
    assert resp.status_code == 200
    body = json.loads(resp.text, parse_float=Decimal)
    assert set(body) == {"subtotal", "final_price", "customer_tier", "applied_coupon"}
