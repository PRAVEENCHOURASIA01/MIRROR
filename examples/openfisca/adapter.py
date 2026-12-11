"""Flat HTTP adapter in front of a local OpenFisca (country template) server.

MIRROR's surfaces are flat JSON objects; OpenFisca's /calculate takes nested
"situations" (entities → variables → periods). This adapter is the only translation:

    POST /person {"salary": n, "age": n, "pension": n}
      → OpenFisca person for period PERIOD (fields that are absent are not sent,
        so OpenFisca's own defaults apply; other values are passed through as is)
      ← {"income_tax", "social_security_contribution", "basic_income"}

One deliberate change: OpenFisca computes in 32-bit floats (3333.33 * 0.15 comes back
as 499.99954), so money outputs are rounded to cents, half-up, from the float's
shortest repr. That rounding is part of this target and MIRROR has to discover it.
OpenFisca's 400 errors are flattened to {"error": "<field>: <message>"}.

Run: OPENFISCA_URL=http://127.0.0.1:5011 uvicorn adapter:app --port 9000
"""

from __future__ import annotations

import json
import os
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response

OPENFISCA_URL = os.environ.get("OPENFISCA_URL", "http://127.0.0.1:5011")
PERIOD = "2024-01"
INPUTS = ("salary", "age", "pension")
OUTPUTS = ("income_tax", "social_security_contribution", "basic_income")
CENT = Decimal("0.01")

app = FastAPI(title="OpenFisca flat adapter")
client = httpx.Client(base_url=OPENFISCA_URL, timeout=10)


def _encode(body: Any) -> str:
    """JSON with Decimals written as exact numbers (never through float)."""
    if isinstance(body, Decimal):
        return str(body)
    if isinstance(body, dict):
        return "{" + ",".join(f"{json.dumps(k)}:{_encode(v)}" for k, v in body.items()) + "}"
    if isinstance(body, list):
        return "[" + ",".join(_encode(v) for v in body) + "]"
    return json.dumps(body)


def _respond(status: int, body: Any) -> Response:
    return Response(_encode(body), status, media_type="application/json")


def _cents(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    return Decimal(repr(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def _first_error(node: Any, path: str = "") -> str:
    if isinstance(node, str):
        return f"{path}: {node}" if path else node
    if isinstance(node, dict):
        for key, child in node.items():
            if key in ("persons", "p", "households", "h", PERIOD):
                found = _first_error(child, path)
            else:
                found = _first_error(child, key)
            if found:
                return found
    if isinstance(node, list):
        for child in node:
            found = _first_error(child, path)
            if found:
                return found
    return ""


@app.post("/person")
async def person(request: Request) -> Response:
    try:
        body = json.loads(await request.body())
    except ValueError:
        return _respond(400, {"error": "body is not valid JSON"})
    if not isinstance(body, dict):
        return _respond(400, {"error": "body must be a JSON object"})

    p: dict[str, Any] = {name: {PERIOD: body[name]} for name in INPUTS if name in body}
    p.update({name: {PERIOD: None} for name in OUTPUTS})
    situation = {"persons": {"p": p}, "households": {"h": {"adults": ["p"]}}}

    r = client.post("/calculate", json=situation)
    try:
        answer = r.json()
    except ValueError:
        return _respond(502, {"error": "openfisca returned non-JSON"})
    if r.status_code != 200:
        return _respond(r.status_code, {"error": _first_error(answer) or "invalid request"})

    values = answer["persons"]["p"]
    return _respond(200, {name: _cents(values[name][PERIOD]) for name in OUTPUTS})
