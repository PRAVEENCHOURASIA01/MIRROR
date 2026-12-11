"""Repository: the only code that talks SQL. Everything else gets/returns model objects.

JSON columns are always *reassigned*, never mutated in place, because SQLAlchemy does
not track in-place mutation of JSON values.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Engine, case, func
from sqlalchemy import select as sa_select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlmodel import Session, col, select

from mirror.client.models import Exchange
from mirror.errors import StorageError
from mirror.storage.models import (
    Decision,
    DiffResult,
    Experiment,
    Hypothesis,
    LLMCall,
    Observation,
    Run,
    SpecVersion,
    utcnow,
)


class Repository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def _session(self) -> Session:
        return Session(self._engine, expire_on_commit=False)

    # ------------------------------------------------------------------------- runs

    def create_run(
        self,
        *,
        target: str,
        base_url: str,
        provider: str,
        strategy: str,
        seed: int,
        config: dict[str, Any] | None = None,
        budget: dict[str, Any] | None = None,
    ) -> Run:
        run = Run(
            target=target,
            base_url=base_url,
            provider=provider,
            strategy=strategy,
            seed=seed,
            config=config or {},
            budget=budget or {},
        )
        with self._session() as s:
            s.add(run)
            s.commit()
        return run

    def get_run(self, run_id: str) -> Run:
        with self._session() as s:
            run = s.get(Run, run_id)
        if run is None:
            raise StorageError(f"run {run_id} not found")
        return run

    def list_runs(self) -> Sequence[Run]:
        with self._session() as s:
            return s.exec(select(Run).order_by(col(Run.created_at).desc())).all()

    def set_run_status(self, run_id: str, status: str) -> None:
        with self._session() as s:
            run = s.get(Run, run_id)
            if run is None:
                raise StorageError(f"run {run_id} not found")
            run.status = status
            run.updated_at = utcnow()
            s.add(run)
            s.commit()

    # ------------------------------------------------------------------ experiments

    def plan_experiment(self, run_id: str, request: dict[str, Any], **meta: Any) -> Experiment:
        """Commit a ``pending`` experiment with the next sequence number (write-ahead)."""
        with self._session() as s:
            last = s.exec(select(func.max(Experiment.seq)).where(Experiment.run_id == run_id)).one()
            exp = Experiment(run_id=run_id, seq=(last or 0) + 1, request=request, **meta)
            s.add(exp)
            s.commit()
        return exp

    def mark_attempt(self, experiment_id: str) -> None:
        with self._session() as s:
            exp = self._get_experiment(s, experiment_id)
            exp.attempts += 1
            s.add(exp)
            s.commit()

    def abandon_experiment(self, experiment_id: str) -> None:
        with self._session() as s:
            exp = self._get_experiment(s, experiment_id)
            exp.status = "abandoned"
            s.add(exp)
            s.commit()

    def pending_experiments(self, run_id: str) -> Sequence[Experiment]:
        with self._session() as s:
            stmt = (
                select(Experiment)
                .where(Experiment.run_id == run_id, Experiment.status == "pending")
                .order_by(col(Experiment.seq))
            )
            return s.exec(stmt).all()

    def experiments(self, run_id: str) -> Sequence[Experiment]:
        with self._session() as s:
            stmt = (
                select(Experiment).where(Experiment.run_id == run_id).order_by(col(Experiment.seq))
            )
            return s.exec(stmt).all()

    @staticmethod
    def _get_experiment(s: Session, experiment_id: str) -> Experiment:
        exp = s.get(Experiment, experiment_id)
        if exp is None:
            raise StorageError(f"experiment {experiment_id} not found")
        return exp

    # ----------------------------------------------------------------- observations

    def record_observation(
        self, experiment_id: str, exchange: Exchange, *, target: str, surprising: bool = False
    ) -> Observation:
        """Store the observation and mark the experiment done, atomically."""
        with self._session() as s:
            exp = self._get_experiment(s, experiment_id)
            if exp.status != "pending":
                raise StorageError(f"experiment {experiment_id} is {exp.status}, not pending")
            resp = exchange.response
            obs = Observation(
                run_id=exp.run_id,
                experiment_id=exp.id,
                target=target,
                method=str(exchange.request["method"]),
                path=str(exchange.request["path"]),
                request=exchange.request,
                status=resp.status if resp else None,
                headers=resp.headers if resp else None,
                body=resp.body if resp else None,
                body_is_json=resp.body_is_json if resp else False,
                raw_text=resp.raw_text if resp else "",
                transport_error=exchange.transport_error,
                duration_ms=exchange.duration_ms,
                category=exp.category,
                behavior_key=exp.behavior_key,
                hypothesis_ids=list(exp.hypothesis_ids),
                predictions=dict(exp.predictions),
                surprising=surprising,
            )
            exp.status = "done"
            s.add(obs)
            s.add(exp)
            s.commit()
        return obs

    def observations(self, run_id: str, behavior_key: str | None = None) -> Sequence[Observation]:
        with self._session() as s:
            stmt = select(Observation).where(Observation.run_id == run_id)
            if behavior_key is not None:
                stmt = stmt.where(Observation.behavior_key == behavior_key)
            stmt = stmt.join(Experiment).order_by(col(Experiment.seq))
            return s.exec(stmt).all()

    def count_observations(self, run_id: str) -> int:
        with self._session() as s:
            stmt = select(func.count()).select_from(Observation).where(Observation.run_id == run_id)
            return int(s.exec(stmt).one())

    # ------------------------------------------------------------------- hypotheses

    def add_hypothesis(self, hypothesis: Hypothesis) -> Hypothesis:
        with self._session() as s:
            s.add(hypothesis)
            s.commit()
        return hypothesis

    def update_hypothesis(self, hypothesis_id: str, **changes: Any) -> Hypothesis:
        allowed = {
            "status",
            "supporting_observation_ids",
            "contradicting_observation_ids",
            "superseded_by",
        }
        if not set(changes) <= allowed:
            raise StorageError(f"cannot update {sorted(set(changes) - allowed)}")
        with self._session() as s:
            hyp = s.get(Hypothesis, hypothesis_id)
            if hyp is None:
                raise StorageError(f"hypothesis {hypothesis_id} not found")
            for key, value in changes.items():
                setattr(hyp, key, list(value) if isinstance(value, list) else value)
            hyp.updated_at = utcnow()
            s.add(hyp)
            s.commit()
        return hyp

    def upsert_hypotheses(self, hypotheses: Sequence[Hypothesis]) -> None:
        """Insert or update many hypotheses in one transaction (ids are deterministic)."""
        if not hypotheses:
            return
        now = utcnow()
        rows = [
            {
                "id": h.id,
                "run_id": h.run_id,
                "behavior_key": h.behavior_key,
                "rule": h.rule,
                "source": h.source,
                "status": h.status,
                "supporting_observation_ids": list(h.supporting_observation_ids),
                "contradicting_observation_ids": list(h.contradicting_observation_ids),
                "superseded_by": h.superseded_by,
                "created_at": now,
                "updated_at": now,
            }
            for h in hypotheses
        ]
        table = Hypothesis.__table__  # type: ignore[attr-defined]
        stmt = sqlite_insert(table)
        stmt = stmt.on_conflict_do_update(
            index_elements=["id"],
            set_={
                c: stmt.excluded[c]
                for c in (
                    "status",
                    "supporting_observation_ids",
                    "contradicting_observation_ids",
                    "superseded_by",
                    "updated_at",
                )
            },
        )
        with self._engine.begin() as conn:
            for start in range(0, len(rows), 500):
                conn.execute(stmt, rows[start : start + 500])

    def hypotheses(self, run_id: str, behavior_key: str | None = None) -> Sequence[Hypothesis]:
        with self._session() as s:
            stmt = select(Hypothesis).where(Hypothesis.run_id == run_id)
            if behavior_key is not None:
                stmt = stmt.where(Hypothesis.behavior_key == behavior_key)
            return s.exec(stmt.order_by(col(Hypothesis.created_at))).all()

    def hypothesis_counts(self, run_id: str) -> list[tuple[str, str, str, int]]:
        """``(behavior_key, status, source, count)`` rows, status ``superseded`` for a
        superseded hypothesis. Counted in SQL so summaries don't load every hypothesis
        (a lookup family can hold ~10k)."""
        status = case(
            (col(Hypothesis.superseded_by).is_not(None), "superseded"), else_=Hypothesis.status
        )
        with self._session() as s:
            rows = s.exec(
                select(Hypothesis.behavior_key, status, Hypothesis.source, func.count())
                .where(Hypothesis.run_id == run_id)
                .group_by(Hypothesis.behavior_key, status, Hypothesis.source)
            ).all()
        return [(k, str(st), src, int(n)) for k, st, src, n in rows]

    def hypothesis_lifecycle(self, run_id: str) -> list[dict[str, Any]]:
        """Per hypothesis: id, behavior_key, status, source, superseded, created_at and
        contradicting observation ids; everything the replay needs, without the rule
        JSON, which is most of a hypothesis row's size."""
        h = Hypothesis.__table__  # type: ignore[attr-defined]
        stmt = (
            sa_select(
                h.c.behavior_key, h.c.status, h.c.source, h.c.superseded_by,
                h.c.created_at, h.c.contradicting_observation_ids,
            )
            .where(h.c.run_id == run_id)
            .order_by(h.c.created_at, h.c.id)
        )  # fmt: skip
        with self._engine.connect() as conn:
            return [dict(row._mapping) for row in conn.execute(stmt)]

    # -------------------------------------------------------------- decisions, etc.

    def add_decision(
        self, run_id: str, kind: str, reason: str, data: dict[str, Any] | None = None
    ) -> Decision:
        with self._session() as s:
            last = s.exec(select(func.max(Decision.seq)).where(Decision.run_id == run_id)).one()
            decision = Decision(
                run_id=run_id, seq=(last or 0) + 1, kind=kind, reason=reason, data=data
            )
            s.add(decision)
            s.commit()
        return decision

    def decisions(self, run_id: str) -> Sequence[Decision]:
        with self._session() as s:
            stmt = select(Decision).where(Decision.run_id == run_id).order_by(col(Decision.seq))
            return s.exec(stmt).all()

    def add_llm_call(self, call: LLMCall) -> LLMCall:
        with self._session() as s:
            s.add(call)
            s.commit()
        return call

    def llm_calls(self, run_id: str) -> Sequence[LLMCall]:
        with self._session() as s:
            stmt = select(LLMCall).where(LLMCall.run_id == run_id).order_by(col(LLMCall.created_at))
            return s.exec(stmt).all()

    def save_spec(self, run_id: str, spec: dict[str, Any]) -> SpecVersion:
        with self._session() as s:
            last = s.exec(
                select(func.max(SpecVersion.version)).where(SpecVersion.run_id == run_id)
            ).one()
            version = SpecVersion(run_id=run_id, version=(last or 0) + 1, spec=spec)
            s.add(version)
            s.commit()
        return version

    def add_diff_results(self, results: Sequence[DiffResult]) -> None:
        with self._session() as s:
            s.add_all(results)
            s.commit()

    def get_spec(self, spec_id: str) -> SpecVersion | None:
        with self._session() as s:
            return s.get(SpecVersion, spec_id)

    def specs(self, run_id: str) -> Sequence[SpecVersion]:
        with self._session() as s:
            return s.exec(
                select(SpecVersion)
                .where(SpecVersion.run_id == run_id)
                .order_by(col(SpecVersion.version))
            ).all()

    def diff_results(self, spec_id: str, test_set: str | None = None) -> Sequence[DiffResult]:
        with self._session() as s:
            query = select(DiffResult).where(DiffResult.spec_id == spec_id)
            if test_set is not None:
                query = query.where(DiffResult.test_set == test_set)
            return s.exec(query).all()
