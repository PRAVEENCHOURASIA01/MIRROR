"""Experiment scorers. Math and rationale: docs/experiment_selection.md.

Information gain (default)
    For behavior B with surviving hypotheses H_i and prior weights w_i, a candidate x
    partitions the hypotheses by predicted outcome o. With p(o) = Σ_{i: o_i(x)=o} w_i,
        IG(x) = -Σ_o p(o) log2 p(o)
    which equals the expected reduction in hypothesis entropy because hypotheses are
    deterministic and observations noiseless. score = IG / cost - β · redundancy.

Heuristic (baseline / ablation)
    score = uncertainty(B) · importance(B) / cost, uncertainty = 1 - max_i w_i;
    the candidate is the family's first untested one (generator order), not the one
    that best splits the hypotheses.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import MISSING, Delta
from mirror.hypotheses.families.base import Candidate, Hyp
from mirror.hypotheses.lifecycle import BehaviorState, predicted
from mirror.rules import classify
from mirror.rules.kinds import NUMERIC_KINDS


@dataclass(frozen=True)
class Scored:
    behavior_key: str
    candidate: Candidate
    score: float
    info_gain: float
    partition: dict[str, list[str]]  # predicted outcome -> hypothesis ids
    reason: str


def weights(hyps: list[Hyp], lam: float) -> list[float]:
    """Simplicity prior: w_i ∝ exp(-λ · complexity_i), normalized. λ=0 gives uniform."""
    if not hyps:
        return []
    raw = [math.exp(-lam * (h.complexity - hyps[0].complexity)) for h in hyps]
    total = sum(raw)
    return [w / total for w in raw]


def entropy(probabilities: list[float]) -> float:
    return -sum(p * math.log2(p) for p in probabilities if p > 0)


def information_gain(predictions: list[str], ws: list[float]) -> tuple[float, dict[str, float]]:
    mass: dict[str, float] = defaultdict(float)
    for pred, w in zip(predictions, ws, strict=True):
        mass[pred] += w
    return entropy(list(mass.values())), dict(mass)


def similarity(a: Delta, b: Delta) -> float:
    """1 for identical deltas, graded for the same fields with nearby numbers, else 0."""
    if a.key() == b.key():
        return 1.0
    if a.fields != b.fields:
        return 0.0
    sims = []
    for (_, va), (_, vb) in zip(a.changes, b.changes, strict=True):
        if va is MISSING or vb is MISSING:
            sims.append(1.0 if va is vb else 0.0)
        elif classify(va) in NUMERIC_KINDS and classify(vb) in NUMERIC_KINDS:
            x, y = Decimal(va), Decimal(vb)
            scale = max(abs(x), abs(y), Decimal(1))
            sims.append(max(0.0, 1.0 - float(abs(x - y) / scale)))
        else:
            sims.append(0.0)
    return min(sims)


def redundancy(delta: Delta, ctx: DiscoveryContext) -> float:
    # Deltas over different fields have similarity 0, so only same-field ones matter.
    return max((similarity(delta, o.delta) for o in ctx.with_fields(delta.fields)), default=0.0)


class Scorer(Protocol):
    name: str

    def best(
        self,
        states: list[BehaviorState],
        ctx: DiscoveryContext,
        candidates: dict[str, list[Candidate]],
    ) -> Scored | None: ...


class InfoGainScorer:
    name = "info_gain"

    def __init__(self, lam: float = 0.05, beta: float = 0.05, cost: float = 1.0) -> None:
        self.lam, self.beta, self.cost = lam, beta, cost

    def score_candidate(
        self, state: BehaviorState, ctx: DiscoveryContext, cand: Candidate
    ) -> Scored:
        if cand.fixed_score is not None:
            reason = f"measurement (fixed score {cand.fixed_score}); {cand.reason}"
            return Scored(state.behavior.key, cand, cand.fixed_score, cand.fixed_score, {}, reason)
        survivors = sorted(state.survivors(), key=lambda h: (h.complexity, h.id))
        ws = weights(survivors, self.lam)
        preds = [predicted(state, ctx, h, cand.delta) for h in survivors]
        ig, _ = information_gain(preds, ws)
        partition: dict[str, list[str]] = defaultdict(list)
        for h, p in zip(survivors, preds, strict=True):
            partition[p].append(h.id)
        score = ig / self.cost
        if ig > 0:
            score -= self.beta * redundancy(cand.delta, ctx)
        split = ", ".join(f"{o}({len(partition[o])})" for o in sorted(partition))
        reason = f"IG {ig:.3f} bits over {len(survivors)} hypotheses: {split}; {cand.reason}"
        return Scored(state.behavior.key, cand, score, ig, dict(partition), reason)

    def best(
        self,
        states: list[BehaviorState],
        ctx: DiscoveryContext,
        candidates: dict[str, list[Candidate]],
    ) -> Scored | None:
        best: Scored | None = None
        for state in states:
            for cand in candidates.get(state.behavior.key, []):
                scored = self.score_candidate(state, ctx, cand)
                if scored.info_gain <= 0:
                    continue
                if best is None or _better(scored, best):
                    best = scored
        return best


class HeuristicScorer:
    name = "heuristic"

    def __init__(self, lam: float = 0.05, cost: float = 1.0) -> None:
        self.lam, self.cost = lam, cost

    def best(
        self,
        states: list[BehaviorState],
        ctx: DiscoveryContext,
        candidates: dict[str, list[Candidate]],
    ) -> Scored | None:
        best: Scored | None = None
        for state in states:
            pool = sorted(
                candidates.get(state.behavior.key, []), key=lambda c: (c.priority, c.delta.key())
            )
            survivors = state.survivors()
            measurements = [c for c in pool if c.fixed_score is not None]
            if measurements:
                pool = measurements  # parameters must be measured before anything is compared
                uncertainty = 1.0
            elif not pool or len(survivors) < 2:
                continue
            else:
                uncertainty = 1.0 - max(weights(survivors, self.lam))
            score = uncertainty * state.family.importance / self.cost
            reason = (
                f"uncertainty {uncertainty:.3f} x importance "
                f"{state.family.importance}; {pool[0].reason}"
            )
            scored = Scored(state.behavior.key, pool[0], score, uncertainty, {}, reason)
            if best is None or _better(scored, best):
                best = scored
        return best


def _better(a: Scored, b: Scored) -> bool:
    key_a: tuple[Any, ...] = (
        -a.score,
        a.candidate.priority,
        a.behavior_key,
        a.candidate.delta.key(),
    )
    key_b: tuple[Any, ...] = (
        -b.score,
        b.candidate.priority,
        b.behavior_key,
        b.candidate.delta.key(),
    )
    return key_a < key_b
