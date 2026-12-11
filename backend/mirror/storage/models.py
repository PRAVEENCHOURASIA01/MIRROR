"""SQLite schema (see docs/architecture.md §4.5).

Write-ahead discipline for resumability: an ``Experiment`` row is committed with status
``pending`` *before* its request is sent; the ``Observation`` and the status change to
``done`` are committed together, in one transaction, after the response arrives.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Column, Index, UniqueConstraint
from sqlmodel import Field, SQLModel

from mirror.storage.types import DecimalJSON


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(UTC)


def _json(factory: Any = dict, *, nullable: bool = False) -> Any:
    """A JSON column. ``factory=None`` means default NULL (column must be nullable)."""
    column = Column(DecimalJSON, nullable=nullable or factory is None)
    if factory is None:
        return Field(default=None, sa_column=column)
    return Field(default_factory=factory, sa_column=column)


class Run(SQLModel, table=True):
    __tablename__ = "runs"
    id: str = Field(default_factory=new_id, primary_key=True)
    target: str
    base_url: str
    provider: str
    strategy: str
    seed: int
    status: str = "created"  # created | running | stopped | finished | failed
    config: dict[str, Any] = _json()
    budget: dict[str, Any] = _json()
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Experiment(SQLModel, table=True):
    __tablename__ = "experiments"
    __table_args__ = (UniqueConstraint("run_id", "seq"),)
    id: str = Field(default_factory=new_id, primary_key=True)
    run_id: str = Field(foreign_key="runs.id", index=True)
    seq: int
    status: str = "pending"  # pending | done | abandoned
    attempts: int = 0
    behavior_key: str | None = None
    category: str | None = None
    request: dict[str, Any] = _json()
    hypothesis_ids: list[str] = _json(list)
    predictions: dict[str, Any] = _json()  # hypothesis_id -> predicted outcome
    score: float | None = None
    scorer: str | None = None
    reason: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Observation(SQLModel, table=True):
    __tablename__ = "observations"
    id: str = Field(default_factory=new_id, primary_key=True)
    run_id: str = Field(foreign_key="runs.id", index=True)
    experiment_id: str = Field(foreign_key="experiments.id", unique=True)
    target: str
    method: str
    path: str
    request: dict[str, Any] = _json()  # redacted
    status: int | None = None  # None when a transport error happened
    headers: dict[str, Any] | None = _json(None)
    body: Any = _json(None)
    body_is_json: bool = False
    raw_text: str = ""
    transport_error: str | None = None
    duration_ms: float
    category: str | None = None
    behavior_key: str | None = None
    hypothesis_ids: list[str] = _json(list)
    predictions: dict[str, Any] = _json()
    surprising: bool = False
    created_at: datetime = Field(default_factory=utcnow)


class Hypothesis(SQLModel, table=True):
    __tablename__ = "hypotheses"
    __table_args__ = (Index("ix_hyp_run_behavior", "run_id", "behavior_key"),)
    id: str = Field(default_factory=new_id, primary_key=True)
    run_id: str = Field(foreign_key="runs.id")
    behavior_key: str
    rule: dict[str, Any] = _json()
    source: str  # "deterministic" | "llm:<provider>"
    status: str = "proposed"  # proposed | consistent | refuted | confirmed
    supporting_observation_ids: list[str] = _json(list)
    contradicting_observation_ids: list[str] = _json(list)
    superseded_by: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class LLMCall(SQLModel, table=True):
    __tablename__ = "llm_calls"
    id: str = Field(default_factory=new_id, primary_key=True)
    run_id: str = Field(foreign_key="runs.id", index=True)
    purpose: str
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0
    ok: bool = True
    error: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


class Decision(SQLModel, table=True):
    __tablename__ = "decisions"
    __table_args__ = (UniqueConstraint("run_id", "seq"),)
    id: str = Field(default_factory=new_id, primary_key=True)
    run_id: str = Field(foreign_key="runs.id", index=True)
    seq: int
    kind: str
    reason: str
    data: dict[str, Any] | None = _json(None)
    created_at: datetime = Field(default_factory=utcnow)


class SpecVersion(SQLModel, table=True):
    __tablename__ = "specs"
    __table_args__ = (UniqueConstraint("run_id", "version"),)
    id: str = Field(default_factory=new_id, primary_key=True)
    run_id: str = Field(foreign_key="runs.id", index=True)
    version: int
    spec: dict[str, Any] = _json()
    created_at: datetime = Field(default_factory=utcnow)


class DiffResult(SQLModel, table=True):
    __tablename__ = "diff_results"
    id: str = Field(default_factory=new_id, primary_key=True)
    spec_id: str = Field(foreign_key="specs.id", index=True)
    test_set: str  # "validation" | "heldout"
    case_id: str | None = None
    stratum: str | None = None
    request: dict[str, Any] = _json()
    target_outcome: dict[str, Any] = _json()
    replica_outcome: dict[str, Any] = _json()
    match: bool
    category: str | None = None  # primary mismatch category
    rule_family: str | None = None
    mismatches: list[Any] = _json(list)  # every mismatch: {category, path, target, replica}
    created_at: datetime = Field(default_factory=utcnow)
