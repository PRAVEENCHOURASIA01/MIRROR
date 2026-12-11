"""Request/response value objects for the black-box client."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from mirror.jsonutil import JSON

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
TransportError = Literal["timeout", "connection", "protocol"]


@dataclass(frozen=True)
class RequestSpec:
    """One request MIRROR wants to send.

    ``json_body`` is the normal case. ``raw_body`` exists for experiments that need a
    malformed or non-JSON body; at most one of the two may be set. A missing field is
    expressed by leaving the key out of ``json_body``.
    """

    method: HttpMethod
    path: str
    json_body: JSON = None
    has_json_body: bool = False
    raw_body: bytes | None = None
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, method: HttpMethod, path: str, body: JSON, **kw: Any) -> RequestSpec:
        return cls(method=method, path=path, json_body=body, has_json_body=True, **kw)

    def __post_init__(self) -> None:
        if self.has_json_body and self.raw_body is not None:
            raise ValueError("set json_body or raw_body, not both")
        if not self.path.startswith("/"):
            raise ValueError("path must start with '/'")

    def to_record(self) -> dict[str, JSON]:
        record: dict[str, JSON] = {"method": self.method, "path": self.path}
        if self.query:
            record["query"] = dict(self.query)
        if self.headers:
            record["headers"] = dict(self.headers)
        if self.has_json_body:
            record["json"] = self.json_body
        elif self.raw_body is not None:
            record["raw"] = self.raw_body.decode("utf-8", errors="replace")
        return record

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> RequestSpec:
        base: dict[str, Any] = {
            "method": record["method"],
            "path": record["path"],
            "query": dict(record.get("query", {})),
            "headers": dict(record.get("headers", {})),
        }
        if "json" in record:
            return cls(json_body=record["json"], has_json_body=True, **base)
        if "raw" in record:
            return cls(raw_body=str(record["raw"]).encode(), **base)
        return cls(**base)


@dataclass(frozen=True)
class ResponseData:
    status: int
    headers: dict[str, str]
    body: JSON  # parsed JSON, or None if the body was empty or not JSON
    body_is_json: bool
    raw_text: str


@dataclass(frozen=True)
class Exchange:
    """A request (already redacted) and what came back."""

    request: dict[str, JSON]
    response: ResponseData | None
    duration_ms: float
    transport_error: TransportError | None = None
    error_detail: str | None = None
