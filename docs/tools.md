# Operator tools: doctor, CLI, explain, HAR import, MCP server

These were added after phase 9. The ideas come from [REA](https://github.com/morluto/rea),
a white-box reverse-engineering tool for agents: readiness checks before work starts, one
CLI and one MCP server over the same code, and "what would settle this?" explanations.
All of them sit in `backend/mirror/tools/` and only call the engine. None of them can mark
a rule confirmed.

| tool | entry points | what it does |
|---|---|---|
| doctor | `mirror doctor`, `GET /api/targets/{name}/doctor`, MCP `doctor` | pre-flight checks: local target, surface loads, target reachable, seed example accepted, **deterministic** (3 identical requests, identical responses), **error style** (do bad requests get an error status?), response fields vs surface, replica sandbox |
| run | `mirror run`, MCP `start_run` | runs doctor first and refuses on a failed check, then the same `RunManager` the dashboard uses |
| explain | `mirror explain RUN`, `GET /api/runs/{id}/explain`, MCP `explain_run` | per unresolved behavior: hypothesis counts, the closest candidates with their first contradiction, the family's limit, and shape hints measured from single-field experiments (linear, step function, piecewise-linear) |
| import-har | `mirror import-har FILE --target NAME --out surfaces/x.json` | writes a surface from recorded browser traffic: JSON POST/PUT/PATCH bodies of one origin, nominal types by majority, up to 3 seed examples from 2xx responses. Secret-looking fields are dropped; headers and query strings are never read |
| MCP server | `mirror mcp` (stdio) | tools: doctor, start_run, run_status, list_runs, get_spec, explain_run, stop_run |

The CLI is `python -m mirror.tools.cli` (`make mirror ARGS="..."`). The MCP SDK is an
optional dependency group (`mcp`), and an import contract keeps it inside
`mirror.tools.mcp_server`. To register the server with Claude Code:

```bash
claude mcp add mirror -- uv --directory /path/to/MIRROR run python -m mirror.tools.cli mcp
```

## Limits

- The determinism check is three identical requests before the run. It catches request
  ids and timestamps, but not randomness that rarely shows, and nothing is checked during
  the run.
- The error-style check sends two requests (no fields; every field an object) and only
  warns. An API whose valid and invalid responses have the same keys is not detected.
- Shape hints are measurements, not rules. A rounded linear function can show as
  "piecewise-linear" (examples/opa/README.md), and too few points give no hint.
- HAR import uses one origin per surface: the busiest loopback origin unless `--origin`
  is given. Field names that look secret are dropped even when they are not secrets.
