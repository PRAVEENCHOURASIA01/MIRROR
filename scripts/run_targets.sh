#!/usr/bin/env bash
# Start both reference targets on localhost. Usage: scripts/run_targets.sh [seed]
set -euo pipefail
cd "$(dirname "$0")/.."
SEED="${1:-0}"
CALC_PORT="${CALC_PORT:-8101}"
PRICING_PORT="${PRICING_PORT:-8102}"
TARGET_SEED="$SEED" uv run uvicorn targets.calculator.app:app --host 127.0.0.1 --port "$CALC_PORT" --log-level warning &
TARGET_SEED="$SEED" uv run uvicorn targets.pricing.app:app --host 127.0.0.1 --port "$PRICING_PORT" --log-level warning &
trap 'kill $(jobs -p) 2>/dev/null' EXIT INT TERM
echo "calculator: http://127.0.0.1:$CALC_PORT/calculate  pricing: http://127.0.0.1:$PRICING_PORT/quote  (seed $SEED)"
wait
