"""Behaviors: the units of investigation (architecture §3.1).

A behavior is one question with a finite hypothesis space, e.g. "what lower bound does
``quantity`` have?". Keys look like ``POST /quote::range_min::quantity``.

Phase 4a covers the validation families. Computation families (lookup dispatch,
formula, rounding, tiers, thresholds) come in Phase 4b.
"""

from __future__ import annotations

from dataclasses import dataclass

from mirror.surface import EndpointSurface

VALIDATION_FAMILIES = ("required", "type", "range_min", "range_max", "lookup", "default")


@dataclass(frozen=True)
class Behavior:
    endpoint: str  # "POST /quote"
    family: str
    field: str | None  # None for endpoint-wide behaviors (precedence)

    @property
    def key(self) -> str:
        return f"{self.endpoint}::{self.family}::{self.field or '*'}"


def behaviors_for(endpoint: EndpointSurface) -> list[Behavior]:
    out: list[Behavior] = []
    for f in endpoint.request_fields:
        out.append(Behavior(endpoint.endpoint_id, "required", f.name))
        out.append(Behavior(endpoint.endpoint_id, "type", f.name))
        if f.nominal_type == "number":
            out.append(Behavior(endpoint.endpoint_id, "range_min", f.name))
            out.append(Behavior(endpoint.endpoint_id, "range_max", f.name))
        if f.nominal_type == "string":
            out.append(Behavior(endpoint.endpoint_id, "lookup", f.name))
            out.append(Behavior(endpoint.endpoint_id, "default", f.name))
    out.append(Behavior(endpoint.endpoint_id, "precedence", None))
    return out
