"""Surface descriptions: what MIRROR is told about a target (see surfaces/README.md)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from mirror.jsonutil import loads

NominalType = Literal["number", "string", "boolean", "object", "array"]


class FieldSurface(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    nominal_type: NominalType


class EndpointSurface(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    method: str
    path: str
    request_fields: tuple[FieldSurface, ...]
    response_fields: tuple[FieldSurface, ...] = ()
    seed_examples: tuple[dict[str, Any], ...] = Field(min_length=1)

    @property
    def endpoint_id(self) -> str:
        return f"{self.method} {self.path}"

    def field(self, name: str) -> FieldSurface:
        return next(f for f in self.request_fields if f.name == name)


class Surface(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    target: str
    endpoints: tuple[EndpointSurface, ...] = Field(min_length=1)


def load_surface(path: Path) -> Surface:
    return Surface.model_validate(loads(path.read_text()))
