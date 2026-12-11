"""SPEC §8 acceptance test: the whole pipeline from one command, with no LLM keys.

Slow (~1 min). Runs ``scripts/demo.sh`` exactly as a user would, with every LLM key
removed from the environment, using the local replica mode so it also runs where Docker
isn't available (the Docker sandbox has its own test below, skipped without a daemon).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from mirror.replica.sandbox import collect_pairs, docker_available
from mirror.rules import endpoint_to_json

from evaluation.heldout import generate
from evaluation.run_discovery import live_target
from evaluation.tests.test_replica_from_truth import _spec
from evaluation.translate import reference_rules

REPO = Path(__file__).resolve().parents[2]
LLM_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MIRROR_ANTHROPIC_API_KEY")


@pytest.mark.slow
def test_demo_runs_end_to_end_without_llm_keys(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k not in LLM_KEYS}
    done = subprocess.run(
        [str(REPO / "scripts" / "demo.sh"), "--mode", "local_unsandboxed", "--out", str(tmp_path)],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=600, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    assert "LLM API keys: none set; provider: deterministic" in done.stdout
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert [r["target"] for r in summary] == ["calculator", "pricing"]
    for r in summary:
        assert r["confirmed"] > 0 and r["compatibility"]["total"] == 500
        report = (tmp_path / r["target"] / "report.md").read_text()
        assert "not a claim of full replication" in report
    assert (tmp_path / "mirror.db").exists()


@pytest.mark.slow
@pytest.mark.skipif(not docker_available(), reason="Docker daemon not available")
def test_docker_sandbox_serves_the_replica(tmp_path: Path) -> None:
    executable = endpoint_to_json(reference_rules("calculator", 3))
    spec = _spec("calculator", executable)
    path = tmp_path / "spec.json"
    from mirror.jsonutil import dumps

    path.write_text(dumps(spec.model_dump(mode="python")))
    cases = [c.to_json() for c in generate("calculator", 3, n=50)]
    with live_target("calculator", 3) as url:
        pairs = collect_pairs(path, cases, url, "docker")
    assert len(pairs) == 50
    assert all(p["replica"]["status"] is not None for p in pairs)
    assert all(p["target"]["status"] is not None for p in pairs)
