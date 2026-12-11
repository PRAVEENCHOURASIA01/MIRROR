"""Experiment-selection strategies (architecture §4.1, decision P4).

Every strategy runs inside the same refinement loop, with the same hypothesis families,
checker, spec builder and replica. They differ **only in which request is sent next**:

- ``random``: a random change to one or two fields of the seed example, with values
  drawn within each field's nominal type (numbers, strings), or the field left out.
- ``boundary``: classic boundary-value analysis per field (fixed edge values, type
  variants, generic words), then binary search between adjacent probes that got
  different statuses. No hypotheses, no scoring.
- ``mirror_heuristic``: MIRROR's candidates, ranked by the heuristic scorer.
- ``mirror_ig``: MIRROR's candidates, ranked by expected information gain.

The two baselines use a ``Selector``. The discovery driver then runs its usual inference
round on every step but ignores its own choice (``NullScorer``), and sends the selector's
request instead. They see the same generic vocabulary as MIRROR's lookup family, but none
of MIRROR's adaptive candidates (tokens mined from responses, solved threshold probes,
measurement probes). That adaptivity is exactly what the benchmark measures.
"""

from __future__ import annotations

from typing import Any

from mirror.experiment.scoring import HeuristicScorer, InfoGainScorer, Scorer
from mirror.strategies.base import NullScorer, Selector
from mirror.strategies.boundary import BoundarySelector
from mirror.strategies.random import RandomSelector
from mirror.surface import EndpointSurface

STRATEGIES = ("random", "boundary", "mirror_heuristic", "mirror_ig")


def make_strategy(
    name: str, endpoint: EndpointSurface, seed: int
) -> tuple[Scorer, Selector | None]:
    if name == "mirror_ig":
        return InfoGainScorer(), None
    if name == "mirror_heuristic":
        return HeuristicScorer(), None
    if name == "random":
        return NullScorer(), RandomSelector(endpoint, seed)
    if name == "boundary":
        return NullScorer(), BoundarySelector(endpoint)
    raise ValueError(f"unknown strategy {name!r}; choose from {', '.join(STRATEGIES)}")


__all__: list[Any] = [
    "STRATEGIES",
    "BoundarySelector",
    "NullScorer",
    "RandomSelector",
    "Selector",
    "make_strategy",
]
