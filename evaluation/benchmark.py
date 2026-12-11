"""Benchmark (SPEC §6): strategies, targets and seeds at equal experiment budgets.

Usage::

    make benchmark                                    # the committed configuration
    PYTHONPATH=backend:. uv run python -m evaluation.benchmark \\
        --seeds 0-9 --budgets 150,400 --workers 4 --out evaluation/results/phase7_benchmark

Every run gets a fresh target process (HTTP only) and a fresh SQLite database. It runs
the refinement loop with the strategy's selection, then measures:

- **experiments used:** target requests sent. Each run's budget is a cap, and a strategy
  may stop early.
- **rule discovery accuracy:** ``evaluation.discovery_accuracy`` (validation families)
  and ``evaluation.computation_accuracy`` (computation families). Accuracy is
  correct / (correct + wrong + missed); expected gaps are reported separately.
- **held-out compatibility:** the final spec in the replica (``local_unsandboxed``),
  against the target on 500 held-out cases. Overall, per stratum, and mismatches per
  rule family.
- **edge-case coverage:** ``evaluation.edge_coverage``.
- **LLM tokens and estimated cost:** from ``llm_calls`` (no LLM strategy runs without a
  key).
- **wall-clock time:** refinement only; held-out measurement excluded.

MIRROR's own validation set is off (``validation_size=0``) for every strategy, so the
whole budget goes to selection: the claim under test is "information-gain selection
beats random/boundary selection at equal budget" (architecture, decision P4).
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from mirror.client import BlackBoxClient, Redactor
from mirror.difftest.engine import judge
from mirror.difftest.normalize import load_normalizations
from mirror.difftest.report import summarize
from mirror.hypotheses.families import default_families
from mirror.jsonutil import dumps
from mirror.logging import configure_logging
from mirror.loop.budget import Budgets
from mirror.loop.executor import ExperimentExecutor
from mirror.loop.refine import Refinement
from mirror.reasoning import DeterministicProvider
from mirror.replica.sandbox import collect_pairs
from mirror.storage import Repository, make_engine
from mirror.strategies import STRATEGIES, make_strategy
from mirror.surface import load_surface

from evaluation.computation_accuracy import score_computation
from evaluation.discovery_accuracy import score_report
from evaluation.edge_coverage import coverage
from evaluation.heldout import generate
from evaluation.run_discovery import code_fingerprint, live_target

REPO = Path(__file__).resolve().parents[1]
LLM_KEYS = ("ANTHROPIC_API_KEY",)


def run_one(target: str, seed: int, strategy: str, budget: int) -> dict[str, Any]:
    configure_logging("ERROR")
    endpoint = load_surface(REPO / "surfaces" / f"{target}.json").endpoints[0]
    budgets = Budgets(experiments=budget, validation_size=0, max_iterations=10_000)
    with live_target(target, seed) as url, tempfile.TemporaryDirectory() as tmp:
        repo = Repository(make_engine(Path(tmp) / "run.db"))
        run = repo.create_run(
            target=target, base_url=url, provider="deterministic", strategy=strategy, seed=seed
        )
        families = default_families()
        scorer, selector = make_strategy(strategy, endpoint, seed)
        with BlackBoxClient(url, Redactor(set(), set())) as client:
            started = time.perf_counter()
            result = Refinement(
                repo, ExperimentExecutor(repo, client, target), endpoint, run.id,
                DeterministicProvider(families), scorer, families, budgets,
                target=target, seed=seed, selector=selector,
            ).run()  # fmt: skip
            elapsed = time.perf_counter() - started
        report, spec = result.report, result.spec
        assert report is not None and spec is not None
        requests = [o.request.get("json") for o in repo.observations(run.id)]
        calls = repo.llm_calls(run.id)
        spec_path = Path(tmp) / "spec.json"
        spec_path.write_text(dumps(spec.model_dump(mode="python")))
        cases = [c.to_json() for c in generate(target, seed)]
        pairs = collect_pairs(spec_path, cases, url, "local_unsandboxed")
    normalizations = load_normalizations(REPO / "config" / "normalizations.json")
    compat = summarize(judge(pairs, spec.endpoints[0], normalizations))
    verdicts = score_report(target, seed, report.behaviors) + score_computation(
        target, seed, report.behaviors
    )
    return {
        "target": target,
        "seed": seed,
        "strategy": strategy,
        "budget": budget,
        "experiments": report.experiments,
        "stop_reason": result.stop_reason,
        "wall_clock_s": round(elapsed, 2),
        "llm_tokens": sum(c.input_tokens + c.output_tokens for c in calls),
        "llm_cost_usd": round(sum(c.estimated_cost_usd for c in calls), 6),
        "verdicts": [
            {"key": v.key, "family": v.family, "verdict": v.verdict, "status": v.status}
            for v in verdicts
        ],
        "heldout": compat.to_json(),
        "edge_coverage": coverage(target, seed, requests),
    }


# ---------------------------------------------------------------------- summary


def accuracy(verdicts: list[dict[str, Any]], family: str | None = None) -> float | None:
    c = Counter(v["verdict"] for v in verdicts if family is None or v["family"] == family)
    scored = c["correct"] + c["wrong"] + c["missed"]
    return c["correct"] / scored if scored else None


def _ms(values: list[float], pct: bool = True) -> str:
    if not values:
        return "n/a"
    m = statistics.mean(values)
    s = statistics.stdev(values) if len(values) > 1 else 0.0
    return f"{m:.1%} ± {s:.1%}" if pct else f"{m:.1f} ± {s:.1f}"


def render(results: list[dict[str, Any]], llm_note: str) -> str:
    groups: dict[tuple[str, int, str], list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        groups[(r["target"], r["budget"], r["strategy"])].append(r)
    order = {s: i for i, s in enumerate(STRATEGIES)}
    keys = sorted(groups, key=lambda k: (k[0], k[1], order.get(k[2], 99)))
    lines = [
        "| target | budget | strategy | seeds | experiments used | rule accuracy | "
        "held-out agreement | edge coverage | LLM tokens | wall-clock (s) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for k in keys:
        rs = groups[k]
        acc = [a for r in rs if (a := accuracy(r["verdicts"])) is not None]
        lines.append(
            f"| {k[0]} | {k[1]} | {k[2]} | {len(rs)} | "
            f"{_ms([r['experiments'] for r in rs], pct=False)} | {_ms(acc)} | "
            f"{_ms([r['heldout']['score'] for r in rs])} | "
            f"{_ms([r['edge_coverage']['fraction'] for r in rs])} | "
            f"{statistics.mean(r['llm_tokens'] for r in rs):.0f} | "
            f"{_ms([r['wall_clock_s'] for r in rs], pct=False)} |"
        )
    lines += ["", f"LLM strategy (`mirror_ig` with the Anthropic provider): {llm_note}", ""]

    lines += ["## Rule discovery accuracy per family", ""]
    families = sorted({v["family"] for r in results for v in r["verdicts"]})
    lines += ["| target | budget | strategy | " + " | ".join(families) + " |"]
    lines += ["|---|---|---|" + "---|" * len(families)]
    for k in keys:
        rs = groups[k]
        cells = []
        for f in families:
            vals = [a for r in rs if (a := accuracy(r["verdicts"], f)) is not None]
            cells.append(f"{statistics.mean(vals):.0%}" if vals else "-")
        lines.append(f"| {k[0]} | {k[1]} | {k[2]} | " + " | ".join(cells) + " |")
    lines += ["", "Mean over seeds of correct / (correct + wrong + missed); - = family absent.", ""]

    lines += ["## Held-out agreement per stratum", ""]
    strata = sorted({s for r in results for s in r["heldout"]["by_stratum"]})
    lines += ["| target | budget | strategy | " + " | ".join(strata) + " |"]
    lines += ["|---|---|---|" + "---|" * len(strata)]
    for k in keys:
        rs = groups[k]
        cells = []
        for s in strata:
            vals = [r["heldout"]["by_stratum"][s]["score"] for r in rs
                    if s in r["heldout"]["by_stratum"]]  # fmt: skip
            cells.append(f"{statistics.mean(vals):.0%}" if vals else "-")
        lines.append(f"| {k[0]} | {k[1]} | {k[2]} | " + " | ".join(cells) + " |")

    lines += ["", "## Held-out mismatches per rule family (mean count per run)", ""]
    fams = sorted({f for r in results for f in r["heldout"]["mismatches_by_family"]})
    lines += ["| target | budget | strategy | " + " | ".join(fams) + " |"]
    lines += ["|---|---|---|" + "---|" * len(fams)]
    for k in keys:
        rs = groups[k]
        cells = [
            f"{statistics.mean(r['heldout']['mismatches_by_family'].get(f, 0) for r in rs):.1f}"
            for f in fams
        ]
        lines.append(f"| {k[0]} | {k[1]} | {k[2]} | " + " | ".join(cells) + " |")

    lines += ["", "## MIRROR (mirror_ig) vs each baseline, paired by seed (held-out)", ""]
    lines += ["| target | budget | vs | wins | ties | losses | mean difference |"]
    lines += ["|---|---|---|---|---|---|---|"]
    for target, budget in sorted({(k[0], k[1]) for k in keys}):
        mine = {
            r["seed"]: r["heldout"]["score"] for r in groups.get((target, budget, "mirror_ig"), [])
        }
        for other in STRATEGIES:
            if other == "mirror_ig" or (target, budget, other) not in groups:
                continue
            theirs = {r["seed"]: r["heldout"]["score"] for r in groups[(target, budget, other)]}
            seeds = sorted(set(mine) & set(theirs))
            if not seeds:
                continue
            diffs = [mine[s] - theirs[s] for s in seeds]
            wins = sum(d > 0 for d in diffs)
            ties = sum(d == 0 for d in diffs)
            lines.append(
                f"| {target} | {budget} | {other} | {wins} | {ties} | "
                f"{len(diffs) - wins - ties} | {statistics.mean(diffs):+.1%} |"
            )
    return "\n".join(lines) + "\n"


def _seeds(spec: str) -> list[int]:
    if "-" in spec:
        lo, hi = spec.split("-")
        return list(range(int(lo), int(hi) + 1))
    return [int(s) for s in spec.split(",")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--targets", default="calculator,pricing")
    parser.add_argument("--strategies", default=",".join(STRATEGIES))
    parser.add_argument("--seeds", default="0-9")
    parser.add_argument("--budgets", default="150,400")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path, default=REPO / "evaluation/results/phase7_benchmark")
    args = parser.parse_args()
    jobs = [
        (t, s, st, int(b))
        for t in args.targets.split(",")
        for b in args.budgets.split(",")
        for st in args.strategies.split(",")
        for s in _seeds(args.seeds)
    ]
    llm_note = (
        "not run: ANTHROPIC_API_KEY is not set."
        if not os.environ.get("ANTHROPIC_API_KEY")
        else "not run: the benchmark does not yet run the LLM strategy."
    )
    started = time.perf_counter()
    results: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_one, *job): job for job in jobs}
        for i, fut in enumerate(as_completed(futures), 1):
            job = futures[fut]
            r = fut.result()
            results.append(r)
            print(
                f"[{i}/{len(jobs)}] {job[0]} seed {job[1]} {job[2]} budget {job[3]}: "
                f"{r['experiments']} exp, held-out {r['heldout']['score']:.1%}, "
                f"{r['wall_clock_s']}s",
                flush=True,
            )
    results.sort(key=lambda r: (r["target"], r["budget"], r["strategy"], r["seed"]))
    args.out.mkdir(parents=True, exist_ok=True)
    meta = {
        "code_fingerprint": code_fingerprint(),
        "jobs": len(jobs),
        "total_wall_clock_s": round(time.perf_counter() - started, 1),
        "workers": args.workers,
        "llm": llm_note,
    }
    (args.out / "results.json").write_text(
        json.dumps({"meta": meta, "results": results}, indent=1) + "\n"
    )
    header = (
        f"# Benchmark results\n\nCode fingerprint `{meta['code_fingerprint']}`; {len(jobs)} "
        f"runs; generated by `python -m evaluation.benchmark` (do not edit by hand). "
        "Mean ± std across seeds. Each run: a fresh target process and database; the "
        "refinement loop with the strategy's selection; the final spec in the replica, "
        "measured on 500 held-out requests. Held-out agreement is exact on status and JSON "
        "body; it measures these test sets only and is not a claim of full replication.\n\n"
    )
    text = header + render(results, llm_note)
    (args.out / "summary.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
