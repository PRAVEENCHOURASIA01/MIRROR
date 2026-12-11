"""The replica: a generic FastAPI app that serves a spec by evaluating its rules.

It knows nothing about any target. On start it loads the spec named by
``MIRROR_SPEC_PATH`` (read-only), registers one route per endpoint and answers every
request with ``rules.evaluate_raw``. It has no network access to the target and needs no
LLM.

Responses carry the evaluator trace in ``x-mirror-trace`` (a JSON list, e.g.
``["validation:a:range"]``). Differential testing uses it to attribute a mismatch to the
rule that produced the replica's answer. Headers are never compared with the target.
When the spec cannot answer (an ``EvaluationError``: e.g. no rule for a non-object body),
the replica returns 500 with code ``replica_error`` and ``x-mirror-replica-error: 1``:
an honest "unknown", never a guess.

Run: ``MIRROR_SPEC_PATH=spec.json uvicorn mirror.replica.app:app``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response

from mirror.errors import EvaluationError
from mirror.jsonutil import dumps, loads, wire
from mirror.rules import EndpointRules, evaluate_raw, parse_endpoint

TRACE_HEADER = "x-mirror-trace"
ERROR_HEADER = "x-mirror-replica-error"


def _respond(status: int, body: Any, headers: dict[str, str]) -> Response:
    return Response(
        content=dumps(wire(body)),
        status_code=status,
        media_type="application/json",
        headers=headers,
    )


def _route(app: FastAPI, endpoint: EndpointRules) -> None:
    async def handle(request: Request) -> Response:
        try:
            outcome = evaluate_raw(endpoint, await request.body())
        except EvaluationError as exc:
            body = {"error": {"code": "replica_error", "message": str(exc)}}
            return _respond(500, body, {ERROR_HEADER: "1"})
        return _respond(outcome.status, outcome.body, {TRACE_HEADER: dumps(list(outcome.trace))})

    app.add_api_route(endpoint.path, handle, methods=[endpoint.method])


def create_app(spec: dict[str, Any]) -> FastAPI:
    app = FastAPI(title="mirror-replica", docs_url=None, redoc_url=None, openapi_url=None)
    for entry in spec["endpoints"]:
        _route(app, parse_endpoint(entry["executable"]))

    async def health() -> Response:
        return _respond(200, {"status": "ok", "target": spec.get("target")}, {})

    app.add_api_route("/__mirror/health", health, methods=["GET"])
    return app


def load_spec(path: Path) -> dict[str, Any]:
    data = loads(path.read_text())
    if not isinstance(data, dict) or "endpoints" not in data:
        raise ValueError(f"{path} is not a MIRROR spec")
    return data


def _from_env() -> FastAPI:
    path = os.environ.get("MIRROR_SPEC_PATH")
    if not path:
        raise SystemExit("MIRROR_SPEC_PATH is not set")
    return create_app(load_spec(Path(path)))


def __getattr__(name: str) -> Any:
    # ``uvicorn mirror.replica.app:app`` builds the app lazily, so importing this module
    # (tests, the sandbox runner) needs no spec.
    if name == "app":
        return _from_env()
    raise AttributeError(name)
