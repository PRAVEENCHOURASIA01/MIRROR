"""End-to-end acceptance demo (SPEC §8), with no LLM API keys.

For each target: start it (a separate process, reached only over HTTP) → run the
refinement loop with the deterministic provider (discovery in iterations, spec rebuilt
and checked against MIRROR's own validation inputs each time; everything stored in
SQLite) → take the final spec → start
the replica in the sandbox → run differential tests on the held-out set → print the
compatibility report.

Usage::

    make demo                      # or: scripts/demo.sh
    PYTHONPATH=backend:. uv run python -m evaluation.demo --seed 3 --mode auto

Everything is written under ``--out`` (default ``demo_output/``): ``mirror.db`` and, per
target, ``spec.json``, ``heldout.json``, ``pairs.json`` and ``report.md``. It lives in
``evaluation/`` because the held-out set does: MIRROR itself never sees ground truth.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from mirror.client import BlackBoxClient, Redactor
from mirror.difftest.engine import judge, to_rows
from mirror.difftest.normalize import load_normalizations
from mirror.difftest.report import render, summarize
from mirror.experiment.scoring import InfoGainScorer
from mirror.hypotheses.families import default_families
from mirror.jsonutil import dumps
from mirror.logging import configure_logging
from mirror.loop.budget import Budgets
from mirror.loop.executor import ExperimentExecutor
from mirror.loop.refine import Refinement
from mirror.reasoning import DeterministicProvider
from mirror.replica.sandbox import UNSANDBOXED_WARNING, choose_mode, collect_pairs
from mirror.storage import Repository, make_engine
from mirror.surface import load_surface

from evaluation.heldout import generate
from evaluation.run_discovery import live_target

REPO = Path(__file__).resolve().parents[1]
LLM_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MIRROR_ANTHROPIC_API_KEY")


def run_target(
    target: str, seed: int, budget: int, mode: str, out: Path, repo: Repository
) -> dict[str, Any]:
    surface = load_surface(REPO / "surfaces" / f"{target}.json")
    endpoint = surface.endpoints[0]
    tdir = out / target
    tdir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    with live_target(target, seed) as url:
        print(f"[{target}] target started at {url} (seed {seed})", flush=True)
        run = repo.create_run(
            target=target, base_url=url, provider="deterministic", strategy="mirror_ig",
            seed=seed,
        )  # fmt: skip
        families = default_families()
        budgets = Budgets(experiments=budget)
        with BlackBoxClient(url, Redactor(set(), set())) as client:
            result = Refinement(
                repo,
                ExperimentExecutor(repo, client, target),
                endpoint,
                run.id,
                DeterministicProvider(families),
                InfoGainScorer(),
                families,
                budgets,
                target=target,
                seed=seed,
            ).run()
        report, spec = result.report, result.spec
        assert report is not None and spec is not None
        confirmed = sum(b.status == "confirmed" for b in report.behaviors)
        for it in result.iterations:
            v = it.validation
            score = f"{v['matched']}/{v['total']}" if v else "n/a"
            print(
                f"[{target}] iteration {it.iteration}: {it.experiments} target requests, "
                f"spec v{it.spec_version}, validation agreement {score}",
                flush=True,
            )
        print(
            f"[{target}] refinement stopped: {result.stop_reason}; {report.experiments} "
            f"target requests ({budgets.validation_size} of them validation inputs), "
            f"{confirmed} behaviors confirmed",
            flush=True,
        )
        spec_json = spec.model_dump(mode="python")
        version = repo.specs(run.id)[-1]
        spec_path = tdir / "spec.json"
        spec_path.write_text(dumps(spec_json))
        print(f"[{target}] spec v{version.version} written to {spec_path}", flush=True)

        cases = [c.to_json() for c in generate(target, seed)]
        (tdir / "heldout.json").write_text(dumps(cases))
        print(f"[{target}] replica sandbox: {mode}; {len(cases)} held-out cases", flush=True)
        pairs = collect_pairs(spec_path, cases, url, mode)  # type: ignore[arg-type]
    (tdir / "pairs.json").write_text(dumps(pairs))
    normalizations = load_normalizations(REPO / "config" / "normalizations.json")
    judged = judge(pairs, spec.endpoints[0], normalizations)
    repo.add_diff_results(to_rows(version.id, "heldout", judged))
    compat = summarize(judged)
    sandbox = mode if mode == "docker" else f"{mode} (WARNING: not isolated)"
    text = render(spec, compat, judged, test_set="held-out", sandbox=sandbox)
    (tdir / "report.md").write_text(text)
    print("\n" + text, flush=True)
    return {
        "target": target,
        "seed": seed,
        "experiments": report.experiments,
        "iterations": len(result.iterations),
        "stop_reason": result.stop_reason,
        "validation": result.iterations[-1].validation if result.iterations else None,
        "confirmed": confirmed,
        "compatibility": compat.to_json(),
        "seconds": round(time.perf_counter() - started, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target", action="append", choices=["calculator", "pricing"])
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--budget", type=int, default=500)
    parser.add_argument("--mode", default=None, help="docker | local_unsandboxed | auto")
    parser.add_argument("--out", type=Path, default=REPO / "demo_output")
    args = parser.parse_args()
    configure_logging("WARNING")

    present = [k for k in LLM_KEYS if os.environ.get(k)]
    if present:
        raise SystemExit(f"acceptance demo runs with no LLM keys; unset {', '.join(present)}")
    print("LLM API keys: none set; provider: deterministic", flush=True)
    mode = choose_mode(args.mode)
    if mode == "local_unsandboxed":
        print(f"WARNING: {UNSANDBOXED_WARNING}", flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    db = args.out / "mirror.db"
    db.unlink(missing_ok=True)
    repo = Repository(make_engine(db))
    results = [
        run_target(t, args.seed, args.budget, mode, args.out, repo)
        for t in (args.target or ["calculator", "pricing"])
    ]
    (args.out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    print("Summary:")
    ok = True
    for r in results:
        c = r["compatibility"]
        print(
            f"  {r['target']}: {r['confirmed']} behaviors confirmed in {r['experiments']} "
            f"experiments; held-out agreement {c['matched']}/{c['total']} "
            f"({c['score']:.1%}); {r['seconds']}s"
        )
        ok = ok and r["confirmed"] > 0 and c["total"] > 0
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
