"""Selector protocol and the scorer that lets a selector choose instead."""

from __future__ import annotations

from typing import Protocol

from mirror.experiment.scoring import Scored
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import Delta
from mirror.hypotheses.families.base import Candidate
from mirror.hypotheses.lifecycle import BehaviorState


class Selector(Protocol):
    name: str

    def next(self, ctx: DiscoveryContext) -> tuple[Delta, str] | None:
        """The next change to the seed example and a reason, or ``None`` when the
        strategy has nothing more to try. ``ctx`` holds every observation so far."""
        ...


class NullScorer:
    """Scores nothing, so the driver's own selection never fires. Inference still runs."""

    name = "none"

    def best(
        self,
        states: list[BehaviorState],
        ctx: DiscoveryContext,
        candidates: dict[str, list[Candidate]],
    ) -> Scored | None:
        return None
