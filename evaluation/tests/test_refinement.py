"""The refinement loop stops on each condition, logs why, and resumes (live targets).

The LLM path uses a stand-in client that replays SDK-shaped responses: no API key is
needed, and nothing leaves the machine.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message
from mirror.client import BlackBoxClient, Redactor
from mirror.experiment.scoring import InfoGainScorer
from mirror.hypotheses.families import default_families
from mirror.loop import budget as stops
from mirror.loop.budget import Budgets, Prices, TokenLedger
from mirror.loop.executor import ExperimentExecutor
from mirror.loop.refine import Refinement, RefinementResult
from mirror.reasoning import DeterministicProvider
from mirror.reasoning.anthropic import AnthropicProvider
from mirror.storage import Repository, make_engine
from mirror.surface import load_surface

from evaluation.run_discovery import live_target

REPO = Path(__file__).resolve().parents[2]
SEED = 3


class _Replay:
    def __init__(self, response: Message) -> None:
        self.response, self.calls = response, 0

    def create(self, **_: Any) -> Message:
        self.calls += 1
        return self.response


class ReplayClient:
    def __init__(self, response: Message) -> None:
        self.messages = _Replay(response)


def _coupon_default_message() -> Message:
    rules = [
        {"kind": "default", "field": "coupon", "value": "SAVE10"},
        {"kind": "default", "field": "coupon", "value": None, "applies_to_null": True},
        {"kind": "not_a_rule"},
    ]
    return Message.model_validate(
        {
            "id": "msg_replay",
            "type": "message",
            "role": "assistant",
            "model": "test-model",
            "content": [
                {"type": "tool_use", "id": "t1", "name": "propose_rules",
                 "input": {"rules": rules}}
            ],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "usage": {"input_tokens": 900, "output_tokens": 120},
        }
    )  # fmt: skip


def _refine(
    target: str,
    db: Path,
    budgets: Budgets,
    *,
    llm: tuple[ReplayClient, int] | None = None,
) -> tuple[RefinementResult, Repository, str]:
    repo = Repository(make_engine(db))
    runs = repo.list_runs()
    endpoint = load_surface(REPO / "surfaces" / f"{target}.json").endpoints[0]
    with live_target(target, SEED) as url:
        run_id = runs[0].id if runs else repo.create_run(
            target=target, base_url=url, provider="deterministic", strategy="mirror_ig",
            seed=SEED,
        ).id  # fmt: skip
        families = default_families()
        assistant = ledger = None
        if llm is not None:
            client, limit = llm
            ledger = TokenLedger(repo, run_id, limit, Prices(Decimal(3), Decimal(15)))
            assistant = AnthropicProvider(client, "test-model", ledger, max_output_tokens=500)
        with BlackBoxClient(url, Redactor(set(), set())) as http:
            result = Refinement(
                repo, ExperimentExecutor(repo, http, target), endpoint, run_id,
                DeterministicProvider(families), InfoGainScorer(), families, budgets,
                target=target, seed=SEED, assistant=assistant, ledger=ledger,
            ).run()  # fmt: skip
    return result, repo, run_id


def _kinds(repo: Repository, run_id: str) -> list[str]:
    return [d.kind for d in repo.decisions(run_id)]


def test_stops_exactly_at_the_experiment_budget(tmp_path: Path) -> None:
    budgets = Budgets(experiments=120, experiments_per_iteration=50, validation_size=20)
    result, repo, run_id = _refine("calculator", tmp_path / "a.db", budgets)
    assert result.stop_reason == stops.STOP_EXPERIMENTS
    assert repo.count_observations(run_id) == 120
    assert [it.experiments for it in result.iterations] == [71, 120]  # 51 + 20 validation
    validation = [o for o in repo.observations(run_id) if o.category == "validation"]
    assert len(validation) == 20
    assert _kinds(repo, run_id)[-1] == "stopped"


def test_stops_at_max_iterations_and_resumes_where_it_left_off(tmp_path: Path) -> None:
    db = tmp_path / "b.db"
    first, repo, run_id = _refine("calculator", db, Budgets(max_iterations=2))
    assert first.stop_reason == stops.STOP_ITERATIONS and len(first.iterations) == 2
    used = repo.count_observations(run_id)
    second, repo, _ = _refine("calculator", db, Budgets(max_iterations=3))
    assert second.stop_reason == stops.STOP_ITERATIONS
    assert [it.iteration for it in second.iterations] == [3]  # continues, doesn't restart
    validation = [o for o in repo.observations(run_id) if o.category == "validation"]
    assert len(validation) == 40  # the validation set is reused, not re-sent
    assert repo.count_observations(run_id) == used + 50
    assert "refinement_resumed" in _kinds(repo, run_id)


def test_stops_when_validation_agreement_reaches_the_target(tmp_path: Path) -> None:
    budgets = Budgets(target_compatibility=0.2)
    result, _, _ = _refine("calculator", tmp_path / "c.db", budgets)
    assert result.stop_reason == stops.STOP_COMPATIBILITY
    last = result.iterations[-1].validation
    assert last is not None and last["score"] >= 0.2
    assert len(result.iterations) == 1


@pytest.mark.slow
def test_stops_when_nothing_scores_above_epsilon(tmp_path: Path) -> None:
    result, repo, run_id = _refine("calculator", tmp_path / "d.db", Budgets())
    assert result.stop_reason == stops.STOP_NOTHING_TO_LEARN
    assert result.iterations[-1].validation["score"] == 1.0  # type: ignore[index]
    assert repo.count_observations(run_id) < Budgets().experiments


@pytest.mark.slow
def test_llm_proposals_are_checked_like_any_hypothesis(tmp_path: Path) -> None:
    client = ReplayClient(_coupon_default_message())
    result, repo, run_id = _refine("pricing", tmp_path / "e.db", Budgets(), llm=(client, 1_000_000))
    # Asked once: only after the deterministic search stalled, only about the behavior
    # the spec couldn't explain, and not again while its evidence is unchanged.
    assert client.messages.calls == 1
    (asked,) = [d for d in repo.decisions(run_id) if d.kind == "assistant_proposals"]
    assert asked.data is not None and asked.data["behavior"] == "POST /quote::default::coupon"
    assert len(asked.data["admitted"]) == 2 and len(asked.data["rejected"]) == 1  # not_a_rule
    # Admitted proposals are stored with their source and judged by the deterministic
    # checker like any hypothesis: here the observations refute both.
    llm_hyps = [h for h in repo.hypotheses(run_id) if h.source == "llm:anthropic"]
    assert len(llm_hyps) == 2
    assert all(h.status == "refuted" and h.contradicting_observation_ids for h in llm_hyps)
    # New hypotheses re-open discovery for another iteration before the loop stops.
    kinds = _kinds(repo, run_id)
    assert "iteration_started" in kinds[kinds.index("assistant_proposals") :]
    assert result.stop_reason == stops.STOP_NOTHING_TO_LEARN
    calls = repo.llm_calls(run_id)
    assert len(calls) == client.messages.calls
    assert all(c.input_tokens > 0 and c.estimated_cost_usd > 0 for c in calls)


@pytest.mark.slow
def test_stops_when_the_token_budget_runs_out(tmp_path: Path) -> None:
    client = ReplayClient(_coupon_default_message())
    result, repo, run_id = _refine("pricing", tmp_path / "f.db", Budgets(), llm=(client, 100))
    assert result.stop_reason == stops.STOP_TOKENS
    assert client.messages.calls == 0  # refused before sending
    assert repo.llm_calls(run_id) == []
    assert "llm_disabled" in _kinds(repo, run_id)
