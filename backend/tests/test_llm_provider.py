"""AnthropicProvider and the token ledger, against SDK-shaped fixtures (no API key)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from anthropic.types import Message
from mirror.config import Settings
from mirror.errors import ConfigError
from mirror.hypotheses.families.base import BehaviorSummary, EvidenceItem
from mirror.loop.budget import Prices, TokenLedger, Usage
from mirror.reasoning.anthropic import TOOL_NAME, AnthropicProvider, from_settings, select_evidence
from mirror.storage import Repository, make_engine

FIXTURES = Path(__file__).parent / "fixtures" / "llm"
PRICES = Prices(input=Decimal("3"), output=Decimal("15"), cache_read=Decimal("0.3"))


def _message(name: str) -> Message:
    return Message.model_validate(json.loads((FIXTURES / name).read_text()))


class _Messages:
    def __init__(self, responses: list[Any]) -> None:
        self.responses, self.calls = list(responses), []  # type: ignore[var-annotated]

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    """Stands in for ``anthropic.Anthropic``: replays responses, records requests."""

    def __init__(self, *responses: Any) -> None:
        self.messages = _Messages(list(responses))


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    return Repository(make_engine(tmp_path / "t.db"))


def _run(repo: Repository) -> str:
    return repo.create_run(
        target="calculator", base_url="http://x", provider="anthropic", strategy="s", seed=0
    ).id


def _summary(n: int = 3) -> BehaviorSummary:
    items = tuple(
        EvidenceItem(f"o{i}", f"d{i}", i, "accept" if i < n - 1 else "reject:s1") for i in range(n)
    )
    template = {"status": 422, "body": {"error": "out_of_range", "field": "${field}"}}
    return BehaviorSummary("POST /calculate::range_max::a", "range_max", "a", items,
                           {"s1": template}, {})  # fmt: skip


def _provider(repo: Repository, client: FakeClient, limit: int = 100_000) -> AnthropicProvider:
    ledger = TokenLedger(repo, _run(repo), limit, PRICES)
    return AnthropicProvider(client, "test-model", ledger, max_output_tokens=1000, top_k=40)


def test_fixtures_are_valid_sdk_messages() -> None:
    for path in FIXTURES.glob("*.json"):
        assert _message(path.name).type == "message"


def test_valid_rules_are_accepted_and_invalid_ones_rejected_unrepaired(repo: Repository) -> None:
    client = FakeClient(_message("propose_mixed.json"))
    provider = _provider(repo, client)
    result = provider.propose_hypotheses(_summary())
    assert [r.kind for r in result.accepted] == ["range", "range"]
    assert len(result.rejected) == 3
    errors = " ".join(r.error for r in result.rejected)
    assert "regex_match" in errors and "exclusive_max" in errors
    raw = [r.raw for r in result.rejected]
    assert {"kind": "regex_match", "field": "a", "pattern": "^[0-9]+$"} in raw  # verbatim


def test_request_shape_forced_tool_cached_system_bounded_context(repo: Repository) -> None:
    client = FakeClient(_message("propose_mixed.json"))
    provider = _provider(repo, client)
    provider.top_k = 10
    provider.propose_hypotheses(_summary(100))
    (call,) = client.messages.calls
    assert call["model"] == "test-model" and call["max_tokens"] == 1000
    assert call["tool_choice"] == {"type": "tool", "name": TOOL_NAME}
    (system,) = call["system"]
    assert system["cache_control"] == {"type": "ephemeral"}
    assert '"discriminator"' in system["text"] or '"oneOf"' in system["text"]  # rule schema
    sent = json.loads(call["messages"][0]["content"])
    assert len(sent["observations"]) == 10 and sent["observations_omitted"] == 90
    # both outcomes stay represented after bounding
    assert {o["outcome"] for o in sent["observations"]} == {"accept", "reject:s1"}


def test_every_call_is_recorded_with_tokens_cost_and_latency(repo: Repository) -> None:
    ticks = iter([1.0, 1.25, 2.0, 2.5])
    client = FakeClient(_message("propose_mixed.json"), _message("explain.json"))
    provider = _provider(repo, client)
    provider.clock = lambda: next(ticks)
    provider.propose_hypotheses(_summary())
    text = provider.explain_mismatch({"category": "numeric"}, [])
    assert text.startswith("The replica rounds half-even")
    first, second = repo.llm_calls(provider.ledger.run_id)
    assert (first.purpose, first.model, first.ok) == ("propose_hypotheses", "test-model", True)
    assert (first.input_tokens, first.output_tokens) == (812 + 4100, 233)
    assert first.latency_ms == 250.0
    # 812*3 + 233*15 + 4100*3 (cache write defaults to the input price) per million
    assert Decimal(str(first.estimated_cost_usd)) == Decimal("0.018231")
    assert (second.input_tokens, second.output_tokens) == (300 + 4100, 30)
    assert provider.ledger.used == 812 + 233 + 4100 + 300 + 30 + 4100


def test_missing_tool_call_and_api_errors_propose_nothing(repo: Repository) -> None:
    client = FakeClient(_message("propose_no_tool.json"), RuntimeError("overloaded"))
    provider = _provider(repo, client)
    first = provider.propose_hypotheses(_summary())
    assert first.accepted == [] and first.rejected[0].error == "no propose_rules tool call"
    second = provider.propose_hypotheses(_summary())
    assert second.accepted == [] and second.rejected == []
    failed = repo.llm_calls(provider.ledger.run_id)[-1]
    assert not failed.ok and failed.error == "RuntimeError: overloaded"


def test_budget_is_checked_before_the_call(repo: Repository) -> None:
    client = FakeClient(_message("propose_mixed.json"))
    provider = _provider(repo, client, limit=500)  # less than max_output_tokens alone
    assert provider.propose_hypotheses(_summary()).accepted == []
    assert client.messages.calls == []  # never sent
    assert provider.ledger.refused
    (decision,) = [d for d in repo.decisions(provider.ledger.run_id) if d.kind == "llm_disabled"]
    assert "token budget" in decision.reason
    provider.propose_hypotheses(_summary())  # refused again, logged once
    assert sum(d.kind == "llm_disabled" for d in repo.decisions(provider.ledger.run_id)) == 1


def test_ledger_resumes_from_stored_calls_and_unknown_prices_cost_zero(
    repo: Repository,
) -> None:
    run_id = _run(repo)
    ledger = TokenLedger(repo, run_id, 10_000, Prices())
    call = ledger.record(purpose="p", provider="llm:x", model="m", usage=Usage(100, 50),
                         latency_ms=1.0, ok=True)  # fmt: skip
    assert call.estimated_cost_usd == 0.0  # no price configured: unknown, not guessed
    assert TokenLedger(repo, run_id, 10_000, Prices()).used == 150


def test_evidence_selection_keeps_every_outcome() -> None:
    accepts = [EvidenceItem(str(i), str(i), i, "accept") for i in range(50)]
    items = (*accepts, EvidenceItem("r", "r", 99, "reject:z"))
    chosen = select_evidence(items, 5)
    assert len(chosen) == 5 and {c.observed for c in chosen} == {"accept", "reject:z"}
    assert [c.obs_id for c in chosen] == ["0", "47", "48", "49", "r"]


def test_settings_require_key_and_model(repo: Repository) -> None:
    ledger = TokenLedger(repo, _run(repo), 1, Prices())
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY"):
        from_settings(Settings(_env_file=None, anthropic_api_key=None), ledger)  # type: ignore[call-arg]
    with pytest.raises(ConfigError, match="MIRROR_ANTHROPIC_MODEL"):
        from_settings(
            Settings(_env_file=None, ANTHROPIC_API_KEY="k", anthropic_model=None),  # type: ignore[call-arg]
            ledger,
        )
