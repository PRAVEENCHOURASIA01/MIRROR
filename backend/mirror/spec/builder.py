"""Build a spec from a discovery report.

Each endpoint's rules are assembled into one executable ``EndpointRules``, in this order:

1. validation, per request field in surface order: required, type, range (min, max),
   lookup, default;
2. precedence (if found; otherwise the evaluator uses field order, and the spec says so);
3. thresholds (business-rule errors). Each carries the program of the value it tests,
   so it runs before the output programs. A threshold may recompute a value *unrounded*
   for its comparison, and the output program then recomputes it rounded;
4. output programs, per response key in surface order: ``output``, then ``factor``, then
   ``formula``. Per-value formulas (``formula::result@op=add``) are folded into one
   ``Lookup`` on the dispatch field.

Only confirmed and inferred behaviors contribute, each labelled as such. ``NoConstraint``
results ("no rule here") are recorded but add nothing executable. Everything that could
not be determined is listed under ``unresolved``. A response key with no program is left
out of the response template, so the replica omits it and the difference shows up as a
``missing_field`` mismatch rather than a guess.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal

from mirror.rules import (
    EndpointRules,
    Lookup,
    ResponseTemplate,
    endpoint_to_json,
    parse_endpoint,
    parse_rule,
)
from mirror.spec.model import Spec, SpecEndpoint, SpecRule, Unresolved
from mirror.surface import EndpointSurface

_VALIDATION_ORDER = ("required", "type", "range_min", "range_max", "lookup", "default")
_OUTPUT_ORDER = ("output", "factor", "formula")


def _usable(b: Any) -> bool:
    return b.status in ("confirmed", "inferred") and b.rule is not None


def _spec_rule(b: Any, rule: Any | None = None) -> SpecRule:
    label: Literal["confirmed", "inferred"] = "confirmed" if b.status == "confirmed" else "inferred"
    return SpecRule(
        behavior_key=b.key,
        family=b.family,
        label=label,
        rule=b.rule if rule is None else rule,
        note=b.note,
    )


def build_spec(target: str, run_id: str, endpoint: EndpointSurface, behaviors: list[Any]) -> Spec:
    """``behaviors``: ``BehaviorReport`` items of one endpoint (``DiscoveryReport.behaviors``)."""
    ep = endpoint.endpoint_id
    mine = [b for b in behaviors if b.key.startswith(ep + "::")]
    by_family: dict[str, list[Any]] = defaultdict(list)
    for b in mine:
        by_family[b.family].append(b)
    recorded: list[SpecRule] = []
    unresolved: list[Unresolved] = []
    rules: list[Any] = []
    notes: list[str] = []

    def find(family: str, field: str | None) -> Any | None:
        return next((b for b in by_family[family] if b.field == field and not b.context), None)

    def missing(b: Any) -> None:
        unresolved.append(
            Unresolved(behavior_key=b.key, family=b.family, reason=b.note or b.status)
        )

    # 1. validation
    for f in endpoint.request_fields:
        for family in _VALIDATION_ORDER:
            b = find(family, f.name)
            if b is None:
                continue
            if family == "default" and b.status == "not_started":
                continue  # only investigated for optional fields
            if not _usable(b):
                missing(b)
                continue
            recorded.append(_spec_rule(b))
            rule = parse_rule(b.rule)
            if rule.kind == "none":
                continue
            if rule.kind == "lookup" and not rule.table:
                # An inferred empty table rejects every string: never put that in a replica.
                notes.append(f"{b.key}: empty lookup table left out (values not found)")
                continue
            rules.append(rule)

    # 2. precedence
    prec = find("precedence", None)
    if prec is not None and _usable(prec):
        recorded.append(_spec_rule(prec))
        rules.append(parse_rule(prec.rule))
    else:
        if prec is not None:
            missing(prec)
        notes.append(
            "error precedence unknown: when several fields are invalid, the replica "
            "reports them in surface field order"
        )

    # 3. thresholds
    for b in sorted(by_family["threshold"], key=lambda b: b.key):
        if _usable(b):
            recorded.append(_spec_rule(b))
            rules.append(parse_rule(b.rule))
        else:
            missing(b)

    # 4. output programs
    outputs: dict[str, str] = {}
    for r in endpoint.response_fields:
        key = r.name
        chosen: Any | None = None
        for family in _OUTPUT_ORDER:
            b = find(family, key)
            if b is None:
                continue
            if _usable(b):
                chosen = b
                break
            missing(b)
        if chosen is not None:
            recorded.append(_spec_rule(chosen))
            rules.append(parse_rule(chosen.rule))
            outputs[key] = chosen.family
            continue
        # Per-value formulas a chosen factor program covers never get here (superseded).
        per_value = [b for b in by_family["formula"] if b.field == key and b.context]
        if per_value:
            dispatch = per_value[0].context[0][0]
            table: dict[str, Any] = {}
            for b in sorted(per_value, key=lambda b: b.key):
                value = dict(b.context)[dispatch]
                if _usable(b):
                    recorded.append(_spec_rule(b))
                    table[value] = parse_rule(b.rule)
                else:
                    missing(b)
            if table:
                rules.append(Lookup(field=dispatch, table=table))
                outputs[key] = "formula"
                continue
        unresolved.append(
            Unresolved(
                behavior_key=f"{ep}::output::{key}",
                family="output",
                reason="no program found for this response key; the replica omits it",
            )
        )

    executable = EndpointRules(
        method=endpoint.method,
        path=endpoint.path,
        rules=tuple(rules),
        response=ResponseTemplate(body={k: "${" + k + "}" for k in outputs}),
    )
    parse_endpoint(endpoint_to_json(executable))  # the replica will load exactly this
    return Spec(
        target=target,
        run_id=run_id,
        endpoints=(
            SpecEndpoint(
                method=endpoint.method,
                path=endpoint.path,
                executable=endpoint_to_json(executable),
                rules=tuple(recorded),
                outputs=outputs,
            ),
        ),
        unresolved=tuple(unresolved),
        notes=tuple(notes),
    )
