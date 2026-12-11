"""Explicitly configured normalizations, and nothing else (docs/architecture.md §4.8).

An entry names a JSON path in the response body (``body.request_id``; ``*`` matches any
key or list index) and an action. ``ignore`` drops the value from both sides before
comparison. Every entry must carry a non-empty justification: loading fails otherwise,
so no difference can be hidden without a written reason.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from mirror.jsonutil import loads


class Normalization(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(pattern=r"^body(\.[^.]+)*$")
    action: Literal["ignore"] = "ignore"
    justification: str = Field(min_length=10)


def load_normalizations(path: Path) -> tuple[Normalization, ...]:
    data = loads(path.read_text())
    entries = data.get("normalizations", []) if isinstance(data, dict) else data
    return tuple(Normalization.model_validate(e) for e in entries)


def apply(body: Any, normalizations: tuple[Normalization, ...]) -> Any:
    for n in normalizations:
        body = _drop(body, n.path.split(".")[1:])
    return body


def _drop(node: Any, parts: list[str]) -> Any:
    if not parts:
        return node
    head, rest = parts[0], parts[1:]
    if isinstance(node, dict):
        keys = list(node) if head == "*" else [head]
        out = dict(node)
        for k in keys:
            if k in out:
                if rest:
                    out[k] = _drop(out[k], rest)
                else:
                    del out[k]
        return out
    if isinstance(node, list) and (head == "*" or head.isdigit()):
        idx = range(len(node)) if head == "*" else [int(head)]
        out_list = list(node)
        for i in idx:
            if i < len(out_list):
                out_list[i] = _drop(out_list[i], rest) if rest else None
        return out_list
    return node
