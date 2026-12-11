"""Hypothesis property tests for the rule language and evaluator.

Oracles are independent of the implementation under test: rounding is checked with
integer arithmetic, ranges and tiers with direct comparisons.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st
from mirror.jsonutil import canonical, dumps, loads
from mirror.rules import (
    Agg,
    BinOp,
    EndpointRules,
    ErrorTemplate,
    FieldRef,
    Formula,
    JsonKind,
    Lit,
    Num,
    NumericRange,
    Precedence,
    ResponseTemplate,
    Rounding,
    RoundingMode,
    TierBand,
    Tiered,
    TypeConstraint,
    VarRef,
    classify,
    endpoint_to_json,
    evaluate,
    parse_endpoint,
    parse_rule,
    round_decimal,
    rule_to_json,
)

decimals = st.decimals(
    min_value=-(10**9), max_value=10**9, allow_nan=False, allow_infinity=False, places=6
)
names = st.sampled_from(["a", "b", "c", "q", "price"])


# ------------------------------------------------------------------------- rounding


def _oracle_round(value: Decimal, places: int, mode: RoundingMode) -> Decimal:
    """Round with integer arithmetic only (no decimal rounding modes)."""
    scale = 10**places
    num, den = (value * scale).as_integer_ratio()  # exact rational
    q, r = divmod(num, den)  # floor division: q = floor(x), 0 <= r < den
    if r == 0 or mode is RoundingMode.FLOOR:
        result = q
    elif mode is RoundingMode.CEIL:
        result = q + 1
    elif mode is RoundingMode.TRUNCATE:
        result = q if num >= 0 else q + 1
    else:
        twice = 2 * r
        if twice < den:
            result = q
        elif twice > den:
            result = q + 1
        elif mode is RoundingMode.HALF_UP:  # tie: away from zero
            result = q + 1 if num > 0 else q
        else:  # HALF_EVEN tie: to even
            result = q if q % 2 == 0 else q + 1
    return Decimal(result) / Decimal(scale)


@given(decimals, st.integers(0, 4), st.sampled_from(list(RoundingMode)))
@settings(max_examples=2000)
def test_rounding_matches_integer_oracle(value: Decimal, places: int, mode: RoundingMode) -> None:
    got = round_decimal(value, places, mode)
    assert got == _oracle_round(value, places, mode)
    assert got.as_tuple().exponent == -places


@given(st.integers(-(10**6), 10**6), st.integers(0, 3), st.sampled_from(list(RoundingMode)))
def test_rounding_exact_ties(base: int, places: int, mode: RoundingMode) -> None:
    value = Decimal(base) / 10**places + Decimal(5) / 10 ** (places + 1)
    assert round_decimal(value, places, mode) == _oracle_round(value, places, mode)


# ---------------------------------------------------------------------------- range


@given(decimals, decimals, decimals, st.booleans(), st.booleans())
def test_numeric_range_accepts_exactly_the_interval(
    x: Decimal, lo: Decimal, hi: Decimal, lo_inc: bool, hi_inc: bool
) -> None:
    lo, hi = min(lo, hi), max(lo, hi)
    ep = EndpointRules(
        method="POST",
        path="/x",
        rules=(
            NumericRange(
                field="a",
                min=lo,
                max=hi,
                min_inclusive=lo_inc,
                max_inclusive=hi_inc,
                error=ErrorTemplate(status=422, body={}),
            ),
        ),
        response=ResponseTemplate(body={}),
    )
    inside = (x > lo or (x == lo and lo_inc)) and (x < hi or (x == hi and hi_inc))
    assert (evaluate(ep, {"a": x}).status == 200) == inside


# ---------------------------------------------------------------------------- tiers


@st.composite
def tier_sets(draw: Any) -> tuple[TierBand, ...]:
    lowers = sorted(draw(st.sets(st.integers(0, 1000), min_size=1, max_size=6)))
    return tuple(
        TierBand(lower=Decimal(lo), lower_inclusive=draw(st.booleans()), value=Decimal(i))
        for i, lo in enumerate(lowers)
    )


@given(tier_sets(), st.integers(-10, 1100))
def test_tiered_picks_highest_reached_band(tiers: tuple[TierBand, ...], x: int) -> None:
    ep = EndpointRules(
        method="POST",
        path="/x",
        rules=(Tiered(subject=FieldRef(name="q"), output="t", tiers=tiers, below=Decimal(-1)),),
        response=ResponseTemplate(body={"t": "${t}"}),
    )
    reached = [t for t in tiers if x > t.lower or (x == t.lower and t.lower_inclusive)]
    expected = reached[-1].value if reached else Decimal(-1)
    assert evaluate(ep, {"q": x}).body == {"t": expected}


@given(tier_sets(), st.integers(-10, 1100), st.integers(-10, 1100))
def test_tiered_is_monotone_when_values_ascend(tiers: tuple[TierBand, ...], x: int, y: int) -> None:
    ep = EndpointRules(
        method="POST",
        path="/x",
        rules=(Tiered(subject=FieldRef(name="q"), output="t", tiers=tiers, below=Decimal(-1)),),
        response=ResponseTemplate(body={"t": "${t}"}),
    )
    lo, hi = min(x, y), max(x, y)
    assert evaluate(ep, {"q": lo}).body["t"] <= evaluate(ep, {"q": hi}).body["t"]


# ----------------------------------------------------------------- kinds/precedence

json_scalars = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.decimals(allow_nan=False, allow_infinity=False)
    | st.text(max_size=8)
)


@given(
    json_scalars
    | st.lists(st.integers(), max_size=2)
    | st.dictionaries(st.text(max_size=2), st.integers(), max_size=2)
)
def test_kinds_partition_json_values(value: Any) -> None:
    kind = classify(value)
    for accepted in JsonKind:
        ep = EndpointRules(
            method="POST",
            path="/x",
            rules=(
                TypeConstraint(
                    field="a", accepted=(accepted,), error=ErrorTemplate(status=422, body={})
                ),
            ),
            response=ResponseTemplate(body={}),
        )
        assert (evaluate(ep, {"a": value}).status == 200) == (accepted is kind)


@given(
    st.permutations(["a", "b", "c", "d"]),
    st.sets(st.sampled_from(["a", "b", "c", "d"]), min_size=1),
)
def test_precedence_returns_first_failing_field_in_order(
    order: list[str], failing: set[str]
) -> None:
    rules = [
        TypeConstraint(
            field=f,
            accepted=(JsonKind.INTEGER,),
            error=ErrorTemplate(status=422, body={"f": "${field}"}),
        )
        for f in "abcd"
    ]
    ep = EndpointRules(
        method="POST",
        path="/x",
        rules=(*rules, Precedence(order=tuple(order))),
        response=ResponseTemplate(body={}),
    )
    payload = {f: ("bad" if f in failing else 1) for f in "abcd"}
    expected = next(f for f in order if f in failing)
    assert evaluate(ep, payload).body == {"f": expected}


# ----------------------------------------------------------- serialization/determinism

exprs = st.recursive(
    st.builds(FieldRef, name=names)
    | st.builds(VarRef, name=names)
    | st.builds(Num, value=decimals)
    | st.builds(Lit, value=st.none() | st.booleans() | st.text(max_size=5)),
    lambda inner: (
        st.builds(
            BinOp, op=st.sampled_from(["add", "sub", "mul", "div", "mod"]), left=inner, right=inner
        )
        | st.builds(
            Agg,
            fn=st.sampled_from(["min", "max"]),
            args=st.lists(inner, min_size=1, max_size=3).map(tuple),
        )
    ),
    max_leaves=8,
)
rules = (
    st.builds(Formula, output=names, expr=exprs)
    | st.builds(
        Rounding, output=names, mode=st.sampled_from(list(RoundingMode)), places=st.integers(0, 6)
    )
    | st.builds(Tiered, subject=exprs, output=names, tiers=tier_sets(), below=st.none() | decimals)
)


@given(rules)
def test_rule_json_roundtrip(rule: Any) -> None:
    text = dumps(rule_to_json(rule))
    assert parse_rule(loads(text)) == rule


@given(
    st.lists(st.builds(Formula, output=names, expr=exprs), min_size=1, max_size=4),
    st.dictionaries(names, decimals, min_size=5, max_size=5),
)
def test_evaluation_is_deterministic_and_pure(
    formulas: list[Formula], payload: dict[str, Decimal]
) -> None:
    ep = EndpointRules(
        method="POST",
        path="/x",
        rules=tuple(formulas),
        response=ResponseTemplate(body={n: f"${{{n}}}" for n in payload}),
    )
    before = canonical(payload)
    results: list[tuple[object, str]] = []
    for _ in range(2):
        try:
            results.append(evaluate(ep, payload).key())
        except Exception as exc:
            results.append(("error", type(exc).__name__))
    assert results[0] == results[1]
    assert canonical(payload) == before
    assert parse_endpoint(loads(dumps(endpoint_to_json(ep)))) == ep
