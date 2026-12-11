#!/usr/bin/env bash
# Acceptance demo (SPEC §8): both targets → discovery (deterministic, no LLM keys) →
# spec → sandboxed replica → differential tests on the held-out set → report.
# MIRROR_REPLICA_MODE=docker|local_unsandboxed|auto (default auto: docker if available).
set -euo pipefail
cd "$(dirname "$0")/.."
unset ANTHROPIC_API_KEY OPENAI_API_KEY MIRROR_ANTHROPIC_API_KEY
PYTHONPATH=backend:. exec uv run python -m evaluation.demo "$@"
