"""Unit tests pinning down the evaluator's documented semantics."""

from __future__ import annotations

from decimal import Decimal

import pytest
from mirror.errors import EvaluationError, RuleValidationError
from mirror.jsonutil import dumps, loads
from mirror.rules import (
    AssignBranch,
    BinOp,
    Clamp,
    Conjunction,
    Default,
    EndpointRules,
    ErrorBranch,
    ErrorTemplate,
    FieldRef,
    Formula,
    JsonKind,
    Lit,
    Lookup,
    Num,
    NumericRange,
    Precedence,
    RequiredField,
    ResponseTemplate,
    Rounding,
    RoundingMode,
    Threshold,
    TierBand,
    Tiered,
    TypeConstraint,
    VarRef,
    classify,
    endpoint_to_json,
    evaluate,
    evaluate_raw,
    parse_endpoint,
    parse_rule,
)

D = Decimal
NUM = (JsonKind.INTEGER, JsonKind.INTEGRAL_DECIMAL, JsonKind.FRACTIONAL_DECIMAL)


def err(code: str) -> ErrorTemplate:
    return ErrorTemplate(
        status=422, body={"code": code, "field": "${field}", "msg": "bad ${field}: ${value}"}
    )


def endpoint(*rules: object, body: object = None, **kw: object) -> EndpointRules:
    return EndpointRules(
        method="POST",
        path="/x",
        rules=rules,  # type: ignore[arg-type]
        response=ResponseTemplate(body=body if body is not None else {"y": "${y}"}),
        **kw,  # type: ignore[arg-type]
    )


def validated(field: str = "a") -> tuple[object, ...]:
    return (
        RequiredField(field=field, error=err("missing")),
        TypeConstraint(field=field, accepted=NUM, error=err("type")),
        NumericRange(field=field, min=D(0), max=D(10), max_inclusive=False, error=err("range")),
    )


# --------------------------------------------------------------------------- kinds


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (None, JsonKind.NULL),
        (True, JsonKind.BOOL),
        (3, JsonKind.INTEGER),
        (D("3.0"), JsonKind.INTEGRAL_DECIMAL),
        (D("1E+2"), JsonKind.INTEGRAL_DECIMAL),
        (D("2.5"), JsonKind.FRACTIONAL_DECIMAL),
        ("12", JsonKind.NUMERIC_STRING),
        ("-1e3", JsonKind.NUMERIC_STRING),
        (" 12", JsonKind.STRING),
        ("NaN", JsonKind.STRING),
        ("", JsonKind.STRING),
        ([], JsonKind.ARRAY),
        ({}, JsonKind.OBJECT),
    ],
)
def test_classify(value: object, kind: JsonKind) -> None:
    assert classify(value) is kind


# ---------------------------------------------------------------------- validation


def test_validation_order_within_a_field() -> None:
    ep = endpoint(*validated(), Formula(output="y", expr=FieldRef(name="a")))
    assert evaluate(ep, {}).body["code"] == "missing"
    assert evaluate(ep, {"a": "x"}).body["code"] == "type"
    assert evaluate(ep, {"a": 10}).body["code"] == "range"  # max exclusive
    assert evaluate(ep, {"a": 0}).status == 200  # min inclusive


def test_error_template_rendering_keeps_raw_types() -> None:
    ep = endpoint(*validated(), Formula(output="y", expr=FieldRef(name="a")))
    out = evaluate(ep, {"a": None})
    assert out.body == {"code": "type", "field": "a", "msg": "bad a: null"}
    out = evaluate(ep, {"a": D("12.50")})
    assert out.body["msg"] == "bad a: 12.50"
    assert out.trace[-1] == "validation:a:range"


def test_null_is_present_unless_configured() -> None:
    ep = endpoint(RequiredField(field="a", error=err("missing")), body={"ok": True})
    assert evaluate(ep, {"a": None}).status == 200
    ep = endpoint(
        RequiredField(field="a", null_is_missing=True, error=err("missing")), body={"ok": True}
    )
    assert evaluate(ep, {"a": None}).status == 422


def test_optional_fields_only_checked_when_present() -> None:
    ep = endpoint(
        TypeConstraint(field="c", accepted=(JsonKind.STRING,), error=err("type")), body={}
    )
    assert evaluate(ep, {}).status == 200
    assert evaluate(ep, {"c": 1}).status == 422


def test_precedence_picks_winner_and_unlisted_fields_follow() -> None:
    rules = (*validated("a"), *validated("b"), *validated("c"))
    bad = {"a": "x", "b": "y", "c": "z"}
    assert evaluate(endpoint(*rules, body={}), bad).body["field"] == "a"
    assert evaluate(endpoint(*rules, Precedence(order=("c",)), body={}), bad).body["field"] == "c"
    ep = endpoint(*rules, Precedence(order=("b", "a")), body={})
    assert evaluate(ep, {"a": "x", "b": 1, "c": "z"}).body["field"] == "a"


def test_default_applies_before_validation() -> None:
    ep = endpoint(
        Default(field="op", value="add"),
        RequiredField(field="op", error=err("missing")),
        body={"op": "${op}"},
    )
    assert evaluate(ep, {}).body == {"op": "add"}
    assert evaluate(ep, {"op": None}).body == {"op": None}
    ep2 = endpoint(Default(field="op", value="add", applies_to_null=True), body={"op": "${op}"})
    assert evaluate(ep2, {"op": None}).body == {"op": "add"}


def test_numeric_string_coercion_only_when_accepted_with_numbers() -> None:
    plus = Formula(output="y", expr=BinOp(op="add", left=FieldRef(name="a"), right=Num(value=D(1))))
    coercing = TypeConstraint(field="a", accepted=(*NUM, JsonKind.NUMERIC_STRING), error=err("t"))
    assert evaluate(endpoint(coercing, plus), {"a": "2"}).body == {"y": D(3)}
    strings = TypeConstraint(field="a", accepted=(JsonKind.NUMERIC_STRING,), error=err("t"))
    with pytest.raises(EvaluationError):
        evaluate(endpoint(strings, plus), {"a": "2"})  # "2" stays a string


def test_lookup_validation_and_dispatch() -> None:
    table = {
        "double": Formula(
            output="y", expr=BinOp(op="mul", left=FieldRef(name="a"), right=Num(value=D(2)))
        ),
        "zero": Formula(output="y", expr=Num(value=D(0))),
    }
    ep = endpoint(Lookup(field="op", table=table, unknown=err("unknown")))
    assert evaluate(ep, {"a": 4, "op": "double"}).body == {"y": D(8)}
    assert evaluate(ep, {"a": 4, "op": "DOUBLE"}).body["code"] == "unknown"
    ci = endpoint(Lookup(field="op", table=table, case_insensitive=True, unknown=err("unknown")))
    assert evaluate(ci, {"a": 4, "op": "DOUBLE"}).body == {"y": D(8)}


def test_lookup_without_unknown_error_ignores_unknown_values() -> None:
    ep = endpoint(
        Formula(output="y", expr=Lit(value=None)),
        Lookup(field="c", table={"A": Formula(output="y", expr=Lit(value="hit"))}),
    )
    assert evaluate(ep, {"c": "B"}).body == {"y": None}
    assert evaluate(ep, {"c": "A"}).body == {"y": "hit"}


# --------------------------------------------------------------------- computation


def test_threshold_branches_and_lazy_division() -> None:
    div = BinOp(op="div", left=FieldRef(name="a"), right=FieldRef(name="b"))
    guard = Threshold(
        subject=FieldRef(name="b"),
        op="eq",
        value=D(0),
        then=AssignBranch(var="y", expr=Lit(value=None)),
        otherwise=AssignBranch(var="y", expr=div),
    )
    ep = endpoint(guard, Rounding(output="y", mode=RoundingMode.HALF_EVEN, places=2))
    assert evaluate(ep, {"a": 1, "b": 0}).body == {"y": None}
    assert evaluate(ep, {"a": 2, "b": 3}).body == {"y": D("0.67")}
    halting = Threshold(
        subject=FieldRef(name="b"),
        op="eq",
        value=D(0),
        then=ErrorBranch(error=ErrorTemplate(status=400, body={"e": "div0"})),
    )
    assert evaluate(endpoint(halting, Formula(output="y", expr=div)), {"a": 1, "b": 0}).key() == (
        400,
        '{"e":"div0"}',
    )


def test_unguarded_division_by_zero_is_an_evaluation_error() -> None:
    ep = endpoint(
        Formula(output="y", expr=BinOp(op="div", left=Num(value=D(1)), right=Num(value=D(0))))
    )
    with pytest.raises(EvaluationError):
        evaluate(ep, {})


def test_tiered_clamp_and_pipeline() -> None:
    ep = endpoint(
        Tiered(
            subject=FieldRef(name="q"),
            output="d",
            tiers=(
                TierBand(lower=D(1), value=D(0)),
                TierBand(lower=D(10), value=D("0.1")),
                TierBand(lower=D(50), lower_inclusive=False, value=D("0.2")),
            ),
        ),
        Formula(
            output="y",
            expr=BinOp(
                op="mul",
                left=FieldRef(name="q"),
                right=BinOp(op="sub", left=Num(value=D(1)), right=VarRef(name="d")),
            ),
        ),
        Clamp(output="y", max=Num(value=D(45))),
    )
    assert evaluate(ep, {"q": 9}).body == {"y": D(9)}
    assert evaluate(ep, {"q": 10}).body == {"y": D(9)}  # 10 * 0.9
    assert evaluate(ep, {"q": 50}).body == {"y": D(45)}  # 50 * 0.9, lower bound 50 exclusive
    assert evaluate(ep, {"q": 51}).body == {"y": D("40.8")}  # 51 * 0.8, under the clamp
    assert evaluate(ep, {"q": 60}).body == {"y": D(45)}  # 60 * 0.8 = 48, clamped to 45
    with pytest.raises(EvaluationError):
        evaluate(ep, {"q": 0})  # below every tier, no 'below'


def test_conjunction_runs_in_order() -> None:
    ep = endpoint(
        Conjunction(
            rules=(
                Formula(output="y", expr=Num(value=D(1))),
                Formula(
                    output="y", expr=BinOp(op="add", left=VarRef(name="y"), right=Num(value=D(1)))
                ),
            )
        )
    )
    assert evaluate(ep, {}).body == {"y": D(2)}


def test_bad_bodies() -> None:
    ep = endpoint(
        non_object_error=err("body"),
        invalid_json_error=ErrorTemplate(status=400, body={"e": "json"}),
        body={},
    )
    assert evaluate(ep, [1]).body["code"] == "body"
    assert evaluate_raw(ep, b"{nope").key() == (400, '{"e":"json"}')
    assert evaluate_raw(ep, b"{}").status == 200


def test_missing_template_variable_is_evaluation_error() -> None:
    with pytest.raises(EvaluationError):
        evaluate(endpoint(), {})


def test_input_is_not_mutated() -> None:
    ep = endpoint(Default(field="op", value="add"), Formula(output="y", expr=Lit(value="v")))
    payload: dict[str, object] = {}
    evaluate(ep, payload)
    assert payload == {}


# ------------------------------------------------------------------ structure checks


def test_structural_validation_rejects_bad_rule_sets() -> None:
    with pytest.raises(ValueError):
        Tiered(
            subject=Num(value=D(1)),
            output="t",
            tiers=(TierBand(lower=D(5), value=D(0)), TierBand(lower=D(5), value=D(1))),
        )
    with pytest.raises(ValueError):
        NumericRange(field="a", error=err("x"))
    with pytest.raises(ValueError):
        endpoint(Precedence(order=("a",)), Precedence(order=("b",)))
    with pytest.raises(ValueError):
        endpoint(Conjunction(rules=(RequiredField(field="a", error=err("m")),)))
    with pytest.raises(ValueError):
        Lookup(
            field="f",
            table={
                "a": Formula(output="y", expr=Num(value=D(1))),
                "A": Formula(output="y", expr=Num(value=D(2))),
            },
            case_insensitive=True,
        )


def test_parse_rule_rejects_invalid_json_without_repair() -> None:
    with pytest.raises(RuleValidationError):
        parse_rule({"kind": "rounding", "output": "y", "mode": "bankers", "places": 2})
    with pytest.raises(RuleValidationError):
        parse_rule({"kind": "rounding", "output": "y", "mode": "half_up", "places": 2, "extra": 1})
    with pytest.raises(RuleValidationError):
        parse_rule({"kind": "teleport"})
    rule = parse_rule({"kind": "rounding", "output": "y", "mode": "half_up", "places": 2})
    assert isinstance(rule, Rounding)


def test_numbers_in_rules_stay_exact_through_json() -> None:
    ep = endpoint(
        Formula(output="y", expr=Num(value=D("0.10"))),
        Threshold(
            subject=Num(value=D(1)),
            op="lt",
            value=D("1.50"),
            then=ErrorBranch(error=ErrorTemplate(status=400, body={"limit": D("1.50")})),
        ),
    )
    text = dumps(endpoint_to_json(ep))
    assert '"value":0.10' in text and '"limit":1.50' in text
    assert parse_endpoint(loads(text)) == ep


def test_literals_are_strict() -> None:
    with pytest.raises(ValueError):
        Lit(value=1)  # type: ignore[arg-type]  # would otherwise coerce to True
    with pytest.raises(RuleValidationError):
        parse_rule({"kind": "formula", "output": "y", "expr": {"kind": "lit", "value": 0}})


# ------------------------------------------- precedence: every violation in one list


def _err(code: str, field: str) -> ErrorTemplate:
    return ErrorTemplate(status=422, body={"title": "bad", "errors": [{"code": code, "at": field}]})


def _listing(**prec: object) -> EndpointRules:
    integer = (JsonKind.INTEGER, JsonKind.INTEGRAL_DECIMAL)
    return EndpointRules(
        method="POST",
        path="/q",
        rules=(
            RequiredField(field="a", error=_err("required", "a")),
            TypeConstraint(field="a", accepted=integer, error=_err("type", "a")),
            NumericRange(field="a", min=Decimal(18), error=_err("min", "a")),
            RequiredField(field="b", error=_err("required", "b")),
            TypeConstraint(field="b", accepted=(JsonKind.STRING,), error=_err("type", "b")),
            Precedence(**{"order": ("a", "b"), **prec}),  # type: ignore[arg-type]
        ),
        response=ResponseTemplate(body={"ok": True}),
    )


def _codes(rules: EndpointRules, payload: dict[str, object]) -> list[str]:
    out = evaluate(rules, payload)
    assert out.status == 422 and isinstance(out.body, dict) and out.body["title"] == "bad"
    return [f"{e['code']}:{e['at']}" for e in out.body["errors"]]


def test_first_wins_reports_one_error() -> None:
    assert _codes(_listing(), {"a": "x", "b": 1}) == ["type:a"]


def test_concat_lists_every_violation_in_field_order() -> None:
    rules = _listing(combine="concat", list_path=("errors",))
    assert _codes(rules, {"a": "x", "b": 1}) == ["type:a", "type:b"]
    # one field failing two checks: a fractional number below the minimum
    assert _codes(rules, {"a": Decimal("17.5"), "b": "ok"}) == ["type:a", "min:a"]
    # a mistyped numeric string is not range-checked as well
    assert _codes(rules, {"a": "7", "b": "ok"}) == ["type:a"]
    assert evaluate(rules, {"a": 20, "b": "ok"}).body == {"ok": True}


def test_concat_variants_sort_and_put_missing_fields_first() -> None:
    sort = _listing(combine="concat", list_path=("errors",), sort_items=True)
    assert _codes(sort, {"a": "x", "b": 1}) == ["type:a", "type:b"]
    assert _codes(_listing(order=("b", "a"), combine="concat", list_path=("errors",)),
                  {"a": "x", "b": 1}) == ["type:b", "type:a"]  # fmt: skip
    first = _listing(combine="concat", list_path=("errors",), required_first=True)
    assert _codes(first, {"a": "x"}) == ["required:b", "type:a"]


def test_concat_needs_a_list_path() -> None:
    with pytest.raises(ValueError, match="list_path"):
        Precedence(order=("a",), combine="concat")
