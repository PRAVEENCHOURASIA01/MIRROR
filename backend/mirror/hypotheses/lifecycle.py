"""Hypothesis lifecycle: check against observations, refute, confirm.

Status rules (deterministic code only; a hypothesis's source never matters):

- ``refuted``: at least one contradicting observation. Kept for history.
- ``consistent``: no contradictions, at least one supporting observation.
- ``proposed``: no evidence either way yet.
- ``confirmed``: see :func:`confirmation`.

**Confirmation criterion** (one behavior B, survivors S = alive hypotheses):

1. *Competitor elimination.* No untested candidate input from B's generators makes two
   survivors predict different outcomes. Confirmation is therefore relative to B's
   candidate pool and resolution: "confirmed at resolution r against pool P".
2. *Best explanation.* Survivors are grouped by the error signature they claim; the group
   with the most supporting observations wins. Survivors left in that group are
   observationally equivalent on everything tested; the family's ``representative`` picks
   one (e.g. the nicest bound, the rule claiming the fewest kinds).
3. *Support.* The representative has at least ``family.min_support`` supporting
   observations.
4. *Boundary evidence* (``family.boundary_ok``): e.g. a range bound must be bracketed by
   observations no more than the resolution apart.

If no hypothesis survives and the provider proposes nothing new, B is ``unresolved``:
the truth is outside the hypothesis space, and we say so instead of guessing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from mirror.behaviors.model import Behavior
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import Verdict, is_unbound, match
from mirror.hypotheses.families.base import Candidate, Family, Hyp, error_of, make_hyp


@dataclass
class BehaviorState:
    behavior: Behavior
    family: Family
    hyps: dict[str, Hyp] = field(default_factory=dict)
    status: str = "open"  # open | confirmed | unresolved
    confirmed_id: str | None = None
    note: str = ""
    epoch: Any = None  # the family's observation_epoch at the last check
    # Cached survivors. Liveness only changes in ``absorb`` and ``check`` (and when the
    # driver clears ``hyps``), which call ``touch``; refuted hypotheses are kept so a
    # re-proposal stays a no-op, which makes the full scan expensive for big spaces.
    _alive: list[Hyp] | None = field(default=None, repr=False)

    def touch(self) -> None:
        self._alive = None

    def survivors(self) -> list[Hyp]:
        if self._alive is None:
            self._alive = [h for h in self.hyps.values() if h.alive]
        return list(self._alive)


def absorb(state: BehaviorState, rules: Iterable[object], run_id: str, source: str) -> None:
    """Add newly proposed rules as hypotheses (ids are deterministic, so re-proposals are
    no-ops). Once any proposal carries a real error signature, hypotheses still using the
    unbound placeholder are retired as superseded: they would otherwise "disagree" with
    their bound twins forever on nothing but the placeholder."""
    state.touch()
    proposed = []
    for rule in rules:
        hyp = make_hyp(run_id, state.behavior, rule, source)
        proposed.append(hyp)
        state.hyps.setdefault(hyp.id, hyp)
    if any(error_of(h.rule) is not None and not is_unbound(error_of(h.rule)) for h in proposed):
        for hyp in state.hyps.values():
            if is_unbound(error_of(hyp.rule)) and not hyp.superseded:
                hyp.superseded, hyp.dirty = True, True


def predicted(
    state: BehaviorState, ctx: DiscoveryContext, hyp: Hyp, candidate_delta: object
) -> str:
    from mirror.hypotheses.core import Delta

    assert isinstance(candidate_delta, Delta)
    key = candidate_delta.key()
    if key not in hyp.preds:
        hyp.preds[key] = state.family.predict(ctx, state.behavior, hyp, candidate_delta)
    return hyp.preds[key]


def check(state: BehaviorState, ctx: DiscoveryContext) -> None:
    """Apply every not-yet-checked evidence observation to every hypothesis."""
    state.touch()
    epoch = state.family.observation_epoch(ctx, state.behavior)
    if epoch != state.epoch:
        # Earlier observations may now read differently: recompute every verdict.
        state.epoch = epoch
        for hyp in state.hyps.values():
            if hyp.sig is not None and hyp.sig not in ctx.signatures and not hyp.superseded:
                hyp.superseded = True  # its error signature was revised away
            hyp.checked.clear()
            hyp.support.clear()
            hyp.contradict.clear()
            hyp.dirty = True
    evidence = state.family.evidence(ctx, state.behavior)
    observed: dict[str, str] = {}
    for hyp in state.hyps.values():
        if hyp.superseded or (hyp.contradict and hyp.status == "refuted"):
            continue  # refuted stays refuted until an epoch change clears the verdicts
        for obs in evidence:
            if obs.id in hyp.checked:
                continue
            hyp.checked.add(obs.id)
            if obs.id not in observed:
                observed[obs.id] = state.family.observe(ctx, state.behavior, obs)
            verdict = match(
                predicted(state, ctx, hyp, obs.delta), observed[obs.id], state.family.claimed(hyp)
            )
            if verdict is Verdict.SUPPORT:
                hyp.support.append(obs.id)
                hyp.dirty = True
            elif verdict is Verdict.CONTRADICT:
                hyp.contradict.append(obs.id)
                hyp.dirty = True
        new_status = "refuted" if hyp.contradict else ("consistent" if hyp.support else "proposed")
        if hyp.status == "confirmed" and new_status == "consistent":
            new_status = "confirmed"
        if new_status != hyp.status:
            hyp.status = new_status
            hyp.dirty = True


def distinguishing(
    state: BehaviorState, ctx: DiscoveryContext, candidates: Iterable[Candidate]
) -> bool:
    survivors = state.survivors()
    for cand in candidates:
        if len({predicted(state, ctx, h, cand.delta) for h in survivors}) > 1:
            return True
    return False


def best_group(
    survivors: list[Hyp], priority: Callable[[list[Hyp]], int] = lambda g: 0
) -> list[Hyp]:
    groups: dict[str, list[Hyp]] = {}
    for h in survivors:
        groups.setdefault(h.sig or "", []).append(h)
    return max(
        groups.values(),
        key=lambda g: (
            priority(g),
            max(len(h.support) for h in g),
            -min(h.complexity for h in g),
            g[0].sig or "",
        ),
    )


def group_priority(state: BehaviorState, ctx: DiscoveryContext) -> Callable[[list[Hyp]], int]:
    return lambda group: state.family.group_priority(ctx, state.behavior, group)


def confirmation(state: BehaviorState, ctx: DiscoveryContext, candidates: list[Candidate]) -> None:
    survivors = state.survivors()
    previous = state.confirmed_id
    if any(c.fixed_score is not None for c in candidates):
        # Parameters are still being measured; hypotheses come after.
        state.status, state.confirmed_id = "open", None
        state.note = "measurements pending"
    elif not survivors:
        state.status, state.confirmed_id = "unresolved", None
        state.note = "every proposed hypothesis was refuted"
    elif distinguishing(state, ctx, candidates):
        state.status, state.confirmed_id = "open", None
        state.note = "untested candidates still distinguish survivors"
    else:
        rep = state.family.representative(best_group(survivors, group_priority(state, ctx)))
        if len(rep.support) < state.family.min_support:
            state.status, state.confirmed_id = "open", None
            state.note = (
                f"representative has {len(rep.support)} < "
                f"{state.family.min_support} supporting observations"
            )
        elif not state.family.boundary_ok(ctx, state.behavior, rep):
            state.status, state.confirmed_id = "open", None
            state.note = state.family.boundary_note(rep)
        else:
            state.status, state.confirmed_id = "confirmed", rep.id
            state.note = (
                f"{len(survivors)} survivor(s); representative chosen from equivalence class"
            )
    for h in state.hyps.values():
        want = "confirmed" if h.id == state.confirmed_id else None
        if want and h.status != "confirmed":
            h.status, h.dirty = "confirmed", True
        elif h.status == "confirmed" and h.id != state.confirmed_id:
            h.status, h.dirty = ("consistent" if h.support else "proposed"), True
    _ = previous
