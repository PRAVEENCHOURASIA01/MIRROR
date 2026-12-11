"""Spec format (docs/architecture.md §4.6, as built in Phase 5).

A spec is plain JSON. The replica reads only ``endpoints[].executable`` (an
``EndpointRules`` document); everything else is provenance for people and reports.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SPEC_VERSION = 1


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SpecRule(_Model):
    """One discovered rule and where it came from."""

    behavior_key: str
    family: str
    label: Literal["confirmed", "inferred"]
    rule: Any
    note: str = ""


class Unresolved(_Model):
    behavior_key: str
    family: str
    reason: str


class SpecEndpoint(_Model):
    method: str
    path: str
    executable: Any  # EndpointRules JSON: the only part the replica reads
    rules: tuple[SpecRule, ...]
    # Response key -> the family whose program renders it (for mismatch attribution).
    outputs: dict[str, str] = Field(default_factory=dict)


class Spec(_Model):
    spec_version: int = SPEC_VERSION
    target: str
    run_id: str
    endpoints: tuple[SpecEndpoint, ...]
    unresolved: tuple[Unresolved, ...] = ()
    notes: tuple[str, ...] = ()

    def endpoint(self, method: str, path: str) -> SpecEndpoint:
        return next(e for e in self.endpoints if e.method == method and e.path == path)
