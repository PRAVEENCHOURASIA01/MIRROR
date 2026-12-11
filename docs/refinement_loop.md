# Refinement loop, budgets, decision log and the LLM provider (Phase 6)

Code: `backend/mirror/loop/refine.py`, `budget.py`, `validation.py`, `driver.py` (`start`/`advance`/`assist`), `backend/mirror/reasoning/anthropic.py`. Tests: `backend/tests/test_llm_provider.py`, `evaluation/tests/test_refinement.py`.

## One iteration

```mermaid
flowchart TD
  A[discovery.advance: experiments up to the next limit] --> V{validation set exists?}
  V -- no --> M[generate and send MIRROR's validation inputs, once]
  V -- yes --> S
  M --> S[build spec, save spec version]
  S --> R[replica = create_app spec, in-process]
  R --> D[difftest on the validation inputs, stored as diff_results 'validation']
  D --> L{deterministic search stalled?}
  L -- yes --> AS[assistant: propose for the spec's unresolved behaviors]
  L -- no --> C
  AS --> C{stopping condition?}
  C -- no --> A
  C -- yes --> X[stop, with reason]
```

Each step writes a row to the decision log (`decisions` table): `refinement_started` (the budgets), `iteration_started` (the limit), `validation_set_created`, `spec_rebuilt`, `replica_validated`, `assistant_proposals` (what was admitted and what was rejected, with the validation error), `llm_disabled`, `iteration_finished`, and `stopped` (the reason). Every experiment also keeps its own score, scorer and reason (Phase 4).

## Stopping conditions

The loop checks these after each iteration, in this order:

| reason | when |
|---|---|
| `token budget exhausted` | the ledger refused an LLM call during this iteration |
| `target compatibility reached on the validation set` | validation agreement ≥ `MIRROR_TARGET_COMPATIBILITY` (off by default, see below) |
| `experiment budget exhausted` | target requests (experiments plus validation inputs) = `MIRROR_BUDGET_EXPERIMENTS`. Never exceeded: each iteration's limit is capped, and room for the validation set is reserved until it exists |
| `no experiment scores above epsilon` | discovery found nothing worth an experiment *and* the assistant (if any) added no hypothesis |
| `maximum iterations reached` | checked before starting an iteration |

`evaluation/tests/test_refinement.py` has a live-target test for each one, plus a resume test. The resume test interrupts after 2 iterations, restarts, and checks that the iteration count continues, the validation set is reused rather than re-sent, and exactly one more iteration of experiments runs.

## MIRROR's validation set

`mirror.loop.validation` generates `MIRROR_VALIDATION_SIZE` (default 40) inputs after the first iteration, from what MIRROR knows by then. It never sees the held-out set. The mix is half typical, 30% single-fault and 20% two-fault inputs. Each is sent to the target once and stored with category `validation`. The driver never uses these observations as evidence: they measure the spec without shaping it.

**Known limitation, measured:** the validation set can only contain inputs MIRROR can think of, so it shares discovery's blind spots. On pricing, seed 3, it reaches 40/40 while the held-out set (which has real coupon codes) gives 305/500. That's why `target_compatibility` is off by default. Stopping on it would trust a measurement that can't see what discovery missed. The final report always uses the held-out set.

## The assistant (LLM) and when it is asked

The `DeterministicProvider` still proposes every hypothesis. An optional assistant (`AnthropicProvider`, with `MIRROR_PROVIDER=anthropic`) is asked **only when the deterministic search has stalled**, and **only about the behaviors the spec still lists as unresolved**. It is asked again about a behavior only if that behavior's evidence has changed. The first version asked during every round, on every unresolved behavior. On pricing that meant 149 calls (about 152k tokens) about per-tier `formula` behaviors that the `factor` behavior already explains. The current rule makes **1 call** in the same run (decision log, live target, replayed responses).

Each proposed rule goes through three gates before it can be confirmed:

1. `parse_rule`: invalid JSON is rejected with the validation error and never repaired.
2. A smoke test: the family must be able to predict with the rule on the behavior's own evidence inputs. Otherwise it's rejected as "not checkable by <family>".
3. Storage with source `llm:anthropic` and status `proposed`, then the same deterministic checks as every other hypothesis.

If anything is admitted, the loop runs another iteration to test it.

**Request shape:**
- The model comes from `MIRROR_ANTHROPIC_MODEL` only.
- Output is structured as one forced tool call, `propose_rules`, returning `{rules: [...], rationale}`.
- The system prompt holds the instructions and the rule JSON Schema generated from the Pydantic union. It carries a `cache_control` breakpoint.
- The user message is the compact `BehaviorSummary`, with evidence capped at `MIRROR_LLM_TOP_K_OBSERVATIONS`. The first example of every distinct outcome is kept, then the most recent.

## Tokens and cost

`TokenLedger` reserves before each call and records after it:

- **Reserve:** the call's worst case is estimated input (characters ÷ 2, conservative) plus the full `max_tokens`. A call that could exceed the budget is not sent. One `llm_disabled` decision is logged, and the loop stops at the end of the iteration.
- **Record:** an `llm_calls` row stores purpose, provider, model, input tokens (cache writes and reads included), output tokens, cost, latency and `ok`/`error`. Failed calls are recorded too.
- **Resume:** a resumed run starts from the tokens already stored.
- **Cost:** computed in `Decimal` from the price table in config (`MIRROR_LLM_PRICE_*_PER_MTOK`). Cache prices fall back to the input price. With no prices configured, cost is recorded as 0 with a warning, never a guessed number.

## What the tests use instead of a live key

`backend/tests/fixtures/llm/*.json` are Messages API responses in the SDK's own shape, validated with `anthropic.types.Message.model_validate`. **They were written by hand, not recorded**: no API key was available when Phase 6 was built (their README says how to replace them with recordings). A stand-in client replays them and records each request, so the tests check the request itself (model, forced tool, cached system prompt, bounded evidence), the parsing, rejection without repair, accounting, cost arithmetic, API failures, and refusal before the call. **No live call to the Anthropic API has been made.** Whether a real model's proposals help, for example on coupons, is unmeasured.

## Optional dependency

`anthropic` is in the `llm` dependency group (included in `dev`). An import contract makes `mirror.reasoning.anthropic` the only module allowed to import it, and it does so lazily, only when the provider is built from settings. Mutation-checked: a planted `import anthropic` in `mirror.loop` breaks the contract.
