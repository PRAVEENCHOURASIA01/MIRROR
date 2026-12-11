"""Runs started from the dashboard execute in a background thread in the API process.

A single-user tool, so there's no queue or worker service (standing rule 9). Each run
gets a thread and a cancel event; ``stop`` sets the event and the loop stops between
experiments, logging ``stopped by the user``. ``resume`` starts the refinement loop again
on the same run id, and it continues from the database. Runs still marked ``running`` when
the API starts were interrupted by a crash or restart, so they are marked ``interrupted``,
which can be resumed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mirror.api.targets import TargetConfig
from mirror.client import BlackBoxClient, Redactor
from mirror.config import Settings
from mirror.difftest.normalize import load_normalizations
from mirror.errors import ConfigError, MirrorError
from mirror.hypotheses.families import default_families
from mirror.logging import get_logger
from mirror.loop.budget import Budgets, Prices, TokenLedger
from mirror.loop.executor import ExperimentExecutor
from mirror.loop.refine import Refinement
from mirror.reasoning import DeterministicProvider
from mirror.reasoning.base import ReasoningProvider
from mirror.storage import Repository
from mirror.strategies import STRATEGIES, make_strategy

log = get_logger(__name__)
PROVIDERS = ("deterministic", "anthropic")
ACTIVE = ("running",)


@dataclass(frozen=True)
class RunRequest:
    target: str
    provider: str = "deterministic"
    strategy: str = "mirror_ig"
    budget: int = 500
    seed: int = 0
    token_budget: int | None = None


class RunManager:
    def __init__(
        self,
        repo: Repository,
        settings: Settings,
        targets: dict[str, TargetConfig],
        root: Path,
        assistant_factory: Callable[[TokenLedger], ReasoningProvider] | None = None,
    ) -> None:
        self.repo, self.settings, self.targets, self.root = repo, settings, targets, root
        self.assistant_factory = assistant_factory
        self._threads: dict[str, threading.Thread] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()
        for run in repo.list_runs():
            if run.status in ACTIVE:
                repo.set_run_status(run.id, "interrupted")

    # ------------------------------------------------------------------ control

    def start(self, req: RunRequest) -> str:
        if req.target not in self.targets:
            raise ConfigError(f"unknown target {req.target!r}")
        if req.provider not in PROVIDERS:
            raise ConfigError(f"unknown provider {req.provider!r}")
        if req.strategy not in STRATEGIES:
            raise ConfigError(f"unknown strategy {req.strategy!r}")
        if req.provider == "anthropic" and req.strategy != "mirror_ig":
            raise ConfigError("the LLM assistant runs with the mirror_ig strategy only")
        if req.provider == "anthropic":
            self._assistant_available()
        base = Budgets.from_settings(self.settings)
        budgets = Budgets(
            experiments=req.budget,
            tokens=req.token_budget if req.token_budget is not None else base.tokens,
            max_iterations=base.max_iterations,
            experiments_per_iteration=base.experiments_per_iteration,
            validation_size=min(base.validation_size, max(0, req.budget // 5)),
            target_compatibility=base.target_compatibility,
        )
        target = self.targets[req.target]
        run = self.repo.create_run(
            target=target.name,
            base_url=target.base_url,
            provider=req.provider,
            strategy=req.strategy,
            seed=req.seed,
            config={"surface": str(target.surface)},
            budget=budgets.to_json(),
        )
        self._launch(run.id)
        return run.id

    def resume(self, run_id: str) -> None:
        run = self.repo.get_run(run_id)
        if self.is_active(run_id):
            raise ConfigError(f"run {run_id} is already running")
        if run.status == "finished":
            raise ConfigError(f"run {run_id} has finished; start a new run instead")
        self._launch(run_id)

    def stop(self, run_id: str) -> bool:
        event = self._cancel.get(run_id)
        if event is None or not self.is_active(run_id):
            return False
        event.set()
        return True

    def is_active(self, run_id: str) -> bool:
        thread = self._threads.get(run_id)
        return thread is not None and thread.is_alive()

    def join(self, run_id: str, timeout: float | None = None) -> None:
        thread = self._threads.get(run_id)
        if thread is not None:
            thread.join(timeout)

    # ------------------------------------------------------------------ worker

    def _assistant_available(self) -> None:
        if self.assistant_factory is None and self.settings.anthropic_api_key is None:
            raise ConfigError("provider 'anthropic' needs ANTHROPIC_API_KEY")
        if self.assistant_factory is None and not self.settings.anthropic_model:
            raise ConfigError("provider 'anthropic' needs MIRROR_ANTHROPIC_MODEL")

    def _launch(self, run_id: str) -> None:
        with self._lock:
            event = threading.Event()
            self._cancel[run_id] = event
            thread = threading.Thread(
                target=self._work, args=(run_id, event), name=f"run-{run_id[:8]}", daemon=True
            )
            self._threads[run_id] = thread
            self.repo.set_run_status(run_id, "running")
            thread.start()

    def _work(self, run_id: str, cancel: threading.Event) -> None:
        try:
            status = self._refine(run_id, cancel)
        except MirrorError as exc:
            log.error("run failed", run_id=run_id, error=str(exc))
            self.repo.add_decision(run_id, "failed", str(exc))
            status = "failed"
        except Exception as exc:
            log.exception("run crashed", run_id=run_id)
            self.repo.add_decision(run_id, "failed", f"{type(exc).__name__}: {exc}")
            status = "failed"
        self.repo.set_run_status(run_id, status)

    def _refine(self, run_id: str, cancel: threading.Event) -> str:
        run = self.repo.get_run(run_id)
        target = self.targets.get(run.target)
        if target is None:
            raise ConfigError(f"target {run.target!r} is no longer configured")
        endpoint = target.endpoint(self.root)
        b = run.budget
        budgets = Budgets.from_json(b) if b else Budgets.from_settings(self.settings)
        families = default_families()
        scorer, selector = make_strategy(run.strategy, endpoint, run.seed)
        ledger = assistant = None
        if run.provider == "anthropic":
            ledger = TokenLedger(
                self.repo, run_id, budgets.tokens, Prices.from_settings(self.settings)
            )
            assistant = self._make_assistant(ledger)
        s = self.settings
        redactor = Redactor(s.redact_headers, s.redact_key_substrings)
        with BlackBoxClient(run.base_url, redactor, timeout_s=s.http_timeout_s) as client:
            executor = ExperimentExecutor(self.repo, client, run.target)
            executor.recover(run_id)  # a crash between plan and record leaves pending rows
            Refinement(
                self.repo, executor, endpoint, run_id,
                DeterministicProvider(families), scorer, families, budgets,
                target=run.target, seed=run.seed, assistant=assistant, ledger=ledger,
                normalizations=load_normalizations(self.root / "config" / "normalizations.json"),
                selector=selector, cancel=cancel,
            ).run()  # fmt: skip
        return "stopped" if cancel.is_set() else "finished"

    def _make_assistant(self, ledger: TokenLedger) -> ReasoningProvider:
        if self.assistant_factory is not None:
            return self.assistant_factory(ledger)
        from mirror.reasoning.anthropic import from_settings

        return from_settings(self.settings, ledger)


def run_summary(repo: Repository, run_id: str, active: bool) -> dict[str, Any]:
    run = repo.get_run(run_id)
    calls = repo.llm_calls(run_id)
    decisions = repo.decisions(run_id)
    stopped = next((d for d in reversed(decisions) if d.kind == "stopped"), None)
    return {
        "id": run.id,
        "target": run.target,
        "base_url": run.base_url,
        "provider": run.provider,
        "strategy": run.strategy,
        "seed": run.seed,
        "status": "running" if active else run.status,
        "budget": run.budget,
        "experiments": repo.count_observations(run_id),
        "tokens": sum(c.input_tokens + c.output_tokens for c in calls),
        "llm_calls": len(calls),
        "cost_usd": round(sum(c.estimated_cost_usd for c in calls), 6),
        "iterations": sum(d.kind == "iteration_finished" for d in decisions),
        "stop_reason": stopped.reason if stopped else None,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
    }
