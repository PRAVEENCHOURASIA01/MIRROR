"""The refinement loop (SPEC §5): iterate discovery, rebuild the spec, reload the replica,
differential-test it on MIRROR's own validation inputs, and stop on a budget or a goal.

One iteration::

    discovery.advance(next limit)        experiments: select → send → observe → check → propose
    (first iteration) validation inputs  sent to the target once, kept out of discovery
    build_spec → save spec version       mirror.spec
    replica = create_app(spec)           the same app the sandbox runs, in-process here
    difftest on the validation inputs    mirror.difftest; stored as diff_results "validation"
    check stopping conditions            mirror.loop.budget

Every step leaves a row in the decision log, with its reason. The loop can resume: the
iteration count, the validation set, spent tokens and all observations come back from
the database.

The replica runs in-process during refinement: it's MIRROR's own rule interpreter on
MIRROR's own spec, called once per validation input. The sandbox is for the final
differential test (``mirror.replica.sandbox``), where the spec is run as an untrusted
artefact.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from fastapi.testclient import TestClient

from mirror.client import RequestSpec
from mirror.difftest.collect import send_case
from mirror.difftest.engine import judge, to_rows
from mirror.difftest.normalize import Normalization
from mirror.difftest.report import Compatibility, summarize
from mirror.experiment.scoring import Scorer
from mirror.hypotheses.families.base import Family
from mirror.jsonutil import dumps, loads
from mirror.logging import get_logger
from mirror.loop import budget as stops
from mirror.loop.budget import Budgets, TokenLedger
from mirror.loop.driver import Discovery, DiscoveryConfig, DiscoveryReport
from mirror.loop.executor import ExperimentExecutor
from mirror.loop.validation import ValidationCase, generate
from mirror.reasoning.base import ReasoningProvider
from mirror.replica.app import create_app
from mirror.spec import Spec, build_spec
from mirror.storage import Repository
from mirror.storage.models import Observation
from mirror.strategies.base import Selector
from mirror.surface import EndpointSurface

log = get_logger(__name__)


def _no_floats(value: Any) -> Any:
    """Stored JSON carries exact numbers only (mirror.jsonutil): scores become Decimals."""
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, dict):
        return {k: _no_floats(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_no_floats(v) for v in value]
    return value


@dataclass
class IterationResult:
    iteration: int
    experiments: int  # target requests so far, validation included
    tokens: int
    spec_version: int
    validation: dict[str, Any] | None  # Compatibility.to_json(), or None without a set


@dataclass
class RefinementResult:
    run_id: str
    stop_reason: str
    iterations: list[IterationResult] = field(default_factory=list)
    report: DiscoveryReport | None = None
    spec: Spec | None = None

    @property
    def experiments(self) -> int:
        return self.report.experiments if self.report else 0


class Refinement:
    def __init__(
        self,
        repo: Repository,
        executor: ExperimentExecutor,
        endpoint: EndpointSurface,
        run_id: str,
        provider: ReasoningProvider,
        scorer: Scorer,
        families: dict[str, Family],
        budgets: Budgets,
        *,
        target: str,
        seed: int = 0,
        epsilon: float = 1e-3,
        assistant: ReasoningProvider | None = None,
        ledger: TokenLedger | None = None,
        normalizations: tuple[Normalization, ...] = (),
        selector: Selector | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.repo, self.executor, self.endpoint = repo, executor, endpoint
        self.run_id, self.budgets, self.target, self.seed = run_id, budgets, target, seed
        self.ledger, self.normalizations = ledger, normalizations
        self.discovery = Discovery(
            repo,
            executor,
            endpoint,
            run_id,
            provider,
            scorer,
            families,
            DiscoveryConfig(budget=budgets.experiments, epsilon=epsilon),
            assistant=assistant,
            selector=selector,
            cancel=cancel,
        )
        self.cancel = cancel

    # ------------------------------------------------------------------ helpers

    def _decide(self, kind: str, reason: str, data: dict[str, Any] | None = None) -> None:
        self.repo.add_decision(self.run_id, kind, reason, _no_floats(data))
        log.info("decision", kind=kind, reason=reason)

    def _tokens(self) -> int:
        return self.ledger.used if self.ledger else 0

    def _stored_validation(self) -> list[tuple[ValidationCase, Observation]]:
        out: list[tuple[ValidationCase, Observation]] = []
        for obs in self.repo.observations(self.run_id):
            if obs.category == "validation":
                stratum = (obs.behavior_key or "validation:?").split(":", 1)[1]
                case = ValidationCase(f"v{len(out):03d}", stratum, obs.request.get("json") or {})
                out.append((case, obs))
        return out

    def _make_validation(self, n: int) -> list[tuple[ValidationCase, Observation]]:
        cases = generate(self.endpoint, self.discovery.ctx, n, self.seed)
        out: list[tuple[ValidationCase, Observation]] = []
        for case in cases:
            spec = RequestSpec.json(self.endpoint.method, self.endpoint.path, case.request)  # type: ignore[arg-type]
            obs = self.executor.execute(
                self.run_id,
                spec,
                behavior_key=f"validation:{case.stratum}",
                category="validation",
                reason="MIRROR validation input (never used as evidence)",
            )
            out.append((case, obs))
        self.discovery.note_external(len(out))
        strata = {s: sum(c.stratum == s for c, _ in out) for s in ("typical", "single", "multi")}
        self._decide(
            "validation_set_created",
            f"{len(out)} validation inputs sent to the target once; kept out of discovery",
            {"size": len(out), "strata": strata},
        )
        return out

    def _validate(
        self, spec: Spec, spec_id: str, cases: Sequence[tuple[ValidationCase, Observation]]
    ) -> Compatibility:
        app = create_app(loads(dumps(spec.model_dump(mode="python"))))
        pairs = []
        with TestClient(app, raise_server_exceptions=False) as client:
            for case, obs in cases:
                raw = {
                    "case_id": case.case_id,
                    "stratum": case.stratum,
                    "method": self.endpoint.method,
                    "path": self.endpoint.path,
                    "request": case.request,
                }
                target = {
                    "status": obs.status,
                    "body": obs.body if obs.body_is_json else obs.raw_text,
                    "is_json": obs.body_is_json,
                    "error": obs.transport_error,
                }
                pairs.append({**raw, "target": target, "replica": send_case(client, "", raw)})
        judged = judge(pairs, spec.endpoints[0], self.normalizations)
        self.repo.add_diff_results(to_rows(spec_id, "validation", judged))
        return summarize(judged)

    # --------------------------------------------------------------------- run

    def run(self) -> RefinementResult:
        b = self.budgets
        result = RefinementResult(self.run_id, "")
        done = sum(d.kind == "iteration_finished" for d in self.repo.decisions(self.run_id))
        if done == 0:
            self._decide("refinement_started", "budgets and stopping conditions", b.to_json())
        else:
            self._decide("refinement_resumed", f"{done} iteration(s) already finished")
        problem = self.discovery.start()
        if problem is not None:
            return self._stop(result, f"{stops.STOP_NO_BASELINE}: {problem}", "")
        validation = self._stored_validation()
        iteration = done
        while True:
            if iteration >= b.max_iterations:
                return self._stop(result, stops.STOP_ITERATIONS, "")
            iteration += 1
            # Leave room in the experiment budget for the validation set until it exists.
            reserve = 0 if validation else b.validation_size
            ceiling = max(self.discovery.used, b.experiments - reserve)
            limit = min(ceiling, self.discovery.used + b.experiments_per_iteration)
            self._decide(
                "iteration_started",
                f"iteration {iteration}: run experiments up to {limit} target requests",
                {"iteration": iteration, "limit": limit, "used": self.discovery.used},
            )
            discovery_stop = self.discovery.advance(limit)
            if not validation and b.validation_size:
                room = b.experiments - self.discovery.used
                validation = self._make_validation(min(b.validation_size, room))
            report = self.discovery.report(discovery_stop)
            spec = build_spec(self.target, self.run_id, self.endpoint, report.behaviors)
            version = self.repo.save_spec(self.run_id, spec.model_dump(mode="python"))
            rules = spec.endpoints[0].rules
            counts = {lbl: sum(r.label == lbl for r in rules) for lbl in ("confirmed", "inferred")}
            self._decide(
                "spec_rebuilt",
                f"spec v{version.version}: {counts['confirmed']} confirmed, "
                f"{counts['inferred']} inferred, {len(spec.unresolved)} unresolved",
                {"version": version.version, "spec_id": version.id, **counts},
            )
            compat = self._validate(spec, version.id, validation) if validation else None
            admitted = 0
            if discovery_stop == stops.STOP_NOTHING_TO_LEARN:
                # The deterministic search has stalled: only now is the assistant asked,
                # and only about what the spec still can't explain.
                admitted = self.discovery.assist([u.behavior_key for u in spec.unresolved])
            if compat is not None:
                self._decide(
                    "replica_validated",
                    f"validation agreement {compat.matched}/{compat.total} ({compat.score:.1%})",
                    compat.to_json(),
                )
            it = IterationResult(
                iteration,
                self.discovery.used,
                self._tokens(),
                version.version,
                compat.to_json() if compat else None,
            )
            result.iterations.append(it)
            result.report, result.spec = report, spec
            self._decide(
                "iteration_finished",
                f"iteration {iteration} finished",
                {"iteration": iteration, "experiments": it.experiments, "tokens": it.tokens},
            )
            reason = self._stop_reason(discovery_stop, compat, admitted)
            if reason is not None:
                return self._stop(result, reason, discovery_stop)

    def _stop_reason(
        self, discovery_stop: str, compat: Compatibility | None, admitted: int
    ) -> str | None:
        b = self.budgets
        if self.cancel is not None and self.cancel.is_set():
            return stops.STOP_CANCELLED
        if self.ledger is not None and self.ledger.refused:
            return stops.STOP_TOKENS
        if (
            b.target_compatibility is not None
            and compat is not None
            and compat.total
            and compat.score >= b.target_compatibility
        ):
            return stops.STOP_COMPATIBILITY
        if self.discovery.used >= b.experiments:
            return stops.STOP_EXPERIMENTS
        if discovery_stop == stops.STOP_NOTHING_TO_LEARN:
            # New assistant hypotheses make experiments worth running again.
            return None if admitted else stops.STOP_NOTHING_TO_LEARN
        if discovery_stop not in ("limit", stops.STOP_EXPERIMENTS):
            return discovery_stop
        return None

    def _stop(self, result: RefinementResult, reason: str, discovery_stop: str) -> RefinementResult:
        result.stop_reason = reason
        if self.discovery.ctx.baseline_obs is not None and not reason.startswith(
            stops.STOP_NO_BASELINE
        ):
            self.discovery.final_inference()
            result.report = self.discovery.report(discovery_stop or reason)
            result.spec = build_spec(self.target, self.run_id, self.endpoint,
                                     result.report.behaviors)  # fmt: skip
            version = self.repo.save_spec(self.run_id, result.spec.model_dump(mode="python"))
            self._decide(
                "final_inference",
                f"inference over all {self.discovery.used} observations; spec v{version.version}",
                {"version": version.version, "spec_id": version.id},
            )
        if result.report is None:
            result.report = self.discovery.report(discovery_stop or reason)
        self._decide(
            "stopped",
            reason,
            {
                "experiments": self.discovery.used,
                "tokens": self._tokens(),
                "iterations": len(result.iterations),
            },
        )
        return result
