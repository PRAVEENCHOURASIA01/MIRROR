"""Calculator target. Run: ``TARGET_SEED=7 uvicorn targets.calculator.app:app``."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from targets.calculator.rules import CalculatorConfig, evaluate
from targets.common.app import build_app, seed_from_env


def create_app(seed: int) -> FastAPI:
    cfg = CalculatorConfig.from_seed(seed)

    def handle(payload: Any) -> tuple[int, dict[str, Any]]:
        result = evaluate(cfg, payload)
        return result.status, result.body

    return build_app("calculator", "/calculate", handle)


app = create_app(seed_from_env())
