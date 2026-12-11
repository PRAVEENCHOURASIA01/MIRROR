"""Write-ahead experiment execution and crash recovery.

The refinement loop (Phase 6) decides *what* to send; this module guarantees *how*:

1. ``plan_experiment`` commits a ``pending`` row (the intent survives a crash).
2. ``mark_attempt`` commits the attempt count.
3. The request is sent.
4. The observation and ``status=done`` are committed in one transaction.

On restart, :func:`recover` finds experiments stuck in ``pending``: the process died
between steps 1 and 4, so we don't know whether the target saw the request. Our
targets are stateless and idempotent, so re-sending is safe and is the default. A
request whose stored copy was redacted is *abandoned* instead: we no longer have the
secret it contained, and sending the placeholder would be a different experiment.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from mirror.client import BlackBoxClient, Exchange, RequestSpec
from mirror.client.redaction import REDACTED
from mirror.jsonutil import dumps
from mirror.logging import get_logger
from mirror.storage import Repository
from mirror.storage.models import Observation

log = get_logger(__name__)

RecoveryPolicy = Literal["resend", "abandon"]


@dataclass(frozen=True)
class RunState:
    """Run progress, derived only from the database (never from process memory)."""

    run_id: str
    observations: int
    pending_experiment_ids: tuple[str, ...]
    next_seq: int

    @classmethod
    def rebuild(cls, repo: Repository, run_id: str) -> RunState:
        experiments = repo.experiments(run_id)
        return cls(
            run_id=run_id,
            observations=repo.count_observations(run_id),
            pending_experiment_ids=tuple(e.id for e in experiments if e.status == "pending"),
            next_seq=(experiments[-1].seq + 1) if experiments else 1,
        )


class ExperimentExecutor:
    def __init__(self, repo: Repository, client: BlackBoxClient, target: str) -> None:
        self._repo = repo
        self._client = client
        self._target = target

    def execute(
        self,
        run_id: str,
        spec: RequestSpec,
        surprise: Callable[[Exchange], bool] | None = None,
        **meta: Any,
    ) -> Observation:
        """Run one experiment. ``surprise(exchange)`` decides the ``surprising`` flag."""
        exp = self._repo.plan_experiment(run_id, self._client.redact(spec), **meta)
        return self._send(exp.id, spec, surprise)

    def _send(
        self,
        experiment_id: str,
        spec: RequestSpec,
        surprise: Callable[[Exchange], bool] | None = None,
    ) -> Observation:
        self._repo.mark_attempt(experiment_id)
        exchange = self._client.send(spec)
        flag = bool(surprise(exchange)) if surprise else False
        return self._repo.record_observation(
            experiment_id, exchange, target=self._target, surprising=flag
        )

    def recover(self, run_id: str, policy: RecoveryPolicy = "resend") -> list[Observation]:
        recovered: list[Observation] = []
        for exp in self._repo.pending_experiments(run_id):
            if policy == "abandon" or REDACTED in dumps(exp.request):
                self._repo.abandon_experiment(exp.id)
                self._repo.add_decision(
                    run_id,
                    "experiment_abandoned",
                    "pending after restart; "
                    + ("request was redacted" if policy == "resend" else "policy=abandon"),
                    {"experiment_id": exp.id, "seq": exp.seq},
                )
                continue
            log.info("resending pending experiment", seq=exp.seq, attempts=exp.attempts)
            recovered.append(self._send(exp.id, RequestSpec.from_record(exp.request)))
            self._repo.add_decision(
                run_id,
                "experiment_resent",
                "pending after restart; target is idempotent",
                {"experiment_id": exp.id, "seq": exp.seq, "previous_attempts": exp.attempts},
            )
        return recovered
