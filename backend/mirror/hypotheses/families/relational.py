"""Families that compare outcomes across experiments: default, precedence."""

from __future__ import annotations

import itertools
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.hypotheses.context import DiscoveryContext, ObsView
from mirror.hypotheses.core import ACCEPT, DIFFERENT, MISSING, SAME, Delta, reject
from mirror.hypotheses.families.base import (
    BehaviorSummary,
    Candidate,
    Family,
    Hyp,
    probe_outcome,
)
from mirror.jsonutil import canonical
from mirror.rules import (
    Default,
    EndpointRules,
    ErrorTemplate,
    JsonKind,
    NoConstraint,
    Precedence,
    RequiredField,
    ResponseTemplate,
    TypeConstraint,
    classify,
    evaluate,
)


class DefaultFamily(Family):
    """When a string field is absent, does the endpoint act as if it had some value v?

    Reference: the outcome of the request without the field. Each explicit value is
    observed as ``same`` or ``different`` relative to that reference.
    """

    name = "default"
    min_support = 1
    importance = 0.6

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        assert behavior.field is not None
        if ctx.missing_outcome(behavior.field) is None:
            return []
        out = [
            o for o in ctx.single(behavior.field) if o.delta.value(behavior.field) is not MISSING
        ]
        # The baseline is itself an explicit-value observation when it carries the field
        # (e.g. op="add"). The candidate "op=add" normalizes to the baseline and is never
        # re-sent, so without this the only experiment telling "no default" from
        # "default add" would be neither run nor counted.
        base = ctx.baseline_obs
        if base is not None and ctx.field_value(behavior.field) is not MISSING:
            out.insert(0, base)
        return out

    def observe(self, ctx: DiscoveryContext, behavior: Behavior, obs: ObsView) -> str:
        assert behavior.field is not None
        ref = ctx.missing_outcome(behavior.field)
        assert ref is not None
        return SAME if obs.outcome_key == ref.outcome_key else DIFFERENT

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        return {"values": self._values(ctx, behavior)}

    @staticmethod
    def _values(ctx: DiscoveryContext, behavior: Behavior) -> list[str]:
        field = behavior.field
        assert field is not None
        values = [
            o.delta.value(field)
            for o in ctx.single(field)
            if o.abstract == ACCEPT and isinstance(o.delta.value(field), str)
        ]
        base = ctx.field_value(field)
        if isinstance(base, str):
            values.append(base)
        return sorted(set(values))

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        field = summary.field
        assert field is not None
        rules: list[Any] = [NoConstraint(field=field, family="default")]
        for value in summary.facts["values"]:
            for applies_to_null in (False, True):
                rules.append(Default(field=field, value=value, applies_to_null=applies_to_null))
        return rules

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        field = behavior.field
        assert field is not None
        if isinstance(hyp.rule, NoConstraint):
            return DIFFERENT
        value = delta.apply(ctx.baseline).get(field, MISSING)  # effective value sent
        assert value is not MISSING, "default evidence always carries the field"
        # Executable check: echo the field with the default applied, with and without it.
        probe = EndpointRules(
            method="POST",
            path="/probe",
            rules=(hyp.rule,),
            response=ResponseTemplate(body={"v": f"${{{field}}}"}),
        )
        absent = evaluate(probe, {}).key()
        present = evaluate(probe, {field: value}).key()
        return SAME if absent == present else DIFFERENT

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return None

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        field = behavior.field
        assert field is not None
        out = [
            Candidate(Delta.of(**{field: v}), i, "explicit value vs absent")
            for i, v in enumerate(self._values(ctx, behavior))
        ]
        out.append(Candidate(Delta.of(**{field: None}), 0, "null vs absent"))
        return [c for c in out if not ctx.tested(c.delta)]

    def representative(self, group: list[Hyp]) -> Hyp:
        return min(group, key=lambda h: (getattr(h.rule, "applies_to_null", False), h.complexity))


class PrecedenceFamily(Family):
    """Which field's error wins when several fields are invalid?

    Each field gets a *witness*: an invalid value observed to produce that field's error
    on its own. Experiments combine two witnesses; hypotheses are orderings of fields.
    """

    name = "precedence"
    min_support = 1
    importance = 0.7

    def __init__(self) -> None:
        self.witnesses: dict[str, tuple[Any, str]] = {}  # field -> (value, sig); set by the driver

    def set_witnesses(self, witnesses: dict[str, tuple[Any, str]]) -> None:
        self.witnesses = dict(witnesses)

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        out = []
        for obs in ctx.observations:
            fields = obs.delta.fields
            if len(fields) < 2 or not set(fields) <= set(self.witnesses):
                continue
            if all(
                canonical(_jsonable(obs.delta.value(f)))
                == canonical(_jsonable(self.witnesses[f][0]))
                for f in fields
            ):
                out.append(obs)
        return out

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        return {"fields": sorted(self.witnesses)}

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        fields = summary.facts["fields"]
        if len(fields) < 2:
            return []
        return [Precedence(order=tuple(p)) for p in itertools.permutations(fields)]

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        rules: list[Any] = []
        sent = []
        for field in delta.fields:
            value, sig = self.witnesses[field]
            template: ErrorTemplate = ctx.signatures[sig]
            if value is MISSING:
                rules.append(RequiredField(field=field, error=template))
            else:
                others = tuple(k for k in JsonKind if k is not classify(value))
                rules.append(TypeConstraint(field=field, accepted=others, error=template))
                sent.append(value)
        rules.append(hyp.rule)
        probe = EndpointRules(
            method="POST", path="/probe", rules=tuple(rules), response=ResponseTemplate(body={})
        )
        payload = {f: v for f, v in delta.changes if v is not MISSING}
        scratch = Hyp("probe", "", None, "", None, 0, probe=probe)
        return probe_outcome(scratch, payload, sent)

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return frozenset(reject(sig) for _, sig in self.witnesses.values())

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        out = []
        for i, (f, g) in enumerate(itertools.combinations(sorted(self.witnesses), 2)):
            delta = Delta.of(**{f: self.witnesses[f][0], g: self.witnesses[g][0]})
            if not ctx.tested(delta):
                out.append(Candidate(delta, i, f"which error wins: {f} vs {g}"))
        return out


def _jsonable(value: Any) -> Any:
    return {"$missing": True} if value is MISSING else value
