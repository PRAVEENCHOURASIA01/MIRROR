"""Secret redaction applied to anything that is stored or logged."""

from __future__ import annotations

from collections.abc import Iterable

from mirror.jsonutil import JSON

REDACTED = "***REDACTED***"


class Redactor:
    def __init__(self, header_names: Iterable[str], key_substrings: Iterable[str]) -> None:
        self._headers = {h.lower() for h in header_names}
        self._keys = tuple(k.lower() for k in key_substrings)

    def is_secret_key(self, key: str) -> bool:
        lowered = key.lower()
        return any(s in lowered for s in self._keys)

    def headers(self, headers: dict[str, str]) -> dict[str, str]:
        return {
            k: REDACTED if k.lower() in self._headers or self.is_secret_key(k) else v
            for k, v in headers.items()
        }

    def json(self, value: JSON) -> JSON:
        if isinstance(value, dict):
            return {
                k: REDACTED if self.is_secret_key(k) else self.json(v) for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.json(v) for v in value]
        return value

    def query(self, query: dict[str, str]) -> dict[str, str]:
        return {k: REDACTED if self.is_secret_key(k) else v for k, v in query.items()}
