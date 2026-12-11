"""The targets the dashboard may run against (``config/targets.json``).

MIRROR is only ever pointed at local services the user owns (CLAUDE.md), so the loader
refuses any base URL whose host isn't loopback. That is a guard against mistakes, not a
security boundary: someone who can edit the config can edit this file too.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_validator

from mirror.errors import ConfigError
from mirror.surface import EndpointSurface, load_surface

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class TargetConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    base_url: str
    surface: Path

    @field_validator("base_url")
    @classmethod
    def _local_only(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.hostname not in LOOPBACK:
            raise ValueError(f"only local targets are allowed, got {url!r}")
        return url.rstrip("/")

    def endpoint(self, root: Path) -> EndpointSurface:
        path = self.surface if self.surface.is_absolute() else root / self.surface
        return load_surface(path).endpoints[0]


def load_targets(path: Path) -> dict[str, TargetConfig]:
    try:
        raw = json.loads(path.read_text())
        targets = [TargetConfig.model_validate(t) for t in raw["targets"]]
    except (OSError, KeyError, ValueError) as exc:
        raise ConfigError(f"invalid targets config {path}: {exc}") from exc
    return {t.name: t for t in targets}


def surface_for_run(run: Any, targets: dict[str, TargetConfig], root: Path) -> EndpointSurface:
    """The endpoint a run investigated: the surface recorded on the run, else its target's."""
    recorded = (run.config or {}).get("surface")
    if recorded:
        path = Path(recorded)
        path = path if path.is_absolute() else root / path
        if path.exists():
            return load_surface(path).endpoints[0]
    target = targets.get(run.target)
    if target is None:
        raise ConfigError(
            f"no surface known for run {run.id}: target {run.target!r} not configured"
        )
    return target.endpoint(root)
