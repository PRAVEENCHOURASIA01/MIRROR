"""Run validation-rule discovery against live targets over several seeds and score it.

Usage::

    PYTHONPATH=backend:. uv run python -m evaluation.run_discovery --target calculator \
        --seeds 0-9 --budget 500 --scorer info_gain --out evaluation/results/discovery

Each (target, seed) gets a fresh target process (reached only over HTTP) and a fresh
SQLite database. Results are written as JSON plus a Markdown summary. Nothing is
invented: every number in the output comes from this run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

import httpx
from mirror.client import BlackBoxClient, Redactor
from mirror.experiment.scoring import HeuristicScorer, InfoGainScorer
from mirror.hypotheses.families import default_families
from mirror.loop.driver import Discovery, DiscoveryConfig
from mirror.loop.executor import ExperimentExecutor
from mirror.reasoning import DeterministicProvider
from mirror.storage import Repository, make_engine
from mirror.surface import load_surface

from evaluation.discovery_accuracy import score_report

REPO = Path(__file__).resolve().parents[1]
APPS = {"calculator": "targets.calculator.app:app", "pricing": "targets.pricing.app:app"}


@contextmanager
def live_target(target: str, seed: int) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "TARGET_SEED": str(seed), "PYTHONPATH": str(REPO)}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            APPS[target],
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=REPO,
        env=env,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                httpx.get(f"{url}/health", timeout=0.5)
                break
            except httpx.TransportError:
                time.sleep(0.1)
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def run_one(target: str, seed: int, budget: int, scorer_name: str) -> dict[str, Any]:
    surface = load_surface(REPO / "surfaces" / f"{target}.json")
    endpoint = surface.endpoints[0]
    with live_target(target, seed) as url, tempfile.TemporaryDirectory() as tmp:
        repo = Repository(make_engine(Path(tmp) / "run.db"))
        run = repo.create_run(
            target=target,
            base_url=url,
            provider="deterministic",
            strategy=f"mirror_{scorer_name}",
            seed=seed,
        )
        families = default_families()
        scorer = InfoGainScorer() if scorer_name == "info_gain" else HeuristicScorer()
        with BlackBoxClient(url, Redactor(set(), set())) as client:
            started = time.perf_counter()
            report = Discovery(
                repo,
                ExperimentExecutor(repo, client, target),
                endpoint,
                run.id,
                DeterministicProvider(families),
                scorer,
                families,
                DiscoveryConfig(budget=budget),
            ).run()
            elapsed = time.perf_counter() - started
    verdicts = score_report(target, seed, report.behaviors)
    return {
        "target": target,
        "seed": seed,
        "scorer": scorer_name,
        "budget": budget,
        "experiments": report.experiments,
        "stop_reason": report.stop_reason,
        "wall_clock_s": round(elapsed, 2),
        "verdicts": [asdict(v) for v in verdicts],
    }


def code_fingerprint() -> str:
    """sha1 over MIRROR's sources and the surfaces: which code produced these numbers."""
    digest = hashlib.sha1()
    for path in sorted(
        [*(REPO / "backend" / "mirror").rglob("*.py"), *(REPO / "surfaces").glob("*.json")]
    ):
        digest.update(str(path.relative_to(REPO)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def summarize(results: list[dict[str, Any]]) -> str:
    lines = [
        "| target | scorer | seeds | experiments (mean ± std) | correct | wrong | missed "
        "| expected gap | time s (mean) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        groups[(r["target"], r["scorer"])].append(r)
    family_lines = ["", "| target | scorer | family | correct / judged |", "|---|---|---|---|"]
    for (target, scorer), rs in sorted(groups.items()):
        exps = [r["experiments"] for r in rs]
        counts: Counter[str] = Counter(v["verdict"] for r in rs for v in r["verdicts"])
        std = statistics.stdev(exps) if len(exps) > 1 else 0.0
        lines.append(
            f"| {target} | {scorer} | {len(rs)} | {statistics.mean(exps):.1f} ± {std:.1f} | "
            f"{counts['correct']} | {counts['wrong']} | {counts['missed']} | "
            f"{counts['expected_gap']} | "
            f"{statistics.mean(r['wall_clock_s'] for r in rs):.1f} |"
        )
        per_family: dict[str, Counter[str]] = defaultdict(Counter)
        for r in rs:
            for v in r["verdicts"]:
                per_family[v["family"]][v["verdict"]] += 1
        for fam, c in sorted(per_family.items()):
            judged = c["correct"] + c["wrong"] + c["missed"]
            family_lines.append(f"| {target} | {scorer} | {fam} | {c['correct']} / {judged} |")
    problems = ["", "Non-correct verdicts:", ""]
    for r in results:
        for v in r["verdicts"]:
            if v["verdict"] in ("wrong", "missed"):
                problems.append(
                    f"- {r['target']} seed {r['seed']} ({r['scorer']}): `{v['key']}` "
                    f"{v['verdict']} [{v['status']}]: {v['detail']}"
                )
    return "\n".join(lines + family_lines + problems) + "\n"


def _seeds(spec: str) -> list[int]:
    if "-" in spec:
        lo, hi = spec.split("-")
        return list(range(int(lo), int(hi) + 1))
    return [int(s) for s in spec.split(",")]


def main() -> None:
    from mirror.logging import configure_logging

    configure_logging("WARNING")
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=sorted(APPS), action="append", required=True)
    parser.add_argument("--seeds", default="0-4")
    parser.add_argument("--budget", type=int, default=500)
    parser.add_argument("--scorer", choices=["info_gain", "heuristic"], action="append")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    fingerprint = code_fingerprint()  # taken before running: the code that ran
    results = []
    for target in args.target:
        for scorer in args.scorer or ["info_gain"]:
            for seed in _seeds(args.seeds):
                r = run_one(target, seed, args.budget, scorer)
                ok = sum(v["verdict"] == "correct" for v in r["verdicts"])
                print(
                    f"{target} seed {seed} {scorer}: {r['experiments']} experiments, "
                    f"{ok}/{len(r['verdicts'])} correct, {r['wall_clock_s']}s",
                    flush=True,
                )
                results.append(r)
    args.out.mkdir(parents=True, exist_ok=True)
    meta = {"code_fingerprint": fingerprint, "budget": args.budget, "seeds": args.seeds}
    (args.out / "results.json").write_text(json.dumps({"meta": meta, "runs": results}, indent=1))
    header = (
        f"Code fingerprint `{fingerprint}`, budget {args.budget}, seeds {args.seeds}. "
        "Generated by `python -m evaluation.run_discovery`; do not edit by hand.\n\n"
    )
    (args.out / "summary.md").write_text(header + summarize(results))
    print(summarize(results))


if __name__ == "__main__":
    main()
