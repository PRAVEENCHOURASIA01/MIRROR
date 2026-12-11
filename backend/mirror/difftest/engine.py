"""Judge collected (target, replica) pairs: normalize, compare, attribute, store."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mirror.difftest.compare import Mismatch, Response, compare, primary
from mirror.difftest.normalize import Normalization, apply
from mirror.spec.model import SpecEndpoint
from mirror.storage.models import DiffResult

_VALIDATION_FAMILY = {"required": "required", "type": "type", "range": "range", "lookup": "lookup"}


@dataclass(frozen=True)
class Judged:
    case_id: str | None
    stratum: str | None
    request: Any
    target: dict[str, Any]
    replica: dict[str, Any]
    mismatches: list[Mismatch] = field(default_factory=list)
    family: str | None = None

    @property
    def match(self) -> bool:
        return not self.mismatches

    @property
    def category(self) -> str | None:
        return primary(self.mismatches)


def _response(raw: dict[str, Any], normalizations: tuple[Normalization, ...]) -> Response:
    body = apply(raw.get("body"), normalizations) if raw.get("is_json") else raw.get("body")
    return Response(
        status=raw.get("status"),
        body=body,
        is_json=bool(raw.get("is_json")),
        error=raw.get("error"),
        trace=tuple(raw.get("trace") or ()),
    )


def attribute(endpoint: SpecEndpoint, target: Response, replica: Response, category: str) -> str:
    """The rule family a mismatch belongs to, from the rule that produced the replica's
    answer (its evaluator trace) or, for a success body, the program of the response key.

    - ``replica_error``: the spec had no rule for this input;
    - a validation family (``required``/``type``/``range``/``lookup``) or ``threshold``:
      the replica rejected, and that rule did it;
    - ``unexplained_rejection``: the target rejected and no replica rule did;
    - an output family (``formula``/``factor``/``output``): a value differs;
    - ``unresolved_output``: a response key the spec has no program for.
    """
    if category in ("replica_error", "target_unavailable"):
        return category
    if (replica.status or 0) >= 400:
        for step in reversed(replica.trace):
            if step.startswith("validation:"):
                return _VALIDATION_FAMILY.get(step.rsplit(":", 1)[1], "validation")
            if step.startswith("threshold:") and step.endswith(":then"):
                return "threshold"
        return "validation"
    if (target.status or 0) >= 400:
        return "unexplained_rejection"
    return "output_shape"


def _output_family(endpoint: SpecEndpoint, mismatch: Mismatch) -> str:
    parts = mismatch.path.split(".")
    if len(parts) >= 2 and parts[0] == "body":
        return endpoint.outputs.get(parts[1].split("[")[0], "unresolved_output")
    return "output_shape"


def judge(
    pairs: list[dict[str, Any]],
    endpoint: SpecEndpoint,
    normalizations: tuple[Normalization, ...] = (),
) -> list[Judged]:
    out = []
    for p in pairs:
        target = _response(p["target"], normalizations)
        replica = _response(p["replica"], normalizations)
        mismatches = compare(target, replica, replica_failed=replica.error == "replica_error")
        family = None
        if mismatches:
            category = primary(mismatches)
            assert category is not None
            family = attribute(endpoint, target, replica, category)
            if family == "output_shape":
                # The primary (most severe) mismatch decides, like the category.
                first = next(m for m in mismatches if m.category == category)
                family = _output_family(endpoint, first)
        out.append(
            Judged(
                p.get("case_id"),
                p.get("stratum"),
                p["request"],
                p["target"],
                p["replica"],
                mismatches,
                family,
            )
        )
    return out


def to_rows(spec_id: str, test_set: str, judged: list[Judged]) -> list[DiffResult]:
    return [
        DiffResult(
            spec_id=spec_id,
            test_set=test_set,
            case_id=j.case_id,
            stratum=j.stratum,
            request=j.request if isinstance(j.request, dict) else {"$body": j.request},
            target_outcome=j.target,
            replica_outcome=j.replica,
            match=j.match,
            category=j.category,
            rule_family=j.family,
            mismatches=[m.to_json() for m in j.mismatches],
        )
        for j in judged
    ]
