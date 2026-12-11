"""Deterministic baseline: boundary-value analysis plus binary search, no hypotheses.

Phase 1, round-robin over fields, one fixed probe per step:

- numbers: 0, ±1, ±0.5, 0.005, 10², 10³, …, 10⁹, -10², -10⁶, a numeric string, a
  non-numeric string, missing, null, true, [], {};
- strings: "", " ", "a", a long string, the seed value in other cases, the generic
  vocabulary, a number, missing, null, true, [], {}.

Phase 2, binary search: for each numeric field, sort that field's one-field probes by
value. Wherever two neighbours got different statuses, probe the midpoint, until every
such gap is narrower than the resolution: 0.01 once the field has accepted a fractional
value, else 1.
Only statuses are compared, never bodies or hypotheses. When nothing is left to probe,
the strategy is done and the run stops early.
"""

from __future__ import annotations

from collections import deque
from decimal import Decimal
from itertools import pairwise
from typing import Any, TypeGuard

from mirror.experiment.vocabulary import VOCABULARY
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import MISSING, Delta
from mirror.surface import EndpointSurface

_NUMBER_EDGES: tuple[Any, ...] = (
    *(Decimal(v) for v in ("0", "1", "-1", "0.5", "-0.5", "0.005")),
    *(Decimal(10) ** e for e in range(2, 10)),
    Decimal(-100),
    Decimal(-(10**6)),
)
_TYPE_VARIANTS: tuple[Any, ...] = (MISSING, None, True, [], {})


def _is_number(v: Any) -> TypeGuard[int | Decimal]:
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


class BoundarySelector:
    name = "boundary"

    def __init__(self, endpoint: EndpointSurface) -> None:
        self.endpoint = endpoint
        seed = endpoint.seed_examples[0]
        queues: list[deque[Any]] = []
        for f in endpoint.request_fields:
            if f.nominal_type == "number":
                probes = [*_NUMBER_EDGES, "12", "abc", *_TYPE_VARIANTS]
            else:
                base = seed.get(f.name)
                variants = (
                    [base.upper(), base.lower(), base.title()] if isinstance(base, str) else []
                )
                probes = ["", " ", "a", "x" * 300, *variants, *VOCABULARY, 12, *_TYPE_VARIANTS]
            queues.append(deque((f.name, p) for p in probes))
        self.queues = queues
        self.numeric = [f.name for f in endpoint.request_fields if f.nominal_type == "number"]
        self.turn = 0
        self.sent: set[str] = set()

    def _fixed(self) -> tuple[Delta, str] | None:
        for _ in range(len(self.queues)):
            queue = self.queues[self.turn % len(self.queues)]
            self.turn += 1
            while queue:
                name, value = queue.popleft()
                delta = Delta.of(**{name: value})
                if delta.key() not in self.sent:
                    return delta, f"boundary value for {name}"
        return None

    @staticmethod
    def _resolution(ctx: DiscoveryContext, name: str) -> Decimal:
        """0.01 once the field has accepted a fractional value, else 1. Judged from
        statuses alone (the fixed probes include 0.5 and 0.005)."""
        for o in ctx.single(name):
            v = o.delta.value(name)
            accepted = o.status is not None and o.status < 400
            if accepted and _is_number(v) and Decimal(v) != Decimal(v).to_integral_value():
                return Decimal("0.01")
        return Decimal(1)

    def _bisect(self, ctx: DiscoveryContext) -> tuple[Delta, str] | None:
        for name in self.numeric:
            points: dict[Decimal, int | None] = {}
            for o in ctx.single(name):
                v = o.delta.value(name)
                if _is_number(v):
                    points[Decimal(v)] = o.status
            base = ctx.baseline.get(name)
            if _is_number(base) and ctx.baseline_obs is not None:
                points[Decimal(base)] = ctx.baseline_obs.status
            ordered = sorted(points.items())
            step = self._resolution(ctx, name)
            for (lo, s_lo), (hi, s_hi) in pairwise(ordered):
                if s_lo == s_hi or hi - lo <= step:
                    continue
                mid = ((lo + hi) / 2).quantize(step)
                if mid in (lo, hi):
                    continue
                delta = Delta.of(**{name: int(mid) if step == 1 else mid})
                if delta.key() in self.sent:
                    continue
                return delta, f"binary search on {name} between {lo} and {hi}"
        return None

    def next(self, ctx: DiscoveryContext) -> tuple[Delta, str] | None:
        chosen = self._fixed() or self._bisect(ctx)
        if chosen is not None:
            self.sent.add(chosen[0].key())
        return chosen
