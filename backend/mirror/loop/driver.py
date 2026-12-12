"""Discovery driver: experiment → observe → check → propose → select, for one endpoint.

``run()`` runs to a stop. The refinement loop (``mirror.loop.refine``) instead calls
``start()`` once and ``advance(limit)`` per iteration, keeping the in-memory state
between iterations. Everything here is rebuilt from the database on start, so an
interrupted run resumes by simply running again.

Observations with category ``validation`` are MIRROR's own validation set for the
replica. They are never evidence for hypotheses (see ``mirror.loop.validation``).

An optional *assistant* provider (the LLM) is consulted through ``assist(keys)``, which
the refinement loop calls only once the deterministic search has stalled, with the
spec's unresolved behaviors (every deterministic hypothesis refuted, and no other
behavior covering the output). It asks again only when a behavior's evidence changed. Its proposals
are validated, smoke-tested against the family, stored with source ``llm:<name>``, and
then judged by exactly the same deterministic checks as any other hypothesis.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from mirror.behaviors.model import Behavior, behaviors_for
from mirror.client import Exchange, RequestSpec
from mirror.errors import EvaluationError
from mirror.experiment.scoring import Scored, Scorer
from mirror.hypotheses.context import DiscoveryContext, ObsView
from mirror.hypotheses.core import ACCEPT, Delta, Verdict, match
from mirror.hypotheses.families.base import Candidate, Family, Hyp, make_hyp
from mirror.hypotheses.families.computation import output_of
from mirror.hypotheses.families.relational import PrecedenceFamily
from mirror.hypotheses.knowledge import COMPUTATION, VALIDATION, confirmed_rule, update_knowledge
from mirror.hypotheses.lifecycle import (
    BehaviorState,
    absorb,
    best_group,
    check,
    confirmation,
    group_priority,
    predicted,
)
from mirror.jsonutil import JSON
from mirror.logging import get_logger
from mirror.loop.executor import ExperimentExecutor
from mirror.reasoning.base import ReasoningProvider, RejectedProposal
from mirror.rules import EndpointRules, NoConstraint, ResponseTemplate, evaluate, rule_to_json
from mirror.storage import Repository
from mirror.storage.models import Hypothesis
from mirror.strategies.base import NullScorer, Selector
from mirror.surface import EndpointSurface

log = get_logger(__name__)

_GATES = {
    "range_min": ("type",),
    "range_max": ("type",),
    "lookup": ("type",),
}
STRATEGY_DONE = "selection strategy has nothing more to try"
CANCELLED = "stopped by the user"
_WITNESS_ORDER = ("type", "required", "lookup", "range_min", "range_max")


@dataclass(frozen=True)
class DiscoveryConfig:
    budget: int = 400  # experiments, including the baseline
    epsilon: float = 1e-3  # minimum score worth an experiment


@dataclass(frozen=True)
class BehaviorReport:
    key: str
    family: str
    field: str | None
    status: str  # confirmed | inferred | unresolved | not_started
    rule: JSON
    survivors: int
    support: int
    note: str
    context: tuple[tuple[str, Any], ...] = ()  # dispatch values, e.g. (("op", "add"),)


@dataclass
class DiscoveryReport:
    run_id: str
    experiments: int
    stop_reason: str
    behaviors: list[BehaviorReport] = field(default_factory=list)

    def by_key(self) -> dict[str, BehaviorReport]:
        return {b.key: b for b in self.behaviors}


class Discovery:
    def __init__(
        self,
        repo: Repository,
        executor: ExperimentExecutor,
        endpoint: EndpointSurface,
        run_id: str,
        provider: ReasoningProvider,
        scorer: Scorer,
        families: dict[str, Family],
        config: DiscoveryConfig | None = None,
        assistant: ReasoningProvider | None = None,
        selector: Selector | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.repo, self.executor, self.endpoint = repo, executor, endpoint
        self.selector = selector
        self.cancel = cancel
        self.run_id, self.provider, self.scorer = run_id, provider, scorer
        self.families, self.config = families, config or DiscoveryConfig()
        self.assistant = assistant
        self.ctx = DiscoveryContext(endpoint)
        self.states = {b.key: BehaviorState(b, families[b.family]) for b in behaviors_for(endpoint)}
        self._evidence_seen: dict[str, tuple[str, ...]] = {}
        self._assisted: dict[str, tuple[str, ...]] = {}  # behavior -> evidence the LLM saw
        self.used = 0
        self._started = False

    # --------------------------------------------------------------------- state

    def _rebuild(self) -> None:
        for obs in self.repo.observations(self.run_id):
            if obs.category == "validation":
                continue
            body = obs.request.get("json")
            if isinstance(body, dict) and obs.path == self.endpoint.path:
                exp_seq = len(self.ctx.observations) + 1
                self.ctx.add(obs.id, exp_seq, body, obs.status, obs.body)

    def _grow(self) -> None:
        """Create the computation behaviors the observations show exist (deterministic:
        a resumed run grows the same ones). See ``mirror.behaviors.model``."""
        ep = self.endpoint.endpoint_id
        base = self.ctx.baseline_obs
        assert base is not None
        for r in self.endpoint.response_fields:
            if r.nominal_type != "number":
                continue
            dispatch = list(self.ctx.dispatch.get(r.name, ()))
            for f in self.endpoint.request_fields:
                if f.name in dispatch or f.name not in self.ctx.tables:
                    continue
                if any(
                    o.abstract == ACCEPT and output_of(o, r.name) != output_of(base, r.name)
                    for o in self.ctx.single(f.name)
                ):
                    dispatch.append(f.name)
            self.ctx.dispatch[r.name] = tuple(dispatch)
            formulas: list[Behavior] = []
            if not dispatch:
                formulas = [Behavior(ep, "formula", r.name)]
            elif len(dispatch) == 1:
                d = dispatch[0]
                formulas = [Behavior(ep, "formula", r.name, ((d, v),)) for v in self.ctx.tables[d]]
            for b in formulas:
                self._add_behavior(b)
            states = [self.states[b.key] for b in formulas]
            if len(dispatch) > 1 or any(s.status == "unresolved" for s in states):
                self._add_behavior(Behavior(ep, "factor", r.name))
        computing = [s for s in self.states.values() if s.behavior.family in ("formula", "factor")]
        if computing and all(s.status != "open" for s in computing):
            claimed = {
                h.sig for s in computing if s.status == "confirmed" for h in s.survivors() if h.sig
            }
            combined = self._validation_combinations()
            for sig in sorted(self.ctx.signatures):
                if sig not in self.ctx.validation_sigs and sig not in claimed | combined:
                    self._add_behavior(Behavior(ep, "threshold", sig))

    def _validation_combinations(self) -> set[str]:
        """Signatures that only ever answered requests the confirmed validation rules
        already reject: several invalid fields reported together, not a business rule
        on a computed value. Precedence models them; a threshold never could."""
        ep = self.endpoint.endpoint_id
        rules = [
            r
            for f in self.endpoint.request_fields
            for fam in VALIDATION
            if (r := confirmed_rule(self.states.get(f"{ep}::{fam}::{f.name}"))) is not None
            and r.kind != "none"
        ]
        if not rules:
            return set()
        probe = EndpointRules(
            method=self.endpoint.method,
            path=self.endpoint.path,
            rules=tuple(rules),
            response=ResponseTemplate(body={}),
        )
        verdicts: dict[str, bool] = {}
        for obs in self.ctx.observations:
            if not obs.abstract.startswith("reject:"):
                continue
            sig = obs.abstract.split(":", 1)[1]
            try:
                invalid = evaluate(probe, obs.delta.apply(self.ctx.baseline)).status >= 400
            except EvaluationError:
                invalid = False
            verdicts[sig] = verdicts.get(sig, True) and invalid
        return {sig for sig, invalid in verdicts.items() if invalid}

    def _add_behavior(self, behavior: Behavior) -> None:
        if behavior.key not in self.states:
            self.states[behavior.key] = BehaviorState(behavior, self.families[behavior.family])

    def _active(self, state: BehaviorState) -> bool:
        b = state.behavior
        if b.family in COMPUTATION:
            return True  # _round only reaches them once validation has nothing to run
        # "unresolved" is not terminal: new evidence (e.g. newly accepted values) can make
        # the provider propose hypotheses it couldn't before, so it keeps being refreshed.
        for gate in _GATES.get(b.family, ()):
            if self.states[f"{b.endpoint}::{gate}::{b.field}"].status == "open":
                return False
        if b.family == "default":
            req = self.states[f"{b.endpoint}::required::{b.field}"]
            if req.status != "confirmed" or not isinstance(
                req.hyps[req.confirmed_id or ""].rule, NoConstraint
            ):
                return False
        # precedence is activated explicitly once everything else is settled
        return b.family != "precedence"

    def _refresh(self, state: BehaviorState) -> None:
        family = state.family
        evidence_ids = tuple(o.id for o in family.evidence(self.ctx, state.behavior))
        facts_key = repr(family.facts(self.ctx, state.behavior))
        signature = (*evidence_ids, facts_key)
        if self._evidence_seen.get(state.behavior.key) != signature or not state.hyps:
            self._evidence_seen[state.behavior.key] = signature
            result = self.provider.propose_hypotheses(family.summarize(self.ctx, state.behavior))
            for rejected in result.rejected:
                log.warning("proposal rejected", behavior=state.behavior.key, error=rejected.error)
            absorb(state, result.accepted, self.run_id, self.provider.name)
        check(state, self.ctx)

    def assist(self, keys: list[str]) -> int:
        """Ask the assistant about these behaviors (the spec's unresolved ones). A behavior
        is asked again only when its evidence has changed since the last ask. Returns how
        many hypotheses were admitted; they are judged in the following rounds."""
        if self.assistant is None:
            return 0
        admitted = 0
        for key in keys:
            state = self.states.get(key)
            if state is None or state.status != "unresolved":
                continue
            seen = tuple(o.id for o in state.family.evidence(self.ctx, state.behavior))
            if self._assisted.get(key) == seen:
                continue
            self._assisted[key] = seen
            admitted += self._assist(state)
        self._persist()
        return admitted

    def _assist(self, state: BehaviorState) -> int:
        """Ask the assistant for hypotheses the deterministic space doesn't contain."""
        assert self.assistant is not None
        summary = state.family.summarize(self.ctx, state.behavior)
        result = self.assistant.propose_hypotheses(summary)
        admitted, rejected = [], list(result.rejected)
        # Smoke-test on inputs the family itself reasons about: its own evidence.
        probes = [o.delta for o in state.family.evidence(self.ctx, state.behavior)[:3]]
        for rule in result.accepted:
            # The family must be able to execute the rule's predictions; a rule kind it
            # can't check is rejected here rather than crashing a later round.
            trial = make_hyp(self.run_id, state.behavior, rule, self.assistant.name)
            try:
                for probe in probes:
                    state.family.predict(self.ctx, state.behavior, trial, probe)
            except Exception as exc:
                rejected.append(
                    RejectedProposal(
                        rule_to_json(rule), f"not checkable by {state.family.name}: {exc}"
                    )
                )
                continue
            admitted.append(rule)
        absorb(state, admitted, self.run_id, self.assistant.name)
        check(state, self.ctx)
        for r in rejected:
            log.warning("assistant proposal rejected", behavior=state.behavior.key, error=r.error)
        self.repo.add_decision(
            self.run_id,
            "assistant_proposals",
            f"{len(admitted)} admitted, {len(rejected)} rejected for {state.behavior.key}",
            {
                "behavior": state.behavior.key,
                "admitted": [rule_to_json(r) for r in admitted],
                "rejected": [{"raw": r.raw, "error": r.error} for r in rejected],
            },
        )
        return len(admitted)

    def _absent(self) -> dict[str, str]:
        """Confirmed required fields -> the signature of leaving each one out."""
        out: dict[str, str] = {}
        for f in self.endpoint.request_fields:
            st = self.states.get(f"{self.endpoint.endpoint_id}::required::{f.name}")
            if st is not None and st.status == "confirmed":
                sig = st.hyps[st.confirmed_id or ""].sig
                if sig is not None:
                    out[f.name] = sig
        return out

    def _witnesses(self) -> dict[str, tuple[Any, str]]:
        out: dict[str, tuple[Any, str]] = {}
        for f in self.endpoint.request_fields:
            for fam in _WITNESS_ORDER:
                st = self.states.get(f"{self.endpoint.endpoint_id}::{fam}::{f.name}")
                if st is None or st.status != "confirmed":
                    continue
                hyp = st.hyps[st.confirmed_id or ""]
                if hyp.sig is None:
                    continue
                obs = next(
                    (o for o in self.ctx.single(f.name) if o.abstract == f"reject:{hyp.sig}"), None
                )
                if obs is not None:
                    out[f.name] = (obs.delta.value(f.name), hyp.sig)
                    break
        return out

    # ---------------------------------------------------------------- one round

    def _round(self) -> Scored | None:
        candidates: dict[str, list[Candidate]] = {}
        open_states: list[BehaviorState] = []
        # Phase 1: validation. Phase 2 (computation) starts only when no validation
        # experiment is worth running: computation probes must stay inside what is known
        # to be accepted, and their predictions run behind the confirmed defaults.
        for phase in ("validation", "computation"):
            if phase == "computation":
                update_knowledge(self.ctx, self.states)
                self._grow()
            for state in list(self.states.values()):
                b = state.behavior
                if b.family == "precedence" or (b.family in COMPUTATION) != (
                    phase == "computation"
                ):
                    continue
                if not self._active(state):
                    continue
                self._refresh(state)
                cands = state.family.candidates(self.ctx, b)
                candidates[b.key] = cands
                confirmation(state, self.ctx, cands)
                if state.status == "open":
                    open_states.append(state)
            best = self.scorer.best(open_states, self.ctx, candidates)
            if best is not None and best.score > self.config.epsilon:
                return best
        # Everything else is settled or stalled: precedence gets its turn.
        prec_state = self.states[f"{self.endpoint.endpoint_id}::precedence::*"]
        family = prec_state.family
        assert isinstance(family, PrecedenceFamily)
        witnesses, absent = self._witnesses(), self._absent()
        if set(witnesses) != set(family.witnesses) or absent != family.absent:
            family.set_witnesses(witnesses, absent)
            prec_state.hyps.clear()
            prec_state.touch()
            self._evidence_seen.pop(prec_state.behavior.key, None)
        if len(witnesses) < 2:
            prec_state.status, prec_state.note = (
                "unresolved",
                "fewer than two fields have a known error",
            )
            return None
        self._refresh(prec_state)
        cands = family.candidates(self.ctx, prec_state.behavior)
        confirmation(prec_state, self.ctx, cands)
        if prec_state.status != "open":
            return None
        best = self.scorer.best([prec_state], self.ctx, {prec_state.behavior.key: cands})
        return best if best is not None and best.score > self.config.epsilon else None

    def _surprise(self, scored: Scored) -> Any:
        state = self.states[scored.behavior_key]

        def judge(exchange: Exchange) -> bool:
            resp = exchange.response
            view = self.ctx.preview(
                scored.candidate.delta, resp.status if resp else None, resp.body if resp else None
            )
            observed = state.family.observe(self.ctx, state.behavior, view)
            return not any(
                match(
                    predicted(state, self.ctx, h, scored.candidate.delta),
                    observed,
                    state.family.claimed(h),
                )
                is Verdict.SUPPORT
                for h in state.survivors()
            )

        return judge

    def _execute(self, delta: Delta, **meta: Any) -> ObsView:
        request = delta.apply(self.ctx.baseline)
        spec = RequestSpec.json(self.endpoint.method, self.endpoint.path, request)  # type: ignore[arg-type]
        obs = self.executor.execute(self.run_id, spec, **meta)
        return self.ctx.add(obs.id, len(self.ctx.observations) + 1, request, obs.status, obs.body)

    def _persist(self) -> None:
        rows = []
        for state in self.states.values():
            for hyp in state.hyps.values():
                if hyp.dirty:
                    rows.append(_to_row(self.run_id, hyp))
                    hyp.dirty = False
        self.repo.upsert_hypotheses(rows)

    # --------------------------------------------------------------------- run

    def run(self) -> DiscoveryReport:
        stop = self.start() or self.advance(self.config.budget)
        self.repo.add_decision(self.run_id, "discovery_stopped", stop, {"experiments": self.used})
        return self.report(stop)

    def start(self) -> str | None:
        """Rebuild from the database and make sure the baseline exists. Returns a stop
        reason if discovery cannot proceed at all."""
        self._rebuild()
        self.used = self.repo.count_observations(self.run_id)
        self._started = True
        if self.ctx.baseline_obs is None:
            if self.used >= self.config.budget:
                return "budget exhausted before baseline"
            self._execute(
                Delta(()), behavior_key="baseline", category="baseline", reason="seed example"
            )
            self.used += 1
        baseline = self.ctx.baseline_obs
        assert baseline is not None
        if baseline.abstract != ACCEPT:
            return f"seed example was not accepted (status {baseline.status})"
        return None

    def final_inference(self) -> None:
        """One inference round with no selection, so every behavior (computation
        included) is inferred from every observation so far. Selection strategies gate
        *when* behaviors are investigated; this pass makes the final inference the same
        for all of them, whatever stopped the run (decision P4)."""
        saved = self.scorer
        self.scorer = NullScorer()
        try:
            self._round()
        finally:
            self.scorer = saved
        self._persist()

    def note_external(self, n: int) -> None:
        """Count target requests made outside discovery (validation inputs)."""
        self.used += n

    def advance(self, limit: int) -> str:
        """Run experiments until ``self.used`` reaches ``limit`` (total target requests
        in this run) or nothing is worth an experiment. Returns why it stopped:
        ``limit``, or the reason discovery itself is done."""
        assert self._started, "call start() first"
        stop = "no experiment scores above epsilon"
        rounds = 0
        while True:
            if self.cancel is not None and self.cancel.is_set():
                stop = CANCELLED
                break
            scored = self._round()
            rounds += 1
            if rounds % 20 == 0:
                # Hypotheses in the DB are a record for the dashboard; on resume they are
                # recomputed from observations, so persisting every round isn't needed.
                self._persist()
            if self.selector is not None:
                # A baseline strategy picks the request; the round above was inference only.
                if self.used >= limit:
                    stop = "limit" if limit < self.config.budget else "experiment budget exhausted"
                    break
                chosen = self.selector.next(self.ctx)
                if chosen is None:
                    stop = STRATEGY_DONE
                    break
                delta, reason = chosen
                self._execute(
                    delta,
                    behavior_key=None,
                    category=f"strategy:{self.selector.name}",
                    scorer=self.selector.name,
                    reason=reason,
                )
                self.used += 1
                continue
            if scored is None:
                break
            if self.used >= limit:
                stop = "limit" if limit < self.config.budget else "experiment budget exhausted"
                break
            state = self.states[scored.behavior_key]
            self._execute(
                scored.candidate.delta,
                surprise=self._surprise(scored),
                behavior_key=scored.behavior_key,
                category=state.behavior.family,
                hypothesis_ids=[h.id for h in state.survivors()],
                predictions=scored.partition,
                score=scored.score,
                scorer=self.scorer.name,
                reason=scored.reason,
            )
            self.used += 1
        self._persist()
        return stop

    def report(self, stop: str) -> DiscoveryReport:
        report = DiscoveryReport(self.run_id, self.used, stop)
        for state in self.states.values():
            survivors = state.survivors()
            rule: JSON = None
            status = "not_started" if not state.hyps else state.status
            hyp: Hyp | None = None
            if state.status == "confirmed" and state.confirmed_id:
                hyp = state.hyps[state.confirmed_id]
            elif state.status == "open" and survivors:
                hyp = state.family.representative(
                    best_group(survivors, group_priority(state, self.ctx))
                )
                status = "inferred"
            if hyp is not None:
                rule = rule_to_json(hyp.rule)
            report.behaviors.append(
                BehaviorReport(
                    state.behavior.key,
                    state.behavior.family,
                    state.behavior.field,
                    status,
                    rule,
                    len(survivors),
                    len(hyp.support) if hyp else 0,
                    state.note,
                    state.behavior.context,
                )
            )
        return report


def _to_row(run_id: str, hyp: Hyp) -> Hypothesis:
    return Hypothesis(
        id=hyp.id,
        run_id=run_id,
        behavior_key=hyp.behavior_key,
        rule=rule_to_json(hyp.rule),
        source=hyp.source,
        status=hyp.status,
        supporting_observation_ids=list(hyp.support),
        contradicting_observation_ids=list(hyp.contradict),
        superseded_by="signature-bound hypotheses" if hyp.superseded else None,
    )


__all__ = ["Behavior", "Discovery", "DiscoveryConfig", "DiscoveryReport"]
