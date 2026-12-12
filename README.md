# MIRROR

**Black-box behavior discovery and replication.** MIRROR is pointed at an HTTP API it
knows almost nothing about. It runs controlled experiments, proposes candidate rules for
what it sees, refutes them with more experiments, and writes the surviving rules into an
executable spec. A generic replica serves that spec, and differential testing on an
independent held-out set measures how closely the replica matches the real service.

It runs entirely without an LLM. An optional LLM assistant can propose more candidates,
but its output is treated like any other guess: stored as "proposed" and confirmed only
by deterministic checks against real observations.

![Hypothesis space: every candidate rule MIRROR considered, replayable experiment by experiment](docs/images/space.png)

---

## The problem

You have a service (an internal API, a legacy system) and want to know exactly what it
does: which inputs it rejects and with what error, which defaults it applies, how it
computes its outputs, and which error wins when several fields are invalid. The docs are
incomplete and the source isn't available.

MIRROR is given only:

- the endpoint, with the names and nominal types of its request and response fields
  ([`surfaces/pricing.json`](surfaces/pricing.json));
- one valid example request.

It has to discover the rest by sending requests and returning a spec that can be
executed, with every rule labelled by how well it is supported.

**Scope:** MIRROR only targets local services you own. The dashboard refuses any target
that isn't on a loopback address. It was built and measured on two reference targets in
this repo ([`targets/`](targets/README.md)), whose hidden rules are generated from a seed:

- a calculator: operand ranges, op set, default op, rounding mode, division by zero, and
  error precedence;
- a pricing engine: validation, quantity discount tiers, customer-tier multipliers,
  coupons, a discount cap, a minimum order, rounding, and error precedence.

---

## Results

Every number below comes from a committed results file, with the command that reproduces
it. Agreement means an exact match on HTTP status and JSON body, numbers compared as
`Decimal`.

### Benchmark: does choosing experiments by information gain help?

There are four strategies. They share the same candidate generators, checker, spec
builder and replica, and differ **only in which experiment they choose next**:

| strategy | how it chooses |
|---|---|
| `random` | random inputs within the nominal types |
| `boundary` | boundary values plus binary search on numeric fields |
| `mirror_heuristic` | ranks behaviors by uncertainty × importance (an ablation) |
| `mirror_ig` | the input with the highest expected information gain |

Held-out agreement on 500 requests per run, mean ± std over 10 seeds
([`evaluation/results/phase7_benchmark/summary.md`](evaluation/results/phase7_benchmark/summary.md), 160 runs):

| target | budget | random | boundary | mirror_heuristic | mirror_ig |
|---|---|---|---|---|---|
| calculator | 150 | 22.1% ± 5.3% | 26.9% ± 7.6% | 23.8% ± 8.7% | **44.1% ± 8.8%** |
| calculator | 400 | 24.5% ± 6.5% | 26.9% ± 7.6% | 23.8% ± 8.7% | **100.0% ± 0.0%** |
| pricing | 150 | 9.3% ± 3.4% | 22.0% ± 5.1% | 22.6% ± 6.4% | 22.6% ± 4.2% |
| pricing | 400 | 9.7% ± 2.4% | 23.6% ± 3.5% | 24.3% ± 6.6% | **61.2% ± 6.1%** |

Rule discovery accuracy against the targets' ground truth, at budget 400:

| target | random | boundary | mirror_heuristic | mirror_ig |
|---|---|---|---|---|
| calculator | 27.0% | 39.1% | 23.6% | **100.0%** |
| pricing | 41.4% | 59.2% | 47.6% | **100.0%** |

At budget 400, `mirror_ig` stops by itself, when no experiment is worth running: after
252.1 requests on average on the calculator and 309.2 on pricing.

**Where MIRROR does not win: pricing at budget 150.** Paired by seed, `mirror_ig` ties
`boundary` (5 wins, 5 losses, +0.7%) and `mirror_heuristic` (6 wins, 4 losses, +0.0%).
At 150 requests, no strategy has yet learned how `final_price` is computed, and most
held-out requests are valid orders, so every strategy is capped near 22%. MIRROR learned
more rules (71.7% accuracy vs 51.7% for boundary), but they were validation rules the
held-out set barely rewards at that stage. The full analysis is in
[`docs/benchmark.md`](docs/benchmark.md).

**Why pricing stops at 61%: coupons.** Valid coupon codes (`SAVE20`-style) follow
patterns that are not in MIRROR's generic vocabulary, so their effect is never observed.
MIRROR reports the coupon behavior as **unresolved** instead of guessing. On requests
without a coupon, agreement is 100%; on requests with a coupon, it is 38.4%. As a control,
a spec built from the *true* rules agrees 500/500 on both targets, coupons included
(`evaluation/tests/test_replica_from_truth.py`). So the gap is in what discovery
learned, not in the replica or the comparison.

**Not measured:**

- the LLM strategy, because no API key was available (token and cost columns are 0);
- whether an LLM would find the coupon codes;
- MIRROR on any API other than these two targets, which its rule families were designed
  around.

### Acceptance demo

One command, with no API keys: start both targets, run discovery with the deterministic
provider, build a spec, start the replica, and difference-test it on the held-out set.

```bash
make demo
```

Output of the last run (seed 3, on the development machine, 25 s in total):

```text
calculator: 19 behaviors confirmed in 280 experiments; held-out agreement 500/500 (100.0%); 7.3s
pricing: 19 behaviors confirmed in 354 experiments; held-out agreement 305/500 (61.0%); 17.9s
```

Docker was not running, so the replica ran in the clearly labelled `local_unsandboxed`
fallback (see Limitations).

---

## How it works

```mermaid
flowchart LR
  S[surface + one example] --> B[behaviors]
  B --> G[candidate hypotheses<br/>deterministic families<br/>+ optional LLM]
  G --> X[choose experiment<br/>max information gain]
  X -->|HTTP| T[(target)]
  T --> O[(observations<br/>SQLite)]
  O --> C[deterministic check:<br/>refute / confirm]
  C --> G
  C --> SP[spec.json<br/>confirmed / inferred / unresolved]
  SP --> R[replica<br/>sandboxed]
  H[held-out set<br/>independent generator] --> D[differential test]
  R --> D
  T --> D
  D --> REP[compatibility report]
```

1. **Behaviors.** The surface is split into behaviors: small questions, each with a
   finite space of candidate answers. Examples: *Is `quantity` required?* *What range of
   `quantity` is accepted?* *How is `final_price` computed?* *Which error wins when two
   fields are invalid?* Behaviors form a dependency order, so precedence is investigated
   only after the validations it depends on.
2. **Hypotheses are executable rules** in a small typed rule language
   ([`docs/rule_language.md`](docs/rule_language.md)): required, type, range, default,
   lookup, threshold, formula, rounding, precedence, and so on. Every hypothesis predicts
   the exact response to any request. All arithmetic is `decimal.Decimal`.
3. **Experiment selection.** For each candidate request, MIRROR groups the surviving
   hypotheses by the response they predict and scores the request by the entropy of that
   split. Because the targets are deterministic, that entropy is exactly the expected
   information gain. MIRROR sends the request with the highest score and stops when
   nothing scores above ε. Details: [`docs/experiment_selection.md`](docs/experiment_selection.md).
4. **Lifecycle.** Each hypothesis is `proposed`, then `consistent` or `refuted`, then
   possibly `confirmed`. **Confirmed** means all of the following:
   - consistent with every observation;
   - every competitor in the behavior's declared candidate set has been refuted;
   - family-specific evidence exists, for example observations on both sides of every
     boundary;
   - minimum support is met.

   If every candidate is refuted, the behavior is **unresolved**, never guessed.
5. **Refinement loop.** The loop runs experiments, rebuilds the spec, validates the
   replica, and asks the optional assistant for help only when the deterministic search
   has stalled. Every step goes into a decision log. Runs stop on budget, convergence or
   user request, and can be resumed from the database.
6. **Spec → replica.** The spec is JSON. The replica is a generic FastAPI app that
   imports only the rule language. When the spec has no rule for an input, the replica
   returns an explicit `replica_error` instead of inventing an answer.
7. **Differential testing** runs on a held-out set that is stratified (typical, boundary,
   invalid single field, invalid multiple fields, type variants) and generated by code
   MIRROR never sees. Mismatches are categorised and attributed to the rule family that
   produced the replica's value.

Full design, including where I disagreed with the original spec and why:
[`docs/architecture.md`](docs/architecture.md).

---

## Dashboard

A local web UI (FastAPI + React) for starting, stopping and resuming runs and inspecting
everything a run did.

```bash
make targets            # terminal 1: both reference targets on :8101 / :8102
make dashboard          # terminal 2: builds the frontend, serves http://127.0.0.1:8000
```

| | |
|---|---|
| ![Overview](docs/images/overview.png) | ![Experiment space](docs/images/probes.png) |

- **Hypothesis space (3D):** every candidate rule as a point, grouped into one cloud per
  behavior. Replay the run to watch candidates appear and get refuted experiment by
  experiment. Click a cloud to see its hypotheses and evidence.
- **Experiment space (3D):** every request MIRROR sent, placed by its input values.
  Boundary probing and formula probing are visible as structure.
- **Overview:** budget, learning curve per spec version, and the decision log.
- **Other tabs:** experiment timeline, hypotheses with evidence, and the spec with its
  compatibility breakdown.

Details: [`docs/dashboard.md`](docs/dashboard.md).

---

## Quick start

Requirements: Python 3.12 with [uv](https://docs.astral.sh/uv/), and Node 20.19+ or 22.12+
for the dashboard. Docker is optional, and only needed for the sandboxed replica.

```bash
uv sync
make check          # ruff, mypy --strict, import contracts, tests
make demo           # acceptance demo, no API keys
make benchmark ARGS="--seeds 0-9 --budgets 150,400 --workers 4"
```

### Your own local API

```bash
make mirror ARGS="doctor --url http://127.0.0.1:9000 --surface surfaces/mine.json"
make mirror ARGS="run --url http://127.0.0.1:9000 --surface surfaces/mine.json --budget 500"
make mirror ARGS="explain <run-id>"      # why behaviors are open, what would settle them
make mirror ARGS="import-har capture.har --target mine --out surfaces/mine.json"
make mirror ARGS="mcp"                   # the same tools for a coding agent, over MCP
```

`doctor` refuses non-local targets and checks the target is reachable, deterministic and
reports errors with error statuses. See [`docs/tools.md`](docs/tools.md). Three worked
examples on real open-source servers, with their failures:
[OpenFisca](examples/openfisca/README.md),
[Open Policy Agent](examples/opa/README.md) and [Prism](examples/prism/README.md).

Configuration is environment-only; see [`.env.example`](.env.example). The default
provider is `deterministic`. To try the LLM assistant, set `MIRROR_PROVIDER=anthropic`,
`ANTHROPIC_API_KEY` and `MIRROR_ANTHROPIC_MODEL`. Model IDs and prices live only in the
environment.

---

## Design decisions

| decision | why |
|---|---|
| Hypotheses are executable rules, not text | Every hypothesis can be checked against every observation by code. "Confirmed" is a computation, not an opinion. |
| Confirmation is relative to a declared candidate set and resolution | A threshold `x > 100` can never be distinguished from `x > 100.0001`, so "confirmed" is only meaningful at a stated resolution. If the truth isn't in the candidate set, the behavior is reported as unresolved. |
| Information gain = outcome entropy | Exact for deterministic targets. The heuristic scorer is kept as an ablation; it scores 24.3% where `mirror_ig` scores 61.2% (pricing, budget 400). |
| All strategies share inference, spec builder and replica | The benchmark then tests one claim only: that choosing experiments well matters. |
| No LLM in the core; LLM output is only ever "proposed" | It works with zero keys and is reproducible. An LLM can widen the search but cannot vouch for anything. |
| `Decimal` everywhere, exact JSON round-trip | Rounding modes and formula constants can't be learned from float-parsed numbers. |
| Isolation enforced by import contracts | MIRROR cannot import the targets or the evaluation code. A test plants a forbidden import and checks that the contract breaks. |
| Held-out set generated independently and stratified | One overall number can be gamed by the test mix, so results are always reported per stratum as well. |
| Replica answers `replica_error` rather than guessing | A mismatch that is visible is better than an agreement that happened by chance. |
| SQLite, one process, background thread per run | The spec rules out complex infrastructure (no queues or microservices). Resumability comes from deriving loop state from database rows. |

More detail on each, written as interview-style Q&A:
[`docs/interview_notes.md`](docs/interview_notes.md).

---

## Limitations

- **Two synthetic targets, three real servers.** The rule families were designed around
  the synthetic targets. On OpenFisca, OPA and Prism (`examples/`) validation rules
  mostly came out right (on Prism, every schema constraint, and 500/500 on an
  independent held-out set) and computations did not: formulas beyond two fields and
  marginal scales.
- **Coupons and other pattern-shaped values** are out of reach of the generic vocabulary.
  This is why pricing stops at 61%.
- **Interactions** not modelled as a behavior are invisible. Behaviors are investigated
  one field at a time against a baseline.
- **The Docker sandbox has never been run.** It is implemented and tested, but the test
  skips when no Docker daemon answers, and none was running during development. Demo
  results so far used `local_unsandboxed`, a plain subprocess on 127.0.0.1 that prints a
  warning on every run.
- **No live LLM call has been made.** The Anthropic provider is tested against
  hand-written responses in the SDK's format; there are no recordings.
- **The validation agreement shown during a run overestimates.** It uses MIRROR's own
  inputs, which share discovery's blind spots: pricing shows 40/40 there, against 305/500
  held-out. Reported numbers always use the held-out set.
- **Deterministic targets are assumed.** The information-gain math and the confirmation
  criterion rely on it. `doctor` repeats the seed request three times before a run,
  which catches request ids and timestamps; nothing is checked during the run, so rare
  noise would simply refute hypotheses.
- **Errors must be status codes.** Any 2xx counts as accepted. An API that answers 200
  with `{"error": ...}` gives useless confirmations; `doctor` warns about it.
- **No browser end-to-end tests for the dashboard.** It was checked by hand.

---

## Repository layout

| path | what |
|---|---|
| `backend/mirror/` | the engine: client, storage, rules, behaviors, hypotheses, experiment selection, loop, spec, replica, difftest, strategies, reasoning providers, API |
| `targets/` | the two reference services (MIRROR may only reach them over HTTP) |
| `evaluation/` | ground truth translation, held-out generator, benchmark, acceptance demo (the only code allowed to read the targets' rules) |
| `frontend/` | the dashboard (React, TypeScript, three.js) |
| `surfaces/` | what MIRROR is told about each target |
| `backend/mirror/tools/` | doctor, explain, HAR import, CLI, MCP server |
| `examples/` | MIRROR on OpenFisca, Open Policy Agent and Prism, with case studies |
| `config/` | comparison normalizations and dashboard targets |
| `docs/` | architecture and per-phase design notes |
| `evaluation/results/` | committed benchmark and demo results |
