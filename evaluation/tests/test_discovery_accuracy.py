"""End-to-end discovery (validation and computation rules) vs ground truth on real
target processes.

Slow (~10-30 s per target): run with ``make test-slow``. The multi-seed numbers come from
``python -m evaluation.run_discovery`` and are written to evaluation/results/.
"""

from __future__ import annotations

import pytest

from evaluation.run_discovery import run_one


@pytest.mark.slow
@pytest.mark.parametrize("target", ["calculator", "pricing"])
def test_discovery_matches_ground_truth(target: str) -> None:
    result = run_one(target, seed=3, budget=500, scorer_name="info_gain")
    bad = [v for v in result["verdicts"] if v["verdict"] in ("wrong", "missed")]
    assert bad == [], bad
