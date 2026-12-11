"""Score a discovery report against ground truth.

Validation families (Phase 4a) are scored here; computation behaviors (Phase 4b) in
``computation_accuracy``.

Comparison is *semantic*: two rules match if they behave the same on the field's
domain, e.g. on an integer field ``min 0 exclusive`` equals ``min 1 inclusive``.
Each behavior gets one verdict:

- ``correct``: the reported rule (confirmed or inferred) matches the truth;
- ``wrong``: a rule was reported and it doesn't match;
- ``missed``: nothing reported (unresolved / not started) where the truth has a rule;
- ``expected_gap``: a documented limitation (e.g. pattern-shaped coupon codes).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from evaluation.ground_truth import ground_truth

NUMBERS = {"integer", "integral_decimal", "fractional_decimal"}
STRINGS = {"string", "numeric_string"}


@dataclass(frozen=True)
class Verdict:
    key: str
    family: str
    verdict: str  # correct | wrong | missed | expected_gap
    status: str  # what MIRROR reported: confirmed | inferred | unresolved | not_started
    detail: str


def _lower(rule: dict[str, Any] | None, integer: bool) -> Decimal | None:
    """Smallest accepted value (integers) or (bound, inclusive) folded into one number."""
    if rule is None or rule.get("kind") == "none" or rule.get("min") is None:
        return None
    b, inc = Decimal(rule["min"]), rule["min_inclusive"]
    if integer:
        return Decimal(math.ceil(b)) if inc else Decimal(math.floor(b) + 1)
    return b if inc else b + Decimal("1e-9")


def _upper(rule: dict[str, Any] | None, integer: bool) -> Decimal | None:
    if rule is None or rule.get("kind") == "none" or rule.get("max") is None:
        return None
    b, inc = Decimal(rule["max"]), rule["max_inclusive"]
    if integer:
        return Decimal(math.floor(b)) if inc else Decimal(math.ceil(b) - 1)
    return b if inc else b - Decimal("1e-9")


def _truth_calculator(gt: dict[str, Any]) -> dict[str, Any]:
    r = gt["operand_range"]
    numbers = NUMBERS | ({"numeric_string"} if gt["coerce_numeric_strings"] else set())
    lo = {"kind": "range", "min": r["min"], "min_inclusive": r["min_inclusive"]}
    hi = {"kind": "range", "max": r["max"], "max_inclusive": r["max_inclusive"]}
    truth: dict[str, Any] = {}
    for f in ("a", "b"):
        truth[f"required::{f}"] = True
        truth[f"type::{f}"] = numbers
        truth[f"range_min::{f}"] = (lo, False)
        truth[f"range_max::{f}"] = (hi, False)
    truth["required::op"] = gt["default_op"] is None
    truth["type::op"] = STRINGS
    truth["lookup::op"] = (set(gt["ops"]), False)
    truth["default::op"] = (gt["default_op"], False) if gt["default_op"] else None
    truth["precedence::*"] = list(gt["precedence"])
    return truth


def _truth_pricing(gt: dict[str, Any]) -> dict[str, Any]:
    coupon = gt["coupon"]
    return {
        "required::base_price": True,
        "type::base_price": NUMBERS,
        "range_min::base_price": ({"kind": "range", "min": "0", "min_inclusive": False}, False),
        "range_max::base_price": (
            {"kind": "range", "max": gt["base_price_range"]["max"], "max_inclusive": True},
            False,
        ),
        "required::quantity": True,
        "type::quantity": {"integer", "integral_decimal"},
        "range_min::quantity": ({"kind": "range", "min": "1", "min_inclusive": True}, True),
        "range_max::quantity": (
            {"kind": "range", "max": str(gt["quantity_range"]["max"]), "max_inclusive": True},
            True,
        ),
        "required::customer_tier": False,
        # null is accepted: the default tier is applied to it.
        "type::customer_tier": STRINGS | {"null"},
        "lookup::customer_tier": (set(gt["tier_multipliers"]), False),
        "default::customer_tier": (gt["default_tier"], True),
        "required::coupon": False,
        "type::coupon": STRINGS | {"null"},
        "lookup::coupon": "GAP" if coupon["invalid_behavior"] == "error" else "open",
        "default::coupon": None,
        "precedence::*": list(gt["precedence"]),
    }


def score_report(target: str, seed: int, behaviors: list[Any]) -> list[Verdict]:
    gt = ground_truth(target, seed)
    truth = _truth_calculator(gt) if target == "calculator" else _truth_pricing(gt)
    out = []
    for b in behaviors:
        suffix = b.key.split("::", 1)[1]
        if suffix not in truth:
            continue
        expected = truth[suffix]
        rule = b.rule if b.status in ("confirmed", "inferred") else None
        verdict, detail = _judge(b.family, expected, rule)
        out.append(Verdict(b.key, b.family, verdict, b.status, detail))
    from evaluation.computation_accuracy import score_computation

    return out + score_computation(target, seed, behaviors)


def _judge(family: str, expected: Any, rule: dict[str, Any] | None) -> tuple[str, str]:
    if family == "required":
        got = None if rule is None else rule["kind"] == "required"
        return _cmp(got, expected)
    if family == "type":
        got = None if rule is None else {str(k) for k in rule["accepted"]}
        return _cmp(got, expected)
    if family in ("range_min", "range_max"):
        truth_rule, integer = expected
        fn = _lower if family == "range_min" else _upper
        got = None if rule is None else (rule.get("kind"), fn(rule, integer))
        return _cmp(got, ("range", fn(truth_rule, integer)))
    if family == "lookup":
        if expected == "GAP":
            return "expected_gap", "coupon codes are pattern-shaped; not in the generic vocabulary"
        if expected == "open":
            return _cmp(None if rule is None else rule["kind"], "none")
        got = (
            None
            if rule is None or rule["kind"] != "lookup"
            else (set(rule["table"]), rule["case_insensitive"])
        )
        return _cmp(got, expected)
    if family == "default":
        if expected is None:
            # No default exists; "unresolved" or an explicit none are both right answers.
            ok = rule is None or rule["kind"] == "none"
            return ("correct" if ok else "wrong"), f"got {rule}"
        got = (
            None
            if rule is None or rule["kind"] != "default"
            else (rule["value"], rule["applies_to_null"])
        )
        return _cmp(got, expected)
    if family == "precedence":
        return _cmp(None if rule is None else list(rule["order"]), expected)
    raise ValueError(family)


def _cmp(got: Any, expected: Any) -> tuple[str, str]:
    if got is None:
        return "missed", f"expected {expected}"
    return ("correct" if got == expected else "wrong"), f"got {got}, expected {expected}"
