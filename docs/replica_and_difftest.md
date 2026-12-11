# Spec, replica, sandbox and differential testing (Phase 5)

Code: `backend/mirror/spec/`, `backend/mirror/replica/`, `backend/mirror/difftest/`, `config/normalizations.json`, `docker/replica.Dockerfile`. The acceptance demo is `evaluation/demo.py` (`make demo`).

```mermaid
flowchart LR
  R[Discovery report] --> SB[spec.build_spec]
  SB --> SPEC[(spec.json + specs table)]
  SPEC -->|read-only mount| REP[Replica: mirror.replica.app]
  H[Held-out cases, evaluation/heldout.py] --> COL[difftest.collect]
  COL -->|HTTP| T[(Target)]
  COL -->|HTTP, internal network| REP
  COL --> P[(pairs)]
  P --> J[difftest.engine.judge: normalize, compare, attribute]
  J --> DB[(diff_results)]
  J --> RPT[difftest.report]
```

## Spec

`mirror.spec.build_spec` assembles the discovery report into one executable `EndpointRules` per endpoint. The order is: validation in surface field order, then precedence, then thresholds, then output programs. The module docstring explains why thresholds come before outputs. Per-value formulas (`formula::result@op=add`) are folded into one `Lookup` on their dispatch field.

The spec JSON (`mirror/spec/model.py`):

| key | content |
|---|---|
| `endpoints[].executable` | the `EndpointRules` document. This is **the only part the replica reads** |
| `endpoints[].rules` | every discovered rule with `behavior_key`, `family`, `label` (`confirmed`/`inferred`) and the discovery note. `NoConstraint` results are recorded here but add nothing executable |
| `endpoints[].outputs` | response key → the family whose program renders it (used to attribute mismatches) |
| `unresolved` | behaviors with no usable rule, with the reason |
| `notes` | known consequences, e.g. "error precedence unknown: fields are reported in surface order" |

Rules that would make the replica guess are left out on purpose. An inferred empty lookup table would reject every string. A response key with no program is left out of the response template, so its absence shows up as a `missing_field` mismatch instead of a made-up value. Each spec is saved as a new version in the `specs` table.

## Replica

`mirror.replica.app` is a generic FastAPI app. It loads `MIRROR_SPEC_PATH`, registers one route per endpoint and answers with `rules.evaluate_raw`. An import contract restricts it to `mirror.rules`, `mirror.jsonutil` and `mirror.errors`, and forbids `httpx` and `sqlmodel` as well. Mutation-checked: a planted `import mirror.storage` breaks the contract.

- **Trace.** Every response carries the evaluator trace in `x-mirror-trace`, used for attribution. Headers are never compared with the target.
- **Honest "unknown".** When the spec has no rule for an input (an op whose formula wasn't resolved, a non-object body), the replica answers 500 `replica_error` with `x-mirror-replica-error: 1`. It never guesses.
- **Wire format.** Zeros are written unsigned (`jsonutil.wire`). JSON gives `-0.00` no meaning, and the targets' encoder drops the sign. Discovery compares predictions in the same form, which fixes an edge case where a truncated `-0.001` at 2 places would have refuted a correct hypothesis.

## Sandbox

`mirror.replica.sandbox.collect_pairs(spec, cases, target_url, mode)`:

| mode | isolation |
|---|---|
| `docker` | The replica container runs on its own `--internal` network (no route out), `--read-only` with a 16 MB `/tmp` tmpfs, as non-root uid 10001, with `--cap-drop ALL`, `no-new-privileges`, 256 MB, 0.5 CPU and 128 pids. The spec is mounted read-only and no port is published. A runner container from the same minimal image joins the internal network and the default bridge, runs `mirror.difftest.collect` against the replica and against the target via `host.docker.internal`, and returns the pairs through a mounted work directory. |
| `local_unsandboxed` | A uvicorn subprocess on 127.0.0.1. **No isolation.** It logs a warning every time it's used, and the report labels it. |
| `auto` (default) | `docker` if the daemon answers, otherwise `local_unsandboxed`. |

The image (`docker/replica.Dockerfile`) contains only the rule language, the replica app and the collector. It has no storage, no discovery, no providers and nothing from `targets/`.

**Status: the Docker mode is written but has not been run.** The Docker daemon wasn't running on the development machine during Phase 5. `evaluation/tests/test_acceptance.py::test_docker_sandbox_serves_the_replica` exercises it, and it is skipped when no daemon answers.

## Differential testing

- **collect** (HTTP only): sends each case's exact JSON (Decimals unchanged) to both target and replica, and records status, parsed body (or raw text), transport errors and the replica trace.
- **normalize**: applies only the entries in `config/normalizations.json`. Each entry needs a justification of at least 10 characters, or loading fails. The shipped list is empty: only status and body are compared, and the reference targets are deterministic. (The architecture said YAML; JSON avoids an undeclared dependency.)
- **compare** (pure, property-tested): availability → status → structure → missing/extra fields → nulls → types → numbers → strings. Numbers are exact on the wire, so `2.50 ≠ 2.5` and `9 ≠ 9.0`, with no tolerance. Strings in error responses count as `message`, elsewhere as `string`. Every difference is stored. The most severe one is the primary category.
- **attribution**: if the replica rejected, the rule in its trace did it (`required`/`type`/`range`/`lookup` or `threshold`). If the target rejected and the replica didn't, it's `unexplained_rejection`. If a success body differs, it's the family of that key's program, or `unresolved_output`.
- **report**: agreement overall, by stratum, and by whether each optional request field was present. That slice is generic, but on pricing it isolates the coupon gap at once. It also lists mismatches by category and by family, unresolved behaviors and examples. It always says what was tested and that this is not a claim of full replication.

## Checks that the machinery itself is right

`evaluation/tests/test_replica_from_truth.py` builds a spec from the *true* rules (`evaluation/translate.py`) and runs it through the real replica process, over HTTP, against the live target, on all 500 held-out cases. Calculator and pricing (seed 3) both agree 500/500, coupons included, so any disagreement in a discovered spec is about what discovery learned. The same test swaps the rounding mode and checks that the comparison fails with `numeric` mismatches attributed to `formula`.
