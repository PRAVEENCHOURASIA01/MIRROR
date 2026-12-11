"""What validation discovery has confirmed, in the form computation families use.

Computation hypotheses are executable programs. To predict a response they need the
request as the target sees it: defaults filled in and numeric strings coerced (confirmed
``Default`` and ``TypeConstraint`` rules run in front of every program). Their probes
must stay inside what validation accepts (confirmed ranges, integer-only fields, the
accepted lookup values), and a rejection that a validation rule explains says nothing
about a computation.

Only *confirmed* validation rules count: an inferred rule is still a guess.
"""

from __future__ import annotations

from typing import Any

from mirror.hypotheses.context import DiscoveryContext
from mirror.jsonutil import canonical
from mirror.rules import JsonKind

VALIDATION = ("required", "type", "range_min", "range_max", "lookup", "default")
COMPUTATION = ("output", "formula", "factor", "threshold")


def confirmed_rule(state: Any) -> Any:
    if state is None or state.status != "confirmed" or not state.confirmed_id:
        return None
    return state.hyps[state.confirmed_id].rule


def update_knowledge(ctx: DiscoveryContext, states: dict[str, Any]) -> None:
    ctx.states = states
    endpoint = ctx.endpoint.endpoint_id
    defaults: dict[str, tuple[Any, bool]] = {}
    background: list[Any] = []
    sigs: set[str] = set()
    integer: set[str] = set()
    bounds: dict[str, tuple[Any, ...]] = {}
    tables: dict[str, tuple[str, ...]] = {}
    for f in ctx.endpoint.request_fields:
        for family in VALIDATION:
            state = states.get(f"{endpoint}::{family}::{f.name}")
            if state is None:
                continue
            for h in state.survivors():
                if h.sig is not None:
                    sigs.add(h.sig)
            rule = confirmed_rule(state)
            if rule is None:
                continue
            if rule.kind == "default":
                defaults[f.name] = (rule.value, rule.applies_to_null)
                background.append(rule)
            elif rule.kind == "type":
                background.append(rule)  # numeric strings are coerced only if it says so
                if JsonKind.FRACTIONAL_DECIMAL not in rule.accepted:
                    integer.add(f.name)
            elif rule.kind == "range":
                bounds[f.name] = (*bounds.get(f.name, ()), rule)
            elif rule.kind == "lookup" and rule.table:
                tables[f.name] = tuple(sorted(rule.table))
    if canonical([d.model_dump(mode="json") for d in background]) != canonical(
        [d.model_dump(mode="json") for d in ctx.background]
    ):
        ctx.background_version += 1
    ctx.defaults, ctx.background = defaults, tuple(background)
    ctx.validation_sigs = frozenset(sigs)
    ctx.integer_fields, ctx.bounds, ctx.tables = frozenset(integer), bounds, tables
    programs: dict[str, Any] = {}
    for r in ctx.endpoint.response_fields:
        for family in ("formula", "factor"):
            rule = confirmed_rule(states.get(f"{endpoint}::{family}::{r.name}"))
            if rule is not None:
                programs[r.name] = rule
    ctx.programs = programs
