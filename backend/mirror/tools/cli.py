"""Command-line interface: ``python -m mirror.tools.cli`` (``make mirror ARGS=...``).

Idea borrowed from REA, whose CLI runs the same steps as its agent interface. Every
command here uses the same code as the dashboard (``RunManager``, the repository,
``doctor``, ``explain``), so a CLI run and a dashboard run are the same thing and show up
in both.

    mirror doctor  --url http://127.0.0.1:9000 --surface surfaces/x.json
    mirror run     --url http://127.0.0.1:9000 --surface surfaces/x.json [--budget 500]
    mirror runs
    mirror spec    <run-id> [--out spec.json]
    mirror explain <run-id> [--json]
    mirror import-har capture.har --target name --out surfaces/name.json
    mirror mcp     # serve these as MCP tools over stdio (needs the ``mcp`` group)

Exit status: 0 success, 1 a check or run failed, 2 bad usage.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mirror.api.runner import PROVIDERS, RunManager, RunRequest, run_summary
from mirror.api.targets import TargetConfig, load_targets, surface_for_run
from mirror.client import Redactor
from mirror.config import Settings, get_settings
from mirror.errors import ConfigError, MirrorError, StorageError
from mirror.jsonutil import dumps
from mirror.storage import Repository, make_engine
from mirror.strategies import STRATEGIES
from mirror.tools.doctor import DoctorReport, diagnose
from mirror.tools.explain import explain
from mirror.tools.har import import_har, write_surface

ROOT = Path(__file__).resolve().parents[3]
ICON = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL"}


class Context:
    """Settings, the database and the known targets, built once per command."""

    def __init__(self, db: Path | None) -> None:
        self.settings: Settings = get_settings()
        path = db or self.settings.db_path
        self.db = path if path.is_absolute() else ROOT / path
        self.repo = Repository(make_engine(self.db))
        tp = self.settings.targets_path
        try:
            self.targets = load_targets(tp if tp.is_absolute() else ROOT / tp)
        except ConfigError:
            self.targets = {}

    def resolve(self, path: Path) -> Path:
        return path if path.is_absolute() else (Path.cwd() / path).resolve()


def _print_doctor(report: DoctorReport) -> None:
    print(f"doctor: {report.target}")
    for c in report.checks:
        print(f"  [{ICON[c.status]}] {c.name}: {c.detail}")
    print("  ready" if report.ok else "  NOT READY: fix the failed checks first")


def cmd_doctor(ctx: Context, a: argparse.Namespace) -> int:
    report = diagnose(a.url, ctx.resolve(a.surface), ctx.settings)
    if a.json:
        print(json.dumps(report.to_json(), indent=2))
    else:
        _print_doctor(report)
    return 0 if report.ok else 1


def _target(ctx: Context, a: argparse.Namespace) -> TargetConfig:
    if a.target:
        if a.target not in ctx.targets:
            raise ConfigError(f"unknown target {a.target!r}; known: {', '.join(ctx.targets)}")
        return ctx.targets[a.target]
    if not (a.url and a.surface):
        raise ConfigError("give --target NAME, or --url and --surface")
    surface = ctx.resolve(a.surface)
    name = a.name or surface.stem
    return TargetConfig(name=name, base_url=a.url, surface=surface)


def cmd_run(ctx: Context, a: argparse.Namespace) -> int:
    target = _target(ctx, a)
    surface = target.surface if target.surface.is_absolute() else ROOT / target.surface
    if not a.skip_doctor:
        report = diagnose(target.base_url, surface, ctx.settings)
        _print_doctor(report)
        if not report.ok:
            return 1
    targets = {**ctx.targets, target.name: target}
    manager = RunManager(ctx.repo, ctx.settings, targets, ROOT)
    run_id = manager.start(
        RunRequest(
            target=target.name,
            provider=a.provider,
            strategy=a.strategy,
            budget=a.budget,
            seed=a.seed,
        )
    )
    print(f"run {run_id} started on {target.name} ({target.base_url}), database {ctx.db}")
    shown = 0
    while manager.is_active(run_id):
        manager.join(run_id, timeout=1.0)
        shown = _progress(ctx.repo, run_id, shown)
    _progress(ctx.repo, run_id, shown)
    s = run_summary(ctx.repo, run_id, False)
    print(
        f"{s['status']}: {s['experiments']} experiments, {s['iterations']} iterations; "
        f"stop reason: {s['stop_reason']}"
    )
    specs = ctx.repo.specs(run_id)
    if specs:
        spec = specs[-1].spec
        rules = [r for ep in spec.get("endpoints", []) for r in ep.get("rules", [])]
        labels: dict[str, int] = {}
        for r in rules:
            labels[r["label"]] = labels.get(r["label"], 0) + 1
        print(
            "spec v{}: {} ; {} unresolved".format(
                specs[-1].version,
                ", ".join(f"{n} {k}" for k, n in sorted(labels.items())) or "no rules",
                len(spec.get("unresolved", [])),
            )
        )
        print(f"next: mirror spec {run_id}   |   mirror explain {run_id}")
    return 0 if s["status"] == "finished" else 1


def _progress(repo: Repository, run_id: str, shown: int) -> int:
    decisions = repo.decisions(run_id)
    for d in decisions[shown:]:
        if d.kind in ("iteration_finished", "replica_validated", "stopped", "failed"):
            print(f"  {d.kind}: {d.reason}")
    return len(decisions)


def cmd_runs(ctx: Context, a: argparse.Namespace) -> int:
    for r in ctx.repo.list_runs():
        s = run_summary(ctx.repo, r.id, False)
        print(
            f"{r.id}  {r.target:<12} {s['status']:<11} {s['experiments']:>5} exp  "
            f"{r.strategy:<16} {r.created_at:%Y-%m-%d %H:%M}"
        )
    return 0


def _run(ctx: Context, run_id: str) -> Any:
    matches = [r for r in ctx.repo.list_runs() if r.id.startswith(run_id)]
    if len(matches) != 1:
        raise ConfigError(f"run id {run_id!r} matches {len(matches)} runs")
    return matches[0]


def cmd_spec(ctx: Context, a: argparse.Namespace) -> int:
    run = _run(ctx, a.run_id)
    specs = ctx.repo.specs(run.id)
    if not specs:
        print("no spec yet", file=sys.stderr)
        return 1
    text = dumps(specs[-1].spec)
    if a.out:
        ctx.resolve(a.out).write_text(text + "\n")
        print(f"spec v{specs[-1].version} written to {a.out}")
    else:
        print(text)
    return 0


def cmd_explain(ctx: Context, a: argparse.Namespace) -> int:
    run = _run(ctx, a.run_id)
    endpoint = surface_for_run(run, ctx.targets, ROOT)
    report = explain(ctx.repo, run.id, endpoint)
    print(json.dumps(report.to_json(), indent=2) if a.json else report.markdown())
    return 0


def cmd_import_har(ctx: Context, a: argparse.Namespace) -> int:
    s = ctx.settings
    result = import_har(
        ctx.resolve(a.har),
        a.target,
        Redactor(s.redact_headers, s.redact_key_substrings),
        origin=a.origin,
    )
    out = ctx.resolve(a.out)
    write_surface(result, out)
    print(f"surface written to {out}")
    for line in result.summary():
        print(f"  {line}")
    local = [u for u in result.base_urls if "127.0.0.1" in u or "localhost" in u]
    if local:
        print(f"next: mirror doctor --url {local[0]} --surface {a.out}")
    return 0


def cmd_mcp(ctx: Context, a: argparse.Namespace) -> int:
    from mirror.tools.mcp_server import build_server

    build_server(ctx.db).run("stdio")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mirror", description="Black-box behavior discovery.")
    p.add_argument("--db", type=Path, default=None, help="SQLite database (MIRROR_DB_PATH)")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="pre-flight checks on a local target")
    d.add_argument("--url", required=True)
    d.add_argument("--surface", type=Path, required=True)
    d.add_argument("--json", action="store_true")
    d.set_defaults(fn=cmd_doctor)

    r = sub.add_parser("run", help="discover a target's behavior")
    r.add_argument("--target", help="a name from config/targets.json")
    r.add_argument("--url")
    r.add_argument("--surface", type=Path)
    r.add_argument("--name", help="target name to record (default: surface file name)")
    r.add_argument("--budget", type=int, default=500)
    r.add_argument("--strategy", choices=STRATEGIES, default="mirror_ig")
    r.add_argument("--provider", choices=PROVIDERS, default="deterministic")
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--skip-doctor", action="store_true")
    r.set_defaults(fn=cmd_run)

    sub.add_parser("runs", help="list runs").set_defaults(fn=cmd_runs)

    s = sub.add_parser("spec", help="print a run's latest spec")
    s.add_argument("run_id")
    s.add_argument("--out", type=Path)
    s.set_defaults(fn=cmd_spec)

    e = sub.add_parser("explain", help="why behaviors are unresolved, what would settle them")
    e.add_argument("run_id")
    e.add_argument("--json", action="store_true")
    e.set_defaults(fn=cmd_explain)

    h = sub.add_parser("import-har", help="write a surface from recorded traffic")
    h.add_argument("har", type=Path)
    h.add_argument("--target", required=True, help="name for the surface")
    h.add_argument("--out", type=Path, required=True)
    h.add_argument("--origin", help="scheme://host:port to keep (default: busiest local one)")
    h.set_defaults(fn=cmd_import_har)

    sub.add_parser("mcp", help="serve MIRROR as MCP tools over stdio").set_defaults(fn=cmd_mcp)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        return int(a.fn(Context(a.db), a))
    except (ConfigError, StorageError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except MirrorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
