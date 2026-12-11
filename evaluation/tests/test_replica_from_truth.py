"""The replica + differential-testing machinery, independent of discovery.

A spec built from the *true* rules (``evaluation.translate``) must agree with the live
target on the whole held-out set, over real HTTP, through the replica process. If it
doesn't, the fault is in the replica, the wire encoding or the comparator, not in what
discovery learned. The mutation test checks the comparison can fail, and that the
failure is attributed to the right rule family.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mirror.difftest.engine import judge
from mirror.difftest.report import summarize
from mirror.jsonutil import dumps
from mirror.replica.sandbox import collect_pairs
from mirror.rules import endpoint_to_json
from mirror.spec.model import Spec, SpecEndpoint

from evaluation.heldout import generate
from evaluation.run_discovery import live_target
from evaluation.translate import reference_rules

SEED = 3


def _spec(target: str, executable: Any) -> Spec:
    outputs = {k: "formula" for k in executable["response"]["body"]}
    endpoint = SpecEndpoint(
        method=executable["method"],
        path=executable["path"],
        executable=executable,
        rules=(),
        outputs=outputs,
    )
    return Spec(target=target, run_id="reference", endpoints=(endpoint,))


def _run(target: str, executable: Any, tmp_path: Path) -> Any:
    spec = _spec(target, executable)
    path = tmp_path / "spec.json"
    path.write_text(dumps(spec.model_dump(mode="python")))
    cases = [c.to_json() for c in generate(target, SEED)]
    with live_target(target, SEED) as url:
        pairs = collect_pairs(path, cases, url, "local_unsandboxed")
    return judge(pairs, spec.endpoints[0])


def _swap_rounding(node: Any) -> Any:
    if isinstance(node, dict):
        if node.get("kind") == "rounding":
            mode = "half_up" if node["mode"] != "half_up" else "half_even"
            return {**node, "mode": mode}
        return {k: _swap_rounding(v) for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return [_swap_rounding(v) for v in node]
    return node


@pytest.mark.parametrize("target", ["calculator", "pricing"])
def test_replica_of_the_true_rules_matches_the_target(target: str, tmp_path: Path) -> None:
    judged = _run(target, endpoint_to_json(reference_rules(target, SEED)), tmp_path)
    bad = [(j.request, [m.to_json() for m in j.mismatches]) for j in judged if not j.match]
    assert len(judged) == 500 and bad == []


def test_a_wrong_rule_is_caught_and_attributed(tmp_path: Path) -> None:
    executable = _swap_rounding(endpoint_to_json(reference_rules("calculator", SEED)))
    compat = summarize(_run("calculator", executable, tmp_path))
    assert compat.matched < compat.total
    assert set(compat.by_category) == {"numeric"}
    assert set(compat.by_family) == {"formula"}
