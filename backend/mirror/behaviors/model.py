"""Behaviors: the units of investigation (architecture §3.1).

A behavior is one question with a finite hypothesis space, e.g. "what lower bound does
``quantity`` have?". Keys look like ``POST /quote::range_min::quantity``.

Phase 4a covers the validation families (created from the surface up front). Phase 4b
adds computation behaviors: ``output`` for non-numeric response keys (from the surface),
and ``formula``/``factor``/``threshold`` behaviors that the driver creates once the
observations show they exist (e.g. one ``formula`` behavior per value of a field the
output is dispatched on: ``POST /calculate::formula::result@op=add``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mirror.surface import EndpointSurface

VALIDATION_FAMILIES = ("required", "type", "range_min", "range_max", "lookup", "default")


@dataclass(frozen=True)
class Behavior:
    endpoint: str  # "POST /quote"
    family: str
    field: str | None  # request field, response key, or None (endpoint-wide: precedence)
    context: tuple[tuple[str, Any], ...] = ()  # request fields held at these values

    @property
    def key(self) -> str:
        base = f"{self.endpoint}::{self.family}::{self.field or '*'}"
        if not self.context:
            return base
        return base + "@" + ",".join(f"{k}={v}" for k, v in self.context)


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
    for f in endpoint.response_fields:
        if f.nominal_type != "number":
            out.append(Behavior(endpoint.endpoint_id, "output", f.name))
    return out
