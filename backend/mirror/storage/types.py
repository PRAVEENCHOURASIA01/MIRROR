"""SQLAlchemy column type that stores JSON with exact Decimals."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Dialect, Text
from sqlalchemy.types import TypeDecorator

from mirror.jsonutil import dumps, loads


class DecimalJSON(TypeDecorator[Any]):
    """JSON in a TEXT column, via ``mirror.jsonutil`` (no float round-trip)."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        return None if value is None else dumps(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> Any:
        return None if value is None else loads(value)
