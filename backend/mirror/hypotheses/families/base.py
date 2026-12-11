"""Family interface shared by all hypothesis families.

A *family* knows, for one kind of behavior:
- which observations are evidence for it (``evidence``) and how to read them (``observe``);
- how to summarize evidence for a reasoning provider (``summarize``);
- how to enumerate candidate rules from a summary (``propose``, used by the
  DeterministicProvider);
- what a rule predicts for a candidate input (``predict``), by *executing the rule*
  with the shared evaluator wherever possible;
- which inputs could discriminate between rules (``candidates``);
- which of several observationally equivalent rules to report (``representative``).
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.hypotheses.context import DiscoveryContext, ObsView
from mirror.hypotheses.core import (
    ACCEPT,
    ANY_REJECT,
    MISSING,
    UNBOUND_TEMPLATE,
    Delta,
    extract_template,
    is_unbound,
    reject,
    signature_of,
)
from mirror.jsonutil import JSON, canonical, dumps
from mirror.rules import (
    EndpointRules,
    ErrorTemplate,
    ResponseTemplate,
    evaluate,
    parse_rule,
    rule_to_json,
)

_OK = ResponseTemplate(body={})


@dataclass(frozen=True)
class Candidate:
    delta: Delta
    priority: int  # lower = tried first on ties
    reason: str
    # A measurement probe: it pins down a continuous parameter (a factor, a breakpoint)
    # that no finite hypothesis set enumerates yet, so it can't be scored by information
    # gain. It is scored at this fixed value instead (see docs/experiment_selection.md).
    fixed_score: float | None = None


@dataclass(frozen=True)
class EvidenceItem:
    obs_id: str
    delta_key: str
    value: JSON  # the varied value; {"$missing": true} when the field was removed
    observed: str


@dataclass(frozen=True)
class BehaviorSummary:
    """What a reasoning provider gets: compact, JSON-able, no raw history."""

    behavior_key: str
    family: str
    field: str | None
    evidence: tuple[EvidenceItem, ...]
    signatures: dict[str, JSON]  # sig -> template JSON
    facts: dict[str, Any]

    def template(self, sig: str) -> ErrorTemplate:
        return ErrorTemplate.model_validate(self.signatures[sig])


@dataclass
class Hyp:
    """In-memory hypothesis. Persisted as ``storage.models.Hypothesis``."""

    id: str
    behavior_key: str
    rule: Any
    source: str
    sig: str | None  # error signature this hypothesis claims; None = unbound/claims all
    complexity: int
    status: str = "proposed"  # proposed | consistent | refuted | confirmed
    support: list[str] = field(default_factory=list)
    contradict: list[str] = field(default_factory=list)
    superseded: bool = False
    checked: set[str] = field(default_factory=set)
    preds: dict[str, str] = field(default_factory=dict)
    probe: EndpointRules | None = None
    dirty: bool = True

    @property
    def alive(self) -> bool:
        return self.status in ("proposed", "consistent", "confirmed") and not self.superseded


def hypothesis_id(run_id: str, behavior_key: str, rule_json: JSON) -> str:
    raw = f"{run_id}|{behavior_key}|{canonical(rule_json)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


def complexity_of(rule_json: JSON) -> int:
    """Node count of the rule's JSON tree: the simplicity prior's measure."""
    if isinstance(rule_json, dict):
        return 1 + sum(complexity_of(v) for v in rule_json.values())
    if isinstance(rule_json, list):
        return 1 + sum(complexity_of(v) for v in rule_json)
    return 1


def error_of(rule: Any) -> ErrorTemplate | None:
    """The error a rule claims: its own, or the first error branch of a program."""
    if rule.kind == "lookup":
        return rule.unknown  # type: ignore[no-any-return]
    if rule.kind == "all":
        for member in rule.rules:
            if (found := error_of(member)) is not None:
                return found
        return None
    if rule.kind == "threshold":
        for branch in (rule.then, rule.otherwise):
            if branch.kind == "error":
                return branch.error  # type: ignore[no-any-return]
        return None
    return getattr(rule, "error", None)


def claimed_sig(rule: Any) -> str | None:
    template = error_of(rule)
    if template is None or is_unbound(template):
        return None
    return signature_of(template)


def make_hyp(run_id: str, behavior: Behavior, rule: Any, source: str) -> Hyp:
    # Round-trip through JSON: the id and the rule are exactly what gets stored.
    rule_json = rule_to_json(rule)
    rule = parse_rule(rule_json)
    return Hyp(
        id=hypothesis_id(run_id, behavior.key, rule_json),
        behavior_key=behavior.key,
        rule=rule,
        source=source,
        sig=claimed_sig(rule),
        complexity=complexity_of(rule_json),
    )


def probe_outcome(hyp: Hyp, payload: dict[str, Any], sent: list[Any]) -> str:
    """Execute ``hyp.rule`` alone on ``payload`` and abstract the result."""
    if hyp.probe is None:
        hyp.probe = EndpointRules(method="POST", path="/probe", rules=(hyp.rule,), response=_OK)
    out = evaluate(hyp.probe, payload)
    if out.status < 400:
        return ACCEPT
    if out.status == UNBOUND_TEMPLATE.status and out.body == UNBOUND_TEMPLATE.body:
        return ANY_REJECT
    template = error_of(hyp.rule) if hyp.rule is not None else None
    if hyp.sig is not None and template is not None and "${" not in dumps(template.body):
        return reject(hyp.sig)  # fast path: nothing to render, the signature is the rule's own
    return reject(signature_of(extract_template(out.status, out.body, sent)))


def field_payload(field_name: str, value: Any) -> dict[str, Any]:
    return {} if value is MISSING else {field_name: value}


def value_json(value: Any) -> JSON:
    return {"$missing": True} if value is MISSING else value


def template_for(summary: BehaviorSummary, sig: str | None) -> ErrorTemplate:
    return UNBOUND_TEMPLATE if sig is None else summary.template(sig)


class Family(ABC):
    name: str
    min_support: int = 2
    importance: float = 1.0  # used by the heuristic scorer only

    # ----------------------------------------------------------------- evidence

    @abstractmethod
    def evidence(self, ctx: DiscoveryContext, behavior: Behavior) -> list[ObsView]: ...

    def observe(self, ctx: DiscoveryContext, behavior: Behavior, obs: ObsView) -> str:
        return obs.abstract

    def observation_epoch(self, ctx: DiscoveryContext, behavior: Behavior) -> Any:
        """A value that changes whenever ``observe`` may reinterpret an *earlier*
        observation. When it changes, every verdict of the behavior is recomputed. The
        context's epoch covers signatures revised after a masking coincidence."""
        return ctx.epoch

    def summarize(self, ctx: DiscoveryContext, behavior: Behavior) -> BehaviorSummary:
        items = []
        sigs: dict[str, JSON] = {}
        for obs in self.evidence(ctx, behavior):
            observed = self.observe(ctx, behavior, obs)
            value = (
                value_json(obs.delta.value(behavior.field))
                if behavior.field and behavior.field in obs.delta.fields
                else {f: value_json(v) for f, v in obs.delta.changes}
            )
            items.append(EvidenceItem(obs.id, obs.delta.key(), value, observed))
            if observed.startswith("reject:") and observed != ANY_REJECT:
                sig = observed.split(":", 1)[1]
                sigs[sig] = ctx.signatures[sig].model_dump(mode="python")
        return BehaviorSummary(
            behavior.key,
            behavior.family,
            behavior.field,
            tuple(items),
            sigs,
            self.facts(ctx, behavior),
        )

    def facts(self, ctx: DiscoveryContext, behavior: Behavior) -> dict[str, Any]:
        return {}

    # -------------------------------------------------------------- hypotheses

    @abstractmethod
    def propose(self, summary: BehaviorSummary) -> list[Any]: ...

    @abstractmethod
    def predict(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp, delta: Delta) -> str: ...

    def claimed(self, hyp: Hyp) -> frozenset[str] | None:
        return None if hyp.sig is None else frozenset({reject(hyp.sig)})

    @abstractmethod
    def candidates(self, ctx: DiscoveryContext, behavior: Behavior) -> list[Candidate]: ...

    def representative(self, group: list[Hyp]) -> Hyp:
        return min(group, key=lambda h: (h.complexity, dumps(rule_to_json(h.rule))))

    def group_priority(self, ctx: DiscoveryContext, behavior: Behavior, group: list[Hyp]) -> int:
        """Rank signature groups before support counts do (higher wins). Families use it
        when the rule language itself says which group must be this behavior's rule."""
        return 0

    def boundary_ok(self, ctx: DiscoveryContext, behavior: Behavior, hyp: Hyp) -> bool:
        return True

    def boundary_note(self, hyp: Hyp) -> str:
        """Why ``boundary_ok`` refused (shown in the report)."""
        return "boundary not bracketed within resolution"

    # --------------------------------------------------------------- utilities

    @staticmethod
    def sigs_of(summary: BehaviorSummary) -> list[str]:
        out: list[str] = []
        for item in summary.evidence:
            if item.observed.startswith("reject:"):
                sig = item.observed.split(":", 1)[1]
                if sig not in out:
                    out.append(sig)
        return out
