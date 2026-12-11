"""DeterministicProvider: enumerates each family's finite hypothesis space from evidence."""

from __future__ import annotations

from typing import Any

from mirror.errors import RuleValidationError
from mirror.hypotheses.families.base import BehaviorSummary, Family
from mirror.reasoning.base import ProposalResult, RejectedProposal
from mirror.rules import parse_rule, rule_to_json


class DeterministicProvider:
    name = "deterministic"

    def __init__(self, families: dict[str, Family]) -> None:
        self._families = families

    def propose_hypotheses(self, summary: BehaviorSummary) -> ProposalResult:
        accepted: list[Any] = []
        rejected: list[RejectedProposal] = []
        for rule in self._families[summary.family].propose(summary):
            raw = rule_to_json(rule)
            try:
                accepted.append(parse_rule(raw))  # same gate as any other provider
            except RuleValidationError as exc:
                rejected.append(RejectedProposal(raw, str(exc)))
        return ProposalResult(accepted, rejected)

    def explain_mismatch(self, mismatch: dict[str, Any], relevant_rules: list[Any]) -> str:
        kinds = ", ".join(sorted({getattr(r, "kind", "?") for r in relevant_rules})) or "none"
        return f"mismatch in {mismatch.get('category', 'unknown')}; rules involved: {kinds}"
