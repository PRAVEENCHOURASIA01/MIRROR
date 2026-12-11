"""Validation families: required, type, range_min/range_max, lookup."""

from __future__ import annotations

import itertools
from decimal import Decimal
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.experiment.generators import (
    kind_examples,
    ladder_values,
    nice_grid,
    niceness,
    quantize_to,
    string_pool,
)
from mirror.hypotheses.context import DiscoveryContext, ObsView
from mirror.hypotheses.core import ACCEPT, MISSING, Delta, reject
from mirror.hypotheses.families.base import (
    BehaviorSummary,
    Candidate,
    Family,
    Hyp,
    field_payload,
    probe_outcome,
    template_for,
)
from mirror.rules import (
    JsonKind,
    Lookup,
    NoConstraint,
    NumericRange,
    RequiredField,
    TypeConstraint,
    classify,
)
from mirror.rules.kinds import NUMERIC_KINDS

_MISSING_JSON = {"$missing": True}
# Kinds that no later per-field check (range: numbers, lookup: strings) can reject.


def _kind(value: object) -> JsonKind | None:
    """JSON kind of a request value; None when the field was left out (MISSING).

    A request without the field has no kind. Callers that classified it directly
    crashed as soon as a target *accepted* a missing field (OpenFisca applies defaults)."""
    return None if value is MISSING else classify(value)


_TYPE_ONLY_KINDS = frozenset({JsonKind.BOOL, JsonKind.ARRAY, JsonKind.OBJECT})


def _is_missing(value: Any) -> bool:
    return isinstance(value, dict) and value == _MISSING_JSON


def _rejected_sig(observed: str) -> str | None:
    if observed.startswith("reject:") and observed != "reject:*":
        return observed.split(":", 1)[1]
    return None


class _SingleField(Family):
    """Families whose evidence is single-field deltas of one field."""

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        assert behavior.field is not None
        value = delta.value(behavior.field)
        return probe_outcome(hyp, field_payload(behavior.field, value), [value])


# ------------------------------------------------------------------------ required


class RequiredFamily(_SingleField):
    """Is the field required? Experiment: remove it.

    Null is deliberately *not* evidence here: a null value is usually rejected by a type
    rule (or replaced by a default), and counting that rejection as "null means missing"
    let a foreign error confirm the wrong hypothesis. Null belongs to the type and default
    families.
    """

    name = "required"
    min_support = 1
    importance = 1.0

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        assert behavior.field is not None
        out = [o for o in ctx.single(behavior.field) if o.delta.value(behavior.field) is MISSING]
        if behavior.field not in ctx.baseline and ctx.baseline_obs is not None:
            out.insert(0, ctx.baseline_obs)  # the baseline already omits it
        return out

    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str:
        assert behavior.field is not None
        value = delta.value(behavior.field) if behavior.field in delta.fields else MISSING
        return probe_outcome(hyp, field_payload(behavior.field, value), [value])

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        field = summary.field
        assert field is not None
        sigs = [_rejected_sig(i.observed) for i in summary.evidence if _is_missing(i.value)]
        bound = [s for s in sigs if s]
        rules: list[Any] = [NoConstraint(field=field, family="required")]
        sig_options: list[str | None] = [*bound] or [None]
        for sig in sig_options:
            rules.append(RequiredField(field=field, error=template_for(summary, sig)))
        return rules

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        assert behavior.field is not None
        delta = Delta.of(**{behavior.field: MISSING})
        if behavior.field not in ctx.baseline or ctx.tested(delta):
            return []
        return [Candidate(delta, 0, "remove field")]


# ---------------------------------------------------------------------------- type


class TypeFamily(_SingleField):
    """Which JSON kinds does the field accept? One experiment per kind."""

    name = "type"
    importance = 1.0

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        assert behavior.field is not None
        return [
            o for o in ctx.single(behavior.field) if o.delta.value(behavior.field) is not MISSING
        ]

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        field = summary.field
        assert field is not None
        accepted: set[JsonKind] = set()
        rejected: dict[str, set[JsonKind]] = {}
        for item in summary.evidence:
            kind = classify(item.value)
            if item.observed == ACCEPT:
                accepted.add(kind)
            elif sig := _rejected_sig(item.observed):
                rejected.setdefault(sig, set()).add(kind)
        rules: list[Any] = []
        type_sigs: list[str | None] = [*rejected] or [None]
        for sig in type_sigs:
            excluded = rejected.get(sig, set()) if sig else set()
            if excluded & accepted:
                continue  # this signature can't be a type error: an accepted kind produced it
            free = [k for k in JsonKind if k not in accepted and k not in excluded]
            for n in range(len(free) + 1):
                for extra in itertools.combinations(free, n):
                    kinds = sorted(accepted | set(extra))
                    if kinds:
                        rules.append(
                            TypeConstraint(
                                field=field, accepted=tuple(kinds), error=template_for(summary, sig)
                            )
                        )
        return rules

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        assert behavior.field is not None
        examples = kind_examples(ctx.field_value(behavior.field))
        out = [
            Candidate(Delta.of(**{behavior.field: value}), i, f"type probe: {kind}")
            for i, (kind, value) in enumerate(examples.items())
        ]
        return [c for c in out if not ctx.tested(c.delta)]

    def group_priority(self, ctx: DiscoveryContext, behavior: Behavior, group: list[Hyp]) -> int:
        """Per field, checks run required -> type -> range -> lookup. Range only sees
        numbers and lookup only strings, so a rejected bool, array or object can only be
        the type rule's doing: the group whose error rejected one *is* the type rule.
        (Without this, ~70 lookup probes rejected as unknown coupons out-voted it.)"""
        sig = group[0].sig
        if sig is None:
            return 0
        assert behavior.field is not None
        return int(
            any(
                o.abstract == reject(sig)
                and _kind(o.delta.value(behavior.field)) in _TYPE_ONLY_KINDS
                for o in self.evidence(ctx, behavior)
            )
        )

    def representative(self, group: list[Hyp]) -> Hyp:
        # Equivalent hypotheses differ only on kinds rejected by *other* rules: don't claim them.
        return max(group, key=lambda h: (len(h.rule.accepted), [str(k) for k in h.rule.accepted]))


# --------------------------------------------------------------------------- range


class RangeFamily(_SingleField):
    """One side of a numeric range. Lower side: ``range_min``; upper side: ``range_max``.

    Bound hypotheses live on a grid between the closest rejected value L and the closest
    value U the rule let through: L, U, the nice numbers in between, and the midpoint
    (quantized to the resolution r). As experiments narrow [L, U] the provider proposes a
    finer grid, which is bisection expressed as hypothesis generation. Before any
    rejection is seen, bounds are proposed on an exploration ladder (0, +-10^k).

    **Bands.** Several rules can reject values of one field on the same side, e.g. a
    validation range (``out_of_range`` for price <= 0) and a business rule that only sees
    validated values (``below_minimum`` for price * quantity < 25). Rules of the form
    "reject everything beyond g" (down-sets) partition the axis into bands, and the band
    furthest out belongs to the rule checked first. This family models that first-checked
    rule: the *outermost* signature, i.e. the one rejecting the most extreme tested value.
    A foreign rejection closer to the accepted side than one of its own rejections shows
    the first-checked rule let that value through, so it counts as "not rejected by this
    rule" (it brackets the bound exactly like an acceptance). Inner bands are not
    competitors of this rule; they are other rules (business rules: Phase 4b).
    """

    importance = 1.2

    def __init__(self, side: str) -> None:
        assert side in ("min", "max")
        self.side = side
        self.name = f"range_{side}"

    # ---------------------------------------------------------------- evidence

    @staticmethod
    def _numeric(obs: ObsView, field: str) -> Decimal | None:
        value = obs.delta.value(field)
        if value is MISSING or classify(value) not in NUMERIC_KINDS:
            return None
        return Decimal(value)

    @staticmethod
    def _accepted_kinds(ctx: DiscoveryContext, field: str) -> set[JsonKind]:
        kinds = {
            k
            for o in ctx.single(field)
            if o.abstract == ACCEPT and (k := _kind(o.delta.value(field))) is not None
        }
        if (base := _kind(ctx.field_value(field))) is not None:
            kinds.add(base)
        return kinds

    def _range_values(self, ctx: DiscoveryContext, field: str) -> list[tuple[ObsView, Decimal]]:
        """Numeric observations of kinds the field accepts. A value of a kind that is never
        accepted (e.g. 4.5 for an integer field) is a type question, not a range question."""
        kinds = self._accepted_kinds(ctx, field)
        out = []
        for obs in ctx.single(field):
            v = self._numeric(obs, field)
            if v is not None and _kind(obs.delta.value(field)) in kinds:
                out.append((obs, v))
        return out

    def _accepted(self, ctx: DiscoveryContext, field: str) -> list[Decimal]:
        values = [self._numeric(o, field) for o in ctx.single(field) if o.abstract == ACCEPT]
        base = ctx.field_value(field)
        if base is not MISSING and classify(base) in NUMERIC_KINDS:
            values.append(Decimal(base))
        return [v for v in values if v is not None]

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        assert behavior.field is not None
        accepted = self._accepted(ctx, behavior.field)
        if not accepted:
            return []
        lo, hi = min(accepted), max(accepted)
        return [
            obs
            for obs, v in self._range_values(ctx, behavior.field)
            if (self.side == "min" and v <= hi) or (self.side == "max" and v >= lo)
        ]

    def _beyond(self, v: Decimal, w: Decimal) -> bool:
        """Is ``v`` further out than ``w`` on this side?"""
        return v < w if self.side == "min" else v > w

    def _outermost(self, ctx: DiscoveryContext, field: str) -> tuple[str, Decimal] | None:
        """The signature rejecting the most extreme tested value beyond the accepted edge
        (the first-checked rule), and that value."""
        accepted = self._accepted(ctx, field)
        if not accepted:
            return None
        edge = min(accepted) if self.side == "min" else max(accepted)
        best: tuple[str, Decimal] | None = None
        for obs, v in self._range_values(ctx, field):
            sig = _rejected_sig(obs.abstract)
            if sig is None or not self._beyond(v, edge):
                continue
            if best is None or self._beyond(v, best[1]) or (v == best[1] and sig < best[0]):
                best = (sig, v)
        return best

    def observe(self, ctx: DiscoveryContext, behavior: Behavior, obs: ObsView) -> str:
        assert behavior.field is not None
        raw = obs.abstract
        sig = _rejected_sig(raw)
        outer = self._outermost(ctx, behavior.field)
        if sig is None or outer is None or sig == outer[0]:
            return raw
        v = self._numeric(obs, behavior.field)
        if v is not None and self._beyond(outer[1], v):
            # The first-checked rule rejected something further out but let v through;
            # a later rule rejected v. For this rule, v passed.
            return ACCEPT
        return raw  # a tie with the most extreme own rejection: says nothing

    def observation_epoch(self, ctx: DiscoveryContext, behavior: Behavior) -> Any:
        assert behavior.field is not None
        outer = self._outermost(ctx, behavior.field)
        return (ctx.epoch, None if outer is None else (outer[0], str(outer[1])))

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        assert behavior.field is not None
        outer = self._outermost(ctx, behavior.field)
        return {
            "side": self.side,
            "accepted": [str(v) for v in self._accepted(ctx, behavior.field)],
            "resolution": str(self.resolution(ctx, behavior.field)),
            "outermost": None if outer is None else outer[0],
        }

    @staticmethod
    def resolution(ctx: DiscoveryContext, field: str) -> Decimal:
        """1 if the field evidently takes integers only, else 0.01."""
        fractional = [
            o
            for o in ctx.single(field)
            if _kind(o.delta.value(field)) is JsonKind.FRACTIONAL_DECIMAL
        ]
        integral_ok = (
            any(
                o.abstract == ACCEPT and _kind(o.delta.value(field)) is JsonKind.INTEGER
                for o in ctx.single(field)
            )
            or _kind(ctx.field_value(field)) is JsonKind.INTEGER
        )
        if fractional and all(o.abstract != ACCEPT for o in fractional) and integral_ok:
            return Decimal(1)
        return Decimal("0.01")

    # -------------------------------------------------------------- hypotheses

    def _bound(self, field: str, g: Decimal, inclusive: bool, template: Any) -> NumericRange:
        if self.side == "min":
            return NumericRange(field=field, min=g, min_inclusive=inclusive, error=template)
        return NumericRange(field=field, max=g, max_inclusive=inclusive, error=template)

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        field = summary.field
        assert field is not None
        accepted = [Decimal(v) for v in summary.facts["accepted"]]
        if not accepted:
            return []
        r = Decimal(summary.facts["resolution"])
        edge = min(accepted) if self.side == "min" else max(accepted)
        outer = summary.facts.get("outermost")
        # "passed": accepted, or let through by the first-checked rule (see observe()).
        passed = list(accepted)
        own: list[Decimal] = []
        for item in summary.evidence:
            if item.observed == ACCEPT:
                passed.append(Decimal(item.value))
            elif outer is not None and item.observed == reject(outer):
                own.append(Decimal(item.value))
        rules: list[Any] = []
        if outer is None:
            rules.append(NoConstraint(field=field, family=self.name))
            template = template_for(summary, None)
            for g in ladder_values(edge, self.side, r):
                for inclusive in (True, False):
                    rules.append(self._bound(field, g, inclusive, template))
        else:
            beyond = [v for v in own if self._beyond(v, edge)]
            if beyond:
                nearest = max(beyond) if self.side == "min" else min(beyond)
                inner = [v for v in passed if self._beyond(nearest, v)]
                stop = min(inner) if self.side == "min" else max(inner)  # edge is in it
                lo, hi = (nearest, stop) if self.side == "min" else (stop, nearest)
                template = template_for(summary, outer)
                for g in nice_grid(lo, hi, r):
                    for inclusive in (True, False):
                        rules.append(self._bound(field, g, inclusive, template))
        return [rule for rule in rules if self._consistent(rule, passed, own)]

    def _consistent(self, rule: Any, passed: list[Decimal], own: list[Decimal]) -> bool:
        if isinstance(rule, NoConstraint):
            return not own

        def passes(v: Decimal) -> bool:
            if self.side == "min":
                return bool(v > rule.min or (v == rule.min and rule.min_inclusive))
            return bool(v < rule.max or (v == rule.max and rule.max_inclusive))

        return all(passes(v) for v in passed) and not any(passes(v) for v in own)

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        field = behavior.field
        assert field is not None
        accepted = self._accepted(ctx, field)
        if not accepted:
            return []
        r = self.resolution(ctx, field)
        edge = min(accepted) if self.side == "min" else max(accepted)
        values: dict[Decimal, tuple[int, str]] = {}
        for v in ladder_values(edge, self.side, r):
            values.setdefault(v, (1, "exploration ladder"))
        # Points between the nearest rejection and the edge, plus each side of it.
        summary = self.summarize(ctx, behavior)
        for rule in self.propose(summary):
            g = getattr(rule, "min" if self.side == "min" else "max", None)
            if g is None:
                continue
            for v in (g - r, g, g + r):
                values.setdefault(
                    quantize_to(v, r), (0, "boundary of a surviving bound hypothesis")
                )
        out = []
        for v, (priority, reason) in values.items():
            value: Any = int(v) if r == 1 else v
            delta = Delta.of(**{field: value})
            if not ctx.tested(delta):
                out.append(Candidate(delta, priority, reason))
        return out

    def representative(self, group: list[Hyp]) -> Hyp:
        def key(h: Hyp) -> tuple[Any, ...]:
            if isinstance(h.rule, NoConstraint):
                return (-1, 0, 0)
            g = h.rule.min if self.side == "min" else h.rule.max
            inclusive = h.rule.min_inclusive if self.side == "min" else h.rule.max_inclusive
            return (niceness(g), not inclusive, abs(g))

        return min(group, key=key)

    def boundary_ok(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp) -> bool:
        """A bound needs bracketing observations: the nearest value rejected with this
        hypothesis's signature, and the next tested value toward the accepted side, no
        more than the resolution apart. That next value may be rejected by a later rule
        (an inner band); it still shows this rule let it through (see observe())."""
        if isinstance(hyp.rule, NoConstraint):
            return True  # its support includes the most extreme ladder values
        field = behavior.field
        assert field is not None
        if hyp.sig is None:
            return False  # no error signature known yet: nothing can bracket it
        accepted = self._accepted(ctx, field)
        if not accepted:
            return False
        r = self.resolution(ctx, field)
        edge = min(accepted) if self.side == "min" else max(accepted)
        values = self._range_values(ctx, field)
        tested = [v for _, v in values]
        own = [v for o, v in values if o.abstract == f"reject:{hyp.sig}"]
        if self.side == "min":
            beyond = [v for v in own if v < edge]
            if not beyond:
                return False
            nearest = max(beyond)
            nxt = min(v for v in [*tested, edge] if v > nearest)
            return nxt - nearest <= r
        beyond = [v for v in own if v > edge]
        if not beyond:
            return False
        nearest = min(beyond)
        nxt = max(v for v in [*tested, edge] if v < nearest)
        return nearest - nxt <= r


# -------------------------------------------------------------------------- lookup


class LookupFamily(_SingleField):
    """Which strings does the field accept? Closed set vs open, case sensitivity.

    For every untested candidate string x there is a competing hypothesis "the set also
    contains x", so testing x always carries some information until the pool is used up.
    A closed set is therefore confirmed only relative to the candidate pool (vocabulary
    plus tokens seen in responses): an accepted value nobody thought to try stays unknown.
    """

    name = "lookup"
    importance = 0.8

    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]:
        assert behavior.field is not None
        return [
            o for o in ctx.single(behavior.field) if isinstance(o.delta.value(behavior.field), str)
        ]

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        assert behavior.field is not None
        tested = {o.delta.value(behavior.field) for o in self.evidence(ctx, behavior)}
        pool = [s for s in self._pool(ctx, behavior) if s not in tested]
        base = ctx.field_value(behavior.field)
        return {"untested_pool": pool, "baseline_value": base if isinstance(base, str) else None}

    def _pool(self, ctx: DiscoveryContext, behavior: Behavior) -> list[str]:
        assert behavior.field is not None
        accepted = [
            o.delta.value(behavior.field)
            for o in self.evidence(ctx, behavior)
            if o.abstract == ACCEPT
        ]
        base = ctx.field_value(behavior.field)
        if isinstance(base, str):
            accepted.append(base)
        return string_pool(ctx.string_tokens(), accepted)

    @staticmethod
    def _table(values: list[str]) -> dict[str, Any]:
        return {v: NoConstraint(field="-", family="lookup_entry") for v in sorted(values)}

    def propose(self, summary: BehaviorSummary) -> list[Any]:
        field = summary.field
        assert field is not None
        accepted_set = {i.value for i in summary.evidence if i.observed == ACCEPT}
        if summary.facts.get("baseline_value") is not None:
            accepted_set.add(summary.facts["baseline_value"])  # the baseline was accepted
        accepted = sorted(accepted_set)
        rejected: dict[str, set[str]] = {}
        for item in summary.evidence:
            if (sig := _rejected_sig(item.observed)) is not None:
                rejected.setdefault(sig, set()).add(item.value)
        rules: list[Any] = []
        if not rejected:
            rules.append(NoConstraint(field=field, family="lookup"))
        lookup_sigs: list[str | None] = [*rejected] or [None]
        for sig in lookup_sigs:
            template = template_for(summary, sig)
            own = rejected.get(sig, set()) if sig else set()
            for ci in (False, True):
                values = accepted
                if ci:
                    folded = {v.upper() for v in accepted}
                    if any(r.upper() in folded for r in own):
                        continue  # a case variant of an accepted value was rejected
                    values = sorted({v.upper(): v for v in accepted}.values())
                extras = [None, *summary.facts.get("untested_pool", [])]
                for extra in extras:
                    members = values if extra is None else sorted({*values, extra})
                    if ci and extra is not None and extra.upper() in {v.upper() for v in values}:
                        continue
                    rules.append(
                        Lookup(
                            field=field,
                            table=self._table(members),
                            case_insensitive=ci,
                            unknown=template,
                        )
                    )
        return rules

    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]:
        assert behavior.field is not None
        out = []
        for i, s in enumerate(self._pool(ctx, behavior)):
            delta = Delta.of(**{behavior.field: s})
            if not ctx.tested(delta):
                out.append(Candidate(delta, i, "string candidate"))
        return out

    def boundary_ok(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp) -> bool:
        # "Accepts no string at all" is never confirmed: it is what an unguessable value
        # space (coupon codes like SAVE20) looks like from a generic vocabulary.
        return not (isinstance(hyp.rule, Lookup) and not hyp.rule.table)

    def boundary_note(self, hyp: Hyp) -> str:
        return (
            "no tried string was accepted; valid values may follow a pattern outside the "
            "candidate pool, so an empty set is not confirmed"
        )

    def representative(self, group: list[Hyp]) -> Hyp:
        def key(h: Hyp) -> tuple[Any, ...]:
            if isinstance(h.rule, NoConstraint):
                return (0, 0, False)
            return (1, len(h.rule.table), h.rule.case_insensitive)

        return min(group, key=key)
