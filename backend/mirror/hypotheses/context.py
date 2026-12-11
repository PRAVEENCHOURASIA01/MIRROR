"""Discovery context: everything known about one endpoint, derived from observations only."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.hypotheses.core import (
    ACCEPT,
    MISSING,
    NEUTRAL_OUTCOME,
    Delta,
    compute_delta,
    extract_template,
    reject,
    signature_of,
)
from mirror.jsonutil import JSON, canonical
from mirror.rules import ErrorTemplate
from mirror.surface import EndpointSurface

_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,30}")


@dataclass(frozen=True)
class ObsView:
    id: str
    seq: int
    delta: Delta
    status: int | None
    body: JSON
    outcome_key: str  # exact (status, body) identity
    abstract: str  # accept | reject:<sig> | neutral

    def single_field(self) -> str | None:
        return self.delta.fields[0] if len(self.delta.fields) == 1 else None


class DiscoveryContext:
    """Observations for one endpoint, viewed as deltas from the baseline request."""

    def __init__(self, endpoint: EndpointSurface) -> None:
        self.endpoint = endpoint
        self.baseline: dict[str, Any] = dict(endpoint.seed_examples[0])
        self.observations: list[ObsView] = []
        self.signatures: dict[str, ErrorTemplate] = {}
        self._by_key: dict[str, ObsView] = {}
        self._by_fields: dict[tuple[str, ...], list[ObsView]] = {}
        # raw (status, body) -> the distinct sent-string sets that produced it
        self._raw_sent: dict[str, set[str]] = {}
        # Bumped whenever an earlier observation's abstract outcome is revised.
        self.epoch = 0
        # What validation discovery has *confirmed*, for the computation families
        # (filled in by ``mirror.hypotheses.knowledge.update_knowledge``).
        self.states: dict[str, Any] = {}
        self.defaults: dict[str, tuple[Any, bool]] = {}  # field -> (value, applies_to_null)
        self.background: tuple[Any, ...] = ()  # confirmed Default/type rules, run first
        self.background_version = 0
        self.validation_sigs: frozenset[str] = frozenset()
        self.integer_fields: frozenset[str] = frozenset()
        self.bounds: dict[str, tuple[Any, ...]] = {}  # field -> confirmed NumericRange rules
        self.tables: dict[str, tuple[str, ...]] = {}  # field -> accepted lookup values
        self.dispatch: dict[str, tuple[str, ...]] = {}  # response key -> dispatch fields
        self.programs: dict[str, Any] = {}  # response key -> confirmed computation rule

    # --------------------------------------------------------------------- ingest

    def add(
        self, obs_id: str, seq: int, request: dict[str, Any], status: int | None, body: JSON
    ) -> ObsView:
        delta = compute_delta(self.baseline, request)
        raw = canonical({"s": status, "b": body})
        seen = self._raw_sent.setdefault(raw, set())
        before = len(seen)
        seen.add(self._sent_key(delta))
        view = self._view(obs_id, seq, delta, status, body)
        self.observations.append(view)
        self._by_key.setdefault(view.delta.key(), view)
        self._by_fields.setdefault(view.delta.fields, []).append(view)
        if before == 1 and len(seen) == 2:
            self._revise(raw)
        if view.abstract.startswith("reject:"):
            sig = view.abstract.split(":", 1)[1]
            self.signatures.setdefault(sig, self._template(delta, status, body))
        return view

    @staticmethod
    def _sent_key(delta: Delta) -> str:
        return canonical(sorted(v for _, v in delta.changes if isinstance(v, str)))

    def _template(self, delta: Delta, status: int | None, body: JSON) -> ErrorTemplate:
        """The error template of a rejection. A sent string found in the body is masked as
        an echo (``${value}``), unless this exact body was also produced by a *different*
        sent value: then the body didn't follow the value, and the match is a coincidence
        (e.g. sending "op" to a field named op, or a token copied from an error code)."""
        assert status is not None
        if len(self._raw_sent.get(canonical({"s": status, "b": body}), ())) > 1:
            return ErrorTemplate(status=status, body=body)
        sent = [v for _, v in delta.changes if v is not MISSING]
        return extract_template(status, body, sent)

    def _revise(self, raw: str) -> None:
        """Re-derive earlier observations of the raw response ``raw`` (now known to be a
        constant) and drop signatures nothing carries any more."""
        changed = False
        for i, old in enumerate(self.observations):
            if old.outcome_key != raw:
                continue
            new = self._view(old.id, old.seq, old.delta, old.status, old.body)
            if new.abstract == old.abstract:
                continue
            changed = True
            self.observations[i] = new
            if self._by_key.get(new.delta.key()) is old:
                self._by_key[new.delta.key()] = new
            group = self._by_fields[new.delta.fields]
            group[group.index(old)] = new
        if changed:
            self.epoch += 1
            live = {
                o.abstract.split(":", 1)[1]
                for o in self.observations
                if o.abstract.startswith("reject:")
            }
            for sig in [s for s in self.signatures if s not in live]:
                del self.signatures[sig]
            for o in self.observations:
                if o.abstract.startswith("reject:"):
                    sig = o.abstract.split(":", 1)[1]
                    self.signatures.setdefault(sig, self._template(o.delta, o.status, o.body))

    def with_fields(self, fields: tuple[str, ...]) -> list[ObsView]:
        return self._by_fields.get(fields, [])

    def preview(self, delta: Delta, status: int | None, body: JSON) -> ObsView:
        """How an observation would look, without recording it (used for surprise flags)."""
        return self._view("preview", -1, delta, status, body)

    def _view(self, obs_id: str, seq: int, delta: Delta, status: int | None, body: JSON) -> ObsView:
        if status is None or status >= 500:
            abstract = NEUTRAL_OUTCOME
        elif status < 400:
            abstract = ACCEPT
        else:
            abstract = reject(signature_of(self._template(delta, status, body)))
        return ObsView(
            obs_id, seq, delta, status, body, canonical({"s": status, "b": body}), abstract
        )

    # -------------------------------------------------------------------- queries

    def normalize(self, delta: Delta) -> Delta:
        """Drop changes that don't change anything (a value equal to the baseline's)."""
        return compute_delta(self.baseline, delta.apply(self.baseline))

    def tested(self, delta: Delta) -> bool:
        """True if this request was already sent. A no-op delta counts as tested: it
        *is* the baseline, so it can never be informative about a field."""
        normal = self.normalize(delta)
        return not normal.changes or normal.key() in self._by_key

    def first(self, delta: Delta) -> ObsView | None:
        return self._by_key.get(delta.key())

    @property
    def baseline_obs(self) -> ObsView | None:
        return self.first(Delta(()))

    def single(self, field: str) -> list[ObsView]:
        return self.with_fields((field,))

    def missing_outcome(self, field: str) -> ObsView | None:
        """The observation of the request *without* ``field``."""
        if field not in self.baseline:
            return self.baseline_obs
        return self.first(Delta.of(**{field: MISSING}))

    def string_tokens(self) -> list[str]:
        """Identifier-like tokens from every string in every observed body, in order seen."""
        seen: dict[str, None] = {}

        def walk(node: JSON) -> None:
            if isinstance(node, dict):
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
            elif isinstance(node, str):
                for tok in _TOKEN.findall(node):
                    seen.setdefault(tok, None)

        for obs in self.observations:
            walk(obs.body)
        return list(seen)

    def in_bounds(self, field: str, value: Any) -> bool:
        """``value`` passes every confirmed range rule of ``field``."""
        from decimal import Decimal

        v = Decimal(value)
        for rule in self.bounds.get(field, ()):
            lo, hi = rule.min, rule.max
            if lo is not None and (v < lo or (v == lo and not rule.min_inclusive)):
                return False
            if hi is not None and (v > hi or (v == hi and not rule.max_inclusive)):
                return False
        return True

    def accepted_box(self, field: str) -> tuple[Any, Any]:
        """The smallest and largest value of ``field`` seen accepted (baseline included)."""
        from decimal import Decimal

        values = [Decimal(self.baseline[field])] if field in self.baseline else []
        for o in self.single(field):
            v = o.delta.value(field)
            if o.abstract == ACCEPT and not isinstance(v, bool) and isinstance(v, int | Decimal):
                values.append(Decimal(v))
        return min(values), max(values)

    def field_value(self, field: str) -> Any:
        return self.baseline.get(field, MISSING)

    def behavior_endpoint_ok(self, behavior: Behavior) -> bool:
        return behavior.endpoint == self.endpoint.endpoint_id
