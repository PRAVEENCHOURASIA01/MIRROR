"""The only gateway to the targets' hidden rules. Evaluation code only — never MIRROR."""

from __future__ import annotations

from typing import Any

from targets.calculator import rules as calculator_rules
from targets.pricing import rules as pricing_rules

TARGETS = ("calculator", "pricing")


def ground_truth(target: str, seed: int) -> dict[str, Any]:
    if target == "calculator":
        return calculator_rules.ground_truth(seed)
    if target == "pricing":
        return pricing_rules.ground_truth(seed)
    raise ValueError(f"unknown target {target!r}; expected one of {TARGETS}")


def target_response(target: str, seed: int, payload: Any) -> tuple[int, Any]:
    """The target's actual (status, body) for a request, computed in-process."""
    if target == "calculator":
        cal = calculator_rules.evaluate(calculator_rules.CalculatorConfig.from_seed(seed), payload)
        return cal.status, cal.body
    if target == "pricing":
        pr = pricing_rules.evaluate(pricing_rules.PricingConfig.from_seed(seed), payload)
        return pr.status, pr.body
    raise ValueError(f"unknown target {target!r}; expected one of {TARGETS}")
