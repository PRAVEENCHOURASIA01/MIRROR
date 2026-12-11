"""Unit tests: deltas, signatures, matching, scoring math."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

import pytest
from mirror.experiment.generators import kind_examples, ladder_values, nice_grid, niceness
from mirror.experiment.scoring import entropy, information_gain, similarity, weights
from mirror.hypotheses.core import (
    ACCEPT,
    ANY_REJECT,
    MISSING,
    NEUTRAL_OUTCOME,
    Delta,
    Verdict,
    compute_delta,
    extract_template,
    match,
    signature_of,
)
from mirror.hypotheses.families.base import Hyp
from mirror.rules import JsonKind, classify


def test_delta_roundtrip_and_normalization() -> None:
    base = {"a": 6, "b": 3, "op": "add"}
    d = Delta.of(a=MISSING, op="mul")
    req = d.apply(base)
    assert req == {"b": 3, "op": "mul"}
    assert compute_delta(base, req).key() == d.key()
    assert compute_delta(base, dict(base)).changes == ()
    assert Delta.of(a=MISSING).key() != Delta.of(a=None).key()


def test_signature_masks_sent_strings_but_not_null_or_numbers() -> None:
    body = {"error": {"code": "unknown", "field": None, "value": "pow", "n": 5}}
    template = extract_template(422, body, ["pow", 5])
    assert template.body == {
        "error": {"code": "unknown", "field": None, "value": "${value}", "n": 5}
    }
    other = extract_template(422, {**body, "error": {**body["error"], "value": "avg"}}, ["avg"])
    assert signature_of(template) == signature_of(other)  # same error shape
    assert signature_of(template) != signature_of(extract_template(400, body, ["pow"]))


@pytest.mark.parametrize(
    ("pred", "obs", "claimed", "verdict"),
    [
        (ACCEPT, ACCEPT, frozenset({"reject:S1"}), Verdict.SUPPORT),
        (ACCEPT, "reject:S1", frozenset({"reject:S1"}), Verdict.CONTRADICT),
        (ACCEPT, "reject:S2", frozenset({"reject:S1"}), Verdict.NEUTRAL),  # foreign error
        ("reject:S1", ACCEPT, frozenset({"reject:S1"}), Verdict.CONTRADICT),
        ("reject:S1", "reject:S2", frozenset({"reject:S1"}), Verdict.NEUTRAL),
        (ANY_REJECT, "reject:S9", None, Verdict.SUPPORT),
        (ACCEPT, "reject:S9", None, Verdict.CONTRADICT),  # claims every error
        (ACCEPT, NEUTRAL_OUTCOME, None, Verdict.NEUTRAL),  # 5xx tells us nothing
        ("reject:S1", "reject:S2", frozenset({"reject:S1", "reject:S2"}), Verdict.CONTRADICT),
    ],
)
def test_match(pred: str, obs: str, claimed: frozenset[str] | None, verdict: Verdict) -> None:
    assert match(pred, obs, claimed) is verdict


def test_information_gain_math() -> None:
    assert information_gain(["a", "a"], [0.5, 0.5])[0] == 0
    assert information_gain(["a", "b"], [0.5, 0.5])[0] == pytest.approx(1.0)
    assert information_gain(["a", "b", "c", "d"], [0.25] * 4)[0] == pytest.approx(2.0)
    # 3 vs 1 split of uniform hypotheses
    assert information_gain(["a", "a", "a", "b"], [0.25] * 4)[0] == pytest.approx(
        -(0.75 * math.log2(0.75) + 0.25 * math.log2(0.25))
    )
    assert entropy([1.0]) == 0


def test_simplicity_weights() -> None:
    hyps = [Hyp(str(i), "k", None, "d", None, c) for i, c in enumerate((5, 5, 15))]
    ws = weights(hyps, 0.0)
    assert ws == pytest.approx([1 / 3] * 3)
    ws = weights(hyps, 0.1)
    assert ws[0] == ws[1] > ws[2] and sum(ws) == pytest.approx(1)


def test_similarity() -> None:
    assert similarity(Delta.of(a=5), Delta.of(a=5)) == 1
    assert similarity(Delta.of(a=5), Delta.of(b=5)) == 0
    assert 0.9 < similarity(Delta.of(a=1000), Delta.of(a=1001)) < 1
    assert similarity(Delta.of(a="x"), Delta.of(a="y")) == 0


def test_generators() -> None:
    assert (
        niceness(Decimal(0)) == 0 and niceness(Decimal(1000)) == 1 and niceness(Decimal(137)) == 3
    )
    grid = nice_grid(Decimal(0), Decimal(137), Decimal(1))
    assert (
        grid[0] == 0 and grid[-1] == 137 and Decimal(100) in grid and Decimal(68) in grid
    )  # midpoint
    assert all(v == v.to_integral_value() for v in grid)
    ladder = ladder_values(Decimal(6), "min", Decimal(1))
    assert all(v < 6 for v in ladder) and ladder[0] == 1
    examples = kind_examples(6)
    assert {classify(v) for v in examples.values()} == set(JsonKind)
    assert 6 not in [v for v in examples.values() if not isinstance(v, bool)]  # never the baseline


def _calc_ctx() -> Any:
    from pathlib import Path

    from mirror.hypotheses.context import DiscoveryContext
    from mirror.surface import load_surface

    repo = Path(__file__).resolve().parents[2]
    return DiscoveryContext(load_surface(repo / "surfaces" / "calculator.json").endpoints[0])


def test_coincidental_echo_is_revised_to_a_constant() -> None:
    """Sending op="op" returns field "op": a coincidence, not an echo. It is exposed when
    the identical body comes back for a different value; both then share one signature
    with the unmasked template, and the context epoch moves so verdicts are recomputed."""
    ctx = _calc_ctx()
    body = {"error": {"code": "unsupported_op", "field": "op", "message": "unsupported op"}}
    first = ctx.add("o1", 1, {**ctx.baseline, "op": "op"}, 422, body)
    assert ctx.signatures[first.abstract.split(":")[1]].body["error"]["field"] == "${value}"
    second = ctx.add("o2", 2, {**ctx.baseline, "op": "pow"}, 422, body)
    revised = ctx.observations[0]
    assert revised.abstract == second.abstract != first.abstract
    assert ctx.epoch == 1
    (template,) = ctx.signatures.values()  # the stale masked signature is gone
    assert template.body == body
    assert ctx.first(Delta.of(op="op")) is revised
    assert ctx.single("op") == [revised, second]


def test_genuine_echo_stays_masked() -> None:
    ctx = _calc_ctx()
    a = ctx.add("o1", 1, {**ctx.baseline, "op": "pow"}, 422, {"error": {"value": "pow"}})
    b = ctx.add("o2", 2, {**ctx.baseline, "op": "avg"}, 422, {"error": {"value": "avg"}})
    assert a.abstract == b.abstract and ctx.epoch == 0
    (template,) = ctx.signatures.values()
    assert template.body == {"error": {"value": "${value}"}}


def test_preview_does_not_register_signatures() -> None:
    ctx = _calc_ctx()
    ctx.preview(Delta.of(op="pow"), 422, {"error": {"code": "x"}})
    assert ctx.signatures == {}
