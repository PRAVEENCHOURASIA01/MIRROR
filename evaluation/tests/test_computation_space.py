"""The formula hypothesis space contains the truth (in-process, no network).

For every calculator seed and op, at least one proposal from ``FormulaFamily`` must
agree with the real target on the evaluation sample. If this fails, discovery cannot
succeed no matter how experiments are chosen: the answer was never proposed.
"""

from __future__ import annotations

from typing import Any

import pytest
from mirror.hypotheses.families.base import BehaviorSummary
from mirror.hypotheses.families.computation import FormulaFamily
from mirror.rules import rule_to_json

from evaluation.computation_accuracy import Expected, _run, judge, samples
from evaluation.ground_truth import ground_truth, target_response


def _agrees(seed: int, rule: Any, requests: list[dict[str, Any]]) -> bool:
    for req in requests:
        status, body = target_response("calculator", seed, req)
        got_status, got = _run(rule, "result", req)
        if got_status != status or (status < 400 and got.get("v") != body.get("result")):
            return False
    return True


@pytest.mark.parametrize("seed", range(10))
def test_formula_library_contains_every_calculator_op(seed: int) -> None:
    gt = ground_truth("calculator", seed)
    places = gt["rounding"]["places"]
    status = gt["division_by_zero"]["status"]
    template = {"status": status, "body": {"error": {"code": "division_by_zero"}}}
    for op in gt["ops"]:
        summary = BehaviorSummary(
            f"POST /calculate::formula::result@op={op}",
            "formula",
            "result",
            (),
            {"S": template},
            {"fields": ["a", "b"], "places": [places], "zero_sigs": ["S"]},
        )
        exp = Expected(f"formula::result@op={op}", "formula", "result", {"op": op}, None, True)
        quick = samples("calculator", seed, gt, exp.context)[:25]
        hits = [
            p
            for p in FormulaFamily().propose(summary)
            if _agrees(seed, p, quick)
            and judge("calculator", seed, gt, exp, rule_to_json(p))[0] == "correct"
        ]
        assert hits, f"seed {seed} op {op}: no proposal matches the target"
