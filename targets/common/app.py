"""Shared FastAPI wiring for the reference targets."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request, Response

from targets.common.jsonio import json_response, parse_body


def seed_from_env(name: str = "TARGET_SEED") -> int:
    raw = os.environ.get(name, "0")
    try:
        return int(raw)
    except ValueError as exc:
        raise SystemExit(f"{name} must be an integer, got {raw!r}") from exc


def build_app(
    title: str, path: str, handler: Callable[[Any], tuple[int, dict[str, Any]]]
) -> FastAPI:
    # docs/openapi disabled: the surface description MIRROR receives lives in surfaces/.
    app = FastAPI(title=title, docs_url=None, redoc_url=None, openapi_url=None)

    @app.post(path)
    async def endpoint(request: Request) -> Response:
        try:
            payload = parse_body(await request.body())
        except ValueError:
            return json_response(
                400,
                {"error": {"code": "invalid_json", "field": None, "message": "invalid JSON"}},
            )
        status, body = handler(payload)
        return json_response(status, body)

    @app.get("/health")
    async def health() -> Response:
        return json_response(200, {"status": "ok"})

    return app
