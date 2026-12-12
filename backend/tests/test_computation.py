"""Computation discovery (Phase 4b): families, lifecycle hooks and scorers, no network."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from mirror.behaviors.model import Behavior
from mirror.experiment.scoring import HeuristicScorer, InfoGainScorer
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import ACCEPT, Delta
from mirror.hypotheses.families.base import BehaviorSummary, Candidate
from mirror.hypotheses.families.computation import (
    FormulaFamily,
    _bands,
    json_number,
    nice_in,
    value_outcome,
)
from mirror.hypotheses.lifecycle import BehaviorState, absorb, check, confirmation
from mirror.rules import BinOp, Conjunction, FieldRef, Formula, Rounding, RoundingMode
from mirror.surface import load_surface

REPO = Path(__file__).resolve().parents[2]
CALC = load_surface(REPO / "surfaces" / "calculator.json").endpoints[0]
ADD = Behavior(CALC.endpoint_id, "formula", "result", (("op", "add"),))


def _ctx(*rows: tuple[dict[str, object], dict[str, object]]) -> DiscoveryContext:
    ctx = DiscoveryContext(CALC)
    for i, (request, body) in enumerate(rows, start=1):
        ctx.add(f"o{i}", i, {**ctx.baseline, **request}, 200, body)
    return ctx


def _summary(behavior: Behavior, facts: dict[str, object]) -> BehaviorSummary:
    return BehaviorSummary(behavior.key, behavior.family, behavior.field, (), {}, facts)


def _formula(op: str, places: int = 2) -> Conjunction:
    expr = BinOp(op=op, left=FieldRef(name="a"), right=FieldRef(name="b"))  # type: ignore[arg-type]
    return Conjunction(
        rules=(
            Formula(output="result", expr=expr),
            Rounding(output="result", mode=RoundingMode.HALF_EVEN, places=places),
        )
    )


def test_behavior_key_carries_its_context() -> None:
    assert ADD.key == "POST /calculate::formula::result@op=add"
    assert Behavior("POST /q", "formula", "subtotal").key == "POST /q::formula::subtotal"


def test_values_compare_as_they_arrive_over_the_wire() -> None:
    # A computed -0 is sent as `-0`, which decodes to the integer 0.
    assert value_outcome(Decimal("-0")) == value_outcome(0)
    assert value_outcome(Decimal("2.50")) != value_outcome(Decimal("2.5"))  # places matter
    assert json_number(Decimal("3")) == 3 and isinstance(json_number(Decimal("3")), int)
    assert json_number(Decimal("1E+3")) == 1000
    assert json_number(Decimal("2.5")) == Decimal("2.5")


def test_nice_in_prefers_fewest_places_near_the_middle() -> None:
    assert nice_in(Decimal("0.8399"), Decimal("0.8401")) == Decimal("0.84")
    assert nice_in(Decimal("0.97"), Decimal("1.02")) == Decimal("1")
    assert nice_in(Decimal("-1E+30"), Decimal("1E+30")) == Decimal("0")


def test_bands_group_points_whose_ratios_overlap() -> None:
    r1 = (Decimal("0.999"), Decimal("1.001"))
    r2 = (Decimal("0.979"), Decimal("0.981"))
    points = [(Decimal(q), r) for q, r in ((1, r1), (10, r1), (100, r2), (200, r2), (500, r1))]
    groups = _bands(points)
    assert [[int(q) for q, _ in g] for g in groups] == [[1, 10], [100, 200], [500]]


def test_formula_prediction_runs_the_program_on_the_request() -> None:
    ctx = _ctx(({}, {"op": "add", "result": Decimal("9.00")}))
    family = FormulaFamily()
    state = BehaviorState(ADD, family)
    absorb(state, [_formula("add"), _formula("mul")], "run", "test")
    hyps = {h.rule.rules[0].expr.op: h for h in state.hyps.values()}
    delta = Delta.of(a=Decimal("1.005"), b=0)
    assert family.predict(ctx, ADD, hyps["add"], delta) == "value:1.00"  # half_even tie
    assert family.predict(ctx, ADD, hyps["mul"], delta) == "value:0.00"


def test_check_refutes_and_survivors_follow() -> None:
    ctx = _ctx(({}, {"op": "add", "result": Decimal("9.00")}))
    state = BehaviorState(ADD, FormulaFamily())
    absorb(state, [_formula("add"), _formula("sub"), _formula("mul")], "run", "test")
    assert len(state.survivors()) == 3
    check(state, ctx)  # baseline a=6, b=3: 9 rules out sub (3) and mul (18)
    assert [h.rule.rules[0].expr.op for h in state.survivors()] == ["add"]
    absorb(state, [_formula("add", places=3)], "run", "test")
    assert len(state.survivors()) == 2  # a new proposal is visible at once
    check(state, ctx)
    assert len(state.survivors()) == 1  # 9.000 is not what the target said


def test_pending_measurements_keep_a_behavior_open() -> None:
    ctx = _ctx(({}, {"op": "add", "result": Decimal("9.00")}))
    state = BehaviorState(ADD, FormulaFamily())
    measurement = Candidate(Delta.of(a=1000), 0, "measure", fixed_score=1.0)
    confirmation(state, ctx, [measurement])
    assert state.status == "open" and state.note == "measurements pending"
    confirmation(state, ctx, [])
    assert state.status == "unresolved"  # no hypotheses and nothing left to measure


def test_scorers_give_measurements_their_fixed_score() -> None:
    ctx = _ctx(({}, {"op": "add", "result": Decimal("9.00")}))
    assert ctx.observations[0].abstract == ACCEPT
    state = BehaviorState(ADD, FormulaFamily())
    measurement = Candidate(Delta.of(a=1000), 0, "measure", fixed_score=1.0)
    for scorer in (InfoGainScorer(), HeuristicScorer()):
        best = scorer.best([state], ctx, {ADD.key: [measurement]})
        assert best is not None and best.candidate is measurement and best.score == 1.0


def test_negative_zero_with_places_is_sent_unsigned() -> None:
    assert value_outcome(Decimal("-0.00")) == value_outcome(Decimal("0.00")) == "value:0.00"


def test_a_constant_numeric_output_is_proposed_and_survives() -> None:
    # A fixed fee: result is 700 whatever a and b are (seen on Prism's static answers).
    family = FormulaFamily()
    ctx = _ctx(({"a": 1}, {"op": "add", "result": 700}), ({"b": 9}, {"op": "add", "result": 700}))
    facts = family.facts(ctx, ADD)
    assert facts["constants"] == [700]
    rules = family.propose(_summary(ADD, facts))
    state = BehaviorState(ADD, family)
    absorb(state, rules, "run", "test")
    check(state, ctx)
    survivors = [h.rule.rules[0].expr for h in state.survivors()]
    assert len(survivors) == 1 and survivors[0].kind == "num" and survivors[0].value == 700

    # Once two values are seen, no constant is proposed.
    ctx = _ctx(({"a": 1}, {"op": "add", "result": 4}), ({"a": 2}, {"op": "add", "result": 5}))
    assert family.facts(ctx, ADD)["constants"] == []
