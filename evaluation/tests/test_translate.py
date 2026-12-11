"""Expressiveness check: the rule language, given the *true* parameters, must reproduce
each target exactly on the held-out set. Also checks that the comparison can fail."""

from __future__ import annotations

from typing import Any

import pytest
from mirror.jsonutil import canonical
from mirror.rules import EndpointRules, Rounding, RoundingMode, evaluate

from evaluation.heldout import generate
from evaluation.translate import reference_rules
from targets.calculator.rules import CalculatorConfig
from targets.calculator.rules import evaluate as calc_eval
from targets.pricing.rules import PricingConfig
from targets.pricing.rules import evaluate as price_eval

SEEDS = range(25)


def _target(target: str, seed: int) -> Any:
    if target == "calculator":
        cfg: Any = CalculatorConfig.from_seed(seed)
        return lambda req: calc_eval(cfg, req)
    cfg = PricingConfig.from_seed(seed)
    return lambda req: price_eval(cfg, req)


def _mismatches(target: str, seed: int, rules: EndpointRules) -> list[str]:
    run = _target(target, seed)
    bad = []
    for case in generate(target, seed, n=400):
        expected = run(case.request)
        got = evaluate(rules, case.request)
        if (expected.status, canonical(expected.body)) != got.key():
            bad.append(f"{case.case_id}: {case.request} -> target {expected} vs rules {got}")
    return bad


@pytest.mark.parametrize("target", ["calculator", "pricing"])
@pytest.mark.parametrize("seed", SEEDS)
def test_reference_rules_reproduce_target(target: str, seed: int) -> None:
    assert _mismatches(target, seed, reference_rules(target, seed)) == []


@pytest.mark.parametrize("target", ["calculator", "pricing"])
def test_comparison_detects_a_wrong_rounding_mode(target: str) -> None:
    """Mutation check: if a wrong rule still 'matched', the test above would be vacuous."""
    detected = 0
    for seed in range(10):
        rules = reference_rules(target, seed)
        mutated = tuple(
            r.model_copy(
                update={
                    "mode": RoundingMode.CEIL
                    if r.mode is not RoundingMode.CEIL
                    else RoundingMode.FLOOR
                }
            )
            if isinstance(r, Rounding)
            else r
            for r in rules.rules
        )
        detected += bool(_mismatches(target, seed, rules.model_copy(update={"rules": mutated})))
    assert detected >= 8, f"wrong rounding mode went unnoticed on {10 - detected}/10 seeds"
