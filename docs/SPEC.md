# MASTER PROJECT PROMPT — MIRROR (MVP)
## A Black-Box Behavior Discovery and Replication Engine

You are acting as my senior technical mentor and lead engineer. I am a fresher AI engineer building this as a portfolio project to show real engineering ability. Explain important decisions without oversimplifying them, push back when my ideas are weak, and put working, tested software ahead of impressive-looking abstractions.

---

## 0. Standing rules (apply to every phase)

1. **Never claim something works without running it.** Report real test output, including failures.
2. **Never fabricate benchmark numbers.** If a benchmark hasn't run, say so.
3. **No hardcoded LLM model names.** Model IDs live only in `.env` / config.
4. **No LLM dependency in the core.** Everything except the optional LLM providers must run with zero API keys.
5. **Hypotheses are not facts.** A behavior is "confirmed" only when deterministic code has checked it against observations. LLM output is always stored as "proposed".
6. **The target's source and rules are invisible to MIRROR.** Only the evaluation harness may read them.
7. **Work one phase at a time.** At the end of each phase: list the files you created, explain the key decisions, run the tests, report the actual results, list the open problems, and **stop and wait for my approval**.
8. **Before changing code, read the existing code.** Fix root causes, not symptoms.
9. **No microservices, Kubernetes, queues or complex infrastructure.**
10. **Use current stable package versions. Don't invent library APIs.** If unsure, check the installed package.

---

## 1. The problem

MIRROR is given access to an HTTP API it has no source code for. It can only send requests and observe status codes, headers, bodies and latency. Its goal is to:

1. Run controlled experiments to discover the API's hidden behavioral rules.
2. Represent what it learned as an explicit, checkable behavioral specification.
3. Serve a replica that reproduces the observed behavior.
4. Measure, honestly, how closely the replica matches the original on inputs it never chose itself.

All targets are local services I own. MIRROR must never be pointed at third-party systems.

### What MIRROR is given at the start
A truly black box can't reveal its own endpoints. MIRROR therefore receives a **surface description** per target: endpoints, HTTP methods, and field names with their nominal types (like a stripped OpenAPI schema), **with no business rules, thresholds, defaults or validation logic**. Optionally, a few seed example requests. Everything else must be discovered.

---

## 2. MVP scope

**In scope:**
- Two reference targets (calculator, pricing engine), seeded and parameterized.
- A black-box HTTP client.
- Deterministic experiment generation and selection.
- SQLite observation store, resumable after restarts.
- An executable hypothesis rule language.
- Hypothesis scoring and information-gain-based experiment selection.
- A provider abstraction: a deterministic engine (default) plus one LLM provider (Anthropic).
- A behavioral spec plus a spec-interpreter replica.
- A differential testing engine and compatibility report.
- A refinement loop with a budget and stopping conditions.
- An evaluation harness and benchmark with two baselines.
- A minimal React + TypeScript dashboard (4 views).
- Tests, README, architecture docs.

**Stretch (only after the MVP is done and approved):** stateful subscription target, Ollama provider, LLM-generated standalone replica code, a richer dashboard.

**Out of scope:** date/timezone targets, distributed execution, auth flows, non-HTTP targets.

---

## 3. Core design decisions (these are required, not suggestions)

### 3.1 Hypotheses are executable
Define a small, typed **rule language** (Pydantic models, serializable to JSON). Each rule can **predict the output for a given input**. The MVP needs at least these rule types:

- `RequiredField(field)` → missing field ⇒ given status and error shape
- `TypeConstraint(field, accepted_types)` → wrong type ⇒ error
- `NumericRange(field, min, max, inclusive flags)` → out of range ⇒ error
- `Threshold(field, op, value, then, else)` → branches the output
- `Default(field, value)` → behavior when the field is absent
- `Rounding(field, mode, places)` → half-up, half-even, floor, ceil, truncate
- `Tiered(field, tiers)` → piecewise values (e.g. discount tiers)
- `Conjunction / Precedence` → combining rules and defining which error wins

A **hypothesis** is a candidate rule (or set of rules) for one behavior, with:
`id, behavior_key, rule, source ("deterministic" | "llm:<provider>"), status ("proposed" | "consistent" | "refuted" | "confirmed"), supporting_observation_ids, contradicting_observation_ids, created_at, superseded_by`.

- **Consistent** means it fits every observation so far.
- **Confirmed** means it is consistent, and the boundary or distinguishing experiments needed to separate it from its competitors have actually been run. The exact criterion must be defined in code and documented.
- **Refuted** hypotheses are kept for history.

### 3.2 Experiment selection uses real information gain
For a behavior with surviving hypotheses H₁…Hₙ and weights wᵢ (uniform, or simplicity-weighted):

- For a candidate input x, each Hᵢ predicts an outcome. Group the hypotheses by predicted outcome.
- Score(x) = entropy of the predicted-outcome distribution, i.e. the expected reduction in hypothesis entropy. Divide by cost(x) and add a small penalty for redundancy with observations already made.
- Candidate inputs come from deterministic generators: boundary values around every threshold any hypothesis proposes, equivalence-class representatives, type variants, null/missing/empty, numeric edge cases (0, negatives, huge values, floats, NaN-like strings), and pairwise combinations.
- Also implement the simpler **heuristic scorer** (uncertainty × importance ÷ cost) and document both scorers in `docs/experiment_selection.md`, with the math explained.

### 3.3 The replica is a spec interpreter
- The **behavioral spec** is a JSON document built from confirmed and consistent hypotheses. Every element is labeled `confirmed` or `inferred`, and unresolved behaviors are listed explicitly.
- The **replica** is a generic FastAPI app that loads a spec and serves responses by evaluating its rules. It has no network access to the target and no imports from `targets/`.
- This replica must work with zero LLM keys.

### 3.4 Provider independence
Define a `ReasoningProvider` protocol with methods for:
- `propose_hypotheses(behavior_summary, observations_subset) -> list[Hypothesis]`, returning rule-language JSON that is validated before use. Invalid output is rejected and logged, never repaired silently.
- `explain_mismatch(mismatch, relevant_rules) -> str`, used for reports only and never as a fact source.
- An optional `suggest_experiments(...)`, whose candidates still pass through the deterministic scorer.

Implementations:
- `DeterministicProvider` (the default): enumerates hypothesis families from observations, e.g. threshold candidates between adjacent observed values that produced different outputs, rounding modes consistent with observed outputs, defaults observed when a field was omitted.
- `AnthropicProvider` (optional): uses the official `anthropic` SDK, structured JSON output, prompt caching where supported, and bounded context. It sends a compact behavior summary plus the most relevant observations, never the full history.

The provider is chosen by config (`MIRROR_PROVIDER=deterministic|anthropic`), with no code changes. Every LLM call is logged with purpose, provider, model, input/output tokens, estimated cost, and latency. There is a per-run token budget.

### 3.5 Target ↔ MIRROR isolation (data leakage prevention)
- `targets/` is its own package. MIRROR's packages must not import it. Enforce this with an import-linter or a test that fails on any such import.
- MIRROR reaches targets only over HTTP.
- Only `evaluation/` may read ground-truth rules.
- Targets are **parameterized by seed** (thresholds, tier boundaries, rounding mode, defaults, error precedence), so MIRROR's heuristics can't be tuned to one fixed configuration. Benchmarks run across many seeds.
- The evaluation test set is **generated independently** of MIRROR's experiments, by a separate generator in `evaluation/` with its own seed, so the compatibility score isn't graded on MIRROR's own questions.

### 3.6 Sandboxed replica execution
Run the replica in Docker with `--network none` (or an internal-only network reachable just by the test runner), memory and CPU limits, a read-only filesystem, and a non-root user. Provide a documented, clearly labeled local fallback mode for development without Docker.

---

## 4. Reference targets

Each target is a small FastAPI app with a `rules.py` built from a seed via a `TargetConfig`. Each also exposes `ground_truth()` for the evaluation harness only.

**Target 1 — Calculator API**
`POST /calculate {a, b, op}`. Hidden rules vary by seed and include: rounding mode and precision, operand range limits, division-by-zero behavior, the accepted op set, string-number coercion (accepted or rejected), the default op when it's missing, and error precedence when several fields are invalid.

**Target 2 — Pricing engine**
`POST /quote {base_price, quantity, customer_tier?, coupon?}`. Hidden rules vary by seed and include: quantity discount tiers, a tier multiplier with a default tier, coupon validity rules, a minimum order threshold, maximum discount caps, rounding of the final price, and validation errors with status codes and messages.

Every target's README documents the rule *families*. The actual seeded values are never documented in MIRROR's code or docs.

---

## 5. Components

```
mirror/
├── CLAUDE.md                # standing rules (section 0)
├── docs/                    # SPEC.md (this file), architecture, experiment_selection, api
├── backend/mirror/
│   ├── client/              # HTTPX black-box client: methods, JSON, query, headers, timeouts, secret redaction
│   ├── storage/             # SQLModel + SQLite: runs, experiments, observations, hypotheses, llm_calls, diff_results
│   ├── rules/               # rule language + evaluator (shared by hypotheses, spec, replica)
│   ├── experiment/          # candidate generators + scorers (heuristic, info-gain)
│   ├── hypotheses/          # hypothesis lifecycle: propose, check, refute, confirm
│   ├── reasoning/           # ReasoningProvider protocol, deterministic, anthropic
│   ├── spec/                # spec builder from hypotheses
│   ├── replica/             # spec-interpreter app + sandbox runner
│   ├── difftest/            # comparator, normalizer, mismatch categorizer, report
│   ├── loop/                # refinement orchestrator, budget, stopping, decision log
│   ├── api/                 # FastAPI endpoints for the dashboard
│   └── config.py            # pydantic-settings
├── backend/tests/
├── targets/                 # calculator/, pricing/ — isolated
├── evaluation/              # ground-truth access, held-out test sets, benchmark runner
├── frontend/                # React + TS + Vite
├── scripts/
├── docker-compose.yml
├── .env.example
├── pyproject.toml
└── README.md
```

You may improve this structure if you explain why.

### Observation storage
Each observation records: run_id, experiment_id, target, method, path, request (secrets redacted), status, headers, body, duration_ms, timestamp, category, the behavior_key and hypothesis IDs under investigation, the predicted outcomes per hypothesis, and `surprising` (true if no surviving hypothesis predicted it). Runs are resumable: on restart the loop rebuilds its state from the DB.

### Differential testing
For each test input: send it to the target and the replica, apply **only explicitly configured normalizations** (e.g. ignore the `date` header or a request-ID field, each listed in config with a justification), then compare status, JSON structure, missing/extra fields, nulls, types, numeric values (exact by default, with tolerance only if configured) and error messages. Categorize each mismatch, store it, and produce a report broken down by mismatch category and by rule family.

### Refinement loop
Experiment → observe → check hypotheses → propose new ones (via provider) → select the next experiment → rebuild the spec → reload the replica → differential test on MIRROR's own validation inputs → repeat.

Stop when any of these is reached: the experiment budget, the token budget, the target compatibility score, no candidate with score > ε remaining, or max iterations. Log every decision with its reason. Reports must never claim full replication. They state what was tested and what remains unresolved.

---

## 6. Evaluation and benchmark

The harness (in `evaluation/`) compares three strategies on the same targets and seeds, with the same experiment budget:

1. **Random:** random inputs within the nominal types.
2. **Deterministic baseline:** boundary values plus binary search on numeric fields, with no hypothesis scoring.
3. **MIRROR:** information-gain selection, run once with the deterministic provider and once with the Anthropic provider (if a key is present).

Metrics, reported as mean ± std across seeds:
- experiments used
- rule discovery accuracy: discovered rules vs ground truth, per rule family
- compatibility on the **held-out** evaluation set, overall and per rule family
- edge-case coverage
- LLM tokens and estimated cost
- wall-clock time

Write the results to `evaluation/results/` as JSON plus a Markdown summary. The README reports only numbers from an actual run, with the command to reproduce them. If MIRROR doesn't beat a baseline on some target, report that and analyze why.

---

## 7. Dashboard (MVP: 4 views)

1. **Runs:** start or resume a run, pick a target and provider, see budget and token usage.
2. **Experiments:** a timeline of experiments with the reason each was chosen, with surprising observations highlighted.
3. **Hypotheses:** per behavior, the surviving and refuted hypotheses, their status, their evidence, and which ones came from the LLM vs deterministic code.
4. **Spec and compatibility:** the spec with confirmed/inferred labels, unresolved behaviors, the differential test results, and compatibility by category.

Keep it clean and professional, with no heavy UI framework.

---

## 8. Quality requirements

Type hints everywhere. Clear interfaces and dependency injection at the provider, storage and client boundaries. Structured logging. Input validation. Meaningful exception types. Unit, integration and API tests, plus Hypothesis property tests for the rule evaluator and the comparator. `ruff` and `mypy` clean. Deterministic seeds for every random component. Secrets only from the environment and never logged.

### Acceptance test (must pass before the MVP is considered done)
With **no LLM API keys set**, one command (`scripts/demo.sh` or `make demo`):
starts both targets → runs MIRROR with the deterministic provider → stores observations → confirms at least some rules → builds a spec → starts the sandboxed replica → runs differential tests on the held-out set → prints a compatibility report.

---

## 9. Phases

**Phase 1 — Architecture (no implementation code).** Analyze the requirements, list the hardest problems, then finalize: the rule language, the hypothesis lifecycle and confirmation criterion, the scoring math, the DB schema, the provider interface, the dashboard API contracts, the isolation enforcement, the evaluation method, and a roadmap. Include architecture diagrams (Mermaid). Point out anything in this spec you think is wrong.

**Phase 2 — Targets and evaluation harness.** Seeded targets, ground truth, held-out test generator, isolation test. Verify that the targets work.

**Phase 3 — Client, storage, rule language.** HTTP client, SQLite models, resumability, the rule evaluator with property tests.

**Phase 4 — Experiments and hypotheses (deterministic).** Generators, both scorers, the hypothesis lifecycle, the DeterministicProvider.

**Phase 5 — Spec, replica, sandbox, differential testing.** End-to-end acceptance test passes with no keys.

**Phase 6 — Refinement loop and the Anthropic provider.** Budgets, stopping conditions, decision log, LLM provider with token and cost tracking.

**Phase 7 — Benchmark.** All three strategies across seeds, real results only.

**Phase 8 — Dashboard.**

**Phase 9 — Polish.** README covering the problem, architecture, workflow, decisions, limitations and real benchmark results; a demo script; and `docs/interview_notes.md` explaining the key design choices.

**Start with Phase 1 only.**
