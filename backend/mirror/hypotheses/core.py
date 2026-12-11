"""Core value types for discovery: deltas, abstract outcomes, error signatures.

**Delta.** Experiments are *controlled*: each request is the baseline (a valid seed
example) with a few fields changed or removed. A delta records exactly those changes,
which is what lets an outcome be attributed to a field.

**Abstract outcome.** Hypotheses about validation don't predict whole responses; they
predict ``accept`` or ``reject:<signature>``. A signature identifies an error *shape*:
the status plus the error body with the sent value masked as ``${value}``. Two
rejections with the same signature are treated as the same rule firing.

**Matching** (``match``). A hypothesis *claims* a set of signatures (its own error).
An observed rejection with a signature the hypothesis doesn't claim is *neutral* for
it: some other rule produced it, so it neither supports nor contradicts. Without this,
one rule's errors (e.g. a minimum order value) would refute every hypothesis about
another rule (e.g. a price range) that the same experiment touched.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from typing import Any

from mirror.jsonutil import JSON, canonical
from mirror.rules import ErrorTemplate


class _Missing:
    _instance: _Missing | None = None

    def __new__(cls) -> _Missing:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "MISSING"


MISSING: Any = _Missing()

ACCEPT = "accept"
ANY_REJECT = "reject:*"
SAME = "same"
DIFFERENT = "different"
NEUTRAL_OUTCOME = "neutral"  # 5xx / transport error: tells us nothing about rules


def reject(sig: str) -> str:
    return f"reject:{sig}"


def is_reject(outcome: str) -> bool:
    return outcome.startswith("reject:")


@dataclass(frozen=True)
class Delta:
    """Changes relative to the baseline: ``(field, value)``; value may be ``MISSING``."""

    changes: tuple[tuple[str, Any], ...]

    @classmethod
    def of(cls, **changes: Any) -> Delta:
        return cls(tuple(sorted(changes.items())))

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(f for f, _ in self.changes)

    def value(self, field: str) -> Any:
        return dict(self.changes)[field]

    def apply(self, baseline: dict[str, Any]) -> dict[str, Any]:
        request = dict(baseline)
        for field, value in self.changes:
            if value is MISSING:
                request.pop(field, None)
            else:
                request[field] = value
        return request

    @cached_property
    def key_text(self) -> str:
        return canonical({f: ({"$missing": True} if v is MISSING else v) for f, v in self.changes})

    def key(self) -> str:
        return self.key_text

    def describe(self) -> str:
        return (
            ", ".join(
                f"{f}=<missing>" if v is MISSING else f"{f}={canonical(v)}" for f, v in self.changes
            )
            or "<baseline>"
        )


def compute_delta(baseline: dict[str, Any], request: dict[str, Any]) -> Delta:
    changes: dict[str, Any] = {}
    for field in set(baseline) | set(request):
        if field not in request:
            changes[field] = MISSING
        elif field not in baseline or canonical(baseline[field]) != canonical(request[field]):
            changes[field] = request[field]
    return Delta.of(**changes)


# --------------------------------------------------------------------- signatures


def _mask(body: JSON, sent: list[Any]) -> JSON:
    """Replace string leaves equal to a sent string value with ``${value}``.

    Only whole strings of length >= 2 are masked: numbers, booleans and null are never
    masked (an error body's ``"field": null`` must not become a placeholder), and
    values embedded inside longer messages are not detected (documented limitation:
    such APIs yield one signature per value).
    """
    if isinstance(body, dict):
        return {k: _mask(v, sent) for k, v in body.items()}
    if isinstance(body, list):
        return [_mask(v, sent) for v in body]
    if isinstance(body, str) and len(body) >= 2 and body in sent:
        return "${value}"
    return body


def extract_template(status: int, body: JSON, sent_values: list[Any]) -> ErrorTemplate:
    strings = [v for v in sent_values if isinstance(v, str)]
    return ErrorTemplate(status=status, body=_mask(body, strings))


def signature_of(template: ErrorTemplate) -> str:
    digest = hashlib.sha1(canonical({"s": template.status, "b": template.body}).encode())
    return "S" + digest.hexdigest()[:8]


# Hypotheses whose error signature is not yet known carry this placeholder template.
UNBOUND_TEMPLATE = ErrorTemplate(status=599, body={"__mirror_unbound__": True})


def is_unbound(template: ErrorTemplate | None) -> bool:
    return template is not None and template.body == UNBOUND_TEMPLATE.body


# ----------------------------------------------------------------------- matching


class Verdict(StrEnum):
    SUPPORT = "support"
    CONTRADICT = "contradict"
    NEUTRAL = "neutral"


def match(predicted: str, observed: str, claimed: frozenset[str] | None) -> Verdict:
    """Compare a prediction with an observation (see module docstring).

    ``claimed=None`` means the hypothesis claims every rejection (used before any error
    signature is known, and by hypotheses that say "nothing is rejected here").
    """
    if observed == NEUTRAL_OUTCOME:
        return Verdict.NEUTRAL
    if is_reject(observed) and claimed is not None and observed not in claimed:
        return Verdict.NEUTRAL
    if predicted == observed or (predicted == ANY_REJECT and is_reject(observed)):
        return Verdict.SUPPORT
    return Verdict.CONTRADICT
