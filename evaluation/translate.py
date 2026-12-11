"""Ground truth (plain JSON from a target) -> MIRROR rule language.

Evaluation-only. Two uses:
1. Phase 3: an expressiveness check. If the rule language can't reproduce a target's
   behavior even when handed the *true* parameters, MIRROR can never learn it.
2. Later: the reference rule set that rule-discovery accuracy is scored against.

Error codes/messages are not seeded, so they are copied here from the targets' fixed
code. Known limits of the translation are listed in ``KNOWN_GAPS`` and are excluded from
the cross-check by construction of the inputs, not by special-casing the comparison.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from mirror.rules import (
    Agg,
    AssignBranch,
    BinOp,
    Clamp,
    Conjunction,
    Default,
    EndpointRules,
    ErrorBranch,
    ErrorTemplate,
    FieldRef,
    Formula,
    JsonKind,
    Lit,
    Lookup,
    Num,
    NumericRange,
    PassBranch,
    Precedence,
    RequiredField,
    ResponseTemplate,
    Rounding,
    RoundingMode,
    Threshold,
    TierBand,
    Tiered,
    TypeConstraint,
    VarRef,
)

from evaluation.ground_truth import ground_truth

KNOWN_GAPS = (
    "pricing coupons: the target parses SAVE<n>/FLAT<n> with a regex, so 'SAVE05' or "
    "non-ASCII digits are valid there; a finite Lookup table only lists canonical codes",
)

NUMBERS = (JsonKind.INTEGER, JsonKind.INTEGRAL_DECIMAL, JsonKind.FRACTIONAL_DECIMAL)
STRINGS = (JsonKind.STRING, JsonKind.NUMERIC_STRING)


def _err(status: int, code: str, field: str | None, message: str) -> ErrorTemplate:
    return ErrorTemplate(
        status=status,
        body={"error": {"code": code, "field": "${field}" if field else None, "message": message}},
    )


def _invalid_json() -> ErrorTemplate:
    return _err(400, "invalid_json", None, "invalid JSON")


def _bin(op: str, left: Any, right: Any) -> BinOp:
    return BinOp(op=op, left=left, right=right)  # type: ignore[arg-type]


# ------------------------------------------------------------------------ calculator


class _DivZero:
    """The target names field "b" in this error; it isn't a field-validation error,
    so ``${field}`` is not set there and the field is written literally."""

    @staticmethod
    def template(status: int) -> ErrorTemplate:
        return ErrorTemplate(
            status=status,
            body={
                "error": {"code": "division_by_zero", "field": "b", "message": "division by zero"}
            },
        )


_CALC_OPS = {"add": "add", "sub": "sub", "mul": "mul", "div": "div", "mod": "mod"}


def calculator_rules(gt: dict[str, Any]) -> EndpointRules:
    status = gt["validation_status"]
    verbose = gt["message_style"] == "verbose"
    rng = gt["operand_range"]
    lo, hi = Decimal(rng["min"]), Decimal(rng["max"])
    rules: list[Any] = []

    for field in ("a", "b"):
        accepted = NUMBERS + ((JsonKind.NUMERIC_STRING,) if gt["coerce_numeric_strings"] else ())
        if verbose:
            lb = "[" if rng["min_inclusive"] else "("
            rb = "]" if rng["max_inclusive"] else ")"
            range_msg = f"{field} must be in {lb}{rng['min']}, {rng['max']}{rb}"
        else:
            range_msg = f"{field} is out of range"
        rules += [
            RequiredField(
                field=field, error=_err(status, "missing_field", field, f"{field} is required")
            ),
            TypeConstraint(
                field=field,
                accepted=accepted,
                error=_err(status, "invalid_type", field, f"{field} must be a number"),
            ),
            NumericRange(
                field=field,
                min=lo,
                max=hi,
                min_inclusive=rng["min_inclusive"],
                max_inclusive=rng["max_inclusive"],
                error=_err(status, "out_of_range", field, range_msg),
            ),
        ]

    if gt["default_op"] is None:
        rules.append(
            RequiredField(field="op", error=_err(status, "missing_field", "op", "op is required"))
        )
    else:
        rules.append(Default(field="op", value=gt["default_op"]))
    rules.append(
        TypeConstraint(
            field="op",
            accepted=STRINGS,
            error=_err(status, "invalid_type", "op", "op must be a string"),
        )
    )

    a, b = FieldRef(name="a"), FieldRef(name="b")
    dz = gt["division_by_zero"]
    table: dict[str, Any] = {}
    for op in gt["ops"]:
        if op in ("min", "max"):
            compute: Any = Formula(output="result", expr=Agg(fn=op, args=(a, b)))
        else:
            compute = Formula(output="result", expr=_bin(_CALC_OPS[op], a, b))
        if op in ("div", "mod"):
            zero_branch: Any = (
                ErrorBranch(error=_DivZero.template(dz["status"]))
                if dz["behavior"] == "error"
                else AssignBranch(var="result", expr=Lit(value=None))
            )
            compute = Threshold(
                subject=b,
                op="eq",
                value=Decimal(0),
                then=zero_branch,
                otherwise=AssignBranch(var="result", expr=compute.expr),
            )
        table[op] = compute
    op_msg = f"op must be one of: {', '.join(gt['ops'])}" if verbose else "unsupported op"
    rules.append(
        Lookup(field="op", table=table, unknown=_err(status, "unsupported_op", "op", op_msg))
    )
    rules.append(
        Rounding(
            output="result",
            mode=RoundingMode(gt["rounding"]["mode"]),
            places=gt["rounding"]["places"],
        )
    )
    rules.append(Precedence(order=tuple(gt["precedence"])))

    return EndpointRules(
        method="POST",
        path="/calculate",
        rules=tuple(rules),
        response=ResponseTemplate(body={"op": "${op}", "result": "${result}"}),
        non_object_error=_err(status, "invalid_body", None, "body must be a JSON object"),
        invalid_json_error=_invalid_json(),
    )


# --------------------------------------------------------------------------- pricing


def _coupon_table(gt: dict[str, Any]) -> dict[str, Any]:
    table: dict[str, Any] = {}
    plo, phi = gt["coupon"]["percent_range"]
    flo, fhi = gt["coupon"]["flat_range"]
    for n in range(plo, phi + 1):
        table[f"SAVE{n}"] = Conjunction(
            rules=(
                Formula(output="coupon_pct", expr=Num(value=Decimal(n) / 100)),
                Formula(output="applied_coupon", expr=Lit(value=f"SAVE{n}")),
            )
        )
    for n in range(flo, fhi + 1):
        table[f"FLAT{n}"] = Conjunction(
            rules=(
                Formula(output="coupon_flat", expr=Num(value=Decimal(n))),
                Formula(output="applied_coupon", expr=Lit(value=f"FLAT{n}")),
            )
        )
    return table


def pricing_rules(gt: dict[str, Any]) -> EndpointRules:
    status = gt["validation_status"]
    coupon = gt["coupon"]
    tiers = gt["quantity_tiers"]
    rules: list[Any] = [
        RequiredField(
            field="base_price",
            error=_err(status, "missing_field", "base_price", "base_price is required"),
        ),
        TypeConstraint(
            field="base_price",
            accepted=NUMBERS,
            error=_err(status, "invalid_type", "base_price", "base_price must be a number"),
        ),
        NumericRange(
            field="base_price",
            min=Decimal(0),
            min_inclusive=False,
            max=Decimal(gt["base_price_range"]["max"]),
            error=_err(status, "out_of_range", "base_price", "base_price is out of range"),
        ),
        RequiredField(
            field="quantity",
            error=_err(status, "missing_field", "quantity", "quantity is required"),
        ),
        TypeConstraint(
            field="quantity",
            accepted=(JsonKind.INTEGER, JsonKind.INTEGRAL_DECIMAL),
            error=_err(status, "invalid_type", "quantity", "quantity must be an integer"),
        ),
        NumericRange(
            field="quantity",
            min=Decimal(1),
            max=Decimal(gt["quantity_range"]["max"]),
            error=_err(status, "out_of_range", "quantity", "quantity is out of range"),
        ),
        Default(field="customer_tier", value=gt["default_tier"], applies_to_null=True),
        TypeConstraint(
            field="customer_tier",
            accepted=STRINGS,
            error=_err(status, "invalid_type", "customer_tier", "customer_tier must be a string"),
        ),
        Lookup(
            field="customer_tier",
            table={
                name: Formula(output="multiplier", expr=Num(value=Decimal(m)))
                for name, m in gt["tier_multipliers"].items()
            },
            unknown=_err(status, "unknown_tier", "customer_tier", "unknown customer_tier"),
        ),
        TypeConstraint(
            field="coupon",
            accepted=(*STRINGS, JsonKind.NULL),
            error=_err(status, "invalid_type", "coupon", "coupon must be a string"),
        ),
        Formula(output="coupon_pct", expr=Num(value=Decimal(0))),
        Formula(output="coupon_flat", expr=Num(value=Decimal(0))),
        Formula(output="applied_coupon", expr=Lit(value=None)),
        Lookup(
            field="coupon",
            table=_coupon_table(gt),
            case_insensitive=coupon["case_insensitive"],
            unknown=(
                _err(status, "invalid_coupon", "coupon", "coupon is not valid")
                if coupon["invalid_behavior"] == "error"
                else None
            ),
        ),
        Formula(
            output="subtotal",
            expr=_bin("mul", FieldRef(name="base_price"), FieldRef(name="quantity")),
        ),
        Tiered(
            subject=FieldRef(name="quantity"),
            output="qty_discount",
            tiers=tuple(
                TierBand(lower=Decimal(t["min_quantity"]), value=Decimal(t["discount"]))
                for t in tiers
            ),
        ),
        Formula(
            output="price",
            expr=_bin(
                "mul",
                VarRef(name="subtotal"),
                _bin("sub", Num(value=Decimal(1)), VarRef(name="qty_discount")),
            ),
        ),
    ]

    def coupon_applied(base: Any) -> Any:
        pct = _bin("mul", base, _bin("sub", Num(value=Decimal(1)), VarRef(name="coupon_pct")))
        return _bin("sub", pct, VarRef(name="coupon_flat"))

    mult = VarRef(name="multiplier")
    price = VarRef(name="price")
    if coupon["stage"] == "before_multiplier":
        final_expr = _bin("mul", coupon_applied(price), mult)
    else:
        final_expr = coupon_applied(_bin("mul", price, mult))
    max_discount = Decimal(gt["max_discount"])
    rounding = gt["rounding"]
    mode = RoundingMode(rounding["mode"])
    rules += [
        Formula(output="price", expr=final_expr),
        Clamp(
            output="price",
            min=_bin("mul", VarRef(name="subtotal"), Num(value=1 - max_discount)),
        ),
        Clamp(output="price", min=Num(value=Decimal(0))),
        Threshold(
            subject=price,
            op="lt",
            value=Decimal(gt["min_order"]["value"]),
            then=ErrorBranch(
                error=_err(
                    gt["min_order"]["status"], "below_minimum", None, "order is below the minimum"
                )
            ),
            otherwise=PassBranch(),
        ),
        Rounding(output="subtotal", mode=mode, places=rounding["places"]),
        Rounding(output="price", mode=mode, places=rounding["places"]),
        Precedence(order=tuple(gt["precedence"])),
    ]
    return EndpointRules(
        method="POST",
        path="/quote",
        rules=tuple(rules),
        response=ResponseTemplate(
            body={
                "subtotal": "${subtotal}",
                "final_price": "${price}",
                "customer_tier": "${customer_tier}",
                "applied_coupon": "${applied_coupon}",
            }
        ),
        non_object_error=_err(status, "invalid_body", None, "body must be a JSON object"),
        invalid_json_error=_invalid_json(),
    )


def reference_rules(target: str, seed: int) -> EndpointRules:
    gt = ground_truth(target, seed)
    if target == "calculator":
        return calculator_rules(gt)
    if target == "pricing":
        return pricing_rules(gt)
    raise ValueError(f"unknown target {target!r}")
