"""HTTPX black-box client.

Sends exactly what it is asked to send (no retries, no redirects, no body rewriting),
and returns status, headers, parsed body and latency. Transport failures become a
recorded ``Exchange`` with ``transport_error`` set, not an exception: a timeout is
itself an observation.
"""

from __future__ import annotations

import time
from typing import Self

import httpx

from mirror.client.models import Exchange, RequestSpec, ResponseData, TransportError
from mirror.client.redaction import Redactor
from mirror.config import Settings
from mirror.errors import ClientError
from mirror.jsonutil import dumps, loads
from mirror.logging import get_logger

log = get_logger(__name__)


class BlackBoxClient:
    def __init__(
        self,
        base_url: str,
        redactor: Redactor,
        *,
        timeout_s: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ClientError(f"base_url must be http(s): {base_url!r}")
        self._redactor = redactor
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout_s,
            follow_redirects=False,
            transport=transport,
        )

    @classmethod
    def from_settings(cls, base_url: str, settings: Settings, **kw: object) -> Self:
        redactor = Redactor(settings.redact_headers, settings.redact_key_substrings)
        return cls(base_url, redactor, timeout_s=settings.http_timeout_s, **kw)  # type: ignore[arg-type]

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def redact(self, spec: RequestSpec) -> dict[str, object]:
        record = spec.to_record()
        if "headers" in record:
            record["headers"] = self._redactor.headers(spec.headers)
        if "query" in record:
            record["query"] = self._redactor.query(spec.query)
        if "json" in record:
            record["json"] = self._redactor.json(spec.json_body)
        return record

    def send(self, spec: RequestSpec) -> Exchange:
        headers = dict(spec.headers)
        content: bytes | None = None
        if spec.has_json_body:
            content = dumps(spec.json_body).encode()
            headers.setdefault("content-type", "application/json")
        elif spec.raw_body is not None:
            content = spec.raw_body

        redacted = self.redact(spec)
        start = time.perf_counter()
        error: TransportError | None = None
        detail: str | None = None
        response: ResponseData | None = None
        try:
            resp = self._http.request(
                spec.method, spec.path, content=content, params=spec.query, headers=headers
            )
            response = self._to_response(resp)
        except httpx.TimeoutException as exc:
            error, detail = "timeout", type(exc).__name__
        except httpx.TransportError as exc:
            # ConnectError, ReadError, RemoteProtocolError, ... (all subclasses)
            error = "connection" if isinstance(exc, httpx.NetworkError) else "protocol"
            detail = type(exc).__name__
        duration_ms = (time.perf_counter() - start) * 1000

        log.debug(
            "exchange",
            method=spec.method,
            path=spec.path,
            status=response.status if response else None,
            transport_error=error,
            duration_ms=round(duration_ms, 2),
        )
        return Exchange(redacted, response, duration_ms, error, detail)

    def _to_response(self, resp: httpx.Response) -> ResponseData:
        text = resp.text
        body: object = None
        is_json = False
        if text:
            try:
                body = loads(text)
                is_json = True
            except ValueError:
                body = None
        headers = self._redactor.headers({k.lower(): v for k, v in resp.headers.items()})
        return ResponseData(resp.status_code, headers, body, is_json, text if not is_json else "")
