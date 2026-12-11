.PHONY: test lint typecheck contracts check targets
export PYTHONPATH := backend:.

test:
	uv run pytest -q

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
