from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from targets.calculator.app import create_app
from targets.calculator.rules import CalculatorConfig, evaluate, ground_truth

SEEDS = range(50)

BASE = CalculatorConfig(
    rounding_mode="half_up",
    places=2,
    operand_min=Decimal(-1000),
    operand_max=Decimal(1000),
    min_inclusive=True,
    max_inclusive=False,
    ops=("add", "sub", "mul", "div", "mod"),
    default_op=None,
    coerce_numeric_strings=False,
    div_zero="error",
    div_zero_status=422,
    validation_status=400,
    precedence=("a", "b", "op"),
    message_style="terse",
)


def run(cfg: CalculatorConfig, payload: Any) -> tuple[int, dict[str, Any]]:
    r = evaluate(cfg, payload)
    return r.status, r.body


# ------------------------------------------------------------------ hand-computed cases


@pytest.mark.parametrize(
    ("payload", "result"),
    [
        ({"a": 6, "b": 3, "op": "add"}, Decimal("9.00")),
        ({"a": 1, "b": 3, "op": "div"}, Decimal("0.33")),
        ({"a": 2, "b": 3, "op": "div"}, Decimal("0.67")),
        ({"a": Decimal("0.005"), "b": 0, "op": "add"}, Decimal("0.01")),
        ({"a": -7, "b": 3, "op": "mod"}, Decimal("-1.00")),
    ],
)
def test_arithmetic_and_rounding(payload: dict[str, Any], result: Decimal) -> None:
    assert run(BASE, payload) == (200, {"op": payload["op"], "result": result})


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("half_up", "0.13"),
        ("half_even", "0.12"),
        ("floor", "0.12"),
        ("ceil", "0.13"),
        ("truncate", "0.12"),
    ],
)
def test_rounding_modes_on_tie(mode: str, expected: str) -> None:
    cfg = replace(BASE, rounding_mode=mode)  # type: ignore[arg-type]
    _, body = run(cfg, {"a": Decimal("0.125"), "b": 0, "op": "add"})
    assert body["result"] == Decimal(expected)


def test_range_bounds_respect_inclusivity() -> None:
    assert run(BASE, {"a": -1000, "b": 1, "op": "add"})[0] == 200  # min inclusive
    status, body = run(BASE, {"a": 1000, "b": 1, "op": "add"})  # max exclusive
    assert status == 400 and body["error"]["code"] == "out_of_range"


def test_division_by_zero_variants() -> None:
    status, body = run(BASE, {"a": 1, "b": 0, "op": "div"})
    assert status == 422 and body["error"]["code"] == "division_by_zero"
    cfg = replace(BASE, div_zero="null_result")
    assert run(cfg, {"a": 1, "b": 0, "op": "mod"}) == (200, {"op": "mod", "result": None})


def test_default_op_and_missing_op() -> None:
    assert run(BASE, {"a": 1, "b": 2})[1]["error"]["code"] == "missing_field"
    cfg = replace(BASE, default_op="mul")
    assert run(cfg, {"a": 4, "b": 2}) == (200, {"op": "mul", "result": Decimal("8.00")})


def test_numeric_string_coercion() -> None:
    assert run(BASE, {"a": "4", "b": 2, "op": "add"})[1]["error"]["code"] == "invalid_type"
    cfg = replace(BASE, coerce_numeric_strings=True)
    assert run(cfg, {"a": "4", "b": 2, "op": "add"})[0] == 200
    assert run(cfg, {"a": " 4", "b": 2, "op": "add"})[0] == 400
    assert run(cfg, {"a": "NaN", "b": 2, "op": "add"})[0] == 400


def test_booleans_are_not_numbers() -> None:
    assert run(BASE, {"a": True, "b": 2, "op": "add"})[1]["error"]["code"] == "invalid_type"


def test_unknown_op() -> None:
    assert run(BASE, {"a": 1, "b": 2, "op": "pow"})[1]["error"]["code"] == "unsupported_op"


def test_error_precedence() -> None:
    bad = {"a": "x", "op": "nope"}  # a: type, b: missing, op: unsupported
    assert run(BASE, bad)[1]["error"]["field"] == "a"
    assert run(replace(BASE, precedence=("op", "b", "a")), bad)[1]["error"]["field"] == "op"
    assert run(replace(BASE, precedence=("b", "op", "a")), bad)[1]["error"]["field"] == "b"


def test_verbose_messages_reveal_limits_terse_do_not() -> None:
    payload = {"a": 5000, "b": 1, "op": "add"}
    assert run(BASE, payload)[1]["error"]["message"] == "a is out of range"
    verbose = replace(BASE, message_style="verbose")
    assert run(verbose, payload)[1]["error"]["message"] == "a must be in [-1000, 1000)"


# ------------------------------------------------------------------------ across seeds


@pytest.mark.parametrize("seed", SEEDS)
def test_seed_example_is_valid_for_every_seed(seed: int) -> None:
    cfg = CalculatorConfig.from_seed(seed)
    status, body = run(cfg, {"a": 6, "b": 3, "op": "add"})
    assert status == 200
    assert body["result"] == Decimal(9)


def test_seeds_are_deterministic_and_varied() -> None:
    assert all(ground_truth(s) == ground_truth(s) for s in SEEDS)
    configs = [ground_truth(s) for s in SEEDS]
    for key in ("rounding", "default_op", "coerce_numeric_strings", "precedence", "ops"):
        distinct = {json.dumps(c[key], sort_keys=True) for c in configs}
        assert len(distinct) > 1, f"{key} never varies across seeds"


@pytest.mark.parametrize("seed", SEEDS)
def test_ground_truth_matches_behavior_at_range_edges(seed: int) -> None:
    gt = ground_truth(seed)
    cfg = CalculatorConfig.from_seed(seed)
    r = gt["operand_range"]
    for edge, inclusive in ((r["min"], r["min_inclusive"]), (r["max"], r["max_inclusive"])):
        status, _ = run(cfg, {"a": Decimal(edge), "b": 1, "op": "add"})
        assert (status == 200) == inclusive


# ------------------------------------------------------------------------------ HTTP


def test_http_roundtrip_is_decimal_exact() -> None:
    client = TestClient(create_app(seed=0))
    resp = client.post("/calculate", content=b'{"a": 6, "b": 3, "op": "add"}')
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    body = json.loads(resp.text, parse_float=Decimal)
    assert body["op"] == "add" and Decimal(body["result"]) == 9


def test_http_invalid_json_and_non_object() -> None:
    client = TestClient(create_app(seed=0))
    resp = client.post("/calculate", content=b"{not json")
    assert resp.status_code == 400 and resp.json()["error"]["code"] == "invalid_json"
    resp = client.post("/calculate", content=b"[1, 2]")
    assert resp.json()["error"]["code"] == "invalid_body"


def test_http_does_not_expose_openapi() -> None:
    client = TestClient(create_app(seed=0))
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/docs").status_code == 404
