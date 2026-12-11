"""Comparator, normalizations, attribution and report (pure; no network)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mirror.difftest.compare import CATEGORIES, Response, compare, primary
from mirror.difftest.engine import judge
from mirror.difftest.normalize import apply, load_normalizations
from mirror.difftest.report import render, summarize
from mirror.spec.model import Spec, SpecEndpoint

json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-(10**6), 10**6),
    st.decimals(allow_nan=False, allow_infinity=False, places=3),
    st.text(max_size=8),
)
json_values = st.recursive(
    json_scalars,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4), st.dictionaries(st.text(max_size=5), inner, max_size=4)
    ),
    max_leaves=12,
)


def _r(status: int, body: Any) -> Response:
    return Response(status=status, body=body)


@given(json_values, st.sampled_from([200, 400, 422]))
def test_identical_responses_never_mismatch(body: Any, status: int) -> None:
    assert compare(_r(status, body), _r(status, body)) == []


@given(json_values, json_values)
def test_comparison_is_symmetric_in_whether_it_matches(a: Any, b: Any) -> None:
    assert (compare(_r(200, a), _r(200, b)) == []) == (compare(_r(200, b), _r(200, a)) == [])


@pytest.mark.parametrize(
    ("target", "replica", "category"),
    [
        (_r(200, {"v": 1}), _r(400, {"v": 1}), "status"),
        (_r(200, {"v": 1}), _r(200, {}), "missing_field"),
        (_r(200, {}), _r(200, {"v": 1}), "extra_field"),
        (_r(200, {"v": None}), _r(200, {"v": 1}), "null"),
        (_r(200, {"v": "1"}), _r(200, {"v": 1}), "type"),
        (_r(200, {"v": [1]}), _r(200, {"v": 1}), "structure"),
        (_r(200, {"v": Decimal("2.50")}), _r(200, {"v": Decimal("2.5")}), "numeric"),
        (_r(400, {"m": "bad a"}), _r(400, {"m": "bad b"}), "message"),
        (_r(200, {"m": "x"}), _r(200, {"m": "y"}), "string"),
        (_r(200, {"v": 1}), Response(status=None, body=None, error="refused"), "replica_error"),
        (Response(status=None, body=None, error="refused"), _r(200, {}), "target_unavailable"),
    ],
)
def test_each_difference_gets_its_category(
    target: Response, replica: Response, category: str
) -> None:
    assert primary(compare(target, replica)) == category


def test_numbers_compare_exactly_but_zero_has_no_sign() -> None:
    assert compare(_r(200, {"v": Decimal("-0.00")}), _r(200, {"v": Decimal("0.00")})) == []
    assert compare(_r(200, {"v": 9}), _r(200, {"v": Decimal("9.0")}))  # 9 vs 9.0 differ


def test_primary_category_is_the_most_severe() -> None:
    found = compare(_r(200, {"a": 1, "b": Decimal("1.5")}), _r(400, {"b": Decimal("1.6")}))
    assert {m.category for m in found} == {"status", "missing_field", "numeric"}
    assert primary(found) == "status"
    assert list(CATEGORIES).index("status") < list(CATEGORIES).index("numeric")


def test_normalizations_need_a_justification(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"normalizations": [{"path": "body.request_id", "justification": ""}]}')
    with pytest.raises(ValueError, match="justification"):
        load_normalizations(bad)
    good = tmp_path / "good.json"
    good.write_text(
        '{"normalizations": [{"path": "body.meta.*.id", '
        '"justification": "request ids are random per call"}]}'
    )
    (n,) = load_normalizations(good)
    body = {"v": 1, "meta": {"a": {"id": 7, "k": 1}, "b": {"id": 8}}}
    assert apply(body, (n,)) == {"v": 1, "meta": {"a": {"k": 1}, "b": {}}}


def test_the_shipped_config_normalizes_nothing() -> None:
    repo = Path(__file__).resolve().parents[2]
    assert load_normalizations(repo / "config" / "normalizations.json") == ()


def _endpoint() -> SpecEndpoint:
    return SpecEndpoint(
        method="POST",
        path="/x",
        executable={},
        rules=(),
        outputs={"result": "formula", "op": "output"},
    )


def _pair(request: Any, target: tuple[int, Any], replica: tuple[int, Any], trace: Any) -> Any:
    return {
        "case_id": "c",
        "stratum": "s",
        "request": request,
        "target": {"status": target[0], "body": target[1], "is_json": True},
        "replica": {"status": replica[0], "body": replica[1], "is_json": True, "trace": trace},
    }


def test_mismatches_are_attributed_to_the_rule_that_answered() -> None:
    pairs = [
        _pair({"a": 1}, (200, {"result": 1}), (422, {"e": 1}), ["validation:a:range"]),
        _pair({"a": 2}, (400, {"e": 1}), (200, {"result": 2}), ["formula:result"]),
        _pair({"a": 3}, (200, {"result": 3, "op": "x"}), (200, {"result": 4, "op": "x"}), []),
        _pair({"a": 4}, (200, {"result": 4, "z": 1}), (200, {"result": 4}), []),
        _pair({"a": 5}, (400, {"e": 2}), (400, {"e": 3}), ["threshold:lt:25:then"]),
        _pair({"a": 6}, (200, {"result": 6}), (200, {"result": 6}), []),
    ]
    families = [j.family for j in judge(pairs, _endpoint())]
    assert families == [
        "range",
        "unexplained_rejection",
        "formula",
        "unresolved_output",
        "threshold",
        None,
    ]


def test_report_states_what_was_tested_and_never_claims_full_replication() -> None:
    pairs = [
        _pair({"a": 1, "c": "x"}, (200, {"result": 1}), (200, {"result": 2}), []),
        _pair({"a": 2}, (200, {"result": 2}), (200, {"result": 2}), []),
    ]
    judged = judge(pairs, _endpoint())
    compat = summarize(judged)
    assert (compat.matched, compat.total) == (1, 2)
    assert compat.by_field["c"] == ((0, 1), (1, 1))
    spec = Spec(target="t", run_id="r" * 8, endpoints=(_endpoint(),))
    text = render(spec, compat, judged, test_set="held-out", sandbox="docker")
    assert "1 / 2 (50.0%)" in text and "not a claim of full replication" in text
