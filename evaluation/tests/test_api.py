"""Dashboard API against a live target: a run started over HTTP, stopped, resumed, and
every view's endpoint read back."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mirror.api.app import create_app
from mirror.api.runner import RunManager
from mirror.api.targets import TargetConfig, load_targets
from mirror.config import Settings
from mirror.errors import ConfigError
from mirror.jsonutil import loads
from mirror.storage import Repository, make_engine

from evaluation.run_discovery import live_target

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def api(tmp_path: Path) -> Iterator[tuple[TestClient, RunManager]]:
    with live_target("calculator", 3) as url:
        targets = {
            "calculator": TargetConfig(
                name="calculator", base_url=url, surface=Path("surfaces/calculator.json")
            )
        }
        settings = Settings(_env_file=None)  # type: ignore[call-arg]
        repo = Repository(make_engine(tmp_path / "api.db"))
        manager = RunManager(repo, settings, targets, REPO)
        with TestClient(create_app(repo, manager, targets, settings)) as client:
            yield client, manager


def _get(client: TestClient, path: str) -> Any:
    resp = client.get(path)
    assert resp.status_code == 200, resp.text
    return loads(resp.content)


def _wait(client: TestClient, run_id: str, seconds: float = 120) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        run = _get(client, f"/api/runs/{run_id}")
        if run["status"] != "running":
            return run  # type: ignore[no-any-return]
        time.sleep(0.2)
    raise AssertionError("run did not finish")


def test_full_run_through_the_api(api: tuple[TestClient, RunManager]) -> None:
    client, _ = api
    meta = _get(client, "/api/meta")
    assert "mirror_ig" in meta["strategies"] and meta["anthropic_configured"] is False
    (target,) = _get(client, "/api/targets")
    assert target["reachable"] is True

    resp = client.post("/api/runs", json={"target": "calculator", "budget": 120})
    assert resp.status_code == 201
    run_id = loads(resp.content)["id"]
    run = _wait(client, run_id)
    assert run["status"] == "finished" and run["experiments"] == 120
    assert run["stop_reason"] == "experiment budget exhausted" and run["tokens"] == 0

    page = _get(client, f"/api/runs/{run_id}/experiments?limit=50")
    assert [e["seq"] for e in page["items"]] == list(range(1, 51)) and page["next_cursor"] == 50
    rest = _get(client, f"/api/runs/{run_id}/experiments?cursor=50&limit=1000")
    assert rest["items"][0]["seq"] == 51 and rest["next_cursor"] is None
    first = page["items"][0]
    assert first["reason"] == "seed example" and first["request"] == {"a": 6, "b": 3, "op": "add"}
    chosen = page["items"][1]
    assert chosen["behavior_key"] and chosen["score"] is not None and chosen["reason"]
    surprising = _get(client, f"/api/runs/{run_id}/experiments?surprising=true&limit=1000")
    assert all(e["surprising"] for e in surprising["items"])

    groups = _get(client, f"/api/runs/{run_id}/hypotheses")
    assert groups and all("hypotheses" not in g for g in groups)  # summaries only
    assert {s for g in groups for s in g["sources"]} == {"deterministic"}
    assert any(g["counts"].get("confirmed") for g in groups)
    big = max(groups, key=lambda g: g["counts"].get("refuted", 0))
    key = big["behavior_key"]
    params: dict[str, str | int] = {"behavior_key": key, "refuted_limit": 3}
    detail = client.get(f"/api/runs/{run_id}/hypotheses", params=params)
    one = loads(detail.content)
    assert one["behavior_key"] == key and one["counts"] == big["counts"]
    shown = [h for h in one["hypotheses"] if h["status"] in ("refuted", "superseded")]
    assert len(shown) == min(3, big["counts"]["refuted"] + big["counts"].get("superseded", 0))
    assert len(one["hypotheses"]) + one["hidden"] == sum(big["counts"].values())
    params["limit"] = 1
    capped = loads(client.get(f"/api/runs/{run_id}/hypotheses", params=params).content)
    alive = [h for h in capped["hypotheses"] if h["status"] not in ("refuted", "superseded")]
    assert (
        len(alive) == 1
        and len(capped["hypotheses"]) + capped["hidden"] == len(one["hypotheses"]) + one["hidden"]
    )
    refuted = next(h for h in one["hypotheses"] if h["status"] == "refuted")
    assert refuted["contradict"] and all(isinstance(s, int) for s in refuted["contradict"])
    missing = client.get(f"/api/runs/{run_id}/hypotheses", params={"behavior_key": "nope"})
    assert missing.status_code == 404

    kinds = [d["kind"] for d in _get(client, f"/api/runs/{run_id}/decisions")]
    assert kinds[0] == "refinement_started" and kinds[-1] == "stopped"

    tl = _get(client, f"/api/runs/{run_id}/timeline")
    n = len(tl["born"])
    assert n == sum(sum(g["counts"].values()) for g in groups)
    assert all(len(tl[c]) == n for c in ("behavior", "died", "status", "llm"))
    assert tl["max_seq"] == 120 and len(tl["behaviors"]) == len(groups)
    for born, died, status in zip(tl["born"], tl["died"], tl["status"], strict=True):
        assert 0 <= born <= 120
        refuted = tl["statuses"][status] == "refuted"
        assert (died is not None) == refuted
        assert died is None or born <= died <= 120
    confirmed = tl["statuses"].index("confirmed")
    per_key = {b["key"]: 0 for b in tl["behaviors"]}
    for b, s in zip(tl["behavior"], tl["status"], strict=True):
        per_key[tl["behaviors"][b]["key"]] += s == confirmed
    assert per_key == {g["behavior_key"]: g["counts"].get("confirmed", 0) for g in groups}

    spec = _get(client, f"/api/runs/{run_id}/spec")
    assert spec["spec"]["target"] == "calculator" and spec["version"] == spec["versions"]
    assert _get(client, f"/api/specs/{spec['id']}")["run_id"] == run_id
    # The validation difftest ran on an earlier spec version (the final-inference spec
    # has no diff rows yet); find the latest one that has them.
    versions = _get(client, f"/api/runs/{run_id}/specs")
    assert [v["version"] for v in versions] == list(range(1, spec["versions"] + 1))
    assert all(v["confirmed"] + v["inferred"] > 0 for v in versions)
    final = spec["spec"]
    rules = final["endpoints"][0]["rules"]
    last = versions[-1]
    assert last["confirmed"] == sum(r["label"] == "confirmed" for r in rules)
    assert last["unresolved"] == len(final["unresolved"])
    measured = [v for v in versions if v["diff_total"]]
    assert measured, "the loop stores validation diff results"
    d = _get(client, f"/api/specs/{measured[-1]['id']}/diff?group_by=stratum")
    assert (d["total"], d["matched"]) == (measured[-1]["diff_total"], measured[-1]["diff_matched"])
    assert d["test_sets"] == ["validation"]
    assert sum(g["total"] for g in d["groups"]) == d["total"]
    by_cat = _get(client, f"/api/specs/{d['spec_id']}/diff?group_by=category")
    assert sum(g["total"] for g in by_cat["groups"]) == d["total"] - d["matched"]


def test_stop_and_resume(api: tuple[TestClient, RunManager]) -> None:
    client, _ = api
    run_id = loads(client.post("/api/runs", json={"target": "calculator"}).content)["id"]
    deadline = time.monotonic() + 30
    while _get(client, f"/api/runs/{run_id}")["experiments"] < 20:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert client.post(f"/api/runs/{run_id}/stop").status_code == 200
    stopped = _wait(client, run_id)
    assert stopped["status"] == "stopped" and stopped["stop_reason"] == "stopped by the user"
    assert client.post(f"/api/runs/{run_id}/stop").status_code == 409
    used = stopped["experiments"]

    assert client.post(f"/api/runs/{run_id}/resume").status_code == 200
    done = _wait(client, run_id)
    assert done["status"] == "finished" and done["experiments"] > used
    assert done["stop_reason"] == "no experiment scores above epsilon"
    kinds = [d["kind"] for d in _get(client, f"/api/runs/{run_id}/decisions")]
    assert "refinement_resumed" in kinds
    assert client.post(f"/api/runs/{run_id}/resume").status_code == 409  # finished


def test_bad_requests_are_rejected(api: tuple[TestClient, RunManager]) -> None:
    client, _ = api
    assert client.post("/api/runs", json={"target": "nope"}).status_code == 400
    bad = {"target": "calculator", "strategy": "oracle"}
    assert client.post("/api/runs", json=bad).status_code == 400
    llm = {"target": "calculator", "provider": "anthropic"}
    resp = client.post("/api/runs", json=llm)
    assert resp.status_code == 400 and "ANTHROPIC_API_KEY" in resp.text
    assert client.post("/api/runs", json={"target": "calculator", "budget": 5}).status_code == 422
    assert client.get("/api/runs/missing").status_code == 404
    assert client.get("/api/specs/missing/diff").status_code == 404


def test_numbers_reach_the_browser_exactly(tmp_path: Path) -> None:
    from decimal import Decimal

    from mirror.api.app import ExactJSON

    body = bytes(ExactJSON({"price": Decimal("2.50"), "score": 0.1}).body)
    assert json.loads(body, parse_float=Decimal) == {
        "price": Decimal("2.50"),
        "score": Decimal("0.1"),
    }
    assert b"2.50" in body


def test_only_local_targets_are_allowed(tmp_path: Path) -> None:
    cfg = tmp_path / "targets.json"
    cfg.write_text(json.dumps({"targets": [
        {"name": "x", "base_url": "https://api.example.com", "surface": "s.json"}]}))  # fmt: skip
    with pytest.raises(ConfigError, match="only local targets"):
        load_targets(cfg)
    assert {"calculator", "pricing"} <= set(load_targets(REPO / "config" / "targets.json"))


def test_runs_left_running_by_a_restart_are_interrupted(tmp_path: Path) -> None:
    repo = Repository(make_engine(tmp_path / "r.db"))
    run = repo.create_run(
        target="calculator", base_url="http://127.0.0.1:1", provider="deterministic",
        strategy="mirror_ig", seed=0,
    )  # fmt: skip
    repo.set_run_status(run.id, "running")
    RunManager(repo, Settings(_env_file=None), load_targets(REPO / "config/targets.json"), REPO)  # type: ignore[call-arg]
    assert repo.get_run(run.id).status == "interrupted"


def test_doctor_and_explain_endpoints(api: tuple[TestClient, RunManager]) -> None:
    client, _ = api
    doc = _get(client, "/api/targets/calculator/doctor")
    names = {c["name"]: c["status"] for c in doc["checks"]}
    assert doc["ok"] and names["deterministic"] == "ok" and names["seed example accepted"] == "ok"
    assert client.get("/api/targets/nope/doctor").status_code == 404

    run_id = client.post("/api/runs", json={"target": "calculator", "budget": 60}).json()["id"]
    _wait(client, run_id)
    report = _get(client, f"/api/runs/{run_id}/explain")
    spec = _get(client, f"/api/runs/{run_id}/spec")["spec"]
    assert report["spec_version"] == _get(client, f"/api/runs/{run_id}/spec")["version"]
    assert {u["behavior_key"] for u in report["unresolved"]} <= {
        u["behavior_key"] for u in spec["unresolved"]
    }
    assert all(u["limit"] for u in report["unresolved"])
