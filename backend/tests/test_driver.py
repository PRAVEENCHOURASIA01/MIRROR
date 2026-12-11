"""Discovery driver against a real target process (reached only over HTTP)."""

from __future__ import annotations

from pathlib import Path

import pytest
from mirror.client import BlackBoxClient, Redactor
from mirror.experiment.scoring import HeuristicScorer, InfoGainScorer, Scorer
from mirror.hypotheses.families import default_families
from mirror.jsonutil import canonical
from mirror.loop.driver import Discovery, DiscoveryConfig, DiscoveryReport
from mirror.loop.executor import ExperimentExecutor
from mirror.reasoning import DeterministicProvider
from mirror.storage import Repository, make_engine
from mirror.surface import load_surface

REPO = Path(__file__).resolve().parents[2]
ENDPOINT = load_surface(REPO / "surfaces" / "calculator.json").endpoints[0]


def _run(repo: Repository, run_id: str, url: str, budget: int, scorer: Scorer) -> DiscoveryReport:
    families = default_families()
    with BlackBoxClient(url, Redactor(set(), set())) as client:
        return Discovery(
            repo,
            ExperimentExecutor(repo, client, "calculator"),
            ENDPOINT,
            run_id,
            DeterministicProvider(families),
            scorer,
            families,
            DiscoveryConfig(budget=budget),
        ).run()


def test_discovery_resumes_from_the_database(tmp_path: Path, live_calculator: str) -> None:
    db = tmp_path / "run.db"
    repo = Repository(make_engine(db))
    run_id = repo.create_run(
        target="calculator",
        base_url=live_calculator,
        provider="deterministic",
        strategy="mirror_ig",
        seed=3,
    ).id
    first = _run(repo, run_id, live_calculator, 40, InfoGainScorer())
    assert first.experiments == 40 and first.stop_reason == "experiment budget exhausted"

    # A fresh process: new engine, new driver, same DB.
    repo2 = Repository(make_engine(db))
    second = _run(repo2, run_id, live_calculator, 90, InfoGainScorer())
    assert second.experiments == 90
    experiments = repo2.experiments(run_id)
    assert [e.seq for e in experiments] == list(range(1, 91))
    requests = [canonical(e.request) for e in experiments]
    assert len(set(requests)) == len(requests), "resume must not repeat experiments"
    assert all(e.reason for e in experiments)
    assert repo2.hypotheses(run_id), "hypotheses are persisted for the dashboard"


def test_experiments_record_why_they_were_chosen(tmp_path: Path, live_calculator: str) -> None:
    repo = Repository(make_engine(tmp_path / "r.db"))
    run_id = repo.create_run(
        target="calculator",
        base_url=live_calculator,
        provider="deterministic",
        strategy="mirror_ig",
        seed=3,
    ).id
    _run(repo, run_id, live_calculator, 15, InfoGainScorer())
    chosen = [e for e in repo.experiments(run_id) if e.behavior_key != "baseline"]
    assert chosen and all(e.scorer == "info_gain" and "IG" in (e.reason or "") for e in chosen)
    assert all(e.predictions and e.hypothesis_ids for e in chosen)


def test_heuristic_scorer_runs_end_to_end(tmp_path: Path, live_calculator: str) -> None:
    repo = Repository(make_engine(tmp_path / "r.db"))
    run_id = repo.create_run(
        target="calculator",
        base_url=live_calculator,
        provider="deterministic",
        strategy="mirror_heuristic",
        seed=3,
    ).id
    report = _run(repo, run_id, live_calculator, 60, HeuristicScorer())
    assert report.experiments == 60
    statuses = {b.key.split("::")[1]: b.status for b in report.behaviors}
    assert statuses["required"] in ("confirmed", "inferred")


@pytest.mark.slow
def test_resume_regrows_computation_behaviors(tmp_path: Path, live_calculator: str) -> None:
    """Computation behaviors are created from observations, so an interrupted run that
    resumes mid-computation must reach the same rules as an uninterrupted one."""

    def new_run(repo: Repository) -> str:
        return repo.create_run(
            target="calculator",
            base_url=live_calculator,
            provider="deterministic",
            strategy="mirror_ig",
            seed=3,
        ).id

    whole_repo = Repository(make_engine(tmp_path / "whole.db"))
    whole = _run(whole_repo, new_run(whole_repo), live_calculator, 600, InfoGainScorer())
    assert whole.stop_reason == "no experiment scores above epsilon"
    computing = [b for b in whole.behaviors if b.family == "formula"]
    assert computing and all(b.status == "confirmed" for b in computing)

    db = tmp_path / "split.db"
    repo = Repository(make_engine(db))
    run_id = new_run(repo)
    cut = whole.experiments - 15  # inside the computation phase
    assert _run(repo, run_id, live_calculator, cut, InfoGainScorer()).experiments == cut
    resumed = _run(Repository(make_engine(db)), run_id, live_calculator, 600, InfoGainScorer())

    def rules(report: DiscoveryReport) -> dict[str, object]:
        return {b.key: (b.status, canonical(b.rule)) for b in report.behaviors}

    assert resumed.experiments == whole.experiments
    assert rules(resumed) == rules(whole)
