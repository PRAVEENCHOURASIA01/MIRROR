from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

import pytest

from evaluation.ground_truth import ground_truth
from evaluation.heldout import (
    DEFAULT_PROPORTIONS,
    STRATA,
    generate,
    read_cases,
    stratum_counts,
    write_cases,
)
from targets.calculator.rules import CalculatorConfig
from targets.calculator.rules import evaluate as calc_eval
from targets.common.jsonio import dumps
from targets.pricing.rules import PricingConfig
from targets.pricing.rules import evaluate as price_eval

TARGETS = ("calculator", "pricing")


@pytest.mark.parametrize("target", TARGETS)
def test_deterministic_for_same_seeds(target: str) -> None:
    a = [c.to_json() for c in generate(target, 3, heldout_seed=7, n=200)]
    b = [c.to_json() for c in generate(target, 3, heldout_seed=7, n=200)]
    assert dumps(a) == dumps(b)


@pytest.mark.parametrize("target", TARGETS)
def test_heldout_seed_changes_the_set(target: str) -> None:
    a = {dumps(c.request) for c in generate(target, 3, heldout_seed=7, n=200)}
    b = {dumps(c.request) for c in generate(target, 3, heldout_seed=8, n=200)}
    assert len(a & b) < len(a) / 2


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("seed", range(10))
def test_strata_counts_and_uniqueness(target: str, seed: int) -> None:
    cases = generate(target, seed, n=500)
    assert Counter(c.stratum for c in cases) == Counter(stratum_counts(500, DEFAULT_PROPORTIONS))
    assert len({dumps(c.request) for c in cases}) == 500


def test_stratum_counts_sum_exactly() -> None:
    for n in (1, 7, 99, 500, 1001):
        counts = stratum_counts(n, DEFAULT_PROPORTIONS)
        assert sum(counts.values()) == n and set(counts) == set(STRATA)


@pytest.mark.parametrize("seed", range(10))
def test_strata_mean_something_calculator(seed: int) -> None:
    """Sanity: valid cases mostly succeed and invalid cases always fail on the target."""
    cfg = CalculatorConfig.from_seed(seed)
    cases = generate("calculator", seed, n=500)
    by = {s: [calc_eval(cfg, c.request).status for c in cases if c.stratum == s] for s in STRATA}
    assert all(s == 200 for s in by["valid_typical"])
    assert all(s != 200 for s in by["invalid_single"])
    assert all(s != 200 for s in by["invalid_multi"])


@pytest.mark.parametrize("seed", range(10))
def test_strata_mean_something_pricing(seed: int) -> None:
    cfg = PricingConfig.from_seed(seed)
    cases = generate("pricing", seed, n=500)
    valid = [price_eval(cfg, c.request).status for c in cases if c.stratum == "valid_typical"]
    # Valid cases can still fall below the seeded minimum order, so "mostly", not "all".
    assert sum(s == 200 for s in valid) / len(valid) > 0.8
    boundary = [price_eval(cfg, c.request).status for c in cases if c.stratum == "boundary"]
    assert 200 in boundary and any(s != 200 for s in boundary)


def test_boundary_cases_hit_real_tier_edges() -> None:
    gt = ground_truth("pricing", 4)
    edges = {t["min_quantity"] for t in gt["quantity_tiers"][1:]}
    qtys = {c.request.get("quantity") for c in generate("pricing", 4) if c.stratum == "boundary"}
    assert edges & qtys


def test_file_roundtrip_keeps_decimals_exact(tmp_path: Path) -> None:
    cases = generate("calculator", 1, n=100)
    out = tmp_path / "h.json"
    write_cases(cases, out)
    assert [dumps(c.to_json()) for c in read_cases(out)] == [dumps(c.to_json()) for c in cases]


def test_heldout_does_not_import_mirror() -> None:
    src = Path(__file__).resolve().parents[1] / "heldout.py"
    tree = ast.parse(src.read_text())
    modules = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module] + [
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    ]
    assert not any(m == "mirror" or m.startswith("mirror.") for m in modules)
