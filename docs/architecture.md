# MIRROR — Phase 1 Architecture

Status: **design only, no implementation code yet.** Everything here is a proposal awaiting approval.

---

## 1. Where this spec is wrong or under-specified (pushback first)

These are the problems I'd fix before writing code. Each has a concrete proposed resolution used in the rest of this document.

| # | Problem in the spec | Why it matters | Proposed resolution |
|---|---|---|---|
| P1 | The rule list can't express **computation**. `Threshold/Tiered/Rounding` branch or post-process a value, but nothing says what `a op b` or `base_price × quantity × (1−discount) × multiplier − coupon` *is*. | The calculator's main output and the pricing engine's `final_price` are unlearnable with the listed rules. The replica would only reproduce errors. | Add two rule types: `Lookup(field, table)` (enum → value/behavior, e.g. op → operator, tier → multiplier) and `Formula(output_field, expr)` where `expr` is a small typed arithmetic AST over input fields, constants and other rule outputs. The deterministic provider only enumerates formulas from a **fixed, documented template family** (see §4.3); it does not do open-ended symbolic regression. |
| P2 | "Seed example requests" are **optional**. | Controlled experiments need at least one known-valid baseline input to vary one field at a time. Without it, MIRROR first has to find a 200 by random search, which wastes budget and makes the benchmark noisy. | Require ≥1 valid seed example per endpoint. It's realistic (every API has a docs example) and it's the same for all strategies, so it doesn't bias the benchmark. |
| P3 | "Confirmed" is defined as "distinguishing experiments have been run", but the hypothesis space for a real-valued threshold is **infinite**. | You can never refute every competitor of `x > 100` (there's always `x > 100.0001`). Without a resolution, "confirmed" is either impossible or meaningless. | Confirmation is **relative to a declared, finite hypothesis space at a declared resolution** (§3.3). Reports say "confirmed at resolution 0.01", never "confirmed" bare. |
| P4 | The benchmark compares three strategies but only MIRROR builds hypotheses. Random/boundary baselines produce observations, not a replica. | Without a shared inference stage, you'd be comparing selection+inference against nothing; the comparison would be unfair or undefined. | All strategies share **the same inference, spec builder and replica**. They differ *only* in which experiments they choose. That isolates the claim "information-gain selection beats random/boundary selection at equal budget", which is the claim actually worth testing. |
| P5 | Pricing output is a **composition** of 6+ rules. Enumerating joint hypotheses is exponential. | Info-gain over the joint space is intractable and the scorer would be meaningless. | Factor into **behaviors** (§3.1): one per validation field, one per lookup, one per pipeline stage. Info-gain is computed per behavior, holding other fields at the baseline. Interactions (precedence, caps) are separate behaviors investigated after their components are confirmed. This is a real limitation: interactions not covered by a behavior are invisible. Documented, not hidden. |
| P6 | "Score(x) = entropy of the predicted-outcome distribution" | This *is* the expected information gain only if hypotheses are deterministic and observations noiseless. True for our targets, but the doc should say so. Also, "outcome" equality needs a definition (latency differs every call). | Outcome = normalized `(status, body)` after configured normalizations, with numbers compared as `Decimal`. Assumption of determinism is stated; a target that produces two different outcomes for an identical request is flagged as `nondeterministic` and its behavior is excluded from confirmation. |
| P7 | Error **messages** must be compared, but no rule type produces them. | Every validation mismatch would be a message mismatch. | Every error-producing rule carries an `ErrorTemplate` learned from observations: `status`, body shape, and a message template with `{field}`/`{value}`/`{limit}` slots extracted by diffing messages across experiments. If a message can't be templated, it's stored verbatim per case and marked `inferred`. |
| P8 | Floats. | `0.1 + 0.2`, half-even vs half-up, etc. Learning rounding over float-parsed JSON is wrong. | JSON parsed with `parse_float=Decimal` everywhere in MIRROR and the evaluator. Targets use `Decimal` too. Comparator is exact by default. |
| P9 | Held-out evaluation distribution is unspecified. | The compatibility score depends almost entirely on how much of the held-out set is "easy" valid input vs. boundary/invalid input. A single number can be gamed by the generator. | Held-out set is **stratified** (valid-typical / boundary / invalid-single / invalid-multi / type-variants) with fixed proportions in config, and results are always reported per stratum as well as overall. |
| P10 | "Rule discovery accuracy" against ground truth requires the ground truth to be comparable to MIRROR's rules. | If `ground_truth()` returns ad-hoc dicts, the comparison becomes a pile of special cases. | `targets/*/ground_truth()` returns plain JSON (targets can't import MIRROR). `evaluation/` owns a translator from that JSON into MIRROR's rule language, and a per-family matcher (exact for enums/rounding mode; threshold matched within resolution). |
| P11 | Docker `--network none` + a test runner that must reach the replica. | With `--network none` nothing can reach it over HTTP. | Sandboxed mode: a Docker network with `internal: true` (no egress), shared only by the replica and a difftest-runner container. Development fallback: a clearly labeled `local_unsandboxed` mode that runs uvicorn as a subprocess on `127.0.0.1`. |
| P12 | Scope vs. a fresher's portfolio timeline. | 9 phases with an LLM provider, benchmark and dashboard is a lot. | Keep it, but the **acceptance test (end of Phase 5)** is the real MVP line. Phases 6–9 can shrink if time runs out; Phases 2–5 cannot. |

---

## 2. Hardest problems (ranked)

1. **Behavior decomposition** (P5). Deciding which observations bear on which behavior, and building a baseline so a one-field change is attributable to that field. Getting this wrong poisons everything downstream.
2. **Hypothesis enumeration that is finite but contains the truth.** The deterministic provider must generate a space small enough to score but rich enough to contain the seeded rule. If the truth isn't in the space, nothing gets confirmed; the system must notice that (all hypotheses refuted ⇒ `unresolved`, not a forced guess).
3. **Formula identification** for pricing: separating discount tier, tier multiplier, coupon, cap and rounding from one output number. Rounding destroys information, so experiments must use inputs where candidate formulas disagree by more than the rounding step.
4. **Error precedence**: needs multi-invalid inputs, which only make sense after the single-field validations are known.
5. **Honest evaluation**: independent held-out generator, stratified scoring, no leakage.
6. **Resumability**: the loop's in-memory state (surviving hypotheses, budget spent) must be a pure function of DB rows.

---

## 3. Core concepts

### 3.1 Behaviors

A **behavior** is the unit of investigation: a question with a finite hypothesis space.

`behavior_key` format: `<endpoint>::<kind>::<subject>` e.g.

| kind | example key | question |
|---|---|---|
| `required` | `POST /quote::required::quantity` | Is the field required? What error if missing? |
| `type` | `POST /calculate::type::a` | Which JSON types are accepted (number, numeric string, …)? |
| `range` | `POST /quote::range::quantity` | Min/max, inclusive? Error? |
| `default` | `POST /calculate::default::op` | Value used when absent? |
| `lookup` | `POST /calculate::lookup::op` | Which values are accepted, what each does |
| `formula` | `POST /quote::formula::final_price` | Arithmetic shape of the output |
| `tiers` | `POST /quote::tiers::quantity` | Piecewise discount by quantity |
| `rounding` | `POST /quote::rounding::final_price` | Mode and places |
| `threshold` | `POST /quote::threshold::subtotal` | Minimum order / caps |
| `precedence` | `POST /quote::precedence::errors` | Which error wins |

Behaviors are created from the **surface description** (one `required/type/range` per field, one `formula`+`rounding` per numeric output field, etc.) plus discovery (e.g. a `lookup` behavior is created when an enum-like string field is seen).

Dependency order (a DAG, enforced by the loop): `required, type` → `range, default, lookup` → `tiers, threshold, formula` → `rounding` → `precedence`. A behavior is only investigated when its prerequisites are `confirmed` or `unresolved`.

### 3.2 Rule language

Pydantic v2 discriminated union on `kind`, JSON-serializable. All numbers `Decimal`.

```text
Rule =
  RequiredField   { field, error: ErrorTemplate }
  TypeConstraint  { field, accepted: set[JsonKind], coerce_numeric_strings: bool, error }
  NumericRange    { field, min?, max?, min_inclusive, max_inclusive, error }
  Default         { field, value }
  Lookup          { field, table: map[str, Value | Rule], unknown: ErrorTemplate }
  Threshold       { subject: Expr, op: <|<=|>|>=|==, value, then: Rule|Value, else: Rule|Value }
  Tiered          { subject: Expr, tiers: list[{lower, lower_inclusive, value}] }   # sorted, contiguous
  Formula         { output_field, expr: Expr }
  Rounding        { output_field, mode: half_up|half_even|floor|ceil|truncate, places }
  Clamp           { output_field, min?, max? }        # e.g. max discount cap
  Precedence      { order: list[behavior_key] }       # first failing validation wins
  Conjunction     { rules: list[Rule] }

Expr = Field(name) | Const(Decimal) | Ref(rule_output) | BinOp(+,-,*,/, l, r) | Min | Max
ErrorTemplate = { status, body_shape: JSON skeleton, message_template: str, verbatim: bool }
JsonKind = null | bool | int | decimal | string | numeric_string | array | object
```

**Evaluator semantics** (one implementation in `rules/`, shared by hypothesis checking, spec, and replica):

`evaluate(spec_or_rules, request) -> Outcome(status, body)`, in fixed phases:
1. Apply `Default`s for absent fields.
2. Run validation rules (`RequiredField`, `TypeConstraint`, `NumericRange`, `Lookup.unknown`) and collect *all* failures; `Precedence` picks which one is returned (unknown precedence ⇒ declared order, and the spec marks it `inferred`).
3. Compute values: `Lookup`, `Tiered`, `Threshold`, `Formula` in dependency order.
4. Post-process: `Clamp`, then `Rounding`.
5. Render body using the response shape learned from observations.

Rules are pure; no I/O. Property tests (Hypothesis) cover: rounding-mode correctness vs. `decimal` module, tier lookup monotonicity/coverage, JSON round-trip of every rule, evaluator determinism.

A hypothesis about one behavior is evaluated **in the context of the current best spec for every other behavior** (the "background spec"). That's how a formula hypothesis can predict a full output.

### 3.3 Hypothesis lifecycle and the confirmation criterion

```mermaid
stateDiagram-v2
    [*] --> proposed: provider proposes (validated JSON)
    proposed --> consistent: deterministic check vs ALL observations for behavior passes
    proposed --> refuted: any contradicting observation
    consistent --> refuted: new contradicting observation
    consistent --> confirmed: confirmation criterion met
    confirmed --> refuted: new contradicting observation (spec rebuilt, logged as surprise)
    refuted --> [*]: kept for history (superseded_by set if replaced)
```

LLM-sourced hypotheses enter as `proposed` and go through exactly the same checks. They're never trusted more.

**Confirmation criterion** (implemented as one function, `is_confirmed(h, behavior, obs)`):

A hypothesis H for behavior B is `confirmed` iff all hold:
1. H is consistent with every non-nondeterministic observation tagged to B (and with every observation whose outcome B's background spec affects).
2. **Competitor elimination:** every other hypothesis in B's *declared competitor set* `C(B)` is refuted, where `C(B)` is generated deterministically from the family at a declared resolution (e.g. thresholds on a grid of step `r`, all 5 rounding modes × places 0–4, all formula templates). LLM proposals are added to `C(B)` too.
3. **Family-specific evidence:** e.g. for `NumericRange`/`Threshold`, there exist observations at `v` and at `v ± r` on both sides of every boundary; for `Rounding`, at least one observation per pair of modes whose outcomes differ; for `Default`, an omitted-field observation equal to the explicit-value observation.
4. **Minimum support** `k ≥ 3` supporting observations (configurable).

Consequences that must appear in reports: confirmation is relative to `C(B)` and `r`. If every member of `C(B)` is refuted, B is `unresolved` ("truth not in hypothesis space"), never guessed.

### 3.4 Experiment selection math

Notation: behavior B, surviving hypotheses `H₁…Hₙ` with weights `wᵢ`, `Σwᵢ = 1`. Simplicity weighting: `wᵢ ∝ exp(−λ·complexity(Hᵢ))` where complexity = AST node count; `λ=0` gives uniform.

For candidate input `x`, each `Hᵢ` predicts outcome `oᵢ(x)` (normalized). Group by outcome: `p(o) = Σ_{i: oᵢ(x)=o} wᵢ`.

**Information-gain score**
```
IG(x) = H(prior) − E_o[ H(posterior | o) ] = −Σ_o p(o) log₂ p(o)
```
The equality holds *because* hypotheses are deterministic and observations noiseless (P6): after observing `o`, exactly the hypotheses predicting `o` survive with renormalized weights, and the expected posterior entropy reduces to `H(prior) − H(outcome)`.

```
score(x) = IG(x) / cost(x) − β · redundancy(x)
cost(x)  = 1 + γ · (expected latency / median latency)        # ~1 for our targets
redundancy(x) = max over past observations y of B: similarity(x, y)  ∈ [0,1]
```
`similarity` = 1 for identical normalized request, otherwise based on per-field equality and relative numeric distance. `β` small (default 0.05) so redundancy only breaks ties.

Global selection: pick `argmax` over all (B, x) for active behaviors. Stop on `max score < ε`.

**Heuristic scorer** (baseline inside MIRROR, and for ablation):
```
score(x) = uncertainty(B) × importance(B) / cost(x)
uncertainty(B) = 1 − max_i wᵢ                          # 0 when one hypothesis dominates
importance(B)  = configured per kind (validation 1.0, formula 1.5, precedence 0.7)
```
It ranks behaviors, then picks `x` from that behavior's generator round-robin. It doesn't look at whether `x` actually discriminates hypotheses; that's exactly the gap info-gain fills, and the benchmark ablation will show whether it matters.

**Candidate generators** (deterministic, seeded): baseline-with-one-field-changed; boundaries `v−r, v, v+r` for every threshold any surviving hypothesis proposes; tier edges; equivalence-class representatives; type variants (`null`, missing, `""`, `"12"`, `"abc"`, `true`, `[]`, `{}`); numeric edges (`0, -0, -1, 1e15, 0.5, 0.005, 2.675`, values chosen so rounding modes disagree); pairwise combinations of invalid fields (precedence only). Full detail goes in `docs/experiment_selection.md` (Phase 4).

---

## 4. Components

### 4.1 Module structure (spec's layout, with two changes)

```
backend/mirror/
  client/       HTTPX black-box client; redaction; Decimal JSON; retries off by default
  storage/      SQLModel models, repositories, migrations-by-create_all (no Alembic in MVP)
  rules/        rule models, Expr, evaluator, normalizer helpers
  behaviors/    NEW: surface description parsing, behavior registry, dependency DAG
  experiment/   generators, scorers
  hypotheses/   check / refute / confirm; competitor-set construction
  reasoning/    ReasoningProvider protocol, deterministic, anthropic
  spec/         spec builder
  replica/      spec-interpreter app, sandbox runner
  difftest/     normalizer, comparator, categorizer, report
  loop/         orchestrator, budget, stopping, decision log
  strategies/   NEW: selection strategies (random, boundary, mirror_heuristic, mirror_ig) behind one interface — used by loop and evaluation
  api/          dashboard endpoints
  config.py
```
Changes: `behaviors/` (P5 needs a home), `strategies/` (P4: makes "only selection differs" structural, not a promise).

**As built in Phase 7:** `strategies/` holds the `random` and `boundary` selectors and `NullScorer`; `mirror_heuristic` and `mirror_ig` are the two scorers. A selector replaces only the driver's choice of request; inference runs unchanged, and `Discovery.final_inference` gives every strategy the same final inference pass. See `docs/benchmark.md`.

### 4.2 Data flow

```mermaid
flowchart LR
  SD[Surface description + seed examples] --> BR[Behavior registry]
  BR --> GEN[Candidate generators]
  HYP[(Surviving hypotheses)] --> GEN
  GEN --> SC[Scorer: IG or heuristic]
  HYP --> SC
  SC -->|chosen x + reason| CL[HTTP client]
  CL -->|HTTP only| T[(Target)]
  CL --> OBS[(Observations, SQLite)]
  OBS --> CHK[Deterministic checker]
  CHK --> HYP
  OBS --> PROV[ReasoningProvider]
  PROV -->|proposed, validated| HYP
  HYP --> SB[Spec builder]
  SB --> SPEC[(spec.json)]
  SPEC --> REP[Replica in sandbox]
  REP --> DT[Difftest]
  T --> DT
  DT --> RPT[Compat report]
```

### 4.3 Deterministic provider — hypothesis families

| family | enumeration |
|---|---|
| required | {required with observed error, optional+default} |
| type | power set restricted to plausible combos (≤ 8 candidates) + coercion flag |
| range | for min/max: candidates between adjacent observed values that changed outcome, at grid resolution `r`; inclusive/exclusive variants |
| default | value equal to output when explicit value v produced identical outcome |
| lookup | accepted values = those observed returning non-error; operator mapping from small known op library (+ − × ÷ % ^ min max) checked against outputs |
| tiers | breakpoints between adjacent quantities with differing unit discount; values from observed ratios |
| formula | fixed templates: `base·qty`, `base·qty·(1−d)`, `base·qty·(1−d)·m`, `…−c`, `…·(1−c%)`, ordering variants of coupon vs discount; `d, m, c` refer to other behaviors' outputs |
| rounding | 5 modes × places 0–4 = 25, filtered by consistency |
| precedence | permutations of confirmed validation behaviors, pruned by observed multi-error outcomes |

**As built in Phase 4a (validation families).** Where this differs from the plan above, the code is authoritative:

- **required:** hypotheses are `NoConstraint` vs `RequiredField(error)`. Evidence is *only* the field removed: `null` is a type question. An earlier version counted a type-rejected `null` as "missing" and confirmed the wrong rule.
- **range (bands):** several down-set rules can reject one field's values on one side, e.g. a validation range and a min-order business rule. Seen from far out toward the accepted values they form bands, and the outermost band is the rule checked first. `range_min`/`range_max` model that first-checked rule. A foreign rejection closer to the accepted side than one of its own rejections counts as "let through" (it brackets the bound like an acceptance). Inner bands are other rules: Phase 4b's `threshold` family finds them as thresholds on computed values. Without this, the min-order band made the scorer chase phantom information for 400 experiments (see `docs/experiment_selection.md`).
- **lookup:** closed set vs open (`NoConstraint`), plus case sensitivity. The candidate pool is response tokens, case variants of accepted values, then a generic vocabulary. A closed set is confirmed *against that pool*. Pattern-shaped values (coupon codes like `SAVE20`) are out of reach for the deterministic provider.
- **type, which group is the type rule:** per field, checks run required → type → range → lookup. Range only sees numbers and lookup only strings, so the error group that rejected a bool, array or object *is* the type rule. This group priority overrides support counts. On strict-coupon seeds, ~70 lookup probes rejected as unknown coupons used to out-vote the real type error.
- **lookup, no empty sets:** "accepts no string at all" is never confirmed. It is what an unguessable value space (pattern-shaped coupon codes) looks like from a generic vocabulary, so it is reported as *inferred*, with that reason.
- **default:** `NoConstraint` vs `Default(value, applies_to_null)`, judged by *same/different* response against the request without the field. The baseline counts as an explicit-value observation.
- **Minimum support** is per family: 2 by default, 1 for required, default and precedence, where one decisive observation is the evidence. This replaces the planned global k ≥ 3. Competitor elimination (criterion 2) carries the weight, not repetition: the targets are deterministic.
- **Error signatures and echoes:** a sent string found verbatim in an error body is masked as `${value}` (an echo), so errors that differ only by the echoed value share a signature. A match can be a coincidence: the lookup pool deliberately includes tokens from the target's own responses, and sending `"op"` to a field named `op` returns `"field": "op"`. That isn't an echo. The tell is that the *identical* raw body also comes back for a different sent value. The body is then treated as a constant: earlier observations are re-signed, the stale signature is dropped, hypotheses bound to it are superseded, and the context epoch moves. Before this fix, calculator seed 3's op lookup ended with 177 surviving hypotheses spread over three spurious signatures; now it ends with one, carrying the correct template. Values embedded *inside* longer strings (`"unknown op 'pow'"`) are still not masked. Neither target does this; noted as a limitation.
- **Observation epochs:** a family may reinterpret earlier observations when new ones arrive (the range bands do). When its epoch changes, every verdict for that behavior is recomputed rather than trusted from cache.

**As built in Phase 4b (computation families).** Full design in `docs/computation_discovery.md`. The planned "formula templates for pricing" became something more generic:

- **output:** a non-numeric response key is an echo of a request field (after defaults) or a constant.
- **formula:** a generic library of `+ − × ÷ mod min max` over pairs of numeric fields (both orders), × rounding (5 modes at the observed places, or none) × a division-by-zero policy (error or null). One behavior per value of a field the output is dispatched on (`formula::result@op=add`). Nothing in it is pricing-specific.
- **factor:** when no formula explains a key, the key = another confirmed key's raw value × a factor per dispatch value × tiered factors of numeric fields, optionally floored relative to the base, then rounded. Parameters are measured first (fixed-score probes at a large anchor), then the fitted programs are verified. This is how pricing's `final_price` is found, with no pricing template.
- **threshold:** a rejection signature no validation rule claims becomes a threshold on a confirmed program's value (raw or rounded), `<` or `≤`.
- **Coupons are an expected gap:** pattern-shaped codes are never produced by the generic vocabulary, so their effect is never observed. Computation evidence is restricted to requests whose unmodelled string fields keep their baseline values.

### 4.4 Provider interface

```python
class ReasoningProvider(Protocol):
    name: str

    def propose_hypotheses(
        self, summary: BehaviorSummary, observations: list[ObservationView]
    ) -> ProposalResult: ...
    def explain_mismatch(self, mismatch: Mismatch, rules: list[Rule]) -> str: ...
    def suggest_experiments(
        self, summary: BehaviorSummary
    ) -> list[CandidateInput]: ...  # optional; still scored
```
`ProposalResult = {accepted: list[Hypothesis], rejected: list[RejectedProposal(raw, validation_error)]}`. Rejected output is logged, never repaired.

Anthropic provider: official `anthropic` SDK, model ID from `MIRROR_ANTHROPIC_MODEL`, structured output via a JSON schema generated from the Pydantic rule union, the rule-language docs as a cached system prompt, context bounded to `BehaviorSummary` + top-K observations (K configurable, chosen by surprise and boundary proximity). Each call writes an `llm_calls` row. A run's token budget is checked *before* each call; exceeding it disables the provider for the rest of the run (logged decision), not an exception. Price table lives in config, not code.

**As built in Phase 6:** see `docs/refinement_loop.md`. The deterministic provider still proposes everything. The LLM is an *assistant*: it is consulted only when the deterministic search has stalled, and only for the spec's unresolved behaviors. Structured output is a forced tool call rather than a JSON-schema response format. A token-budget refusal disables the LLM (logged), and the loop then stops at the end of the iteration with reason `token budget exhausted`, as SPEC §5 lists it. `ProposalResult` has no `suggest_experiments` yet.

### 4.5 Database schema (SQLite via SQLModel)

```mermaid
erDiagram
  runs ||--o{ experiments : has
  runs ||--o{ hypotheses : has
  runs ||--o{ llm_calls : has
  runs ||--o{ decisions : has
  runs ||--o{ specs : has
  experiments ||--|| observations : produces
  specs ||--o{ diff_results : tested_by
  runs { str id PK; str target; str provider; str strategy; json config; json budget; str status; int seed; ts created_at }
  experiments { str id PK; str run_id FK; int seq; str behavior_key; json request; json hypothesis_ids; json predictions; float score; str scorer; str reason; str category; ts created_at }
  observations { str id PK; str run_id FK; str experiment_id FK; str method; str path; json request_redacted; int status; json headers; json body; float duration_ms; bool surprising; ts created_at }
  hypotheses { str id PK; str run_id FK; str behavior_key; json rule; str source; str status; json supporting_ids; json contradicting_ids; str superseded_by; ts created_at; ts updated_at }
  llm_calls { str id PK; str run_id FK; str purpose; str provider; str model; int in_tokens; int out_tokens; float est_cost; float latency_ms; bool ok; str error }
  decisions { str id PK; str run_id FK; int seq; str kind; str reason; json data; ts created_at }
  specs { str id PK; str run_id FK; int version; json spec; ts created_at }
  diff_results { str id PK; str spec_id FK; str test_set; json request; json target_out; json replica_out; bool match; str category; str rule_family; str stratum }
```

**Resumability:** experiments are written *before* sending (status `pending`), observations after. On restart: pending experiments without an observation are re-sent (targets are idempotent for MVP) or marked `abandoned`; hypotheses statuses are recomputed from observations (not trusted from the last write); budget spent = count of observations. The `decisions` table is append-only.

### 4.6 Spec format

```json
{
  "spec_version": 1, "target": "pricing", "run_id": "...", "resolution": {"default": "0.01"},
  "endpoints": [{
    "method": "POST", "path": "/quote",
    "response_shape": {...},
    "rules": [{"behavior_key": "...", "label": "confirmed|inferred", "hypothesis_id": "...", "rule": {...}}]
  }],
  "unresolved": [{"behavior_key": "...", "reason": "all candidates refuted | budget exhausted | prerequisites unresolved"}],
  "normalizations": [{"path": "headers.date", "justification": "..."}]
}
```
`confirmed` = from a confirmed hypothesis. `inferred` = the highest-weight consistent hypothesis of a not-yet-confirmed behavior.

**As built in Phase 5:** see `docs/replica_and_difftest.md`. The spec adds `outputs` (response key → family, for attribution) and `notes`. Rules are labelled per discovered behavior, not per hypothesis id.

### 4.7 Replica and sandbox

Generic FastAPI app: on startup loads `spec.json` from a read-only mount, registers one route per endpoint, calls `rules.evaluate`. Imports only `mirror.rules` (enforced by an import contract). Docker: `python:3.12-slim`, non-root UID, `--read-only`, `--tmpfs /tmp`, `--memory 256m --cpus 0.5`, `--cap-drop ALL`, `--security-opt no-new-privileges`, on an `internal: true` Docker network reached by the difftest runner. Local fallback `MIRROR_REPLICA_MODE=local_unsandboxed` runs uvicorn as a subprocess on 127.0.0.1 and prints a warning on every run.

### 4.8 Differential testing

Normalizer applies only entries from `config/normalizations.yaml` (each with a `justification`; loading fails without one). Comparator checks, in order: status → JSON structure → missing/extra fields → nulls → types → numeric (Decimal exact unless a tolerance is configured for that path) → string/messages. Each mismatch gets one primary category (`status`, `structure`, `missing_field`, `extra_field`, `type`, `numeric`, `message`, `replica_error`) plus the rule family attributed by which spec rule produced the replica's value (the evaluator returns a trace).

**As built in Phase 5:** as above, with two changes. Normalizations live in `config/normalizations.json` (JSON, to avoid an undeclared YAML dependency), and a `null` category is added. The Docker sandbox is implemented but has not yet been run (no daemon on the development machine); see `docs/replica_and_difftest.md`.

### 4.9 Isolation enforcement

- `import-linter` contracts in `pyproject.toml`: `mirror` forbidden from importing `targets` and `evaluation`; `mirror.replica` may import only `mirror.rules` (+ stdlib/fastapi/pydantic).
- A pytest that runs `lint-imports` and also AST-scans `backend/mirror/**` for `targets`/`evaluation` imports (defense in depth, also catches `importlib` string literals).
- Targets run as separate uvicorn processes; MIRROR config only knows their base URL.
- Ground truth: only `evaluation/` calls `ground_truth()`, via in-process import of the target package with the same seed.
- Held-out generator in `evaluation/heldout.py` with its own seed stream, never shares RNG or code with `mirror.experiment`.

---

## 5. Targets (Phase 2)

`TargetConfig.from_seed(seed)` uses `random.Random(seed)` to sample each hidden parameter from a documented *family range* (e.g. rounding mode ∈ 5 modes, places ∈ {0,1,2,3}, quantity tiers 2–4 breakpoints in [5, 500]). `rules.py` is pure functions of `(config, request)`. The FastAPI app reads `TARGET_SEED` from env. `ground_truth()` returns `config` as JSON. Seed values are never written in docs or MIRROR code.

---

## 6. Dashboard API contracts (Phase 8)

All JSON, all under `/api`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/targets` | configured targets |
| GET | `/runs` · POST `/runs` `{target, provider, strategy, budget}` | list / start |
| POST | `/runs/{id}/resume` · `/runs/{id}/stop` | control |
| GET | `/runs/{id}` | status, budget spent, tokens, cost |
| GET | `/runs/{id}/experiments?cursor=&surprising=` | timeline with `reason`, `score`, `behavior_key` |
| GET | `/runs/{id}/hypotheses?behavior_key=` | grouped by behavior, with status, source, evidence IDs |
| GET | `/runs/{id}/decisions` | decision log |
| GET | `/runs/{id}/spec` (latest) · `/specs/{id}` | spec |
| GET | `/specs/{id}/diff?group_by=category|rule_family|stratum` | compat results |

Runs execute in a background thread inside the API process (single-user tool; no queue — rule 9). Frontend polls every 2 s.

**As built in Phase 8:** see `docs/dashboard.md`. Endpoints as above, plus:
- `GET /meta` (strategies, providers, whether an LLM key is configured);
- `GET /runs/{id}/specs` (versions with diff totals);
- `GET /runs/{id}/llm_calls`.

`GET /runs/{id}/timeline` (columnar hypothesis lifecycles for the 3D replay). `/hypotheses` without `behavior_key` returns per-behavior summaries only; with it, that behavior's hypotheses, capped (a full listing was 29 MB on a pricing run). Targets come from `config/targets.json` and must be loopback. Stop is a cancel event checked between experiments; resume reruns the loop on the same run id; runs left `running` by a restart become `interrupted`.

---

## 7. Evaluation method (Phase 7)

- Seeds: 10 per target (configurable). Budgets: same experiment budget for every strategy (e.g. 150 and 400).
- Strategies: `random`, `boundary` (boundary values + binary search per numeric field, no scoring), `mirror_heuristic`, `mirror_ig[deterministic]`, `mirror_ig[anthropic]` if a key is present. All share inference/spec/replica (P4).
- Held-out set: 500 requests per (target, seed), stratified (P9), generated from the surface description + `heldout_seed`. It may use ground truth only to label strata (e.g. "boundary"), never to influence MIRROR.
- Metrics (mean ± std across seeds): experiments used; rule discovery accuracy per family (match rules in §P10); held-out compat overall/per family/per stratum; edge-case coverage = fraction of ground-truth boundaries with observations within `r` on both sides; tokens & cost; wall-clock.
- Output: `evaluation/results/<timestamp>/{results.json, summary.md}`. README quotes only these files.

---

## 8. Roadmap

| Phase | Deliverable | Done when |
|---|---|---|
| 2 | `targets/calculator`, `targets/pricing`, `evaluation/{ground_truth,heldout}`, isolation test | targets serve correct output across ≥20 seeds (tests against `ground_truth`); isolation test passes and fails on a planted import |
| 3 | client, storage, rule language + evaluator | property tests pass; kill-and-resume test passes |
| 4 | behaviors, generators, both scorers, lifecycle, DeterministicProvider | on fixed seeds, unit tests show correct hypotheses confirmed for each family in isolation |
| 5 | spec builder, replica, sandbox, difftest, `make demo` | **acceptance test** with no keys |
| 6 | loop, budgets, decision log, AnthropicProvider | loop stops correctly on each condition; LLM path tested with recorded responses (no live key needed for tests) |
| 7 | benchmark | real `results/` committed |
| 8 | dashboard | 4 views against real API |
| 9 | README, docs, interview notes | — |

Stack: Python 3.12 (3.14 is installed locally; I'll pin 3.12 for the Docker image and dependency compatibility), `uv`, FastAPI, SQLModel, HTTPX, Pydantic v2, pydantic-settings, structlog, pytest + hypothesis, ruff, mypy (strict on `mirror/`), import-linter; React + TS + Vite, no UI framework.

---

## 9. Decisions I need from you

1. Accept P1 (add `Lookup`, `Formula`, `Clamp`)? Without it the pricing target can't be replicated.
2. Accept P2 (≥1 seed example mandatory)?
3. Accept P4 (strategies differ only in selection)?
4. Python 3.12 pin vs. 3.14.
