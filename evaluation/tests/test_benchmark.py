"""Edge-case coverage, the benchmark's summary arithmetic, and one real benchmark run."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from evaluation.benchmark import accuracy, render, run_one
from evaluation.edge_coverage import boundaries, coverage
from evaluation.ground_truth import ground_truth

D = Decimal


def test_calculator_boundaries_follow_inclusivity() -> None:
    gt = ground_truth("calculator", 3)["operand_range"]  # (-100000, 100000]
    assert (gt["min_inclusive"], gt["max_inclusive"]) == (False, True)
    by_name = {b.name: b for b in boundaries("calculator", 3)}
    assert set(by_name) == {"a min", "a max", "b min", "b max"}
    lo, hi = by_name["a min"], by_name["a max"]
    assert lo.below(D(-100000)) and not lo.below(D("-99999.99"))  # exclusive min
    assert hi.below(D(100000)) and not hi.below(D("100000.01"))  # inclusive max


def test_coverage_needs_both_sides_within_r() -> None:
    one_side = [{"a": D(100000)}, {"a": D(99999)}]
    assert coverage("calculator", 3, one_side)["covered"] == 0
    both = [{"a": D(100000)}, {"a": D("100000.01")}, {"b": D(-100000)}, {"b": D("-99999.99")}]
    result = coverage("calculator", 3, both)
    assert (result["covered"], result["total"]) == (2, 4)
    assert set(result["missed"]) == {"a min", "b max"}
    too_far = [{"a": D(100000)}, {"a": D("100000.02")}]
    assert coverage("calculator", 3, too_far)["covered"] == 0
    # Booleans and non-dicts are never numbers or requests.
    assert coverage("calculator", 3, [{"a": True}, [1], None])["covered"] == 0


def test_pricing_counts_tier_breakpoints() -> None:
    tiers = [t["min_quantity"] for t in ground_truth("pricing", 3)["quantity_tiers"]]
    names = {b.name for b in boundaries("pricing", 3)}
    assert {f"quantity tier at {t}" for t in tiers if t > 1} <= names
    first = next(t for t in tiers if t > 1)
    result = coverage("pricing", 3, [{"quantity": first - 1}, {"quantity": first}])
    assert result["covered"] == 1


def _r(strategy: str, seed: int, score: float, verdicts: list[str]) -> dict[str, Any]:
    return {
        "target": "t", "budget": 10, "strategy": strategy, "seed": seed, "experiments": 10,
        "wall_clock_s": 1.0, "llm_tokens": 0,
        "verdicts": [{"family": "range", "verdict": v} for v in verdicts],
        "heldout": {"score": score, "by_stratum": {}, "mismatches_by_family": {}},
        "edge_coverage": {"fraction": 0.5},
    }  # fmt: skip


def test_accuracy_excludes_expected_gaps() -> None:
    verdicts = [{"family": "f", "verdict": v} for v in
                ("correct", "correct", "wrong", "missed", "expected_gap")]  # fmt: skip
    assert accuracy(verdicts) == 0.5
    assert accuracy([{"family": "f", "verdict": "expected_gap"}]) is None


def test_paired_comparison_counts_wins_ties_losses() -> None:
    results = [
        _r("mirror_ig", 0, 0.9, ["correct"]), _r("random", 0, 0.5, ["wrong"]),
        _r("mirror_ig", 1, 0.5, ["correct"]), _r("random", 1, 0.5, ["correct"]),
        _r("mirror_ig", 2, 0.1, ["missed"]), _r("random", 2, 0.3, ["correct"]),
    ]  # fmt: skip
    text = render(results, "not run")
    assert "| t | 10 | random | 1 | 1 | 1 | +6.7% |" in text


@pytest.mark.slow
def test_one_benchmark_run_measures_everything() -> None:
    r = run_one("calculator", 3, "boundary", 60)
    assert r["experiments"] == 60 and r["stop_reason"] == "experiment budget exhausted"
    assert r["heldout"]["total"] == 500
    assert r["verdicts"] and r["edge_coverage"]["total"] == 4
    assert r["llm_tokens"] == 0 and r["llm_cost_usd"] == 0
