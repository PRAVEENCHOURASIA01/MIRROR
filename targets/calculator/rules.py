"""Hidden rules of the calculator target, built from a seed.

Nothing in here may be read by MIRROR. Only ``evaluation/`` may call ``ground_truth``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from targets.common.numeric import (
    CONTEXT,
    ROUNDING_MODES,
    RoundingMode,
    as_number,
    round_to,
)

Field = Literal["a", "b", "op"]
FIELDS: tuple[Field, ...] = ("a", "b", "op")
BASE_OPS = ("add", "sub", "mul", "div")
OPTIONAL_OPS = ("mod", "min", "max")
DivZero = Literal["error", "null_result"]
MessageStyle = Literal["verbose", "terse"]


@dataclass(frozen=True)
class CalculatorConfig:
    rounding_mode: RoundingMode
    places: int
    operand_min: Decimal
    operand_max: Decimal
    min_inclusive: bool
    max_inclusive: bool
    ops: tuple[str, ...]
    default_op: str | None  # None means op is required
    coerce_numeric_strings: bool
    div_zero: DivZero
    div_zero_status: int
    validation_status: int
    precedence: tuple[Field, ...]  # first field in this order with an error wins
    message_style: MessageStyle

    @classmethod
    def from_seed(cls, seed: int) -> CalculatorConfig:
        rng = random.Random(f"calculator:{seed}")
        limit = Decimal(10) ** rng.randint(3, 6)
        ops = BASE_OPS + tuple(op for op in OPTIONAL_OPS if rng.random() < 0.5)
        precedence = list(FIELDS)
        rng.shuffle(precedence)
        return cls(
            rounding_mode=rng.choice(ROUNDING_MODES),
            places=rng.randint(0, 4),
            operand_min=-limit if rng.random() < 0.7 else Decimal(0),
            operand_max=limit,
            min_inclusive=rng.random() < 0.5,
            max_inclusive=rng.random() < 0.5,
            ops=ops,
            default_op=rng.choice(ops) if rng.random() < 0.5 else None,
            coerce_numeric_strings=rng.random() < 0.5,
            div_zero=rng.choice(("error", "null_result")),
            div_zero_status=rng.choice((400, 422)),
            validation_status=rng.choice((400, 422)),
            precedence=tuple(precedence),
            message_style=rng.choice(("verbose", "terse")),
        )


@dataclass(frozen=True)
class Result:
    status: int
    body: dict[str, Any]


def _error(status: int, code: str, field: str | None, message: str) -> Result:
    return Result(status, {"error": {"code": code, "field": field, "message": message}})


def _in_range(cfg: CalculatorConfig, value: Decimal) -> bool:
    low_ok = value >= cfg.operand_min if cfg.min_inclusive else value > cfg.operand_min
    high_ok = value <= cfg.operand_max if cfg.max_inclusive else value < cfg.operand_max
    return low_ok and high_ok


def _field_error(cfg: CalculatorConfig, field: Field, payload: dict[str, Any]) -> Result | None:
    status = cfg.validation_status
    verbose = cfg.message_style == "verbose"
    if field == "op":
        if "op" not in payload:
            if cfg.default_op is not None:
                return None
            return _error(status, "missing_field", "op", "op is required")
        op = payload["op"]
        if not isinstance(op, str):
            return _error(status, "invalid_type", "op", "op must be a string")
        if op not in cfg.ops:
            msg = f"op must be one of: {', '.join(cfg.ops)}" if verbose else "unsupported op"
            return _error(status, "unsupported_op", "op", msg)
        return None

    if field not in payload:
        return _error(status, "missing_field", field, f"{field} is required")
    number = as_number(payload[field], coerce_strings=cfg.coerce_numeric_strings)
    if number is None:
        return _error(status, "invalid_type", field, f"{field} must be a number")
    if not _in_range(cfg, number):
        if verbose:
            lo = "[" if cfg.min_inclusive else "("
            hi = "]" if cfg.max_inclusive else ")"
            msg = f"{field} must be in {lo}{cfg.operand_min}, {cfg.operand_max}{hi}"
        else:
            msg = f"{field} is out of range"
        return _error(status, "out_of_range", field, msg)
    return None


def _apply(op: str, a: Decimal, b: Decimal) -> Decimal:
    if op == "add":
        return CONTEXT.add(a, b)
    if op == "sub":
        return CONTEXT.subtract(a, b)
    if op == "mul":
        return CONTEXT.multiply(a, b)
    if op == "div":
        return CONTEXT.divide(a, b)
    if op == "mod":
        return CONTEXT.remainder(a, b)  # sign follows the dividend
    if op == "min":
        return min(a, b)
    if op == "max":
        return max(a, b)
    raise ValueError(f"unknown op {op}")


def evaluate(cfg: CalculatorConfig, payload: Any) -> Result:
    if not isinstance(payload, dict):
        return _error(cfg.validation_status, "invalid_body", None, "body must be a JSON object")

    for field in cfg.precedence:
        err = _field_error(cfg, field, payload)
        if err is not None:
            return err

    op = payload.get("op", cfg.default_op)
    assert isinstance(op, str)
    a = as_number(payload["a"], coerce_strings=cfg.coerce_numeric_strings)
    b = as_number(payload["b"], coerce_strings=cfg.coerce_numeric_strings)
    assert a is not None and b is not None

    if op in ("div", "mod") and b == 0:
        if cfg.div_zero == "error":
            return _error(cfg.div_zero_status, "division_by_zero", "b", "division by zero")
        return Result(200, {"op": op, "result": None})

    raw = _apply(op, a, b)
    return Result(200, {"op": op, "result": round_to(raw, cfg.places, cfg.rounding_mode)})


def ground_truth(seed: int) -> dict[str, Any]:
    """Seeded hidden parameters as plain JSON-able data. Evaluation harness only."""
    cfg = CalculatorConfig.from_seed(seed)
    return {
        "target": "calculator",
        "seed": seed,
        "rounding": {"mode": cfg.rounding_mode, "places": cfg.places},
        "operand_range": {
            "min": str(cfg.operand_min),
            "max": str(cfg.operand_max),
            "min_inclusive": cfg.min_inclusive,
            "max_inclusive": cfg.max_inclusive,
        },
        "ops": list(cfg.ops),
        "default_op": cfg.default_op,
        "coerce_numeric_strings": cfg.coerce_numeric_strings,
        "division_by_zero": {"behavior": cfg.div_zero, "status": cfg.div_zero_status},
        "validation_status": cfg.validation_status,
        "precedence": list(cfg.precedence),
        "message_style": cfg.message_style,
    }
