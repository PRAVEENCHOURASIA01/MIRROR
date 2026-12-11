"""Baseline selection strategies, against simulated targets (no network)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from mirror.experiment.scoring import HeuristicScorer, InfoGainScorer
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import MISSING
from mirror.strategies import BoundarySelector, NullScorer, RandomSelector, make_strategy
from mirror.surface import load_surface

REPO = Path(__file__).resolve().parents[2]
CALC = load_surface(REPO / "surfaces" / "calculator.json").endpoints[0]
PRICING = load_surface(REPO / "surfaces" / "pricing.json").endpoints[0]


def _simulate(selector: Any, endpoint: Any, accept: Any, steps: int) -> DiscoveryContext:
    """Drive a selector against ``accept(request) -> bool`` for up to ``steps`` steps."""
    ctx = DiscoveryContext(endpoint)
    ctx.add("o0", 1, dict(ctx.baseline), 200, {})
    for i in range(steps):
        chosen = selector.next(ctx)
        if chosen is None:
            break
        request = chosen[0].apply(ctx.baseline)
        ctx.add(f"o{i + 1}", i + 2, request, 200 if accept(request) else 422, {})
    return ctx


def test_random_stays_within_nominal_types_and_is_seeded() -> None:
    a, b = RandomSelector(CALC, 7), RandomSelector(CALC, 7)
    ctx = DiscoveryContext(CALC)
    seq_a = [a.next(ctx) for _ in range(300)]
    assert seq_a == [b.next(ctx) for _ in range(300)]
    assert seq_a != [RandomSelector(CALC, 8).next(ctx) for _ in range(300)]
    nominal = {f.name: f.nominal_type for f in CALC.request_fields}
    sizes = set()
    for chosen in seq_a:
        assert chosen is not None
        delta, _ = chosen
        sizes.add(len(delta.fields))
        for field, value in delta.changes:
            if value is MISSING:
                continue
            if nominal[field] == "number":
                assert isinstance(value, Decimal)
            else:
                assert isinstance(value, str)
    assert sizes == {1, 2}


def test_boundary_finds_a_decimal_bound_to_the_cent_and_then_stops() -> None:
    def accept(req: dict[str, Any]) -> bool:
        a = req.get("a")
        return isinstance(a, Decimal | int) and not isinstance(a, bool) and -50 < a <= 1000

    selector = BoundarySelector(CALC)
    ctx = _simulate(selector, CALC, accept, 2000)
    assert selector.next(ctx) is None, "the schedule is finite"
    values = [Decimal(o.delta.value("a")) for o in ctx.single("a")
              if isinstance(o.delta.value("a"), Decimal | int)
              and not isinstance(o.delta.value("a"), bool)]  # fmt: skip
    near_max = [v for v in values if abs(v - 1000) <= Decimal("0.01")]
    assert any(v <= 1000 for v in near_max) and any(v > 1000 for v in near_max)
    near_min = [v for v in values if abs(v + 50) <= Decimal("0.01")]
    assert any(v <= -50 for v in near_min) and any(v > -50 for v in near_min)


def test_boundary_bisects_integer_fields_to_whole_numbers() -> None:
    def accept(req: dict[str, Any]) -> bool:
        q = req.get("quantity")
        if not isinstance(q, Decimal | int) or isinstance(q, bool) or q != int(q):
            return False
        return 1 <= q <= 777

    selector = BoundarySelector(PRICING)
    ctx = _simulate(selector, PRICING, accept, 2000)
    assert selector.next(ctx) is None
    sent = [o.delta.value("quantity") for o in ctx.single("quantity")]
    numbers = {v for v in sent if isinstance(v, Decimal | int) and not isinstance(v, bool)}
    assert 777 in numbers and 778 in numbers
    fractional = {v for v in numbers if Decimal(v) != Decimal(v).to_integral_value()}
    # Only the fixed probes are fractional: the bisection itself stays on whole numbers.
    assert fractional == {Decimal("0.5"), Decimal("-0.5"), Decimal("0.005")}


def test_make_strategy() -> None:
    assert isinstance(make_strategy("mirror_ig", CALC, 0)[0], InfoGainScorer)
    assert isinstance(make_strategy("mirror_heuristic", CALC, 0)[0], HeuristicScorer)
    scorer, selector = make_strategy("random", CALC, 0)
    assert isinstance(scorer, NullScorer) and isinstance(selector, RandomSelector)
    assert scorer.best([], DiscoveryContext(CALC), {}) is None
    with pytest.raises(ValueError, match="unknown strategy"):
        make_strategy("oracle", CALC, 0)
