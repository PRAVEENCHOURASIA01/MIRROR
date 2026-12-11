"""Budgets, stopping conditions and the LLM token ledger (SPEC §5 "Refinement loop").

The loop stops at the first of: the experiment budget, the token budget, the target
compatibility score on MIRROR's own validation set, no candidate scoring above ε, or the
maximum number of iterations. Each stop is a logged decision with its reason.

Tokens are accounted *before* a call: ``TokenLedger.reserve`` refuses a call that could
take the run past its budget, counting the call's full ``max_tokens`` output allowance
plus its (estimated) input. Afterwards ``record`` stores the real usage in ``llm_calls``.
So a run never exceeds its token budget, at the price of stopping a little early.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from mirror.config import Settings
from mirror.logging import get_logger
from mirror.storage import Repository
from mirror.storage.models import LLMCall

log = get_logger(__name__)
_MTOK = Decimal(1_000_000)

# Stop reasons, as stored in the decision log.
STOP_EXPERIMENTS = "experiment budget exhausted"
STOP_TOKENS = "token budget exhausted"
STOP_COMPATIBILITY = "target compatibility reached on the validation set"
STOP_NOTHING_TO_LEARN = "no experiment scores above epsilon"
STOP_ITERATIONS = "maximum iterations reached"
STOP_NO_BASELINE = "seed example unusable"
STOP_CANCELLED = "stopped by the user"  # driver.CANCELLED
STOP_STRATEGY_DONE = "selection strategy has nothing more to try"  # driver.STRATEGY_DONE


@dataclass(frozen=True)
class Budgets:
    experiments: int = 500  # target requests in total: experiments + validation inputs
    tokens: int = 200_000  # LLM input + output tokens per run (0 = no LLM calls)
    max_iterations: int = 20
    experiments_per_iteration: int = 50
    validation_size: int = 40  # MIRROR-generated validation inputs (counted in experiments)
    target_compatibility: float | None = None  # stop when validation agreement ≥ this

    @classmethod
    def from_settings(cls, s: Settings) -> Budgets:
        return cls(
            experiments=s.budget_experiments,
            tokens=s.budget_tokens,
            max_iterations=s.max_iterations,
            experiments_per_iteration=s.experiments_per_iteration,
            validation_size=s.validation_size,
            target_compatibility=s.target_compatibility,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "experiments": self.experiments,
            "tokens": self.tokens,
            "max_iterations": self.max_iterations,
            "experiments_per_iteration": self.experiments_per_iteration,
            "validation_size": self.validation_size,
            # Stored JSON holds exact numbers only (mirror.jsonutil): no floats.
            "target_compatibility": None
            if self.target_compatibility is None
            else Decimal(repr(self.target_compatibility)),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Budgets:
        tc = data.get("target_compatibility")
        return cls(**{**data, "target_compatibility": None if tc is None else float(tc)})


@dataclass(frozen=True)
class Prices:
    """USD per million tokens. ``None`` = unknown; the cost is then reported as unknown."""

    input: Decimal | None = None
    output: Decimal | None = None
    cache_write: Decimal | None = None
    cache_read: Decimal | None = None

    @classmethod
    def from_settings(cls, s: Settings) -> Prices:
        return cls(
            s.llm_price_input_per_mtok,
            s.llm_price_output_per_mtok,
            s.llm_price_cache_write_per_mtok,
            s.llm_price_cache_read_per_mtok,
        )

    def cost(self, usage: Usage) -> Decimal | None:
        if self.input is None or self.output is None:
            return None
        # Cache prices default to the input price when not configured.
        write = self.cache_write if self.cache_write is not None else self.input
        read = self.cache_read if self.cache_read is not None else self.input
        total = (
            usage.input_tokens * self.input
            + usage.output_tokens * self.output
            + usage.cache_write_tokens * write
            + usage.cache_read_tokens * read
        )
        return total / _MTOK


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_write_tokens
            + self.cache_read_tokens
        )


class TokenLedger:
    """Per-run token accounting, backed by the ``llm_calls`` table (so it survives a
    restart: a resumed run starts from the tokens it already spent)."""

    def __init__(self, repo: Repository, run_id: str, limit: int, prices: Prices) -> None:
        self.repo, self.run_id, self.limit, self.prices = repo, run_id, limit, prices
        self.used = sum(c.input_tokens + c.output_tokens for c in repo.llm_calls(run_id))
        self.refused = False  # set once a call is refused; the loop then stops

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def reserve(self, worst_case: int, purpose: str) -> bool:
        """May a call that uses at most ``worst_case`` tokens go ahead?"""
        if worst_case <= self.remaining:
            return True
        if not self.refused:
            self.refused = True
            self.repo.add_decision(
                self.run_id,
                "llm_disabled",
                f"token budget: a {purpose} call could use {worst_case} tokens, "
                f"{self.remaining} of {self.limit} remain",
                {"used": self.used, "limit": self.limit},
            )
        return False

    def record(
        self,
        *,
        purpose: str,
        provider: str,
        model: str,
        usage: Usage,
        latency_ms: float,
        ok: bool,
        error: str | None = None,
    ) -> LLMCall:
        cost = self.prices.cost(usage)
        if cost is None:
            log.warning("llm price not configured; cost recorded as unknown (0)", model=model)
        self.used += usage.total
        return self.repo.add_llm_call(
            LLMCall(
                run_id=self.run_id,
                purpose=purpose,
                provider=provider,
                model=model,
                input_tokens=usage.total - usage.output_tokens,
                output_tokens=usage.output_tokens,
                estimated_cost_usd=float(cost) if cost is not None else 0.0,
                latency_ms=latency_ms,
                ok=ok,
                error=error,
            )
        )
