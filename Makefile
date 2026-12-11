.PHONY: test test-slow lint typecheck contracts check targets demo benchmark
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
