# Experiment selection

Code: `backend/mirror/experiment/scoring.py`, `backend/mirror/experiment/generators.py`, families in `backend/mirror/hypotheses/families/`.

## Setting

MIRROR investigates one **behavior** at a time, such as "what lower bound does `quantity` have?". Each behavior has a finite set of surviving hypotheses H₁…Hₙ. Each hypothesis is an executable rule. For a candidate request *x*, each Hᵢ predicts an **abstract outcome** oᵢ(x):

- validation families: `accept` or `reject:<signature>`, where the signature is the status plus the error body with the sent value masked;
- default family: `same` or `different` relative to the request without the field;
- computation families (Phase 4b): `value:<v>` for an output key, where *v* is the value as it decodes from JSON (a computed `-0` is sent as `-0` and decodes to `0`), or `reject:<signature>` for a program's own errors (division by zero, a minimum order).

Predictions come from running the rule through the shared evaluator, not from hand-written per-family logic.

Candidates are always the **baseline** (a valid seed example) with one or two fields changed. That is what lets an outcome be attributed to a field. Computation probes change up to three (an arithmetic pair, plus the dispatch value the behavior is about).

**Two phases.** Every round, validation behaviors are scored first. Computation behaviors are scored only when no validation experiment is worth running. Their probes must stay inside what is confirmed as accepted, and their predictions run behind the confirmed defaults and type coercion (`docs/computation_discovery.md`).

## Prior weights

Weights use a simplicity prior: wᵢ ∝ exp(−λ · complexityᵢ), where complexity is the node count of the rule's JSON. With λ = 0 the weights are uniform; the default is λ = 0.05. The prior matters mainly for enum-like fields. "Accepts any string" is much simpler than a closed set listing 80 values, so once nothing has been rejected, testing more strings is worth little. The effect is Occam's razor, with an explicit knob.

## Information-gain scorer (default)

Group the hypotheses by predicted outcome: p(o) = Σ_{i : oᵢ(x) = o} wᵢ.

    IG(x) = H(prior) − E_o[ H(posterior | o) ] = −Σ_o p(o) log₂ p(o)

**Why the equality holds.** Hypotheses are deterministic and observations noiseless, so observing o leaves exactly the hypotheses that predicted o. The posterior entropy given o is then H(w restricted to that group, renormalized). Expanding the expectation, the H(prior) terms cancel, leaving the entropy of the outcome distribution.

Some consequences:
- A candidate on which every survivor agrees scores 0 and is never chosen.
- Splitting the weight evenly in two scores 1 bit. For a threshold, the midpoint of the [rejected, accepted] gap does exactly that, so bisection emerges without being coded.
- A 1-vs-99 split of uniform hypotheses scores about 0.08 bits. That is small but nonzero, so testing yet another candidate string stays worthwhile until the pool runs out.

**Final score.**

    score(x) = IG(x) / cost(x) − β · redundancy(x)

- `cost` = 1 for local targets. It's there so latency or rate limits can be priced in later.
- `redundancy(x)` = the maximum similarity to an already-observed delta over the same fields. Identical deltas score 1, numbers within 1% about 0.99, and different strings 0. β = 0.05, so redundancy only breaks near-ties. Exact repeats are excluded anyway.
- The globally best (behavior, candidate) pair is run. Ties are broken by generator priority, then behavior key, then candidate key, so runs are reproducible.
- Stop when no candidate scores above ε = 10⁻³.

**Caveat: neutral outcomes.** IG assumes the observed outcome is one of the predicted ones, and that observing it eliminates every hypothesis that predicted something else. A *neutral* outcome breaks both: some other rule answered, with an error no survivor claims. Hypotheses that predicted something else are not refuted, so the information the score promised never arrives, and the same split is predicted again at the next untested value.

This is not hypothetical. Pricing seed 0 has a minimum order of 25, so with the baseline quantity, base_price values from 0.01 up to about 9.92 are rejected with `below_minimum`. Before the fix, the range family kept hypotheses bound to both `out_of_range` and `below_minimum` as competitors. Every `below_minimum` observation was neutral for the `out_of_range` group, so the scorer stepped upward 0.01 at a time for **402 of 500 experiments**, starving lookup, default and precedence.

The fix is in the hypothesis space, not the scorer. Range rules are down-sets, and seen from far out they form bands; the range family models only the outermost (first-checked) band. Inside its bracket [nearest own rejection, nearest value let through] every outcome is informative: own error, or anything else, which means "let through". Seed 0 now resolves `min 0 exclusive` and the whole run takes 250 experiments.

Other families can still meet neutral outcomes, for example a lookup value rejected by a business rule. None was observed to burn budget on the two targets. The general fix, an expected-posterior IG computed with each hypothesis's own match function, is listed as an open problem.

## Heuristic scorer (baseline / ablation)

    score(B) = uncertainty(B) × importance(B) / cost,   uncertainty(B) = 1 − maxᵢ wᵢ

It picks the most uncertain, most important behavior, then that behavior's *first untested candidate in generator order*. It never asks whether that candidate actually separates the hypotheses. That gap is exactly what information gain is supposed to close. The Phase 7 benchmark measures whether it matters.

## Measurement probes (fixed score)

The `factor` family must *measure* continuous parameters (a tier multiplier, a quantity breakpoint) before it can write any hypothesis. No finite hypothesis set exists yet, so information gain is undefined (zero survivors, zero bits). Those candidates carry `fixed_score = 1.0` (one bit, the most a binary split is worth), and both scorers use it as is. A behavior with pending measurements stays `open` even with no hypotheses. Once the measurements are complete, the fitted programs are verified by information gain like everything else. This is the one place where a candidate's value is asserted rather than computed. It is a documented exception, limited to the measurement plan in `FactorFamily`.

## Candidate generators

| family | candidates |
|---|---|
| required | field removed |
| type | one value per JSON kind (9 kinds), close to the baseline value and never equal to it |
| range_min / range_max | exploration ladder 0, ±10ᵏ (k = 0…12) beyond the accepted values; each surviving bound g and g ± r. *r* is the resolution: 1 if the field evidently takes only integers, else 0.01 |
| lookup | tokens from the target's own responses (including error messages), case variants of accepted values, then a generic vocabulary (`experiment/vocabulary.py`) |
| default | each accepted value, and null |
| precedence | pairs of fields, each set to a *witness*: a value observed to trigger that field's own error |
| output | each accepted value of each string field, null, missing |
| formula | each numeric field alone and in pairs (one side from a small set incl. 0) over: small exact values, rounding ties at the observed places (also ±1000 away, so a minimum-order rule doesn't swallow them), and a 1-2-5 ladder across the accepted range. Restricted to confirmed bounds and integer-only fields |
| factor | the measurement plan (fixed score, see above), then every dispatch value × every tier band × awkward prices (19.99, 33.33, …) for verification |
| threshold | a grid between the largest rejected and smallest accepted value of a field, and probes *solved from the hypotheses*: for each surviving threshold c, the request whose subject lands just below, at, or just above c |

Range hypotheses are re-proposed on a grid between the nearest rejected value L and the nearest accepted value U. The grid includes L, U, the "nice" numbers d·10ᵏ (d ∈ {1, 2, 5}) between them, and the midpoint. As L and U close in, the grid refines.

## Confirmation (summary; full text in `hypotheses/lifecycle.py`)

A behavior is confirmed when all of these hold:
1. No untested candidate splits the survivors.
2. The representative of the best-supported signature group has at least `min_support` supporting observations.
3. Family checks pass. For example, a range bound must be bracketed within the resolution.

Confirmation is **relative to the candidate pool and resolution**. A closed set of strings is only "closed against the strings we thought to try".
