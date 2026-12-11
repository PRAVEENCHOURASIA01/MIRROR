"""Runtime configuration, from environment variables (prefix ``MIRROR_``) or ``.env``."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MIRROR_", env_file=".env", extra="ignore")

    db_path: Path = Path("mirror.db")
    targets_path: Path = Path("config/targets.json")
    frontend_dist: Path = Path("frontend/dist")  # served by the API when it exists
    provider: Literal["deterministic", "anthropic"] = "deterministic"
    # Model IDs live only in config (standing rule 3). No default on purpose.
    anthropic_model: str | None = None
    # Read from ANTHROPIC_API_KEY (the SDK's own variable), never logged or stored.
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    # Prices in USD per million tokens, for cost *estimates* in llm_calls. Prices change
    # and differ per model, so they live in config; unset means "cost unknown" (recorded
    # as 0 with a warning), never a guessed number.
    llm_price_input_per_mtok: Decimal | None = None
    llm_price_output_per_mtok: Decimal | None = None
    llm_price_cache_write_per_mtok: Decimal | None = None
    llm_price_cache_read_per_mtok: Decimal | None = None
    llm_max_output_tokens: int = Field(default=4096, gt=0)
    llm_top_k_observations: int = Field(default=40, gt=0)  # bounded context per call

    # Refinement loop budgets and stopping conditions (mirror.loop.budget.Budgets).
    budget_experiments: int = Field(default=500, gt=0)
    budget_tokens: int = Field(default=200_000, ge=0)
    max_iterations: int = Field(default=20, gt=0)
    experiments_per_iteration: int = Field(default=50, gt=0)
    validation_size: int = Field(default=40, ge=0)
    target_compatibility: float | None = Field(default=None, gt=0, le=1)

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
