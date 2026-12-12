"""Families that compare outcomes across experiments: default, precedence."""

from __future__ import annotations

import itertools
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.hypotheses.context import DiscoveryContext, ObsView
from mirror.hypotheses.core import ACCEPT, DIFFERENT, MISSING, SAME, Delta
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
        # Required fields -> the signature of leaving them out. Pairing an absent field
        # with another field's witness tells "missing-field errors first" from field order.
        self.absent: dict[str, str] = {}

    def set_witnesses(
        self, witnesses: dict[str, tuple[Any, str]], absent: dict[str, str] | None = None
    ) -> None:
        self.witnesses = dict(witnesses)
        self.absent = dict(absent or {})

    def _known(self, field: str, value: Any) -> bool:
        if value is MISSING and field in self.absent:
            return True
        w = self.witnesses.get(field)
        return w is not None and canonical(_jsonable(value)) == canonical(_jsonable(w[0]))

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        out = []
        for obs in ctx.observations:
            fields = obs.delta.fields
            if len(fields) >= 2 and all(self._known(f, obs.delta.value(f)) for f in fields):
                out.append(obs)
        return out

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        paths: set[tuple[str, ...]] | None = None
        for sig in [*(w[1] for w in self.witnesses.values()), *self.absent.values()]:
            mine = set(_list_paths(ctx.signatures[sig].body))
            paths = mine if paths is None else paths & mine
        return {
            "fields": sorted(self.witnesses),
            "list_paths": [list(p) for p in sorted(paths or ())],
        }

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        fields = summary.facts["fields"]
        if len(fields) < 2:
            return []
        orders = [tuple(p) for p in itertools.permutations(fields)]
        rules: list[Any] = [Precedence(order=o) for o in orders]
        # APIs that list every violation: one list in the error body, concatenated in
        # field order or sorted.
        for path in summary.facts.get("list_paths", []):
            lp = tuple(path)
            rules += [
                Precedence(order=o, combine="concat", list_path=lp, required_first=rf)
                for o in orders
                for rf in (False, True)
            ]
            rules.append(
                Precedence(order=tuple(fields), combine="concat", list_path=lp, sort_items=True)
            )
        return rules

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        rules: list[Any] = []
        sent = []
        for field in delta.fields:
            value = delta.value(field)
            sig = self.absent[field] if value is MISSING and field in self.absent else ""
            sig = sig or self.witnesses[field][1]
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
        # Evidence is only witness combinations, which are invalid by construction, so
        # every model claims whatever error comes back: a combined error the "first wins"
        # model cannot produce refutes it rather than being ignored.
        return None

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        out = []
        for i, (f, g) in enumerate(itertools.combinations(sorted(self.witnesses), 2)):
            delta = Delta.of(**{f: self.witnesses[f][0], g: self.witnesses[g][0]})
            if not ctx.tested(delta):
                out.append(Candidate(delta, i, f"which error wins: {f} vs {g}"))
        n = len(out)
        for f in sorted(self.absent):
            for g in sorted(self.witnesses):
                if g == f:
                    continue
                delta = Delta.of(**{f: MISSING, g: self.witnesses[g][0]})
                if not ctx.tested(delta):
                    out.append(Candidate(delta, n, f"missing {f} with invalid {g}"))
                    n += 1
        return out


def _list_paths(body: Any, prefix: tuple[str, ...] = (), depth: int = 3) -> list[tuple[str, ...]]:
    """Paths (object keys only) to non-empty lists in an error body."""
    out: list[tuple[str, ...]] = []
    if isinstance(body, dict) and depth > 0:
        for key, value in body.items():
            if isinstance(value, list) and value:
                out.append((*prefix, key))
            else:
                out += _list_paths(value, (*prefix, key), depth - 1)
    return out


def _jsonable(value: Any) -> Any:
    return {"$missing": True} if value is MISSING else value
