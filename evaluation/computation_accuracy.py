"""Score computation behaviors (Phase 4b) against the real target, semantically.

A computation rule is judged by what it *does*: each reported program runs on a seeded
sample of valid requests (the target's hidden domain, read from ground truth, so samples
reach places discovery may not have probed) and its output is compared with the target's
actual response. Verdicts as in ``discovery_accuracy``:

- ``correct``: the program agrees with the target on every sampled request;
- ``wrong``: it disagrees on at least one (the first disagreement is the detail), or a
  rule was reported for a behavior the truth doesn't have;
- ``missed``: the truth has the behavior but nothing was reported;
- ``expected_gap``: a documented limitation (coupon effects: coupons are pattern-shaped
  codes the generic vocabulary doesn't produce, so their effect is never observed).

Samples carry every field explicitly (no defaults exercised: those are validation
behaviors) and never a coupon.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from mirror.errors import EvaluationError
from mirror.jsonutil import canonical
from mirror.rules import EndpointRules, ResponseTemplate, evaluate, parse_rule

from evaluation.ground_truth import ground_truth, target_response

SAMPLES = 400


@dataclass(frozen=True)
class Expected:
    key: str  # behavior key suffix, e.g. "formula::result@op=add"
    family: str
    output: str | None  # response key; None for a threshold (accept/reject only)
    context: dict[str, Any]
    gap: str | None = None
    owns_rejections: bool = False  # the calculator's formulas own division by zero


def expected_behaviors(target: str, gt: dict[str, Any]) -> list[Expected]:
    if target == "calculator":
        out = [Expected("output::op", "output", "op", {})]
        out += [
            Expected(f"formula::result@op={op}", "formula", "result", {"op": op}, None, True)
            for op in sorted(gt["ops"])
        ]
        return out
    out = [
        Expected("output::customer_tier", "output", "customer_tier", {}),
        Expected("output::applied_coupon", "output", "applied_coupon", {}),
        Expected("formula::subtotal", "formula", "subtotal", {}),
        Expected("factor::final_price", "factor", "final_price", {}),
        Expected(
            "coupon effects",
            "factor",
            None,
            {},
            gap="coupon codes are pattern-shaped; their effect is never observed",
        ),
    ]
    if Decimal(gt["min_order"]["value"]) > 0:
        out.append(Expected("threshold::below_minimum", "threshold", None, {}))
    return out


# ----------------------------------------------------------------------- sampling


def _decimal(rng: random.Random, lo: Decimal, hi: Decimal, places: int) -> Decimal:
    unit = Decimal(1).scaleb(-places)
    steps = int((hi - lo) / unit)
    return lo + unit * rng.randint(0, max(steps, 0))


def samples(target: str, seed: int, gt: dict[str, Any], context: dict[str, Any]) -> list[Any]:
    rng = random.Random(f"eval:{target}:{seed}:{sorted(context.items())}")
    out: list[dict[str, Any]] = []
    if target == "calculator":
        r = gt["operand_range"]
        lo, hi = Decimal(r["min"]), Decimal(r["max"])
        lo += 0 if r["min_inclusive"] else Decimal("0.0001")
        hi -= 0 if r["max_inclusive"] else Decimal("0.0001")
        places = gt["rounding"]["places"]

        def operand() -> Any:
            kind = rng.random()
            if kind < 0.1:
                return 0 if lo <= 0 <= hi else 1
            if kind < 0.35:
                return int(_decimal(rng, max(lo, Decimal(-20)), min(hi, Decimal(20)), 0))
            if kind < 0.55:  # a tie at the rounding position
                v = _decimal(rng, max(lo, Decimal(-50)), min(hi, Decimal(50)), places)
                return v + Decimal(5).scaleb(-places - 1)
            return _decimal(rng, lo, hi, rng.randint(0, 4))

        ops = [context["op"]] if "op" in context else gt["ops"]
        for _ in range(SAMPLES):
            req = {"a": operand(), "b": operand(), "op": rng.choice(ops)}
            if lo <= req["a"] <= hi and lo <= req["b"] <= hi:
                out.append(req)
        return out
    price_max = Decimal(gt["base_price_range"]["max"])
    qmax = int(gt["quantity_range"]["max"])
    edges = [t["min_quantity"] for t in gt["quantity_tiers"]]
    tiers = sorted(gt["tier_multipliers"])
    min_order = Decimal(gt["min_order"]["value"])
    for _ in range(SAMPLES):
        kind = rng.random()
        if kind < 0.3:
            q = rng.choice(edges) + rng.choice((-1, 0, 0, 1))
        elif kind < 0.6:
            q = rng.randint(1, min(qmax, 1000))
        else:
            q = rng.randint(1, qmax)
        q = min(max(q, 1), qmax)
        if rng.random() < 0.3 and min_order > 0:
            # near the minimum order: base_price so the subtotal is close to it
            p = (min_order / q * Decimal(rng.uniform(0.5, 2.0))).quantize(Decimal("0.001"))
        else:
            p = _decimal(rng, Decimal("0.01"), min(price_max, Decimal(1000)), rng.choice((0, 2, 3)))
        p = min(max(p, Decimal("0.001")), price_max)
        out.append({"base_price": p, "quantity": q, "customer_tier": rng.choice(tiers)})
    return out


# ---------------------------------------------------------------------------- judge


def _run(rule: Any, output: str | None, request: dict[str, Any]) -> tuple[int, Any]:
    probe = EndpointRules(
        method="POST",
        path="/probe",
        rules=(rule,),
        response=ResponseTemplate(body={} if output is None else {"v": "${" + output + "}"}),
    )
    try:
        out = evaluate(probe, request)
    except EvaluationError as exc:
        return -1, str(exc)
    return out.status, out.body


def judge(
    target: str, seed: int, gt: dict[str, Any], exp: Expected, rule_json: Any
) -> tuple[str, str]:
    rule = parse_rule(rule_json)
    checked = 0
    for req in samples(target, seed, gt, exp.context):
        status, body = target_response(target, seed, req)
        got_status, got = _run(rule, exp.output, req)
        if exp.output is None:  # threshold: accept/reject must agree
            if (status < 400) != (0 <= got_status < 400):
                return "wrong", f"{req}: target {status}, program {got_status}"
            checked += 1
            continue
        if status >= 400 and not exp.owns_rejections:
            continue  # a business rejection is the threshold's to explain
        if status >= 400:
            if got_status != status:
                return "wrong", f"{req}: target {status} {body}, program {got_status} {got}"
        elif got_status != 200 or canonical(got.get("v")) != canonical(body.get(exp.output)):
            return "wrong", f"{req}: target {body.get(exp.output)}, program {got_status} {got}"
        checked += 1
    return "correct", f"agrees on {checked} sampled requests"


def find(behaviors: list[Any], exp: Expected) -> Any:
    for b in behaviors:
        suffix = b.key.split("::", 1)[1]
        if exp.family == "threshold" and b.family == "threshold":
            return b
        if suffix == exp.key:
            return b
    return None


def score_computation(target: str, seed: int, behaviors: list[Any]) -> list[Any]:
    from evaluation.discovery_accuracy import Verdict

    gt = ground_truth(target, seed)
    out = []
    for exp in expected_behaviors(target, gt):
        b = find(behaviors, exp)
        key = b.key if b is not None else exp.key
        status = b.status if b is not None else "absent"
        if exp.gap is not None:
            out.append(Verdict(key, exp.family, "expected_gap", status, exp.gap))
            continue
        if b is None or b.status not in ("confirmed", "inferred"):
            out.append(Verdict(key, exp.family, "missed", status, "no program reported"))
            continue
        verdict, detail = judge(target, seed, gt, exp, b.rule)
        out.append(Verdict(key, exp.family, verdict, b.status, detail))
    # A computation rule reported where the truth has none is a false discovery. Per-value
    # formulas of a key that a factor program covers are superseded by it, not extra.
    matched = {v.key for v in out}
    factored = {b.field for b in behaviors if b.family == "factor"}
    for b in behaviors:
        if b.family not in ("output", "formula", "factor", "threshold") or b.key in matched:
            continue
        if b.family == "formula" and b.field in factored:
            continue
        if b.status in ("confirmed", "inferred"):
            out.append(Verdict(b.key, b.family, "wrong", b.status, "no such behavior in truth"))
    return out
