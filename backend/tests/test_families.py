"""Family behavior on hand-built evidence (no HTTP)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from mirror.behaviors import Behavior, behaviors_for
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import MISSING, Delta
from mirror.hypotheses.families import default_families
from mirror.hypotheses.lifecycle import BehaviorState, absorb, check, confirmation
from mirror.reasoning import DeterministicProvider
from mirror.rules import JsonKind, NoConstraint, NumericRange
from mirror.surface import load_surface

REPO = Path(__file__).resolve().parents[2]
EP = load_surface(REPO / "surfaces" / "calculator.json").endpoints[0]
FAMILIES = default_families()
PROVIDER = DeterministicProvider(FAMILIES)


def err(code: str, field: str) -> dict[str, Any]:
    return {"error": {"code": code, "field": field, "message": f"{field} {code}"}}


class FakeTarget:
    """A rule-driven stand-in for an API: a in [-100, 100), required; op in {add, mul}."""

    def respond(self, req: dict[str, Any]) -> tuple[int, Any]:
        if "a" not in req:
            return 422, err("missing", "a")
        a = req["a"]
        if isinstance(a, bool) or not isinstance(a, (int, Decimal)):
            return 422, err("type", "a")
        if not (-100 <= a < 100):
            return 422, err("range", "a")
        if req.get("op", "add") not in ("add", "mul"):
            return 422, err("unknown", "op")
        return 200, {"result": 1}


def behavior(family: str, field: str | None) -> Behavior:
    return next(b for b in behaviors_for(EP) if b.family == family and b.field == field)


def investigate(family: str, field: str, budget: int = 120) -> BehaviorState:
    """Mini driver: propose -> check -> confirm -> pick the most informative candidate."""

    ctx = DiscoveryContext(EP)
    target = FakeTarget()
    ctx.add("o0", 0, ctx.baseline, *target.respond(ctx.baseline))
    for f in ("type",):  # ranges need the field's type evidence (resolution)
        if family.startswith("range"):
            _run(ctx, target, behavior(f, field), 30)
    return _run(ctx, target, behavior(family, field), budget)


def _run(ctx: DiscoveryContext, target: FakeTarget, b: Behavior, budget: int) -> BehaviorState:
    from mirror.experiment.scoring import InfoGainScorer

    fam = FAMILIES[b.family]
    state = BehaviorState(b, fam)
    scorer = InfoGainScorer()
    for i in range(budget):
        absorb(
            state,
            PROVIDER.propose_hypotheses(fam.summarize(ctx, b)).accepted,
            "run",
            "deterministic",
        )
        check(state, ctx)
        cands = fam.candidates(ctx, b)
        confirmation(state, ctx, cands)
        best = scorer.best([state], ctx, {b.key: cands})
        if best is None or best.score <= 1e-3:
            break
        req = best.candidate.delta.apply(ctx.baseline)
        ctx.add(f"o{len(ctx.observations)}", i + 1, req, *target.respond(req))
    return state


def test_required_confirmed() -> None:
    state = investigate("required", "a")
    assert state.status == "confirmed"
    assert state.hyps[state.confirmed_id or ""].rule.kind == "required"


def test_type_confirmed_with_numeric_kinds() -> None:
    state = investigate("type", "a")
    rule = state.hyps[state.confirmed_id or ""].rule
    assert state.status == "confirmed"
    assert set(rule.accepted) == {
        JsonKind.INTEGER,
        JsonKind.INTEGRAL_DECIMAL,
        JsonKind.FRACTIONAL_DECIMAL,
    }


def test_range_bounds_found_with_inclusivity() -> None:
    lo = investigate("range_min", "a")
    hi = investigate("range_max", "a")
    rmin = lo.hyps[lo.confirmed_id or ""].rule
    rmax = hi.hyps[hi.confirmed_id or ""].rule
    assert isinstance(rmin, NumericRange) and rmin.min == -100 and rmin.min_inclusive
    assert isinstance(rmax, NumericRange) and rmax.max == 100 and not rmax.max_inclusive


def test_lookup_finds_closed_set() -> None:
    state = investigate("lookup", "op", budget=200)
    rule = state.hyps[state.confirmed_id or ""].rule
    assert state.status == "confirmed"
    assert sorted(rule.table) == ["add", "mul"] and not rule.case_insensitive


def test_unbound_hypotheses_are_superseded_by_signature_bound_ones() -> None:
    ctx = DiscoveryContext(EP)
    ctx.add("o0", 0, ctx.baseline, 200, {})
    b = behavior("required", "a")
    rules = PROVIDER.propose_hypotheses(FAMILIES["required"].summarize(ctx, b)).accepted
    assert any(isinstance(r, NoConstraint) for r in rules)
    assert all(getattr(r, "error", None) is None or r.error.status == 599 for r in rules)
    ctx.add("o1", 1, Delta.of(a=MISSING).apply(ctx.baseline), 422, err("missing", "a"))
    rules = PROVIDER.propose_hypotheses(FAMILIES["required"].summarize(ctx, b)).accepted
    assert [r.error.status for r in rules if r.kind == "required"] == [422]


def _range_state(ctx: DiscoveryContext, family: str = "range_min") -> BehaviorState:
    b = behavior(family, "a")
    fam = FAMILIES[family]
    state = BehaviorState(b, fam)
    absorb(state, PROVIDER.propose_hypotheses(fam.summarize(ctx, b)).accepted, "r", "d")
    check(state, ctx)
    return state


def _bounds(state: BehaviorState) -> set[tuple[Decimal, bool]]:
    return {
        (h.rule.min, h.rule.min_inclusive)
        for h in state.survivors()
        if isinstance(h.rule, NumericRange) and h.rule.min is not None
    }


def test_inner_band_rejection_brackets_the_first_checked_rule() -> None:
    """Bands: the range rule rejected -200, a later business rule rejected 1. So the
    range rule let 1 through: its bound lies in (-200, 1], and the business rule's
    error is not a competing explanation of the range (no hypotheses bound to it)."""
    ctx = DiscoveryContext(EP)
    ctx.add("o0", 0, ctx.baseline, 200, {})
    ctx.add("o1", 1, {**ctx.baseline, "a": -200}, 422, err("range", "a"))
    ctx.add("o2", 2, {**ctx.baseline, "a": 1}, 400, err("below_minimum", "a"))
    state = _range_state(ctx)
    range_sig = next(s for s, t in ctx.signatures.items() if "range" in str(t.body))
    assert {h.sig for h in state.survivors()} == {range_sig}
    bounds = _bounds(state)
    assert (Decimal(-100), True) in bounds
    assert all(-200 <= b <= 1 for b, _ in bounds)
    assert not any(h.contradict for h in state.survivors())


def test_most_extreme_rejection_decides_the_first_checked_rule() -> None:
    """Down-set rules checked in order show up as bands; the band furthest out belongs
    to the rule checked first, whatever its error. Here that is the "below_minimum"
    rule, so the range behavior is about it (the -200 "range" error is an inner band)."""
    ctx = DiscoveryContext(EP)
    ctx.add("o0", 0, ctx.baseline, 200, {})
    ctx.add("o1", 1, {**ctx.baseline, "a": -5000}, 400, err("below_minimum", "a"))
    ctx.add("o2", 2, {**ctx.baseline, "a": -200}, 422, err("range", "a"))
    state = _range_state(ctx)
    # The value furthest out decides the first-checked rule.
    minimum_sig = next(s for s, t in ctx.signatures.items() if "below_minimum" in str(t.body))
    assert {h.sig for h in state.survivors()} == {minimum_sig}


def test_outermost_band_switch_rechecks_earlier_verdicts() -> None:
    """An earlier verdict must be recomputed when a more extreme rejection with another
    signature appears (the observation epoch changes)."""
    ctx = DiscoveryContext(EP)
    ctx.add("o0", 0, ctx.baseline, 200, {})
    ctx.add("o1", 1, {**ctx.baseline, "a": 1}, 400, err("below_minimum", "a"))
    state = _range_state(ctx)
    minimum_sig = next(s for s, t in ctx.signatures.items() if "below_minimum" in str(t.body))
    assert {h.sig for h in state.survivors()} == {minimum_sig}
    ctx.add("o2", 2, {**ctx.baseline, "a": -200}, 422, err("range", "a"))
    fam = FAMILIES["range_min"]
    absorb(
        state, PROVIDER.propose_hypotheses(fam.summarize(ctx, state.behavior)).accepted, "r", "d"
    )
    check(state, ctx)
    range_sig = next(s for s, t in ctx.signatures.items() if "range" in str(t.body))
    # Hypotheses bound to the inner band are refuted now: 1 was let through by the
    # first-checked rule, yet they predict it rejected with their signature.
    assert {h.sig for h in state.survivors()} == {range_sig}
    assert all(-200 <= b <= 1 for b, _ in _bounds(state))


def test_default_equal_to_baseline_value_is_found() -> None:
    """Regression (calculator seed 7): the default ("add") is the baseline's own value, so
    the only distinguishing experiment *is* the baseline. It must count as evidence."""
    ctx = DiscoveryContext(EP)
    assert ctx.baseline["op"] == "add"
    ok = {"result": 9}
    ctx.add("o0", 0, ctx.baseline, 200, ok)
    ctx.add("o1", 1, Delta.of(op=MISSING).apply(ctx.baseline), 200, ok)  # acts like add
    ctx.add("o2", 2, Delta.of(op="mul").apply(ctx.baseline), 200, {"result": 18})
    ctx.add("o3", 3, Delta.of(op=None).apply(ctx.baseline), 422, err("type", "op"))
    b = behavior("default", "op")
    fam = FAMILIES["default"]
    state = BehaviorState(b, fam)
    absorb(state, PROVIDER.propose_hypotheses(fam.summarize(ctx, b)).accepted, "r", "d")
    check(state, ctx)
    confirmation(state, ctx, fam.candidates(ctx, b))
    rule = state.hyps[state.confirmed_id or ""].rule
    assert state.status == "confirmed"
    assert rule.kind == "default" and rule.value == "add" and not rule.applies_to_null


def test_type_rule_is_the_group_rejecting_type_only_kinds() -> None:
    """Regression (pricing seeds 4-7): every string tried is rejected by a later lookup
    rule (unknown coupon), many times over. The type rule is still the group whose error
    rejected a bool/array/object: no later per-field check can reject those."""
    ctx = DiscoveryContext(EP)
    ctx.add("o0", 0, ctx.baseline, 200, {})

    def strict_coupon(value: Any) -> tuple[int, Any]:
        if value is None:
            return 200, {}
        if isinstance(value, str):
            return 422, err("unknown", "op")
        return 422, err("type", "op")

    seq = 1
    for word in ["pow", "avg", "sum", "neg", "abs", "foo", "bar", "baz", "7"]:  # lookup probes
        ctx.add(f"s{seq}", seq, {**ctx.baseline, "op": word}, *strict_coupon(word))
        seq += 1
    for cand in FAMILIES["type"].candidates(ctx, behavior("type", "op")):  # kind probes
        req = cand.delta.apply(ctx.baseline)
        ctx.add(f"k{seq}", seq, req, *strict_coupon(req["op"]))
        seq += 1
    ctx.add("n", seq, {**ctx.baseline, "op": None}, *strict_coupon(None))
    b = behavior("type", "op")
    fam = FAMILIES["type"]
    state = BehaviorState(b, fam)
    absorb(state, PROVIDER.propose_hypotheses(fam.summarize(ctx, b)).accepted, "r", "d")
    check(state, ctx)
    confirmation(state, ctx, fam.candidates(ctx, b))
    rule = state.hyps[state.confirmed_id or ""].rule
    assert state.status == "confirmed"
    assert {JsonKind.STRING, JsonKind.NUMERIC_STRING, JsonKind.NULL} <= set(rule.accepted)
    assert JsonKind.BOOL not in rule.accepted


def test_empty_lookup_is_never_confirmed() -> None:
    """Every string tried is rejected (pricing coupons follow a pattern we can't guess).
    That must not be confirmed as "the field accepts no string"."""
    pricing = load_surface(REPO / "surfaces" / "pricing.json").endpoints[0]
    assert "coupon" not in pricing.seed_examples[0]
    ctx = DiscoveryContext(pricing)
    ctx.add("o0", 0, ctx.baseline, 200, {})
    b = next(x for x in behaviors_for(pricing) if x.family == "lookup" and x.field == "coupon")
    fam = FAMILIES["lookup"]
    state = BehaviorState(b, fam)
    for seq in range(1, 400):
        absorb(state, PROVIDER.propose_hypotheses(fam.summarize(ctx, b)).accepted, "r", "d")
        check(state, ctx)
        cands = fam.candidates(ctx, b)
        confirmation(state, ctx, cands)
        if not cands:
            break
        req = cands[0].delta.apply(ctx.baseline)
        ctx.add(f"o{seq}", seq, req, 400, err("invalid_coupon", "coupon"))
    assert not fam.candidates(ctx, b), "the whole pool was tried"
    assert state.status == "open"
    assert "not confirmed" in state.note


def test_numeric_families_survive_an_accepted_missing_field() -> None:
    """Regression (OpenFisca): a target that *accepts* a request without a numeric field
    (it applies a default) crashed the range families with
    ``TypeError: not a JSON value: _Missing`` while they classified accepted values."""
    ctx = DiscoveryContext(EP)
    ok = {"result": 1}
    ctx.add("o0", 0, ctx.baseline, 200, ok)
    ctx.add("o1", 1, Delta.of(a=MISSING).apply(ctx.baseline), 200, ok)  # accepted: default
    ctx.add("o2", 2, Delta.of(a=50).apply(ctx.baseline), 200, ok)
    ctx.add("o3", 3, Delta.of(a=1000).apply(ctx.baseline), 422, err("range", "a"))
    for family in ("range_min", "range_max", "type"):
        b = behavior(family, "a")
        fam = FAMILIES[family]
        state = BehaviorState(b, fam)
        absorb(state, PROVIDER.propose_hypotheses(fam.summarize(ctx, b)).accepted, "r", "d")
        check(state, ctx)
        confirmation(state, ctx, fam.candidates(ctx, b))
    hi = _range_state(ctx, "range_max")
    assert hi.survivors(), "the accepted missing field must not refute every max bound"


def test_precedence_proposes_list_models_only_when_errors_carry_a_list() -> None:
    from mirror.hypotheses.families.base import BehaviorSummary
    from mirror.hypotheses.families.relational import PrecedenceFamily

    def summary(paths: list[list[str]]) -> BehaviorSummary:
        facts = {"fields": ["a", "b"], "list_paths": paths}
        return BehaviorSummary("ep::precedence::*", "precedence", None, (), {}, facts)

    family = PrecedenceFamily()
    plain = family.propose(summary([]))
    assert {r.combine for r in plain} == {"first"} and len(plain) == 2
    listed = family.propose(summary([["validation"]]))
    concat = [r for r in listed if r.combine == "concat"]
    # 2 orders x required-first or not, plus one sorted model
    assert len(concat) == 5 and all(r.list_path == ("validation",) for r in concat)
    assert sum(r.sort_items for r in concat) == 1
