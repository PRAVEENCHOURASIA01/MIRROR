"""AnthropicProvider: an optional LLM that *proposes* rules (SPEC §3.4, architecture §4.4).

It never decides anything. The loop consults it only for a behavior whose every
deterministic hypothesis was refuted (``mirror.loop.driver``). Every rule it returns is
validated with ``parse_rule``: invalid output is rejected and logged, never repaired.
What survives is stored with source ``llm:anthropic`` and status ``proposed``, and it is
confirmed or refuted by the same deterministic checks as everything else.

- **Model:** from ``MIRROR_ANTHROPIC_MODEL`` only. No model name appears in code.
- **Structured output:** a forced tool call (``tool_choice`` = the one tool) whose input
  is ``{"rules": [...], "rationale": "..."}``. The rule JSON Schema, generated from the
  Pydantic rule union, goes in the system prompt.
- **Prompt caching:** the system prompt (instructions + rule schema) is the stable part
  and carries a ``cache_control`` breakpoint.
- **Bounded context:** the compact ``BehaviorSummary``, with evidence cut to the top K
  observations (``MIRROR_LLM_TOP_K_OBSERVATIONS``). It never sends the run's history.
- **Budget and accounting:** before each call the token ledger must allow the call's
  worst case (input estimated conservatively at 2 characters per token, plus the full
  output allowance). Each call writes an ``llm_calls`` row with purpose, model, tokens,
  estimated cost and latency, including failed calls. An API error is recorded and
  returns no proposals; it never stops the run.

The ``anthropic`` package is an optional dependency (``uv sync --group llm``) and is
imported only when the provider is built from settings.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from mirror.errors import ConfigError, RuleValidationError
from mirror.hypotheses.families.base import BehaviorSummary, EvidenceItem
from mirror.jsonutil import dumps
from mirror.logging import get_logger
from mirror.loop.budget import TokenLedger, Usage
from mirror.reasoning.base import ProposalResult, RejectedProposal
from mirror.rules import parse_rule, rule_json_schema

log = get_logger(__name__)

TOOL_NAME = "propose_rules"
CHARS_PER_TOKEN_FLOOR = 2  # conservative: real text is ~3-4 characters per token

SYSTEM = """\
You help a black-box API analysis tool. It observes an HTTP endpoint only through \
requests and responses, and models one *behavior* at a time (one validation rule for a \
field, or one computed output) as a rule in a small JSON rule language.

You get one behavior: its key, its family, the field, the observations that bear on it \
(each a varied input value and the abstracted outcome: "accept", "reject:<signature>" or \
"value:<output>"), the error templates behind each rejection signature, and known facts. \
Every rule the tool could enumerate for this behavior has already been refuted by these \
observations, so propose rules outside that obvious space.

Call the tool exactly once. Propose up to 5 candidate rules, most plausible first. Each \
rule must be one JSON object that validates against the schema below. Use the error \
templates you were given verbatim for rejections ("${field}" and "${value}" are \
placeholders the evaluator fills in). Your rules are hypotheses: the tool tests each one \
against observations and discards those that fail, so prefer simple, falsifiable rules \
and never invent data you were not shown.

Rule JSON Schema:
"""

TOOL: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": "Return candidate rules for the behavior, as rule-language JSON objects.",
    "input_schema": {
        "type": "object",
        "properties": {
            "rules": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Each item is one rule object that validates against the "
                "rule JSON Schema in the system prompt.",
            },
            "rationale": {"type": "string", "description": "One or two sentences."},
        },
        "required": ["rules"],
    },
}


def select_evidence(items: tuple[EvidenceItem, ...], k: int) -> list[EvidenceItem]:
    """Bound the context to ``k`` observations. Keep the first example of every distinct
    outcome (each rejection signature and computed value class is represented), then
    fill up with the most recent observations, which the scorer chose to sit closest to
    the boundaries still in question. Order is preserved."""
    if len(items) <= k:
        return list(items)
    chosen: list[int] = []
    seen: set[str] = set()
    for i, item in enumerate(items):
        if item.observed not in seen:
            seen.add(item.observed)
            chosen.append(i)
    for i in range(len(items) - 1, -1, -1):
        if len(chosen) >= k:
            break
        if i not in chosen:
            chosen.append(i)
    return [items[i] for i in sorted(chosen[:k])]


def user_message(summary: BehaviorSummary, k: int) -> str:
    evidence = select_evidence(summary.evidence, k)
    payload = {
        "behavior": summary.behavior_key,
        "family": summary.family,
        "field": summary.field,
        "observations": [{"input": e.value, "outcome": e.observed} for e in evidence],
        "observations_omitted": len(summary.evidence) - len(evidence),
        "error_templates": summary.signatures,
        "facts": summary.facts,
    }
    return dumps(payload)


class AnthropicProvider:
    name = "llm:anthropic"

    def __init__(
        self,
        client: Any,  # anthropic.Anthropic, or a recorded-response stand-in in tests
        model: str,
        ledger: TokenLedger,
        *,
        max_output_tokens: int = 4096,
        top_k: int = 40,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        if not model:
            raise ConfigError("MIRROR_ANTHROPIC_MODEL is not set")
        self.client, self.model, self.ledger = client, model, ledger
        self.max_output_tokens, self.top_k, self.clock = max_output_tokens, top_k, clock
        self.system = SYSTEM + json.dumps(rule_json_schema(), separators=(",", ":"))

    # ----------------------------------------------------------------- calls

    def _call(self, purpose: str, user: str, **extra: Any) -> Any | None:
        worst = (len(self.system) + len(user)) // CHARS_PER_TOKEN_FLOOR + self.max_output_tokens
        if not self.ledger.reserve(worst, purpose):
            return None
        started = self.clock()
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_output_tokens,
                system=[
                    {"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}
                ],
                messages=[{"role": "user", "content": user}],
                **extra,
            )
        except Exception as exc:
            self.ledger.record(
                purpose=purpose,
                provider=self.name,
                model=self.model,
                usage=Usage(),
                latency_ms=(self.clock() - started) * 1000,
                ok=False,
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
            log.warning("llm call failed", purpose=purpose, error=type(exc).__name__)
            return None
        u = response.usage
        self.ledger.record(
            purpose=purpose,
            provider=self.name,
            model=self.model,
            usage=Usage(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_write_tokens=u.cache_creation_input_tokens or 0,
                cache_read_tokens=u.cache_read_input_tokens or 0,
            ),
            latency_ms=(self.clock() - started) * 1000,
            ok=True,
        )
        return response

    def propose_hypotheses(self, summary: BehaviorSummary) -> ProposalResult:
        response = self._call(
            "propose_hypotheses",
            user_message(summary, self.top_k),
            tools=[TOOL],
            tool_choice={"type": "tool", "name": TOOL_NAME},
        )
        if response is None:
            return ProposalResult()
        blocks = [b for b in response.content if b.type == "tool_use" and b.name == TOOL_NAME]
        if not blocks:
            return ProposalResult([], [RejectedProposal(None, "no propose_rules tool call")])
        raw_rules = blocks[0].input.get("rules") if isinstance(blocks[0].input, dict) else None
        if not isinstance(raw_rules, list):
            return ProposalResult([], [RejectedProposal(blocks[0].input, "'rules' is not a list")])
        accepted: list[Any] = []
        rejected: list[RejectedProposal] = []
        for raw in raw_rules:
            try:
                accepted.append(parse_rule(raw))
            except RuleValidationError as exc:
                rejected.append(RejectedProposal(raw, str(exc)[:500]))
        return ProposalResult(accepted, rejected)

    def explain_mismatch(self, mismatch: dict[str, Any], relevant_rules: list[Any]) -> str:
        """Plain-language note for reports. Never a source of facts."""
        user = dumps({"mismatch": mismatch, "rules": relevant_rules})
        response = self._call(
            "explain_mismatch",
            "In two sentences, suggest why the replica's response differs from the "
            "target's for this mismatch, given these rules. Say if unsure.\n" + user,
        )
        if response is None:
            return "(no explanation: LLM unavailable or over budget)"
        texts = [b.text for b in response.content if b.type == "text"]
        return " ".join(texts).strip() or "(empty explanation)"


def from_settings(settings: Any, ledger: TokenLedger) -> AnthropicProvider:
    """Build the provider from config. Fails loudly if key or model is missing."""
    if settings.anthropic_api_key is None:
        raise ConfigError("MIRROR_PROVIDER=anthropic needs ANTHROPIC_API_KEY")
    if not settings.anthropic_model:
        raise ConfigError("MIRROR_PROVIDER=anthropic needs MIRROR_ANTHROPIC_MODEL")
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ConfigError("the anthropic package is not installed: uv sync --group llm") from exc
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value())
    return AnthropicProvider(
        client,
        settings.anthropic_model,
        ledger,
        max_output_tokens=settings.llm_max_output_tokens,
        top_k=settings.llm_top_k_observations,
    )
