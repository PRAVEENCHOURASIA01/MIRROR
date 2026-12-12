"""Computation families (Phase 4b): what a *valid* request's response contains.

- ``output``: a non-numeric response key is an echo of a request field (after defaults)
  or a constant.
- ``formula``: a numeric response key is closed-form arithmetic over the numeric request
  fields (a small generic library), then rounding. When the key depends on a categorical
  field, there is one behavior per value of it (``formula::result@op=add``).
  Division-like formulas carry a division-by-zero policy (an error, or null).
- ``factor``: a numeric key no formula explains is another key's raw value times
  per-category factors and piecewise-constant (tiered) factors of numeric fields, with an
  optional floor relative to that base, then rounding. Parameters are *measured* first
  (fixed-score probes at a large-magnitude anchor, so rounding error is negligible);
  the fitted programs are then verified by information gain like everything else.
- ``threshold``: a business-rule error (a signature no validation rule claims) is a
  threshold on a computed value.

Every hypothesis is one executable rule (a ``Conjunction`` program). Predictions run it
through the same evaluator the replica uses, on the full request, with the confirmed
defaults and type rules in front (``ctx.background``).
"""

from __future__ import annotations

import itertools
from decimal import Decimal
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.errors import EvaluationError
from mirror.experiment.generators import nice_grid, niceness, quantize_to
from mirror.hypotheses.context import DiscoveryContext, ObsView
from mirror.hypotheses.core import (
    ACCEPT,
    ANY_REJECT,
    MISSING,
    NEUTRAL_OUTCOME,
    UNBOUND_TEMPLATE,
    Delta,
    extract_template,
    reject,
    signature_of,
)
from mirror.hypotheses.families.base import (
    BehaviorSummary,
    Candidate,
    Family,
    Hyp,
    template_for,
)
from mirror.jsonutil import canonical, dumps, loads, wire
from mirror.rules import (
    Agg,
    AssignBranch,
    BinOp,
    Clamp,
    Conjunction,
    EndpointRules,
    ErrorBranch,
    FieldRef,
    Formula,
    Lit,
    Lookup,
    Num,
    PassBranch,
    ResponseTemplate,
    Rounding,
    RoundingMode,
    Threshold,
    TierBand,
    Tiered,
    VarRef,
    evaluate,
    parse_rule,
    rule_to_json,
)

ABSENT = "value:<absent>"
EVAL_ERROR = "error:evaluation"
MODES = tuple(RoundingMode)
_SMALL = (0, 1, 2, 3, 7, -2, Decimal("0.5"))
_POOL = (
    0, 1, -1, 2, 3, -3, 7, -7, 10, -10, 100, 1000,
    Decimal("0.5"), Decimal("-0.5"), Decimal("1.5"), Decimal("2.5"), Decimal("-2.5"),
    Decimal("3.5"), Decimal("0.25"), Decimal("0.125"), Decimal("1.7"), Decimal("-1.7"),
    Decimal("12.345"),
)  # fmt: skip
_TIES = (Decimal("2.5"), Decimal("-2.5"), Decimal("3.5"), Decimal("1.7"), Decimal("-1.7"))
_AWKWARD = (Decimal("19.99"), Decimal("33.33"), Decimal("7.77"), Decimal("123.45"),
            Decimal("0.99"), Decimal("555.55"))  # fmt: skip


# ------------------------------------------------------------------- shared helpers


def value_outcome(value: Any) -> str:
    """A response value as it arrives over the wire (``jsonutil.wire``, then a JSON round
    trip): a computed ``Decimal('-0.00')`` is sent as ``0.00``, and an integral ``-0`` as
    ``0``, which decodes to the integer 0."""
    return "value:" + canonical(loads(dumps(wire(value))))


def output_of(obs: ObsView, key: str) -> str:
    if obs.abstract != ACCEPT:
        return obs.abstract
    if not isinstance(obs.body, dict) or key not in obs.body:
        return ABSENT
    return value_outcome(obs.body[key])


def request_of(ctx: DiscoveryContext, obs: ObsView) -> dict[str, Any]:
    return obs.delta.apply(ctx.baseline)


def effective(ctx: DiscoveryContext, request: dict[str, Any], field: str) -> Any:
    """A field's value after the confirmed default (absent, or null if it applies)."""
    value = request.get(field, MISSING)
    default = ctx.defaults.get(field)
    if default is not None and (value is MISSING or (value is None and default[1])):
        return default[0]
    return value


def _rejected_sig(outcome: str) -> str | None:
    if outcome.startswith("reject:") and outcome != ANY_REJECT:
        return outcome.split(":", 1)[1]
    return None


def strings_at_baseline(
    ctx: DiscoveryContext, request: dict[str, Any], free: tuple[str, ...]
) -> bool:
    """Every string field not in ``free`` has its baseline (effective) value: requests
    that vary a field this behavior doesn't model are not evidence for it."""
    for f in ctx.endpoint.request_fields:
        if f.nominal_type != "string" or f.name in free:
            continue
        if _key(effective(ctx, request, f.name)) != _key(effective(ctx, ctx.baseline, f.name)):
            return False
    return True


def _key(value: Any) -> str:
    return "<missing>" if value is MISSING else canonical(value)


def is_validation_rejection(ctx: DiscoveryContext, obs: ObsView) -> bool:
    sig = _rejected_sig(obs.abstract)
    return sig is not None and sig in ctx.validation_sigs


def json_number(v: Decimal) -> Any:
    """Integral values travel as JSON integers (1, not 1.0): what a person would send."""
    exponent = v.as_tuple().exponent
    integral = isinstance(exponent, int) and exponent >= 0 and v == v.to_integral_value()
    return int(v) if integral else v


def places_of(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        return None
    exponent = Decimal(value).as_tuple().exponent
    return -exponent if isinstance(exponent, int) and exponent <= 0 else 0


def nice_in(lo: Decimal, hi: Decimal) -> Decimal:
    """The decimal with the fewest places in [lo, hi], closest to the middle."""
    mid = (lo + hi) / 2
    for places in range(0, 9):
        unit = Decimal(1).scaleb(-places)
        first = (lo / unit).to_integral_value(rounding="ROUND_CEILING") * unit
        last = (hi / unit).to_integral_value(rounding="ROUND_FLOOR") * unit
        if first <= last:
            best = min(max((mid / unit).to_integral_value() * unit, first), last)
            return best.normalize() if best != 0 else Decimal(0)
    return mid


def rounding_variants(places: list[int]) -> list[tuple[RoundingMode, int] | None]:
    out: list[tuple[RoundingMode, int] | None] = [None]
    for p in places:
        out += [(m, p) for m in MODES]
    return out


def _with_rounding(rules: list[Any], output: str, r: tuple[RoundingMode, int] | None) -> Any:
    if r is not None:
        rules = [*rules, Rounding(output=output, mode=r[0], places=r[1])]
    return Conjunction(rules=tuple(rules))


class Runner:
    """Runs hypothesis programs on requests. Probes are cached per hypothesis and per
    background version (the confirmed defaults/type rules they run behind)."""

    def __init__(self) -> None:
        self._probes: dict[tuple[str, int], EndpointRules] = {}

    def run(
        self, ctx: DiscoveryContext, hyp: Hyp, output: str | None, request: dict[str, Any]
    ) -> str:
        """The outcome of ``hyp`` on ``request``: ``value:<output>``, or ``accept`` when
        ``output`` is None (the program only decides accept/reject)."""
        key = (hyp.id, ctx.background_version)
        probe = self._probes.get(key)
        if probe is None:
            body: Any = {} if output is None else {"v": "${" + output + "}"}
            probe = EndpointRules(
                method="POST",
                path="/probe",
                rules=(*ctx.background, hyp.rule),
                response=ResponseTemplate(body=body),
            )
            self._probes[key] = probe
        return run_probe(probe, hyp.sig, request)


def run_probe(probe: EndpointRules, sig: str | None, request: dict[str, Any]) -> str:
    try:
        out = evaluate(probe, request)
    except EvaluationError:
        return EVAL_ERROR
    if out.status >= 400:
        if out.status == UNBOUND_TEMPLATE.status and out.body == UNBOUND_TEMPLATE.body:
            return ANY_REJECT
        if sig is not None:
            return reject(sig)
        sent = [v for v in request.values() if isinstance(v, str)]
        return reject(signature_of(extract_template(out.status, out.body, sent)))
    assert isinstance(out.body, dict)
    return value_outcome(out.body["v"]) if "v" in out.body else ACCEPT


def numeric_singles(ctx: DiscoveryContext, field: str) -> list[tuple[Decimal, str]]:
    """(value, outcome) of the single-field observations of ``field`` with a JSON number."""
    out = []
    for o in ctx.single(field):
        v = o.delta.value(field)
        if not isinstance(v, bool) and isinstance(v, int | Decimal):
            out.append((Decimal(v), o.abstract))
    return out


def numeric_fields(ctx: DiscoveryContext) -> list[str]:
    return [f.name for f in ctx.endpoint.request_fields if f.nominal_type == "number"]


def field_pool(ctx: DiscoveryContext, field: str, values: tuple[Any, ...]) -> list[Any]:
    """``values`` restricted to what the field's confirmed range and resolution allow."""
    out = []
    for v in values:
        d = Decimal(v)
        if field in ctx.integer_fields and d != d.to_integral_value():
            continue
        if not ctx.in_bounds(field, d):
            continue
        out.append(json_number(d) if not isinstance(v, int) else v)
    return out


# ----------------------------------------------------------------------- output


class OutputFamily(Family):
    """A non-numeric response key: an echo of a request field, or a constant."""

    name = "output"
    importance = 0.6
    min_support = 2

    def __init__(self) -> None:
        self.runner = Runner()

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        return [o for o in ctx.observations if o.abstract == ACCEPT]

    def observe(self, ctx: DiscoveryContext, behavior: Behavior, obs: ObsView) -> str:
        assert behavior.field is not None
        return output_of(obs, behavior.field)

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        assert behavior.field is not None
        seen: dict[str, Any] = {}
        for o in self.evidence(ctx, behavior):
            if isinstance(o.body, dict) and behavior.field in o.body:
                v = o.body[behavior.field]
                if v is None or isinstance(v, (str, bool)):
                    seen.setdefault(canonical(v), v)
        fields = [f.name for f in ctx.endpoint.request_fields if f.nominal_type == "string"]
        return {"fields": fields, "values": [seen[k] for k in sorted(seen)]}

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        key = summary.field
        assert key is not None
        rules: list[Any] = [
            Conjunction(rules=(Formula(output=key, expr=FieldRef(name=f)),))
            for f in summary.facts["fields"]
        ]
        rules += [
            Conjunction(rules=(Formula(output=key, expr=Lit(value=v)),))
            for v in summary.facts["values"]
        ]
        return rules

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        assert behavior.field is not None
        return self.runner.run(ctx, hyp, behavior.field, delta.apply(ctx.baseline))

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return frozenset()  # an output key never explains a rejection

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        out = []
        for f in ctx.endpoint.request_fields:
            if f.nominal_type != "string":
                continue
            for i, v in enumerate([*ctx.tables.get(f.name, ()), None, MISSING]):
                delta = Delta.of(**{f.name: v})
                if not ctx.tested(delta):
                    out.append(Candidate(delta, i, f"vary {f.name}"))
        return out


# ---------------------------------------------------------------------- formula


def formula_library(fields: list[str]) -> list[tuple[str, Any, str | None]]:
    """(name, expression, divisor field or None). Pairs of distinct numeric fields under
    + - x / mod min max (both orders where it matters), plus each field on its own."""
    lib: list[tuple[str, Any, str | None]] = [(f, FieldRef(name=f), None) for f in fields]
    for x, y in itertools.combinations(fields, 2):
        fx, fy = FieldRef(name=x), FieldRef(name=y)
        lib += [
            (f"{x}+{y}", BinOp(op="add", left=fx, right=fy), None),
            (f"{x}-{y}", BinOp(op="sub", left=fx, right=fy), None),
            (f"{y}-{x}", BinOp(op="sub", left=fy, right=fx), None),
            (f"{x}*{y}", BinOp(op="mul", left=fx, right=fy), None),
            (f"{x}/{y}", BinOp(op="div", left=fx, right=fy), y),
            (f"{y}/{x}", BinOp(op="div", left=fy, right=fx), x),
            (f"{x}%{y}", BinOp(op="mod", left=fx, right=fy), y),
            (f"{y}%{x}", BinOp(op="mod", left=fy, right=fx), x),
            (f"min({x},{y})", Agg(fn="min", args=(fx, fy)), None),
            (f"max({x},{y})", Agg(fn="max", args=(fx, fy)), None),
        ]
    return lib


class FormulaFamily(Family):
    """A numeric response key as arithmetic over numeric request fields, then rounding,
    or a constant."""

    name = "formula"
    importance = 1.0
    min_support = 2

    def __init__(self) -> None:
        self.runner = Runner()

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        fields = numeric_fields(ctx)
        out = []
        for o in ctx.observations:
            if o.abstract == NEUTRAL_OUTCOME or is_validation_rejection(ctx, o):
                continue
            req = request_of(ctx, o)
            if any(f not in req for f in fields):
                continue
            free = tuple(d for d, _ in behavior.context)
            if all(effective(ctx, req, d) == v for d, v in behavior.context) and (
                strings_at_baseline(ctx, req, free)
            ):
                out.append(o)
        return out

    def observe(self, ctx: DiscoveryContext, behavior: Behavior, obs: ObsView) -> str:
        assert behavior.field is not None
        return output_of(obs, behavior.field)

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        assert behavior.field is not None
        places: set[int | None] = set()
        seen: dict[str, Any] = {}
        zero_sigs: set[str] = set()
        divisors = numeric_fields(ctx)
        for o in self.evidence(ctx, behavior):
            if o.abstract == ACCEPT and isinstance(o.body, dict):
                v = o.body.get(behavior.field)
                if v is not None:
                    places.add(places_of(v))
                    seen.setdefault(canonical(v), v)
            elif (sig := _rejected_sig(o.abstract)) is not None:
                req = request_of(ctx, o)
                if any(_is_zero(req.get(f)) for f in divisors):
                    zero_sigs.add(sig)
        fixed = sorted(p for p in places if p is not None) if len(places) == 1 else []
        # A constant is proposed only while every accepted response agrees on one value
        # (a fixed fee, a static mock answer); a varying key would refute it at once.
        constants = list(seen.values()) if len(seen) == 1 else []
        return {
            "fields": divisors,
            "places": fixed,
            "zero_sigs": sorted(zero_sigs),
            "constants": constants,
        }

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        key = summary.field
        assert key is not None
        roundings = rounding_variants(summary.facts["places"])
        rules: list[Any] = [
            Conjunction(rules=(Formula(output=key, expr=Num(value=Decimal(str(v)))),))
            for v in summary.facts.get("constants", [])
        ]
        for _, expr, divisor in formula_library(summary.facts["fields"]):
            if divisor is None:
                for r in roundings:
                    rules.append(_with_rounding([Formula(output=key, expr=expr)], key, r))
                continue
            policies: list[Any] = [AssignBranch(var=key, expr=Lit(value=None))]
            sigs = summary.facts["zero_sigs"]
            policies += [ErrorBranch(error=template_for(summary, s)) for s in sigs]
            if not sigs:
                policies.append(ErrorBranch(error=UNBOUND_TEMPLATE))
            for policy, r in itertools.product(policies, roundings):
                guard = Threshold(
                    subject=FieldRef(name=divisor),
                    op="eq",
                    value=Decimal(0),
                    then=policy,
                    otherwise=AssignBranch(var=key, expr=expr),
                )
                rules.append(_with_rounding([guard], key, r))
        return rules

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        assert behavior.field is not None
        return self.runner.run(ctx, hyp, behavior.field, delta.apply(ctx.baseline))

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return frozenset({reject(hyp.sig)}) if hyp.sig else frozenset()

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        fields = numeric_fields(ctx)
        places = sorted({r.places for h in _alive(ctx, behavior) if (r := _rounding_of(h.rule))})
        # Rounding ties at the observed places, small and large: a small tie can land
        # where a business rule rejects (a minimum order), which says nothing.
        ties = [t.scaleb(-p) for p in (places or [0, 1, 2]) for t in _TIES]
        values = (*_POOL, *ties, *(t + 1000 for t in ties), *(t - 1000 for t in ties))
        # Small exact values expose the operation; a 1-2-5 ladder over the whole accepted
        # range catches piecewise behavior (tiers) that no closed form here explains.
        pools = {f: field_pool(ctx, f, (*values, *_ladder(ctx, f))) for f in fields}
        small = {f: field_pool(ctx, f, _SMALL) for f in fields}
        context = dict(behavior.context)
        deltas: list[dict[str, Any]] = [{f: v} for f in fields for v in pools[f]]
        for x, y in itertools.permutations(fields, 2):
            deltas += [{x: s, y: v} for s in small[x] for v in pools[y]]
        out = []
        for i, d in enumerate(deltas):
            delta = Delta.of(**context, **d)
            if not ctx.tested(delta):
                out.append(Candidate(delta, i, "arithmetic probe"))
        return out


def _alive(ctx: DiscoveryContext, behavior: Behavior) -> list[Hyp]:
    state = ctx.states.get(behavior.key)
    return state.survivors() if state is not None else []


def _rounding_of(rule: Any) -> Rounding | None:
    if rule.kind == "all":
        return next((r for r in rule.rules if isinstance(r, Rounding)), None)
    return None


def _is_zero(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, Decimal)) and Decimal(value) == 0


# ----------------------------------------------------------------------- factor


class FactorFamily(Family):
    """``key = round(clamp(base x f_d[d] x s_y(y)))``: a base key's raw value times a factor
    per value of each dispatch field d and a tiered (piecewise-constant) factor of each
    numeric field y whose ratio varies, floored at ``base x kappa`` when that is observed.

    Measurement plan (fixed-score probes; each is a single request):

    1. Anchor: the baseline with one *flat* numeric field (whose ratio key/base doesn't
       change when it alone varies) raised to its largest accepted value, so the base is
       large and rounding error in every measured ratio is negligible.
    2. The anchor with each accepted value of each dispatch field.
    3. For every other numeric field: a sweep at the anchor (with the least-discounted
       dispatch value) over a 1-2-5 ladder, then bisection wherever adjacent points
       differ, until every breakpoint is pinned to the field's resolution. This assumes
       step functions (tiers); a field that keeps changing between every pair of points
       is reported as not tiered.
    4. A separability grid: every dispatch value at one point of every band. It checks
       that the factors multiply, and exposes a floor (a cap on the total discount).

    Then programs are proposed from the measurements (nicest decimal in each measured
    interval) for every rounding variant and with/without the observed floor, and the
    usual lifecycle verifies them against *all* observations.
    """

    name = "factor"
    importance = 1.0
    min_support = 2
    max_breaks = 8

    def __init__(self) -> None:
        self.runner = Runner()
        self._cache: dict[tuple[str, int, int], dict[str, Any]] = {}

    # -- measurements -----------------------------------------------------------

    def _base(self, ctx: DiscoveryContext, key: str) -> tuple[str, Any] | None:
        for f in ctx.endpoint.response_fields:
            rule = ctx.programs.get(f.name)
            if f.name == key or rule is None or rule.kind != "all":
                continue
            formula = next((r for r in rule.rules if isinstance(r, Formula)), None)
            if formula is not None and formula.output == f.name and len(rule.rules) <= 2:
                return f.name, formula.expr
        return None

    def _base_value(self, ctx: DiscoveryContext, expr: Any, request: dict[str, Any]) -> Any:
        probe = EndpointRules(
            method="POST",
            path="/probe",
            rules=(*ctx.background, Formula(output="_base", expr=expr)),
            response=ResponseTemplate(body={"v": "${_base}"}),
        )
        try:
            out = evaluate(probe, request)
        except EvaluationError:
            return None
        return out.body["v"] if out.status < 400 and isinstance(out.body, dict) else None

    def _ratio(
        self, ctx: DiscoveryContext, key: str, expr: Any, obs: ObsView
    ) -> tuple[Decimal, Decimal] | None:
        if obs.abstract != ACCEPT or not isinstance(obs.body, dict):
            return None
        value = obs.body.get(key)
        base = self._base_value(ctx, expr, request_of(ctx, obs))
        if not isinstance(value, Decimal | int) or isinstance(value, bool):
            return None
        if not isinstance(base, Decimal) or base <= 0:
            return None
        unit = Decimal(1).scaleb(-(places_of(value) or 0))
        v = Decimal(value)
        return (v - unit) / base, (v + unit) / base

    def measure(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        key = behavior.field
        assert key is not None
        cache_key = (key, len(ctx.observations), ctx.epoch)
        if cache_key not in self._cache:
            self._cache = {cache_key: self._measure(ctx, key)}
        return self._cache[cache_key]

    def _measure(self, ctx: DiscoveryContext, key: str) -> dict[str, Any]:
        base = self._base(ctx, key)
        if base is None:
            return {"ready": False, "why": "no confirmed base output"}
        base_key, expr = base
        dispatch = [d for d in ctx.dispatch.get(key, ()) if d in ctx.tables]
        numeric = numeric_fields(ctx)
        by_req: dict[str, tuple[Decimal, Decimal] | None] = {}
        for o in ctx.observations:
            if o.abstract == ACCEPT:
                by_req[canonical(request_of(ctx, o))] = self._ratio(ctx, key, expr, o)

        def ratio_at(request: dict[str, Any]) -> tuple[Decimal, Decimal] | str | None:
            k = canonical(request)
            if k not in by_req:
                tested = ctx.tested(Delta.of(**_delta_dict(ctx.baseline, request)))
                return "rejected" if tested else "missing"
            return by_req[k]

        # 1. anchor: raise a flat numeric field to its largest accepted value
        flat, big = None, None
        for x in numeric:
            seen = [ctx.baseline_obs] if ctx.baseline_obs else []
            seen += [
                o
                for o in ctx.single(x)
                if o.abstract == ACCEPT
                and not isinstance(o.delta.value(x), bool)
                and isinstance(o.delta.value(x), int | Decimal)
            ]
            intervals = [r for o in seen if (r := self._ratio(ctx, key, expr, o))]
            values = [Decimal(o.delta.value(x)) for o in seen if o.delta.changes]
            if len(intervals) >= 2 and max(i[0] for i in intervals) <= min(i[1] for i in intervals):
                flat = x
                big = json_number(max([*values, Decimal(ctx.baseline[x])]))
                break
        anchor = dict(ctx.baseline)
        if flat is not None:
            anchor[flat] = big
        missing: list[dict[str, Any]] = []

        # 2. dispatch values at the anchor
        categorical: dict[str, dict[str, Any]] = {}
        for d in dispatch:
            categorical[d] = {}
            for v in ctx.tables[d]:
                at = ratio_at({**anchor, d: v})
                if at == "missing":
                    missing.append({**anchor, d: v})
                categorical[d][v] = at
        star = dict(anchor)
        ready = not missing
        for d in dispatch:
            measured = {v: r for v, r in categorical[d].items() if isinstance(r, tuple)}
            if measured:
                star[d] = max(measured, key=lambda v: measured[v][0] + measured[v][1])
        anchor_ratio = ratio_at(star)
        if anchor_ratio == "missing":
            missing.append(star)
            ready = False

        # 3. sweeps of the non-flat numeric fields
        sweeps: dict[str, list[list[Any]]] = {}
        bands: dict[str, list[Any]] = {}
        not_tiered: list[str] = []
        if ready:
            for y in numeric:
                if y == flat:
                    continue
                points: list[tuple[Decimal, tuple[Decimal, Decimal]]] = []
                for q in _ladder(ctx, y):
                    at = ratio_at({**star, y: q})
                    if at == "missing":
                        missing.append({**star, y: q})
                    elif isinstance(at, tuple):
                        points.append((Decimal(q), at))
                for o in ctx.observations:  # bisection points already tested
                    req = request_of(ctx, o)
                    if _delta_dict(star, req).keys() == {y} and (
                        known := by_req.get(canonical(req))
                    ):
                        points.append((Decimal(req[y]), known))
                points = sorted({p[0]: p for p in points}.values())
                groups = _bands(points)
                res = Decimal(1) if y in ctx.integer_fields else Decimal("0.01")
                for (_, last), (first, _) in itertools.pairwise(
                    [(g[0][0], g[-1][0]) for g in groups]
                ):
                    if first - last > res:
                        mid = quantize_to((first + last) / 2, res)
                        missing.append({**star, y: json_number(mid)})
                if len(groups) - 1 > self.max_breaks:
                    not_tiered.append(y)
                sweeps[y] = [[str(q), str(r[0]), str(r[1])] for q, r in points]
                bands[y] = [str(g[0][0]) for g in groups]
        # 4. separability grid
        grid: list[dict[str, Any]] = []
        if ready and not missing:
            for d in dispatch:
                for v in ctx.tables[d]:
                    for y, lowers in bands.items():
                        for lower in lowers:
                            req = {**star, d: v, y: json_number(Decimal(lower))}
                            at = ratio_at(req)
                            if at == "missing":
                                missing.append(req)
                            elif isinstance(at, tuple):
                                grid.append(
                                    {
                                        "values": {d: v},
                                        "at": {y: lower},
                                        "ratio": [str(at[0]), str(at[1])],
                                    }
                                )
        places = {
            places_of(o.body[key])
            for o in ctx.observations
            if o.abstract == ACCEPT and isinstance(o.body, dict) and o.body.get(key) is not None
        }
        return {
            "ready": ready and not missing and not not_tiered,
            "missing": [_delta_dict(ctx.baseline, m) for m in _unique(missing)],
            "not_tiered": not_tiered,
            "base_output": base_key,
            "base": rule_to_json(Formula(output="_base", expr=expr)),
            "dispatch": dispatch,
            "star": {d: star.get(d) for d in dispatch},
            "anchor_ratio": [str(x) for x in anchor_ratio]
            if isinstance(anchor_ratio, tuple)
            else None,
            "categorical": {
                d: {v: [str(r[0]), str(r[1])] for v, r in vs.items() if isinstance(r, tuple)}
                for d, vs in categorical.items()
            },
            "sweeps": sweeps,
            "bands": bands,
            "grid": grid,
            "places": sorted(p for p in places if p is not None) if len(places) == 1 else [],
        }

    # -- family interface --------------------------------------------------------

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        fields = numeric_fields(ctx)
        assert behavior.field is not None
        free = ctx.dispatch.get(behavior.field, ())
        out = []
        for o in ctx.observations:
            if o.abstract == NEUTRAL_OUTCOME or is_validation_rejection(ctx, o):
                continue
            req = request_of(ctx, o)
            if all(f in req for f in fields) and strings_at_baseline(ctx, req, free):
                out.append(o)
        return out

    def observe(self, ctx: DiscoveryContext, behavior: Behavior, obs: ObsView) -> str:
        assert behavior.field is not None
        return output_of(obs, behavior.field)

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        m = self.measure(ctx, behavior)
        return {k: v for k, v in m.items() if k != "missing"}

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        f = summary.facts
        key = summary.field
        assert key is not None
        if not f.get("ready") or f.get("anchor_ratio") is None:
            return []
        base = parse_rule(f["base"]).expr
        lo, hi = (Decimal(x) for x in f["anchor_ratio"])
        rules: list[Any] = [Formula(output=key, expr=base)]
        product: Any = VarRef(name=key)
        factors: dict[str, dict[str, Decimal]] = {}
        for d in f["dispatch"]:
            factors[d] = {
                v: nice_in(Decimal(r[0]), Decimal(r[1])) for v, r in f["categorical"][d].items()
            }
            var = f"_f_{d}"
            rules.append(
                Lookup(
                    field=d,
                    table={
                        v: Formula(output=var, expr=Num(value=m)) for v, m in factors[d].items()
                    },
                )
            )
            product = BinOp(op="mul", left=product, right=VarRef(name=var))
        if not f["dispatch"]:
            k0 = nice_in(lo, hi)
            if k0 != 1:
                product = BinOp(op="mul", left=product, right=Num(value=k0))
        levels: dict[str, list[tuple[Decimal, Decimal]]] = {}
        for y, lowers in f["bands"].items():
            points = {Decimal(q): (Decimal(a), Decimal(b)) for q, a, b in f["sweeps"][y]}
            tiers = []
            for i, lower in enumerate(lowers):
                a, b = points[Decimal(lower)]
                level = nice_in(a / hi, b / lo)  # normalized by the anchor ratio
                levels.setdefault(y, []).append((Decimal(lower), level))
                tiers.append(
                    TierBand(
                        lower=Decimal(lower) if i else Decimal("-1E+30"),
                        lower_inclusive=True,
                        value=level,
                    )
                )
            var = f"_s_{y}"
            rules.append(Tiered(subject=FieldRef(name=y), output=var, tiers=tuple(tiers)))
            product = BinOp(op="mul", left=product, right=VarRef(name=var))
        rules.append(Formula(output=key, expr=product))
        floors: list[Decimal | None] = [None]
        kappa = _floor_evidence(f, factors, levels)
        if kappa is not None:
            floors.append(kappa)
        out = []
        for floor, r in itertools.product(floors, rounding_variants(f["places"])):
            program = list(rules)
            if floor is not None:
                program.append(
                    Clamp(output=key, min=BinOp(op="mul", left=base, right=Num(value=floor)))
                )
            out.append(_with_rounding(program, key, r))
        return out

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        assert behavior.field is not None
        return self.runner.run(ctx, hyp, behavior.field, delta.apply(ctx.baseline))

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return frozenset()

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        m = self.measure(ctx, behavior)
        if not m.get("base"):
            return []
        if m["missing"]:
            return [
                Candidate(Delta.of(**d), i, "factor measurement", fixed_score=1.0)
                for i, d in enumerate(m["missing"])
                if not ctx.tested(Delta.of(**d))
            ]
        if not m["ready"]:
            return []
        flat = [x for x in numeric_fields(ctx) if x not in m["bands"]]
        prices = {x: field_pool(ctx, x, _AWKWARD) for x in flat}
        combos: list[dict[str, Any]] = [{}]
        for d in m["dispatch"]:
            combos = [{**c, d: v} for c in combos for v in ctx.tables[d]]
        for y, lowers in m["bands"].items():
            combos = [{**c, y: json_number(Decimal(q))} for c in combos for q in lowers]
        out = []
        for i, (c, x) in enumerate(itertools.product(combos, flat)):
            for p in prices[x]:
                delta = Delta.of(**c, **{x: p})
                if not ctx.tested(delta):
                    out.append(Candidate(delta, i, "factor verification"))
        return out

    def boundary_ok(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp) -> bool:
        m = self.measure(ctx, behavior)
        return bool(m.get("ready")) and not m["missing"]

    def boundary_note(self, hyp: Hyp) -> str:
        return "factor measurements incomplete"


def _floor_evidence(
    f: dict[str, Any],
    factors: dict[str, dict[str, Decimal]],
    levels: dict[str, list[tuple[Decimal, Decimal]]],
) -> Decimal | None:
    """A floor (cap on the total discount): grid points whose measured ratio is above
    the product of their factors. Their ratios must agree; that value is the floor."""
    lo, hi = Decimal("-1E+30"), Decimal("1E+30")
    found = False
    for point in f["grid"]:
        predicted = Decimal(1)
        for d, v in point["values"].items():
            predicted *= factors[d][v]
        for y, at in point["at"].items():
            band = [lvl for lower, lvl in levels[y] if lower <= Decimal(at)]
            predicted *= band[-1]
        a, b = Decimal(point["ratio"][0]), Decimal(point["ratio"][1])
        if a > predicted:
            found = True
            lo, hi = max(lo, a), min(hi, b)
    if not found or lo > hi:
        return None
    return nice_in(lo, hi)


def _ladder(ctx: DiscoveryContext, field: str) -> list[Any]:
    lo, hi = ctx.accepted_box(field)
    values = {lo, hi}
    for k in range(-2, 13):
        for d in (1, 2, 5):
            v = Decimal(d).scaleb(k)
            if lo < v < hi:
                values.add(v)
    out = []
    for v in sorted(values):
        if field in ctx.integer_fields and v != v.to_integral_value():
            continue
        out.append(json_number(v))
    return out


def _bands(points: list[tuple[Decimal, tuple[Decimal, Decimal]]]) -> list[list[Any]]:
    """Group sorted sweep points into runs whose ratio intervals share a common value."""
    groups: list[list[Any]] = []
    common: tuple[Decimal, Decimal] | None = None
    for q, (a, b) in points:
        if common is not None and max(common[0], a) <= min(common[1], b):
            groups[-1].append((q, (a, b)))
            common = (max(common[0], a), min(common[1], b))
        else:
            groups.append([(q, (a, b))])
            common = (a, b)
    return groups


def _delta_dict(baseline: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in {*baseline, *request}:
        if k not in request:
            out[k] = MISSING
        elif k not in baseline or canonical(baseline[k]) != canonical(request[k]):
            out[k] = request[k]
    return out


def _unique(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for r in requests:
        seen.setdefault(canonical(r), r)
    return list(seen.values())


# -------------------------------------------------------------------- threshold


class ThresholdFamily(Family):
    """A business-rule error as a threshold on a computed value: ``subject < c`` (or
    ``<=``) rejects with this signature. Subjects are the confirmed programs of the
    numeric outputs, before rounding and after it."""

    name = "threshold"
    importance = 0.9
    min_support = 2

    def __init__(self) -> None:
        self.runner = Runner()

    def _subjects(self, ctx: DiscoveryContext) -> list[tuple[str, str, Any]]:
        out = []
        for f in ctx.endpoint.response_fields:
            rule = ctx.programs.get(f.name)
            if rule is None or rule.kind != "all":
                continue
            raw = tuple(r for r in rule.rules if not isinstance(r, Rounding))
            out.append((f.name, "raw", raw))
            if len(raw) != len(rule.rules):
                out.append((f.name, "rounded", tuple(rule.rules)))
        return out

    def _subject_value(
        self, ctx: DiscoveryContext, output: str, program: tuple[Any, ...], req: dict[str, Any]
    ) -> Decimal | None:
        probe = EndpointRules(
            method="POST",
            path="/probe",
            rules=(*ctx.background, Conjunction(rules=program)),
            response=ResponseTemplate(body={"v": "${" + output + "}"}),
        )
        try:
            out = evaluate(probe, req)
        except EvaluationError:
            return None
        v = out.body.get("v") if out.status < 400 and isinstance(out.body, dict) else None
        return v if isinstance(v, Decimal) else None

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        sig = behavior.field
        fields = numeric_fields(ctx)
        free = tuple(sorted({d for ds in ctx.dispatch.values() for d in ds}))
        out = []
        for o in ctx.observations:
            if o.abstract != ACCEPT and o.abstract != reject(sig or ""):
                continue
            req = request_of(ctx, o)
            if all(f in req for f in fields) and strings_at_baseline(ctx, req, free):
                out.append(o)
        return out

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        sig = behavior.field
        subjects = []
        for output, variant, program in self._subjects(ctx):
            rejected: list[Decimal] = []
            accepted: list[Decimal] = []
            for o in self.evidence(ctx, behavior):
                v = self._subject_value(ctx, output, program, request_of(ctx, o))
                if v is None:
                    continue
                (accepted if o.abstract == ACCEPT else rejected).append(v)
            if not rejected:
                continue
            low = max(rejected)
            above = [v for v in accepted if v > low]
            subjects.append(
                {
                    "output": output,
                    "variant": variant,
                    "program": [rule_to_json(r) for r in program],
                    "rejected_max": str(low),
                    "accepted_min": str(min(above)) if above else None,
                }
            )
        return {"sig": sig, "subjects": subjects}

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        sig = summary.facts["sig"]
        if sig not in summary.signatures:
            return []
        error = template_for(summary, sig)
        rules = []
        for s in summary.facts["subjects"]:
            if s["accepted_min"] is None:
                continue
            program = tuple(parse_rule(r) for r in s["program"])
            lo, hi = Decimal(s["rejected_max"]), Decimal(s["accepted_min"])
            for c in nice_grid(lo, hi, Decimal("0.01")):
                for op in ("lt", "le"):
                    gate = Threshold(
                        subject=VarRef(name=s["output"]),
                        op=op,
                        value=c,
                        then=ErrorBranch(error=error),
                        otherwise=PassBranch(),
                    )
                    rules.append(Conjunction(rules=(*program, gate)))
        return rules

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        return self.runner.run(ctx, hyp, None, delta.apply(ctx.baseline))

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return frozenset({reject(hyp.sig)}) if hyp.sig else frozenset()

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        sig = behavior.field
        out: list[Candidate] = []
        combos: list[dict[str, Any]] = [{}]
        for d in sorted({d for ds in ctx.dispatch.values() for d in ds}):
            combos = [{**c, d: v} for c in combos for v in ctx.tables.get(d, ())]
        for x in numeric_fields(ctx):
            single = numeric_singles(ctx, x)
            rejected = [v for v, a in single if a == reject(sig or "")]
            if not rejected:
                continue
            low = max(rejected)
            above = [v for v, a in single if a == ACCEPT and v > low]
            if not above:
                continue
            res = Decimal(1) if x in ctx.integer_fields else Decimal("0.01")
            points = set(nice_grid(low, min(above), res))
            points |= {p + res for p in list(points)} | {p - res for p in list(points)}
            for i, (c, p) in enumerate(itertools.product(combos, sorted(points))):
                if not ctx.in_bounds(x, p):
                    continue
                delta = Delta.of(**c, **{x: json_number(p)})
                if not ctx.tested(delta):
                    out.append(Candidate(delta, i, f"threshold probe on {x}"))
        out += self._solved(ctx, behavior)
        return out

    def _solved(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        """Probes solved from the hypotheses: for every surviving threshold value c, the
        request whose subject lands just under, at, or just over c. Thresholds sit on
        round values of the *subject*, which a grid over request fields rarely hits.
        Assumes the subject is proportional to one numeric field with the others held
        (true of products; anything else just yields uninformative probes)."""
        values = sorted({h.rule.rules[-1].value for h in _alive(ctx, behavior)})
        subjects = self._subjects(ctx)
        if not values or not subjects:
            return []
        output, _, program = subjects[0]
        fields = numeric_fields(ctx)
        out: list[Candidate] = []
        for x in fields:
            resolutions = [Decimal(1)]
            if x not in ctx.integer_fields:
                resolutions += [Decimal("0.01"), Decimal("0.001")]
            settings = [dict(ctx.baseline)]
            ones = {**ctx.baseline, **{y: 1 for y in fields if y != x}}
            if all(ctx.in_bounds(y, 1) for y in fields if y != x):
                settings.append(ones)
            for setting in settings:
                unit = self._subject_value(ctx, output, program, {**setting, x: 1})
                if unit is None or unit <= 0:
                    continue
                for c in values:
                    for res, rounding in itertools.product(
                        resolutions, ("ROUND_FLOOR", "ROUND_CEILING")
                    ):
                        p = (c / unit).quantize(res, rounding=rounding)
                        if p <= 0 or not ctx.in_bounds(x, p):
                            continue
                        request = {**setting, x: json_number(p)}
                        delta = Delta.of(**_delta_dict(ctx.baseline, request))
                        if not ctx.tested(delta):
                            out.append(Candidate(delta, len(out), f"threshold at {c} via {x}"))
        return out

    def representative(self, group: list[Hyp]) -> Hyp:
        def key(h: Hyp) -> tuple[Any, ...]:
            gate = h.rule.rules[-1]
            raw = not any(isinstance(r, Rounding) for r in h.rule.rules)
            return (niceness(gate.value), not raw, gate.op != "lt", dumps(rule_to_json(h.rule)))

        return min(group, key=key)


__all__ = [
    "FactorFamily",
    "FormulaFamily",
    "OutputFamily",
    "ThresholdFamily",
    "effective",
    "output_of",
    "request_of",
    "value_outcome",
]
