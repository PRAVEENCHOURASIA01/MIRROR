"""Compatibility report: what was tested, how much agreed, where it didn't, and what the
spec leaves unresolved. It never claims full replication: agreement is measured on a
finite test set, and the report says which one."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from mirror.difftest.engine import Judged
from mirror.spec.model import Spec


@dataclass(frozen=True)
class Compatibility:
    total: int
    matched: int
    by_category: dict[str, int]
    by_family: dict[str, int]
    by_stratum: dict[str, tuple[int, int]]  # stratum -> (matched, total)
    # Request field -> ((matched, total) with the field present, (matched, total) absent).
    # Only fields present in some requests and absent in others. A generic slice: it
    # shows when disagreement concentrates on inputs that use one field.
    by_field: dict[str, tuple[tuple[int, int], tuple[int, int]]] = field(default_factory=dict)

    @property
    def score(self) -> float:
        return self.matched / self.total if self.total else 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "matched": self.matched,
            "score": round(self.score, 4),
            "mismatches_by_category": self.by_category,
            "mismatches_by_family": self.by_family,
            "by_stratum": {
                s: {"matched": m, "total": t, "score": round(m / t, 4) if t else None}
                for s, (m, t) in self.by_stratum.items()
            },
            "by_field_presence": {
                f: {"present": list(p), "absent": list(a)} for f, (p, a) in self.by_field.items()
            },
        }


def summarize(judged: list[Judged]) -> Compatibility:
    strata: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for j in judged:
        cell = strata[j.stratum or "unlabelled"]
        cell[1] += 1
        cell[0] += int(j.match)
    fields = sorted({k for j in judged if isinstance(j.request, dict) for k in j.request})
    by_field: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {}
    for f in fields:
        present = [j for j in judged if isinstance(j.request, dict) and _present(j.request, f)]
        absent = [j for j in judged if not (isinstance(j.request, dict) and _present(j.request, f))]
        if present and absent:
            by_field[f] = (
                (sum(j.match for j in present), len(present)),
                (sum(j.match for j in absent), len(absent)),
            )
    return Compatibility(
        total=len(judged),
        matched=sum(j.match for j in judged),
        by_category=dict(Counter(j.category for j in judged if j.category).most_common()),
        by_family=dict(Counter(j.family for j in judged if j.family).most_common()),
        by_stratum={s: (m, t) for s, (m, t) in sorted(strata.items())},
        by_field=by_field,
    )


def _present(request: dict[str, Any], name: str) -> bool:
    """Present with a value (null counts as absent: most APIs treat them alike)."""
    return request.get(name) is not None


def render(
    spec: Spec,
    compat: Compatibility,
    judged: list[Judged],
    *,
    test_set: str,
    sandbox: str,
    examples: int = 3,
) -> str:
    confirmed = sum(r.label == "confirmed" for e in spec.endpoints for r in e.rules)
    inferred = sum(r.label == "inferred" for e in spec.endpoints for r in e.rules)
    lines = [
        f"# Compatibility report: {spec.target} (run {spec.run_id[:8]})",
        "",
        f"Test set: {test_set} ({compat.total} requests, generated independently of "
        "MIRROR's experiments). Replica sandbox: "
        f"{sandbox}.",
        "",
        f"**Agreement: {compat.matched} / {compat.total} ({compat.score:.1%})** on status and "
        "JSON body, compared exactly. This measures this test set only; it is not a claim "
        "of full replication.",
        "",
        f"Spec: {confirmed} confirmed and {inferred} inferred rules, "
        f"{len(spec.unresolved)} unresolved behaviors.",
        "",
        "## By stratum",
        "",
        "| stratum | agreement |",
        "|---|---|",
    ]
    for s, (m, t) in compat.by_stratum.items():
        lines.append(f"| {s} | {m} / {t} ({m / t:.1%}) |")
    if compat.by_field:
        lines += [
            "",
            "## By optional request field",
            "",
            "| field | agreement when present | when absent or null |",
            "|---|---|---|",
        ]
        for f, ((pm, pt), (am, at)) in compat.by_field.items():
            lines.append(f"| {f} | {pm} / {pt} ({pm / pt:.1%}) | {am} / {at} ({am / at:.1%}) |")
    lines += ["", "## Mismatches by category", ""]
    lines += [f"- {c}: {n}" for c, n in compat.by_category.items()] or ["- none"]
    lines += ["", "## Mismatches by rule family", ""]
    lines += [f"- {f}: {n}" for f, n in compat.by_family.items()] or ["- none"]
    if spec.unresolved:
        lines += ["", "## Unresolved behaviors", ""]
        lines += [f"- `{u.behavior_key}`: {u.reason}" for u in spec.unresolved]
    if spec.notes:
        lines += ["", "## Notes", ""]
        lines += [f"- {n}" for n in spec.notes]
    by_family: dict[str, list[Judged]] = defaultdict(list)
    for j in judged:
        if j.family:
            by_family[j.family].append(j)
    if by_family:
        lines += ["", "## Example mismatches", ""]
        for fam, items in sorted(by_family.items()):
            for j in items[:examples]:
                first = j.mismatches[0]
                lines.append(
                    f"- [{fam}/{first.category}] `{_short(j.request)}` at `{first.path}`: "
                    f"target `{_short(first.target)}`, replica `{_short(first.replica)}`"
                )
    return "\n".join(lines) + "\n"


def _short(value: Any, limit: int = 120) -> str:
    from mirror.jsonutil import dumps

    try:
        text = dumps(value)
    except TypeError:
        text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."
