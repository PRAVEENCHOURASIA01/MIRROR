"""ReasoningProvider protocol (architecture §4.4).

Providers *propose*; they never decide. Every proposed rule goes through
``mirror.rules.parse_rule`` (invalid output is rejected and logged, never repaired) and
then through exactly the same deterministic checks, whatever its source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from mirror.hypotheses.families.base import BehaviorSummary


@dataclass(frozen=True)
class RejectedProposal:
    raw: Any
    error: str


@dataclass(frozen=True)
class ProposalResult:
    accepted: list[Any] = field(default_factory=list)  # validated rule-language objects
    rejected: list[RejectedProposal] = field(default_factory=list)


class ReasoningProvider(Protocol):
    name: str  # recorded as hypothesis source: "deterministic" or "llm:<provider>"

    def propose_hypotheses(self, summary: BehaviorSummary) -> ProposalResult: ...

    def explain_mismatch(self, mismatch: dict[str, Any], relevant_rules: list[Any]) -> str: ...
