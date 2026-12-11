from __future__ import annotations

from decimal import Decimal

import pytest
from mirror.client.models import Exchange, ResponseData
from mirror.errors import StorageError
from mirror.storage import Repository
from mirror.storage.models import Hypothesis


def _exchange(body: object, status: int = 200) -> Exchange:
    return Exchange(
        request={"method": "POST", "path": "/x", "json": {"a": Decimal("0.10")}},
        response=ResponseData(status, {"content-type": "application/json"}, body, True, ""),
        duration_ms=1.5,
    )


def _run(repo: Repository) -> str:
    return repo.create_run(
        target="calc", base_url="http://t", provider="deterministic", strategy="mirror_ig", seed=1
    ).id


def test_decimals_survive_the_database_exactly(repo: Repository) -> None:
    run_id = _run(repo)
    exp = repo.plan_experiment(
        run_id, {"method": "POST", "path": "/x", "json": {"a": Decimal("0.10")}}
    )
    repo.record_observation(exp.id, _exchange({"result": Decimal("9.000")}), target="calc")
    obs = repo.observations(run_id)[0]
    assert str(obs.body["result"]) == "9.000"
    assert str(obs.request["json"]["a"]) == "0.10"
    assert str(repo.experiments(run_id)[0].request["json"]["a"]) == "0.10"


def test_seq_is_contiguous_and_per_run(repo: Repository) -> None:
    r1, r2 = _run(repo), _run(repo)
    seqs = [repo.plan_experiment(r1, {"method": "GET", "path": "/"}).seq for _ in range(3)]
    assert seqs == [1, 2, 3]
    assert repo.plan_experiment(r2, {"method": "GET", "path": "/"}).seq == 1


def test_record_observation_is_once_only(repo: Repository) -> None:
    run_id = _run(repo)
    exp = repo.plan_experiment(run_id, {"method": "GET", "path": "/"})
    repo.record_observation(exp.id, _exchange({}), target="calc")
    with pytest.raises(StorageError):
        repo.record_observation(exp.id, _exchange({}), target="calc")
    assert repo.count_observations(run_id) == 1
    assert repo.pending_experiments(run_id) == []


def test_observation_copies_experiment_metadata(repo: Repository) -> None:
    run_id = _run(repo)
    exp = repo.plan_experiment(
        run_id,
        {"method": "GET", "path": "/"},
        behavior_key="POST /x::range::a",
        hypothesis_ids=["h1", "h2"],
        predictions={"h1": {"status": 200}},
        reason="boundary",
        score=0.9,
    )
    obs = repo.record_observation(exp.id, _exchange({}), target="calc", surprising=True)
    assert obs.behavior_key == "POST /x::range::a"
    assert obs.hypothesis_ids == ["h1", "h2"] and obs.surprising
    assert [o.id for o in repo.observations(run_id, "POST /x::range::a")] == [obs.id]


def test_hypothesis_update_and_guard(repo: Repository) -> None:
    run_id = _run(repo)
    hyp = repo.add_hypothesis(
        Hypothesis(run_id=run_id, behavior_key="k", rule={"kind": "x"}, source="deterministic")
    )
    repo.update_hypothesis(hyp.id, status="refuted", contradicting_observation_ids=["o1"])
    stored = repo.hypotheses(run_id, "k")[0]
    assert stored.status == "refuted" and stored.contradicting_observation_ids == ["o1"]
    with pytest.raises(StorageError):
        repo.update_hypothesis(hyp.id, rule={"kind": "y"})  # rules are immutable


def test_decisions_and_specs_are_versioned(repo: Repository) -> None:
    run_id = _run(repo)
    repo.add_decision(run_id, "start", "user request")
    repo.add_decision(run_id, "stop", "budget")
    assert [d.seq for d in repo.decisions(run_id)] == [1, 2]
    assert repo.save_spec(run_id, {"v": 1}).version == 1
    assert repo.save_spec(run_id, {"v": 2}).version == 2


def test_unknown_run(repo: Repository) -> None:
    with pytest.raises(StorageError):
        repo.get_run("nope")
