"""Why is a behavior unresolved, and what would settle it? (``mirror explain``)

Idea borrowed from REA's coverage evaluator, which returns a status, the reasons, the
evidence and *recommended probes*. For each behavior the latest spec lists as
unresolved, this reports:

- the hypothesis counts and the closest candidates (fewest contradicting observations),
  with the first observation that refuted each;
- why that family typically ends unresolved (what its hypothesis space can't express);
- **shape hints** for numeric outputs, measured directly from the observations: for each
  numeric request field, the single-field experiments are plotted as (input, output) and
  split into straight segments. That shows a proportional rule, a step or a marginal
  scale even when no family can express it.

Shape hints are observations, not rules: they are never written into the spec and never
"confirmed". They point at the family that would need to exist.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from mirror.jsonutil import canonical
from mirror.storage import Repository
from mirror.storage.models import Observation
from mirror.surface import EndpointSurface

CLOSEST = 3
FRAGMENTED_THRESHOLDS = 5

FAMILY_LIMITS: dict[str, str] = {
    "formula": (
        "The formula library covers each numeric field alone and pairs of fields "
        "(x+y, x-y, x*y, x/y, mod, min, max) with optional rounding, or a constant. It has no "
        "field * constant, no sums of three or more fields, and nothing piecewise."
    ),
    "factor": (
        "factor needs another output's confirmed formula as its base and models "
        "piecewise-constant multipliers only (tiers), not marginal rates."
    ),
    "output": (
        "No program explains this response key, so the replica leaves it out rather "
        "than inventing a value."
    ),
    "threshold": (
        "threshold explains a rejection by a bound on one field or on a confirmed "
        "program's value. A step in an output value is not a threshold here."
    ),
    "lookup": (
        "lookup tries tokens from the target's own responses, case variants and a generic "
        "vocabulary. Pattern-shaped values (codes like SAVE20) are out of reach."
    ),
    "default": "Every candidate default value was contradicted by an observation.",
    "range_min": "No bound in the candidate grid fits every observation.",
    "range_max": "No bound in the candidate grid fits every observation.",
    "type": "No set of accepted JSON kinds fits every observation.",
    "required": "Neither 'required' nor 'optional' fits every observation.",
    "precedence": "No error order fits every multi-invalid observation.",
}


@dataclass(frozen=True)
class Closest:
    rule: str
    contradictions: int
    first_contradiction: str | None


@dataclass
class Explanation:
    behavior_key: str
    family: str
    reason: str
    counts: dict[str, int]
    limit: str
    closest: list[Closest] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExplainReport:
    run_id: str
    spec_version: int | None
    explanations: list[Explanation]
    notes: list[str]

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "spec_version": self.spec_version,
            "unresolved": [e.to_json() for e in self.explanations],
            "notes": self.notes,
        }

    def markdown(self) -> str:
        lines = [f"# Unresolved behaviors: run {self.run_id[:8]} (spec v{self.spec_version})", ""]
        if not self.explanations:
            lines.append("Nothing unresolved.")
        for note in self.notes:
            lines += [f"> {note}", ""]
        for e in self.explanations:
            n = e.counts
            lines += [
                f"## `{e.behavior_key}`",
                "",
                f"- **Why it is open:** {e.reason}",
                (
                    f"- **Hypotheses:** {sum(n.values())} tried: "
                    + ", ".join(f"{v} {k}" for k, v in sorted(n.items()))
                    if n
                    else "- **Hypotheses:** none were proposed"
                ),
                f"- **Family limit:** {e.limit}",
            ]
            for c in e.closest:
                lines.append(
                    f"- Closest candidate `{c.rule}`: {c.contradictions} contradiction(s)"
                    + (f", first: {c.first_contradiction}" if c.first_contradiction else "")
                )
            lines += [f"- **Hint:** {h}" for h in e.hints]
            lines.append("")
        return "\n".join(lines)


# ----------------------------------------------------------------------------- core


def explain(repo: Repository, run_id: str, endpoint: EndpointSurface) -> ExplainReport:
    specs = repo.specs(run_id)
    if not specs:
        return ExplainReport(run_id, None, [], ["no spec has been built for this run yet"])
    latest = specs[-1]
    merged: dict[str, dict[str, Any]] = {}
    for u in latest.spec.get("unresolved", []):
        if u["behavior_key"] in merged:  # one behavior can be listed for two reasons
            merged[u["behavior_key"]]["reason"] += "; " + u["reason"]
        else:
            merged[u["behavior_key"]] = dict(u)
    unresolved = list(merged.values())
    observations = list(repo.observations(run_id))
    by_id = {o.id: o for o in observations}
    baseline = dict(endpoint.seed_examples[0])
    shapes = _shapes(observations, baseline, endpoint)

    notes: list[str] = []
    thresholds = [u for u in unresolved if u["family"] == "threshold"]
    if len(thresholds) > FRAGMENTED_THRESHOLDS:
        notes.append(
            f"{len(thresholds)} threshold behaviors are unresolved, one per distinct "
            "rejection signature. That usually means the error messages echo the request "
            "value in a form MIRROR's masking does not match (reformatted numbers, quotes), "
            "so one rule looks like many. They are summarized below as one entry."
        )

    out: list[Explanation] = []
    shown_threshold = False
    for u in unresolved:
        if u["family"] == "threshold" and len(thresholds) > FRAGMENTED_THRESHOLDS:
            if shown_threshold:
                continue
            shown_threshold = True
        out.append(_explain_one(repo, run_id, u, by_id, shapes))
    return ExplainReport(run_id, latest.version, out, notes)


def _explain_one(
    repo: Repository,
    run_id: str,
    u: dict[str, Any],
    by_id: dict[str, Observation],
    shapes: dict[str, list[str]],
) -> Explanation:
    key, family = u["behavior_key"], u["family"]
    hyps = list(repo.hypotheses(run_id, key))
    counts = Counter("superseded" if h.superseded_by else h.status for h in hyps)
    live = [h for h in hyps if not h.superseded_by]
    live.sort(key=lambda h: (len(h.contradicting_observation_ids), canonical(h.rule)))
    distinct: dict[str, Any] = {}
    for h in live:
        distinct.setdefault(canonical(h.rule), h)
    closest = []
    for h in list(distinct.values())[:CLOSEST]:
        first = next((by_id[o] for o in h.contradicting_observation_ids if o in by_id), None)
        closest.append(
            Closest(
                rule=_short(canonical(h.rule), 140),
                contradictions=len(h.contradicting_observation_ids),
                first_contradiction=_describe(first) if first else None,
            )
        )
    hints: list[str] = []
    subject = key.split("::")[-1].split("@")[0]
    if family == "output":
        hints += shapes.get(subject, [])
    elif family in ("formula", "factor"):
        hints.append(f"See output::{subject} for how {subject} moves with each input.")
    if family in ("lookup", "default"):
        hints.append(
            f"If valid values of {subject} follow a pattern, add a seed example that "
            "contains one: MIRROR varies fields around seed examples."
        )
    if family.startswith("range"):
        hints.append(
            "Check the closest candidates' contradictions: a rejection with a different "
            "error message is treated as another rule's (neutral) outcome."
        )
    return Explanation(
        behavior_key=key,
        family=family,
        reason=u.get("reason", ""),
        counts=dict(counts),
        limit=FAMILY_LIMITS.get(family, ""),
        closest=closest,
        hints=hints,
    )


def _describe(o: Observation) -> str:
    body = o.request.get("json") if isinstance(o.request, dict) else None
    response = canonical(o.body) if o.body_is_json else o.raw_text[:80]
    return _short(f"{canonical(body)} -> {o.status} {response}", 200)


def _short(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


# --------------------------------------------------------------------- shape hints


def _num(v: Any) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, Decimal)):
        return Decimal(v)
    return None


RELATIVE = Decimal("1e-6")
MIN_SPAN = Decimal("0.1")  # inputs must span at least 10% of their magnitude


def _same_slope(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= max(abs(a), abs(b), Decimal(1)) * Decimal("1e-4")


def _places(values: list[Decimal]) -> int:
    return max((max(0, -int(v.as_tuple().exponent)) for v in values), default=0)


def _shapes(
    observations: list[Observation], baseline: dict[str, Any], endpoint: EndpointSurface
) -> dict[str, list[str]]:
    """For each numeric output key: how it moves when one numeric input moves alone."""
    numeric_inputs = [f.name for f in endpoint.request_fields if f.nominal_type == "number"]
    out: dict[str, list[str]] = {}
    accepted = [
        o
        for o in observations
        if o.status is not None and 200 <= o.status < 300 and isinstance(o.body, dict)
    ]
    keys = sorted({k for o in accepted for k, v in o.body.items() if _num(v) is not None})
    for f in numeric_inputs:
        points: dict[str, dict[Decimal, Decimal]] = {k: {} for k in keys}
        for o in accepted:
            req = o.request.get("json") if isinstance(o.request, dict) else None
            if not isinstance(req, dict):
                continue
            changed = {
                k
                for k in set(req) | set(baseline)
                if canonical(req.get(k)) != canonical(baseline.get(k))
            }
            if changed - {f}:
                continue
            x = _num(req.get(f))
            if x is None:
                continue
            for k in keys:
                y = _num(o.body.get(k))
                if y is not None:
                    points[k].setdefault(x, y)
        for k, pts in points.items():
            hint = _segments(f, k, pts)
            if hint:
                out.setdefault(k, []).append(hint)
    return out


def _fmt(d: Decimal) -> str:
    q = d.normalize()
    return format(q, "f") if abs(q) < Decimal("1e12") else format(q, "E")


def _segments(xname: str, yname: str, pts: dict[Decimal, Decimal]) -> str | None:
    """Split the points into straight segments (exact up to the output's last place)."""
    if len(pts) < 3:
        return None
    xs = sorted(pts)
    ys = [pts[x] for x in xs]
    # Points a hair apart (probes at g +- 0.01) say nothing about the shape.
    if xs[-1] - xs[0] < max(abs(xs[0]), abs(xs[-1]), Decimal(1)) * MIN_SPAN:
        return None
    if len(set(ys)) == 1:
        return f"{yname} does not change when {xname} alone changes ({len(xs)} points)."
    unit = Decimal(1).scaleb(-_places(ys))  # one unit in the output's last place

    def close(predicted: Decimal, actual: Decimal) -> bool:
        # One unit in the last place, or 1 ppm: targets that compute in binary floats
        # (OpenFisca uses float32) drift by more than a unit at large magnitudes.
        return abs(predicted - actual) <= max(unit, abs(actual) * RELATIVE)

    segments: list[tuple[int, int, Decimal]] = []  # (start index, end index, slope)
    i = 0
    while i < len(xs) - 1:
        slope = (ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i])
        j = i + 1
        while j + 1 < len(xs):
            predicted = ys[i] + slope * (xs[j + 1] - xs[i])
            if not close(predicted, ys[j + 1]):
                break
            j += 1
        if segments and _same_slope(segments[-1][2], slope):
            segments[-1] = (segments[-1][0], j, segments[-1][2])
        else:
            segments.append((i, j, slope))
        i = j
    n = len(xs)
    if len(segments) == 1:
        s = segments[0][2]
        ref = min(range(n), key=lambda k: abs(xs[k]))  # smallest |x|: least float noise
        intercept = ys[ref] - s * xs[ref]
        return (
            f"{yname} is linear in {xname} on {n} single-field experiments: "
            f"{yname} ≈ {_fmt(s.quantize(Decimal('1e-6')))} * {xname} + "
            f"{_fmt(intercept.quantize(unit))} (within ±{_fmt(unit)} or 1 ppm). A field * constant "
            "template would express it."
        )
    if len(segments) > 8:
        return (
            f"{yname} vs {xname}: {len(segments)} straight pieces over {n} points; no simple shape."
        )
    parts = []
    for start, end, s in segments:
        parts.append(
            f"[{_fmt(xs[start])}..{_fmt(xs[end])}] slope {_fmt(s.quantize(Decimal('1e-6')))}"
        )
    # Two-point pieces between flat ones are the jumps of a step function.
    flat_jumps = all(s == 0 for start, end, s in segments if end - start > 1)
    kind = (
        "a step function (flat pieces with jumps)"
        if flat_jumps
        else "piecewise-linear (the slope changes: a marginal scale or a cap)"
    )
    return f"{yname} vs {xname} looks {kind}: " + "; ".join(parts) + f" ({n} points)."
