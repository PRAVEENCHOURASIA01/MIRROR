# Interview notes

The questions I'd expect about MIRROR, with the answer, the evidence from this repo, and
the honest weakness. Every number below comes from a file in `evaluation/results/` or from
a test.

---

## 1. In one minute: what is it?

MIRROR learns what an HTTP API does by experimenting on it. It splits the API into small
questions ("what range of `quantity` is accepted?", "how is `final_price` computed?"),
holds a finite set of executable candidate answers for each question, and sends the
request that best splits those candidates. Code checks every candidate against every
response. Candidates are confirmed only when all their competitors are refuted. The
survivors become a JSON spec that a generic replica executes, and a held-out set that
MIRROR never sees measures how close the replica is.

On two seeded reference targets, at a budget of 400 requests, information-gain selection
reaches 100.0% (calculator) and 61.2% (pricing) held-out agreement. The baselines reach
22–27% and 9.7–24.3%. Pricing stops at 61% because MIRROR never discovers valid coupon
codes, and it reports that gap instead of hiding it.

---

## 2. Why are hypotheses rules and not natural language?

Because then "confirmed" can be a computation. Each hypothesis is a program in a small
rule language: required, type, range, default, lookup, formula, factor, threshold,
rounding, precedence. Given any request, it predicts the exact response. Checking a
hypothesis means running it through the same evaluator the replica uses and comparing
its prediction with what the target returned.

This has three consequences:

- the experiment scorer can ask every hypothesis what it predicts for a candidate
  request;
- the spec is just the surviving rules, so the replica needs no extra translation;
- an LLM's proposal has to be a valid rule in that language. It is then checked like any
  other candidate, so it can't be trusted on its say-so.

**Weakness:** the rule language bounds what MIRROR can learn. Anything outside the
families (a hash, a call to another service, state across requests) can only end up
`unresolved`.

---

## 3. What does "confirmed" mean? Isn't `x > 100` indistinguishable from `x > 100.0001`?

Yes, which is why confirmation is defined **relative to a declared candidate set at a
declared resolution**. A behavior is confirmed when:

1. no untested candidate request splits the surviving hypotheses;
2. the winner has at least `min_support` supporting observations;
3. family-specific evidence holds. For example, a range bound must be bracketed by
   observations within the resolution (1 for integer fields, 0.01 otherwise).

If every candidate is refuted, the behavior is `unresolved`, which means "the truth isn't
in my candidate set". MIRROR never forces a guess. On pricing, the coupon behavior ends
this way, and the spec says so.

The original spec defined "confirmed" as "distinguishing experiments have been run". I
pushed back in Phase 1 (`docs/architecture.md`, P3), because over an infinite hypothesis
space that is either impossible or meaningless.

---

## 4. Explain the experiment selection math.

For one behavior with surviving hypotheses H₁…Hₙ and prior weights wᵢ, each candidate
request x makes each hypothesis predict an outcome. Group the weights by predicted
outcome to get p(o). Then:

    IG(x) = H(prior) − E_o[H(posterior | o)] = −Σ p(o) log₂ p(o)

The equality holds because the hypotheses are deterministic and the observations
noiseless. After seeing o, exactly the hypotheses that predicted o survive, so the
expected posterior entropy cancels down to the entropy of the outcome split.

Consequences:

- A request every survivor agrees on scores 0 and is never sent.
- An even two-way split scores 1 bit. For a threshold, the midpoint of the gap between
  rejected and accepted values is such a split, so **binary search emerges without being
  coded**.
- MIRROR stops when nothing scores above ε = 10⁻³. That's why `mirror_ig` stops at about
  252 and 308 requests out of a budget of 400.

The prior is a simplicity weight, exp(−λ · rule size). It mostly matters for enum-like
fields: "accepts any string" is simpler than a closed list of 80 values.

**Weakness, found live:** information gain assumes the observed outcome is one of the
predicted ones. A *neutral* outcome breaks that. For example, a minimum-order rule
rejects a request that a range hypothesis was probing. The hypotheses that predicted
something else are then not refuted, so the score keeps promising information that never
arrives. Pricing seed 0 burned budget this way. I fixed it in the range family's
hypothesis space; the general fix (an expected-posterior score using each hypothesis's own
match function) is open. Details: `docs/experiment_selection.md`.

---

## 5. How do you know information gain is what helps, and not your candidate generators?

There is an ablation. `mirror_heuristic` uses the same candidate generators, checker,
spec builder and replica, but picks the most uncertain behavior and then its first
untested candidate, without asking whether that candidate separates the hypotheses. At a
budget of 400 it reaches 23.8% (calculator) and 24.3% (pricing), against `mirror_ig`'s
100.0% and 61.2%. It is also the slowest: 150.5 s per calculator run against 30.5 s,
because it keeps re-probing behaviors it can't resolve.

All four strategies share the same inference and replica and differ only in selection
(architecture, P4). Otherwise the baselines would produce observations with nothing to
turn them into a spec, and the comparison would be undefined.

I also found and fixed an unfairness to MIRROR's own side. MIRROR defers computation
until validation is settled, so on small budgets it could run out before inferring
formulas from observations it already had. A final inference pass over all observations
now runs for every strategy before the spec is built.

---

## 6. Where does MIRROR lose?

On pricing at budget 150, it ties the baselines:

| comparison | wins | losses | mean difference |
|---|---|---|---|
| vs `boundary` | 5 | 5 | +0.7% |
| vs `mirror_heuristic` | 6 | 4 | +0.0% |

At 150 requests, no strategy has learned how `final_price` is computed, and most held-out
requests are valid orders, so everyone is capped near 22%. MIRROR had learned more
(71.7% rule accuracy vs boundary's 51.7%), but those were validation rules the held-out
set barely rewards at that point. `boundary` happens to hit the customer-tier names early
from the generic vocabulary.

I report this rather than tuning the budget until it goes away. Spec §6 asks for the
analysis when MIRROR doesn't win.

---

## 7. Why 61% on pricing? Is the replica broken?

No, and I can show it. `evaluation/tests/test_replica_from_truth.py` builds a spec from
the target's *true* rules and runs it through the real replica, over HTTP, against the
live target: 500/500 on both targets, coupons included. So the pipeline from spec to
replica to comparison is sound, and any gap is in what discovery learned.

The gap is coupons. Valid codes are pattern-shaped (`SAVE20`-style) and not in MIRROR's
generic vocabulary, so their effect is never observed. MIRROR learns `applied_coupon` as
the constant `null`, which is correct whenever no valid coupon is sent. The report slices
agreement by whether each optional field was present:

| requests | agreement (mean over 10 seeds) |
|---|---|
| without a coupon | 100.0% |
| with a coupon | 38.4% |

This is exactly the case an LLM might help with (it can guess `SAVE20`). That hasn't
been measured, because no API key was available.

---

## 8. What role does the LLM play, and how do you stop it from making things up?

It is optional and constrained:

- **Not needed.** The core runs with zero keys. An import contract allows exactly one
  module to import the `anthropic` SDK, and only lazily.
- **Asked rarely.** It is asked only when the deterministic search has stalled, and only
  about behaviors the spec still lists as unresolved. The first version asked every
  round: 149 calls and about 152k tokens on one pricing run, mostly about behaviors
  another family already explained. The current rule makes 1 call in the same run.
- **Checked like anything else.** Its output must validate as rule-language JSON, with no
  repair attempted. It is stored with status `proposed` and source `llm:anthropic`, then
  goes through the same deterministic checks as every other hypothesis.
- **Accounted for.** Every call is recorded with its tokens, cost and latency, against a
  token budget that is reserved before the call. Cost is computed in `Decimal` from
  prices in config. With no prices configured, it records 0 with a warning instead of
  guessing a price.
- **No hardcoded model names.** The model ID comes only from the environment.

**Weakness:** no live API call has been made. The tests replay hand-written responses in
the SDK's exact schema, so they check the request, the parsing, rejection and
accounting, but not whether a real model's proposals help.

---

## 9. How do you stop MIRROR from cheating by reading the targets?

Isolation is enforced, not promised:

- `import-linter` contracts forbid `mirror` from importing `targets` or `evaluation`.
- An AST scan of `backend/mirror` catches string-based imports too. A test plants a
  forbidden import and checks that the scanner catches it.
- The replica may import only the rule language, `jsonutil` and `errors`. A planted
  `import mirror.storage` breaks that contract.
- Targets run as separate processes, and MIRROR only knows their URL.
- The held-out generator lives in `evaluation/`, with its own random stream.

`make check` runs these contracts (5/5 kept) along with the 574 tests.

---

## 10. Why `Decimal` everywhere?

Learning a rounding mode or a formula constant from float-parsed JSON is wrong:
`0.1 + 0.2` is not `0.3`, and half-up vs half-even only differ on exact ties. MIRROR parses
JSON with `Decimal`, evaluates rules in `Decimal`, compares exactly, and emits numbers
exactly, all the way to the dashboard. The browser parser keeps each number's source text.

One live bug showed that equality must be judged over the wire. Truncating −1/3 gives
`Decimal('-0')`, which is sent as `-0` and decodes to the integer 0. Comparing unencoded
values refuted every division hypothesis on calculator seed 8. Predictions now go through
a JSON round trip before comparison.

---

## 11. How is the evaluation kept honest?

- **Independent held-out set.** 500 requests per target and seed, generated in
  `evaluation/heldout.py`, never shared with MIRROR.
- **Stratified.** The set mixes typical, boundary, single-invalid, multi-invalid and
  type-variant requests, and results are always reported per stratum. One overall number
  can be gamed by choosing the test mix.
- **Validation is not evaluation.** MIRROR's own validation set shares its blind spots:
  pricing shows 40/40 there against 305/500 on the held-out set. So stopping on target
  compatibility is off by default, and the dashboard labels that number "overestimates".
- **Results are generated, not written.** Summary files are generated from `results.json`
  with a code fingerprint, and the README copies from them.
- **Mean ± std over 10 seeds,** with paired win/loss counts per seed.

---

## 12. What would you do next?

In order of value:

1. Run the LLM strategy with a key and measure whether it closes the coupon gap.
2. Run the Docker sandbox. It's implemented, but there has never been a daemon to test
   it on.
3. Point MIRROR at a third API it wasn't designed around (one I own). Until then, the
   results are evidence about these two targets only.
4. The general neutral-outcome fix in the scorer.
5. Interactions between behaviors beyond error precedence, and nondeterminism detection
   (designed in Phase 1, not built).

---

## 13. What was the hardest part?

Behavior decomposition. Everything depends on being able to attribute an outcome to one
field. That is why MIRROR requires one valid example request (architecture, P2) and
varies one or two fields from that baseline at a time. Computation needed a second layer:

- formula behaviors are created only once validation is confirmed, so probes stay inside
  accepted inputs;
- pricing's `final_price` isn't a simple formula, so a `factor` family *measures* tier
  multipliers and breakpoints before it can write any hypothesis.

On pricing seed 0 that recovers the exact pricing program. The cost is a real limitation:
interactions that aren't modelled as a behavior are invisible.

---

## 14. Why so little infrastructure?

The spec rules it out, and the problem doesn't need it. Everything runs in one process:
SQLite through SQLModel, one background thread per dashboard run, and a cancel event to
stop it. Resumability comes from deriving the loop's state from database rows, which a
kill-and-resume test checks. A queue or separate workers would add failure modes without
answering any question this project asks.
