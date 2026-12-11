"""Helper process for test_resume.py: runs N experiments, optionally dying mid-flight.

Usage: crash_runner.py DB BASE_URL N [CRASH_AT]
If CRASH_AT is given, the process is killed with os._exit right after the response to
experiment number CRASH_AT arrives and *before* it is recorded: the worst moment.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from mirror.client import BlackBoxClient, Redactor, RequestSpec
from mirror.client.models import Exchange
from mirror.loop.executor import ExperimentExecutor
from mirror.storage import Repository, make_engine


def main() -> None:
    db, base_url, n = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    crash_at = int(sys.argv[4]) if len(sys.argv) > 4 else None
    repo = Repository(make_engine(db))
    runs = repo.list_runs()
    run_id = (
        runs[0].id
        if runs
        else repo.create_run(
            target="calculator",
            base_url=base_url,
            provider="deterministic",
            strategy="test",
            seed=0,
        ).id
    )

    client = BlackBoxClient(base_url, Redactor(set(), set()))
    sends = 0
    real_send = client.send

    def send(spec: RequestSpec) -> Exchange:
        nonlocal sends
        exchange = real_send(spec)
        sends += 1
        if crash_at is not None and sends == crash_at:
            os._exit(9)
        return exchange

    client.send = send  # type: ignore[method-assign]
    executor = ExperimentExecutor(repo, client, "calculator")
    executor.recover(run_id)
    while (i := len(repo.experiments(run_id))) < n:
        executor.execute(
            run_id, RequestSpec.json("POST", "/calculate", {"a": i, "b": 1, "op": "add"})
        )


if __name__ == "__main__":
    main()
