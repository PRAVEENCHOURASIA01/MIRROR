"""Thin HTTP adapter in front of a local OPA server (examples/opa/README.md).

OPA's data API wraps documents: POST /v1/data/insurance/quote {"input": <body>} answers
{"result": <quote>}. This adapter only removes that envelope:

    POST /quote <body>  ->  200 <quote>

Nothing else changes by default. OPA answers 200 for a denied quote too
({"allow": false, "reasons": [...]}), and the adapter keeps that: it is how OPA is
normally deployed. With DENY_STATUS=422 a denied quote is answered with that status and
the same body (run 2 in the README; `mirror doctor` recommends it).
Numbers pass through as exact JSON text (no float conversion).

Run: OPA_URL=http://127.0.0.1:8181 uv run uvicorn adapter:app --port 9100
"""

from __future__ import annotations

import os

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response

OPA_URL = os.environ.get("OPA_URL", "http://127.0.0.1:8181")
DOCUMENT = "/v1/data/insurance/quote"
DENY_STATUS = int(os.environ.get("DENY_STATUS", "200"))

app = FastAPI(title="OPA insurance adapter")
client = httpx.Client(base_url=OPA_URL, timeout=10)


@app.post("/quote")
async def quote(request: Request) -> Response:
    raw = (await request.body()).decode() or "null"
    # Splice the body into the envelope as text, so numbers are never re-encoded.
    r = client.post(
        DOCUMENT, content=f'{{"input":{raw}}}', headers={"content-type": "application/json"}
    )
    if r.status_code != 200:
        return Response(r.content, r.status_code, media_type="application/json")
    text = r.text.strip()
    prefix = '{"result":'
    if not text.startswith(prefix):  # {} when the document is undefined
        return Response('{"error":"undefined"}', 500, media_type="application/json")
    quote = text[len(prefix) : -1]
    denied = quote.startswith('{"allow":false')
    return Response(quote, DENY_STATUS if denied else 200, media_type="application/json")
