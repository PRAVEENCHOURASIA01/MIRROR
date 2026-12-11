"""Compare a target response with a replica response (pure; no I/O).

Checks, in order: availability → status → JSON structure → missing/extra fields → nulls
→ types → numbers → strings. Numbers are exact: equal only if they are written the same
way on the wire (``2.50`` ≠ ``2.5``: a client sees the difference), with no tolerance
unless one is configured (none is). Zeros are compared unsigned (``jsonutil.wire``).

Every difference becomes a ``Mismatch``. The *primary* category of a comparison is the
most severe one present, in ``CATEGORIES`` order.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from mirror.jsonutil import canonical, wire

CATEGORIES = (
    "replica_error",  # the replica could not answer (spec has no rule for this input)
    "target_unavailable",  # the target didn't answer: not the replica's fault
    "status",
    "structure",  # object vs list vs scalar, or list lengths
    "missing_field",
    "extra_field",
    "type",  # number vs string vs bool
    "null",  # null on one side only
    "numeric",
    "message",  # a string in an error response
    "string",  # a string in a success response
    "value",  # booleans
)
_RANK = {c: i for i, c in enumerate(CATEGORIES)}


@dataclass(frozen=True)
class Response:
    status: int | None  # None: no response (transport error)
    body: Any
    is_json: bool = True
    error: str | None = None  # transport error, or the replica's own failure
    trace: tuple[str, ...] = ()  # replica only


@dataclass(frozen=True)
class Mismatch:
    category: str
    path: str
    target: Any
    replica: Any

    def to_json(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "path": self.path,
            "target": self.target,
            "replica": self.replica,
        }


def primary(mismatches: list[Mismatch]) -> str | None:
    if not mismatches:
        return None
    return min((m.category for m in mismatches), key=lambda c: _RANK[c])


def compare(target: Response, replica: Response, *, replica_failed: bool = False) -> list[Mismatch]:
    if target.status is None:
        return [Mismatch("target_unavailable", "status", target.error, replica.status)]
    if replica.status is None or replica_failed:
        return [Mismatch("replica_error", "status", target.status, replica.error)]
    out: list[Mismatch] = []
    if target.status != replica.status:
        out.append(Mismatch("status", "status", target.status, replica.status))
    if target.is_json != replica.is_json:
        out.append(Mismatch("structure", "body", target.body, replica.body))
        return out
    error = (target.status or 0) >= 400 or (replica.status or 0) >= 400
    _walk(wire(target.body), wire(replica.body), "body", error, out)
    return out


def _kind(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, Decimal)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, list):
        return "array"
    return type(v).__name__


def _walk(t: Any, r: Any, path: str, error: bool, out: list[Mismatch]) -> None:
    kt, kr = _kind(t), _kind(r)
    if kt != kr:
        if "null" in (kt, kr):
            out.append(Mismatch("null", path, t, r))
        elif {kt, kr} & {"object", "array"}:
            out.append(Mismatch("structure", path, t, r))
        else:
            out.append(Mismatch("type", path, t, r))
        return
    if kt == "object":
        for k in t:
            if k not in r:
                out.append(Mismatch("missing_field", f"{path}.{k}", t[k], None))
        for k in r:
            if k not in t:
                out.append(Mismatch("extra_field", f"{path}.{k}", None, r[k]))
        for k in t:
            if k in r:
                _walk(t[k], r[k], f"{path}.{k}", error, out)
        return
    if kt == "array":
        if len(t) != len(r):
            out.append(Mismatch("structure", path, len(t), len(r)))
        for i, (a, b) in enumerate(zip(t, r, strict=False)):
            _walk(a, b, f"{path}[{i}]", error, out)
        return
    if canonical(t) == canonical(r):
        return
    if kt == "number":
        out.append(Mismatch("numeric", path, t, r))
    elif kt == "string":
        out.append(Mismatch("message" if error else "string", path, t, r))
    else:
        out.append(Mismatch("value", path, t, r))
