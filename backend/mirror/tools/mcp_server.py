"""MIRROR as MCP tools, so a coding agent can run it (``mirror mcp``).

Idea borrowed from REA, whose primary interface is an MCP server. An agent can ask
"what does my local API on port 9000 do?" and get MIRROR's confirmed rules back. The
engine stays LLM-free: MCP is just another way to call the same code as the CLI and the
dashboard, and nothing an agent sends can mark a rule confirmed.

Register with a client, e.g. Claude Code:

    claude mcp add mirror -- uv --directory /path/to/MIRROR run python -m mirror.tools.cli mcp

The ``mcp`` package is an optional dependency group; only this module imports it
(import contract).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from mirror.api.runner import RunManager, RunRequest, run_summary
from mirror.api.targets import TargetConfig, load_targets, surface_for_run
from mirror.config import get_settings
from mirror.errors import ConfigError
from mirror.jsonutil import dumps, loads
from mirror.storage import Repository, make_engine
from mirror.tools.doctor import diagnose
from mirror.tools.explain import explain

ROOT = Path(__file__).resolve().parents[3]
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

INSTRUCTIONS = """\
MIRROR discovers the behavior of a LOCAL HTTP JSON API by experimenting on it.
1. Write a surface file: endpoint, field names and nominal types, one valid example.
2. Call doctor, then start_run, then poll run_status until it is not running.
3. get_spec returns rules labelled confirmed / inferred / unresolved. Only 'confirmed'
   rules were checked by deterministic code against every observation.
4. explain says why behaviors are unresolved and what would settle them.
Only loopback targets (127.0.0.1, localhost, ::1) are accepted.
"""


def build_server(db: Path) -> MCPServer:
    settings = get_settings()
    repo = Repository(make_engine(db))
    tp = settings.targets_path
    try:
        targets = load_targets(tp if tp.is_absolute() else ROOT / tp)
    except ConfigError:
        targets = {}
    manager = RunManager(repo, settings, targets, ROOT)
    server = MCPServer(name="mirror", instructions=INSTRUCTIONS)

    def _path(p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else ROOT / path

    def _exact(value: Any) -> dict[str, Any]:
        # Exact numbers survive as JSON text round-trips; MCP clients get plain JSON.
        out: dict[str, Any] = loads(dumps(value))
        return out

    @server.tool(annotations=READ_ONLY)
    def doctor(url: str, surface: str) -> dict[str, Any]:
        """Pre-flight checks on a local target: reachable, seed example accepted,
        deterministic (same request, same response), response fields match."""
        return diagnose(url, _path(surface), settings).to_json()

    @server.tool()
    def start_run(
        url: str,
        surface: str,
        budget: int = 500,
        strategy: str = "mirror_ig",
        seed: int = 0,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Start a discovery run in the background. Runs doctor first and refuses to
        start if a check fails. Returns the run summary; poll run_status."""
        report = diagnose(url, _path(surface), settings)
        if not report.ok:
            return {"started": False, "doctor": report.to_json()}
        target = TargetConfig(
            name=name or _path(surface).stem, base_url=url, surface=_path(surface)
        )
        manager.targets[target.name] = target
        run_id = manager.start(
            RunRequest(target=target.name, strategy=strategy, budget=budget, seed=seed)
        )
        return {"started": True, **run_summary(repo, run_id, manager.is_active(run_id))}

    @server.tool(annotations=READ_ONLY)
    def run_status(run_id: str) -> dict[str, Any]:
        """Status, experiments used and stop reason of a run."""
        return _exact(run_summary(repo, run_id, manager.is_active(run_id)))

    @server.tool(annotations=READ_ONLY)
    def list_runs() -> list[dict[str, Any]]:
        """All runs in the database, newest first."""
        return [_exact(run_summary(repo, r.id, manager.is_active(r.id))) for r in repo.list_runs()]

    @server.tool(annotations=READ_ONLY)
    def get_spec(run_id: str, confirmed_only: bool = False) -> dict[str, Any]:
        """The latest spec: rules with labels (confirmed / inferred), unresolved
        behaviors and notes."""
        specs = repo.specs(run_id)
        if not specs:
            return {"version": None, "spec": None}
        spec = _exact(specs[-1].spec)
        if confirmed_only:
            for ep in spec.get("endpoints", []):
                ep["rules"] = [r for r in ep.get("rules", []) if r.get("label") == "confirmed"]
        return {"version": specs[-1].version, "spec": spec}

    @server.tool(annotations=READ_ONLY)
    def explain_run(run_id: str) -> dict[str, Any]:
        """Why each unresolved behavior is open, the closest candidates, and shape hints
        measured from the observations (hints are not rules)."""
        run = repo.get_run(run_id)
        return _exact(explain(repo, run_id, surface_for_run(run, manager.targets, ROOT)).to_json())

    @server.tool()
    def stop_run(run_id: str) -> dict[str, Any]:
        """Ask a running run to stop after its current experiment."""
        return {"stopping": manager.stop(run_id)}

    return server
