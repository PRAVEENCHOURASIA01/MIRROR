"""MIRROR's own validation set for the replica (SPEC §5, "Refinement loop").

Made once per run, after the first discovery iteration, from what MIRROR knows at that
point: the surface, the seed example, accepted values seen so far. It doesn't use the
evaluation harness's held-out set, which MIRROR must never see. Each input is sent to
the target exactly once, stored as an observation with category ``validation``, and
counted against the experiment budget. These observations are **never evidence for
hypotheses** (the driver skips them), so they measure the spec instead of shaping it.

The mix, seeded per run:

- ``typical``: every field from values seen accepted, or numbers drawn between the
  smallest and largest accepted value;
- ``single``: one field missing, null, the wrong type, or scaled far outside what was
  seen accepted;
- ``multi``: two such changes at once.

Targets are assumed deterministic: the stored response is reused every iteration rather
than re-sent. That's true of the reference targets; a non-deterministic target would
need re-sending and is out of MVP scope.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import ACCEPT
from mirror.surface import EndpointSurface

_TOKENS = ("x", "zz", "AB12", "none", "Other")


@dataclass(frozen=True)
class ValidationCase:
    case_id: str
    stratum: str
    request: dict[str, Any]


def _accepted_values(ctx: DiscoveryContext, field: str) -> list[Any]:
    out = []
    for o in ctx.observations:
        if o.abstract == ACCEPT:
            value = o.delta.apply(ctx.baseline).get(field)
            if value is not None and value not in out:
                out.append(value)
    return out


def _number(rng: random.Random, lo: Decimal, hi: Decimal) -> Decimal:
    places = rng.choice((0, 0, 1, 2))
    step = Decimal(1).scaleb(-places)
    span = int((hi - lo) / step)
    value = lo + step * rng.randint(0, max(span, 0))
    return value.quantize(step)


class _Pools:
    def __init__(self, endpoint: EndpointSurface, ctx: DiscoveryContext) -> None:
        self.fields = endpoint.request_fields
        self.seen = {f.name: _accepted_values(ctx, f.name) for f in self.fields}
        self.tables = ctx.tables

    def typical(self, rng: random.Random, name: str, nominal: str) -> Any:
        seen = self.seen[name]
        if nominal == "number":
            nums = [Decimal(str(v)) for v in seen if not isinstance(v, (bool, str, dict, list))]
            if nums and rng.random() < 0.8:
                lo, hi = min(nums), max(nums)
                return _number(rng, lo, hi) if lo < hi and rng.random() < 0.7 else rng.choice(nums)
            return _number(rng, Decimal(0), Decimal(100))
        table = list(self.tables.get(name, ()))
        strings = table or [v for v in seen if isinstance(v, str)]
        if strings and rng.random() < 0.9:
            return rng.choice(strings)
        return rng.choice(_TOKENS)

    def mutate(self, rng: random.Random, request: dict[str, Any], name: str, nominal: str) -> None:
        kind = rng.choice(("missing", "null", "type", "far"))
        if kind == "missing":
            request.pop(name, None)
        elif kind == "null":
            request[name] = None
        elif kind == "type":
            request[name] = rng.choice(([1], {"a": 1}, True, "7" if nominal == "number" else 7))
        elif nominal == "number":
            base = Decimal(str(request.get(name) or 1))
            if isinstance(request.get(name), bool):
                base = Decimal(1)
            request[name] = (base * rng.choice((Decimal(-1), Decimal(100), Decimal(-1000)))) or -1
        else:
            request[name] = rng.choice(_TOKENS) + "_" + str(rng.randint(10, 99))


def generate(
    endpoint: EndpointSurface, ctx: DiscoveryContext, n: int, seed: int
) -> list[ValidationCase]:
    rng = random.Random(f"mirror-validation-{seed}")
    pools = _Pools(endpoint, ctx)
    cases = []
    for i in range(n):
        r = rng.random()
        stratum = "typical" if r < 0.5 else "single" if r < 0.8 else "multi"
        request: dict[str, Any] = {}
        for f in pools.fields:
            in_seed = f.name in ctx.baseline
            # Optional-looking fields (not in the seed example) appear about half the time.
            if in_seed or rng.random() < 0.5:
                request[f.name] = pools.typical(rng, f.name, f.nominal_type)
        if stratum != "typical":
            k = 1 if stratum == "single" else 2
            for f in rng.sample(list(pools.fields), min(k, len(pools.fields))):
                pools.mutate(rng, request, f.name, f.nominal_type)
        cases.append(ValidationCase(f"v{i:03d}", stratum, request))
    return cases
