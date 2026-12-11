"""Kill-and-resume: run state must be rebuilt from the database alone."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from mirror.client import BlackBoxClient, Redactor, RequestSpec
from mirror.client.redaction import REDACTED
from mirror.loop.executor import ExperimentExecutor, RunState
from mirror.storage import Repository, make_engine

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]


def _runner(db: Path, url: str, n: int, crash_at: int | None = None) -> int:
    args = [sys.executable, str(HERE / "crash_runner.py"), str(db), url, str(n)]
    if crash_at is not None:
        args.append(str(crash_at))
    env = {**os.environ, "PYTHONPATH": f"{REPO_ROOT / 'backend'}{os.pathsep}{REPO_ROOT}"}
    return subprocess.run(args, env=env, timeout=60, check=False).returncode


def test_crash_between_send_and_record_then_resume(tmp_path: Path, live_calculator: str) -> None:
    db = tmp_path / "run.db"
    assert _runner(db, live_calculator, n=20, crash_at=7) == 9  # really died

    repo = Repository(make_engine(db))
    run_id = repo.list_runs()[0].id
    state = RunState.rebuild(repo, run_id)
    assert state.observations == 6
    assert len(state.pending_experiment_ids) == 1  # experiment 7: sent, never recorded
    assert state.next_seq == 8

    assert _runner(db, live_calculator, n=20) == 0
    experiments = repo.experiments(run_id)
    assert [e.seq for e in experiments] == list(range(1, 21))
    assert all(e.status == "done" for e in experiments)
    assert repo.count_observations(run_id) == 20
    seventh = experiments[6]
    assert seventh.attempts == 2  # sent once before the crash, once on recovery
    obs = {o.experiment_id: o for o in repo.observations(run_id)}
    assert obs[seventh.id].body["result"] == 7  # request 7 was a=6, b=1
    kinds = [d.kind for d in repo.decisions(run_id)]
    assert kinds == ["experiment_resent"]


def test_resume_is_a_noop_on_a_clean_run(tmp_path: Path, live_calculator: str) -> None:
    db = tmp_path / "run.db"
    assert _runner(db, live_calculator, n=5) == 0
    assert _runner(db, live_calculator, n=5) == 0
    repo = Repository(make_engine(db))
    run_id = repo.list_runs()[0].id
    assert repo.count_observations(run_id) == 5 and repo.decisions(run_id) == []


def test_redacted_pending_request_is_abandoned_not_resent(
    tmp_path: Path, live_calculator: str
) -> None:
    repo = Repository(make_engine(tmp_path / "r.db"))
    run_id = repo.create_run(
        target="calculator",
        base_url=live_calculator,
        provider="deterministic",
        strategy="test",
        seed=0,
    ).id
    repo.plan_experiment(
        run_id, {"method": "POST", "path": "/calculate", "json": {"token": REDACTED}}
    )
    client = BlackBoxClient(live_calculator, Redactor(set(), {"token"}))
    assert ExperimentExecutor(repo, client, "calculator").recover(run_id) == []
    assert repo.experiments(run_id)[0].status == "abandoned"
    assert repo.count_observations(run_id) == 0
    assert [d.kind for d in repo.decisions(run_id)] == ["experiment_abandoned"]


def test_execute_records_redacted_request(tmp_path: Path, live_calculator: str) -> None:
    repo = Repository(make_engine(tmp_path / "r.db"))
    run_id = repo.create_run(
        target="calculator",
        base_url=live_calculator,
        provider="deterministic",
        strategy="test",
        seed=0,
    ).id
    client = BlackBoxClient(live_calculator, Redactor({"authorization"}, set()))
    spec = RequestSpec.json(
        "POST",
        "/calculate",
        {"a": 1, "b": 2, "op": "add"},
        headers={"Authorization": "Bearer secret"},
    )
    obs = ExperimentExecutor(repo, client, "calculator").execute(run_id, spec, behavior_key="k")
    assert obs.status == 200 and obs.behavior_key == "k"
    assert obs.request["headers"] == {"Authorization": REDACTED}
    assert "secret" not in str(repo.experiments(run_id)[0].request)
