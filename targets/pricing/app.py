"""Pricing-engine target. Run: ``TARGET_SEED=7 uvicorn targets.pricing.app:app``."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from targets.common.app import build_app, seed_from_env
from targets.pricing.rules import PricingConfig, evaluate


def create_app(seed: int) -> FastAPI:
    cfg = PricingConfig.from_seed(seed)

    def handle(payload: Any) -> tuple[int, dict[str, Any]]:
        result = evaluate(cfg, payload)
        return result.status, result.body

    return build_app("pricing", "/quote", handle)


app = create_app(seed_from_env())
