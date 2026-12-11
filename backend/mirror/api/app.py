"""Dashboard API (architecture §6). All JSON, all under ``/api``; the built frontend is
served from ``/`` when ``frontend/dist`` exists.

Responses are encoded with ``mirror.jsonutil``, not FastAPI's encoder, so numbers from
the target (Decimals) reach the browser exactly as observed: ``2.50`` stays ``2.50``.
Floats MIRROR computes itself (scores, costs) are sent as their shortest decimal form.
The API never returns secrets: the settings view says only whether a key is configured.

Run it with ``make dashboard`` (it builds the frontend first if needed).
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from mirror.api.runner import PROVIDERS, RunManager, RunRequest, run_summary
from mirror.api.targets import TargetConfig, load_targets, surface_for_run
from mirror.config import Settings, get_settings
from mirror.errors import ConfigError, StorageError
from mirror.jsonutil import dumps
from mirror.storage import Repository, make_engine
from mirror.strategies import STRATEGIES
from mirror.tools.doctor import diagnose
from mirror.tools.explain import explain

REPO_ROOT = Path(__file__).resolve().parents[3]


def wire(value: Any) -> Any:
    """Make a value encodable by ``jsonutil.dumps``: floats become exact decimals of
    their shortest repr, datetimes ISO strings, tuples lists."""
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): wire(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [wire(v) for v in value]
    return value


class ExactJSON(Response):
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return dumps(wire(content)).encode()


class StartRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str
    provider: str = "deterministic"
    strategy: str = "mirror_ig"
    budget: int = Field(default=500, ge=10, le=5000)
    seed: int = Field(default=0, ge=0)
    token_budget: int | None = Field(default=None, ge=0)


def _reachable(url: str) -> bool:
    try:
        httpx.get(url, timeout=0.5)
    except httpx.HTTPError:
        return False
    return True


def create_app(
    repo: Repository,
    manager: RunManager,
    targets: dict[str, TargetConfig],
    settings: Settings,
    frontend_dist: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="MIRROR dashboard API", default_response_class=ExactJSON)

    def _run_or_404(run_id: str) -> Any:
        try:
            return repo.get_run(run_id)
        except StorageError as exc:
            raise HTTPException(404, f"run {run_id} not found") from exc

    def _spec_or_404(spec_id: str) -> Any:
        spec = repo.get_spec(spec_id)
        if spec is None:
            raise HTTPException(404, f"spec {spec_id} not found")
        return spec

    # ----------------------------------------------------------------- meta

    @app.get("/api/meta")
    def meta() -> Any:
        return {
            "providers": list(PROVIDERS),
            "strategies": list(STRATEGIES),
            "anthropic_configured": settings.anthropic_api_key is not None
            and bool(settings.anthropic_model),
            "defaults": {"budget": settings.budget_experiments, "tokens": settings.budget_tokens},
        }

    @app.get("/api/targets/{name}/doctor")
    def doctor(name: str) -> Any:
        target = targets.get(name)
        if target is None:
            raise HTTPException(404, f"target {name!r} not configured")
        surface = target.surface if target.surface.is_absolute() else REPO_ROOT / target.surface
        return diagnose(target.base_url, surface, settings).to_json()

    @app.get("/api/targets")
    def list_targets() -> Any:
        return [
            {"name": t.name, "base_url": t.base_url, "reachable": _reachable(t.base_url)}
            for t in targets.values()
        ]

    # ----------------------------------------------------------------- runs

    @app.get("/api/runs")
    def list_runs() -> Any:
        return [run_summary(repo, r.id, manager.is_active(r.id)) for r in repo.list_runs()]

    @app.post("/api/runs", status_code=201)
    def start_run(body: StartRun) -> Any:
        try:
            run_id = manager.start(RunRequest(**body.model_dump()))
        except ConfigError as exc:
            raise HTTPException(400, str(exc)) from exc
        return run_summary(repo, run_id, True)

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: str) -> Any:
        _run_or_404(run_id)
        try:
            manager.resume(run_id)
        except ConfigError as exc:
            raise HTTPException(409, str(exc)) from exc
        return run_summary(repo, run_id, True)

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> Any:
        _run_or_404(run_id)
        if not manager.stop(run_id):
            raise HTTPException(409, f"run {run_id} is not running")
        return {"stopping": True}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> Any:
        _run_or_404(run_id)
        return run_summary(repo, run_id, manager.is_active(run_id))

    @app.get("/api/runs/{run_id}/experiments")
    def experiments(
        run_id: str,
        cursor: int = Query(0, ge=0, description="return experiments with seq > cursor"),
        limit: int = Query(200, ge=1, le=1000),
        surprising: bool | None = None,
    ) -> Any:
        _run_or_404(run_id)
        obs = {o.experiment_id: o for o in repo.observations(run_id)}
        rows = []
        for e in repo.experiments(run_id):
            if e.seq <= cursor:
                continue
            o = obs.get(e.id)
            if surprising is not None and (o is not None and o.surprising) != surprising:
                continue
            rows.append(
                {
                    "seq": e.seq,
                    "status": e.status,
                    "behavior_key": e.behavior_key,
                    "category": e.category,
                    "reason": e.reason,
                    "score": e.score,
                    "scorer": e.scorer,
                    "request": e.request.get("json"),
                    "hypotheses": len(e.hypothesis_ids),
                    "response_status": o.status if o else None,
                    "response": (o.body if o.body_is_json else o.raw_text) if o else None,
                    "surprising": bool(o and o.surprising),
                    "duration_ms": o.duration_ms if o else None,
                    "created_at": e.created_at,
                }
            )
            if len(rows) >= limit:
                break
        next_cursor = rows[-1]["seq"] if len(rows) == limit else None
        return {"items": rows, "next_cursor": next_cursor}

    @app.get("/api/runs/{run_id}/hypotheses")
    def hypotheses(
        run_id: str,
        behavior_key: str | None = None,
        limit: int = Query(50, ge=1, le=1000),
        refuted_limit: int = Query(50, ge=0, le=1000),
    ) -> Any:
        """Without ``behavior_key``: one summary per behavior (counts by status and
        source, the spec label), counted in SQL. With it: that behavior's hypotheses as
        well: at most ``limit`` surviving ones, then at most ``refuted_limit`` refuted or
        superseded ones; ``hidden`` says how many were left out. A lookup family can hold
        ~10k refuted candidates and ~150 surviving ones of ~5 KB each, so sending them
        all on every 2 s poll is not an option."""
        _run_or_404(run_id)
        labels, notes = _spec_labels(repo, run_id)
        absent = "not in spec" if labels else "open"
        absent_note = (
            "the latest spec doesn't use this behavior; another program may cover the same value"
            if labels
            else None
        )
        summary: dict[str, dict[str, Any]] = {}
        for key, status, source, n in repo.hypothesis_counts(run_id):
            if behavior_key is not None and key != behavior_key:
                continue
            g = summary.setdefault(
                key,
                {
                    "behavior_key": key,
                    "family": key.split("::")[1] if "::" in key else None,
                    "label": labels.get(key, absent),
                    "note": notes.get(key, absent_note if key not in labels else None),
                    "counts": Counter[str](),
                    "sources": Counter[str](),
                },
            )
            g["counts"][status] += n
            g["sources"][source] += n
        if behavior_key is None:
            return [summary[k] for k in sorted(summary)]
        if behavior_key not in summary:
            raise HTTPException(404, f"no hypotheses for {behavior_key!r}")
        exp_seq = {e.id: e.seq for e in repo.experiments(run_id)}
        seq_of = {o.id: exp_seq.get(o.experiment_id) for o in repo.observations(run_id)}
        hyps = sorted(repo.hypotheses(run_id, behavior_key), key=_hyp_order)
        alive = [h for h in hyps if not _dead(h)][:limit]
        dead = [h for h in hyps if _dead(h)][:refuted_limit]
        return {
            **summary[behavior_key],
            "hypotheses": [_hyp_view(h, seq_of) for h in alive + dead],
            "hidden": len(hyps) - len(alive) - len(dead),
        }

    @app.get("/api/runs/{run_id}/timeline")
    def timeline(run_id: str) -> Any:
        """Every hypothesis's life in experiment numbers, columnar, for the 3D replay.

        ``born``: the last experiment planned before the hypothesis was stored.
        ``died``: its first contradicting experiment if it is refuted (never before
        ``born``: a candidate refuted by existing evidence dies the moment it appears),
        else null. Superseded hypotheses have no recorded time; they carry status
        ``superseded`` and ``died`` null, and the client shows them as inactive."""
        _run_or_404(run_id)
        exps = repo.experiments(run_id)
        planned = [e.created_at for e in exps]
        exp_seq = {e.id: e.seq for e in exps}
        seq_of = {o.id: exp_seq.get(o.experiment_id) for o in repo.observations(run_id)}
        labels, _ = _spec_labels(repo, run_id)
        keys: dict[str, int] = {}
        cols: dict[str, list[Any]] = {"behavior": [], "born": [], "died": [], "status": [],
                                      "llm": []}  # fmt: skip
        for row in repo.hypothesis_lifecycle(run_id):
            key = row["behavior_key"]
            idx = keys.setdefault(key, len(keys))
            born = exps[i - 1].seq if (i := bisect_right(planned, row["created_at"])) else 0
            status = "superseded" if row["superseded_by"] else row["status"]
            died = None
            if status == "refuted":
                hits = [s for o in row["contradicting_observation_ids"]
                        if (s := seq_of.get(o)) is not None]  # fmt: skip
                died = max(born, min(hits)) if hits else born
            cols["behavior"].append(idx)
            cols["born"].append(born)
            cols["died"].append(died)
            cols["status"].append(STATUS_CODES.index(status) if status in STATUS_CODES else 0)
            cols["llm"].append(int(row["source"].startswith("llm:")))
        behaviors = [
            {"key": k, "family": k.split("::")[1] if "::" in k else k,
             "field": "::".join(k.split("::")[2:]),
             "label": labels.get(k, "not in spec" if labels else "open")}
            for k in keys
        ]  # fmt: skip
        return {
            "max_seq": exps[-1].seq if exps else 0,
            "statuses": list(STATUS_CODES),
            "behaviors": behaviors,
            **cols,
        }

    @app.get("/api/runs/{run_id}/decisions")
    def decisions(run_id: str) -> Any:
        _run_or_404(run_id)
        return [
            {"seq": d.seq, "kind": d.kind, "reason": d.reason, "data": d.data,
             "created_at": d.created_at}
            for d in repo.decisions(run_id)
        ]  # fmt: skip

    @app.get("/api/runs/{run_id}/llm_calls")
    def llm_calls(run_id: str) -> Any:
        _run_or_404(run_id)
        return [
            {"purpose": c.purpose, "provider": c.provider, "model": c.model,
             "input_tokens": c.input_tokens, "output_tokens": c.output_tokens,
             "estimated_cost_usd": c.estimated_cost_usd, "latency_ms": c.latency_ms,
             "ok": c.ok, "error": c.error, "created_at": c.created_at}
            for c in repo.llm_calls(run_id)
        ]  # fmt: skip

    # ----------------------------------------------------------------- specs

    @app.get("/api/runs/{run_id}/explain")
    def explain_run(run_id: str) -> Any:
        run = _run_or_404(run_id)
        try:
            endpoint = surface_for_run(run, targets, REPO_ROOT)
        except ConfigError as exc:
            raise HTTPException(409, str(exc)) from exc
        return explain(repo, run_id, endpoint).to_json()

    @app.get("/api/runs/{run_id}/spec")
    def latest_spec(run_id: str) -> Any:
        _run_or_404(run_id)
        specs = repo.specs(run_id)
        if not specs:
            raise HTTPException(404, "no spec built yet")
        s = specs[-1]
        return {"id": s.id, "version": s.version, "versions": len(specs), "spec": s.spec}

    @app.get("/api/runs/{run_id}/specs")
    def spec_versions(run_id: str) -> Any:
        _run_or_404(run_id)
        out = []
        for s in repo.specs(run_id):
            rows = repo.diff_results(s.id)
            rules = [r for ep in s.spec.get("endpoints", []) for r in ep.get("rules", [])]
            out.append(
                {
                    "id": s.id,
                    "version": s.version,
                    "created_at": s.created_at,
                    "diff_total": len(rows),
                    "diff_matched": sum(r.match for r in rows),
                    "test_sets": sorted({r.test_set for r in rows}),
                    "confirmed": sum(r["label"] == "confirmed" for r in rules),
                    "inferred": sum(r["label"] == "inferred" for r in rules),
                    "unresolved": len(s.spec.get("unresolved", [])),
                }
            )
        return out

    @app.get("/api/specs/{spec_id}")
    def get_spec(spec_id: str) -> Any:
        s = _spec_or_404(spec_id)
        return {"id": s.id, "run_id": s.run_id, "version": s.version, "spec": s.spec}

    @app.get("/api/specs/{spec_id}/diff")
    def diff(
        spec_id: str,
        group_by: str = Query("category", pattern="^(category|rule_family|stratum)$"),
        test_set: str | None = None,
        examples: int = Query(20, ge=0, le=200),
    ) -> Any:
        _spec_or_404(spec_id)
        rows = repo.diff_results(spec_id, test_set)
        sets = sorted({r.test_set for r in rows})
        groups: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "matched": 0})
        for r in rows:
            key = (r.stratum if group_by == "stratum" else
                   r.category if group_by == "category" else r.rule_family)  # fmt: skip
            if group_by != "stratum" and r.match:
                continue  # categories and families describe mismatches only
            g = groups[key or "unknown"]
            g["total"] += 1
            g["matched"] += int(r.match)
        bad = [r for r in rows if not r.match][:examples]
        return {
            "spec_id": spec_id,
            "test_sets": sets,
            "test_set": test_set,
            "total": len(rows),
            "matched": sum(r.match for r in rows),
            "group_by": group_by,
            "groups": [{"key": k, **v} for k, v in sorted(groups.items(),
                                                          key=lambda kv: -kv[1]["total"])],
            "examples": [
                {"case_id": r.case_id, "stratum": r.stratum, "request": r.request,
                 "category": r.category, "rule_family": r.rule_family,
                 "mismatches": r.mismatches, "target": r.target_outcome,
                 "replica": r.replica_outcome}
                for r in bad
            ],
        }  # fmt: skip

    # ------------------------------------------------------------- frontend

    if frontend_dist is not None and (frontend_dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="assets")
        index = frontend_dist / "index.html"

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith("api/"):
                raise HTTPException(404)
            return FileResponse(index)

    return app


_STATUS_ORDER = {"confirmed": 0, "consistent": 1, "proposed": 2, "refuted": 3}


def _hyp_view(h: Any, seq_of: dict[str, int | None]) -> dict[str, Any]:
    """A hypothesis with its evidence as experiment sequence numbers: the first
    ``EVIDENCE_SHOWN`` of each list, plus its full length."""

    def seqs(ids: list[str]) -> list[int]:
        return sorted(s for i in ids if (s := seq_of.get(i)) is not None)[:EVIDENCE_SHOWN]

    return {
        "id": h.id,
        "rule": h.rule,
        "source": h.source,
        "status": "superseded" if h.superseded_by else h.status,
        "support": seqs(h.supporting_observation_ids),
        "support_total": len(h.supporting_observation_ids),
        "contradict": seqs(h.contradicting_observation_ids),
        "contradict_total": len(h.contradicting_observation_ids),
    }


EVIDENCE_SHOWN = 30
STATUS_CODES = ("proposed", "consistent", "confirmed", "refuted", "superseded")


def _dead(h: Any) -> bool:
    return bool(h.superseded_by) or h.status == "refuted"


def _spec_labels(repo: Repository, run_id: str) -> tuple[dict[str, str], dict[str, str]]:
    """Each behavior's label in the latest spec: confirmed / inferred / unresolved.
    Empty when no spec has been built yet."""
    labels: dict[str, str] = {}
    notes: dict[str, str] = {}
    specs = repo.specs(run_id)
    if specs:
        spec = specs[-1].spec
        for ep in spec.get("endpoints", []):
            for r in ep.get("rules", []):
                labels[r["behavior_key"]] = r["label"]
        for u in spec.get("unresolved", []):
            labels[u["behavior_key"]] = "unresolved"
            notes[u["behavior_key"]] = u["reason"]
    return labels, notes


def _hyp_order(h: Any) -> tuple[int, int, str]:
    return (1 if h.superseded_by else 0, _STATUS_ORDER.get(h.status, 9), h.id)


def build() -> FastAPI:
    settings = get_settings()
    root = REPO_ROOT
    targets_path = settings.targets_path
    targets = load_targets(targets_path if targets_path.is_absolute() else root / targets_path)
    db = settings.db_path if settings.db_path.is_absolute() else root / settings.db_path
    repo = Repository(make_engine(db))
    manager = RunManager(repo, settings, targets, root)
    dist = settings.frontend_dist
    return create_app(repo, manager, targets, settings, dist if dist.is_absolute() else root / dist)


def __getattr__(name: str) -> Any:
    """``uvicorn mirror.api.app:app`` builds the app from settings on first access."""
    if name == "app":
        app = build()
        globals()["app"] = app
        return app
    raise AttributeError(name)
