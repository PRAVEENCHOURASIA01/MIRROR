.PHONY: test test-slow lint typecheck contracts check targets demo benchmark frontend frontend-check dashboard dashboard-api mirror
export PYTHONPATH := backend:.

test:
	uv run pytest -q

test-slow:
	uv run pytest -q -m slow

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy targets evaluation backend

contracts:
	uv run lint-imports

check: lint typecheck contracts test

targets:
	scripts/run_targets.sh $(SEED)

demo:
	scripts/demo.sh $(ARGS)

benchmark:
	PYTHONPATH=$(PYTHONPATH) uv run python -m evaluation.benchmark $(ARGS)

frontend:
	cd frontend && npm ci && npm run build

frontend-check:
	cd frontend && npm run typecheck && npm test

# API on :8000, serving the built frontend at http://127.0.0.1:8000
dashboard: frontend dashboard-api

dashboard-api:
	uv run uvicorn mirror.api.app:app --app-dir backend --host 127.0.0.1 --port 8000

# CLI: make mirror ARGS="doctor --url http://127.0.0.1:9000 --surface surfaces/x.json"
mirror:
	uv run python -m mirror.tools.cli $(ARGS)
