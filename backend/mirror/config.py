"""Runtime configuration, from environment variables (prefix ``MIRROR_``) or ``.env``."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MIRROR_", env_file=".env", extra="ignore")

    db_path: Path = Path("mirror.db")
    provider: Literal["deterministic", "anthropic"] = "deterministic"
    # Model IDs live only in config (standing rule 3). No default on purpose.
    anthropic_model: str | None = None

    http_timeout_s: float = Field(default=10.0, gt=0)
    # Header names and JSON keys whose values are replaced before anything is stored or logged.
    redact_headers: frozenset[str] = frozenset(
        {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
    )
    redact_key_substrings: frozenset[str] = frozenset(
        {"password", "secret", "token", "api_key", "apikey"}
    )
    log_level: str = "INFO"
    log_json: bool = False


def get_settings() -> Settings:
    return Settings()
