# Computation discovery (Phase 4b)

Code: `backend/mirror/hypotheses/families/computation.py`, `backend/mirror/hypotheses/knowledge.py`, behavior growth in `backend/mirror/loop/driver.py` (`_grow`). Evaluation: `evaluation/computation_accuracy.py`.

Validation discovery (Phase 4a) answers *which requests are accepted*. Computation discovery answers *what an accepted request's response contains*. Every hypothesis is still one executable rule-language program, and it is still checked by running it through the shared evaluator against observations. Nothing is confirmed any other way.

## What computation needs from validation

Computation hypotheses predict values. To do that they need the request as the target sees it, and their probes must not trip validation. `knowledge.update_knowledge` derives the following from **confirmed** validation rules only (an inferred rule is still a guess):

| knowledge | from | used for |
|---|---|---|
| background rules | confirmed `Default` and `TypeConstraint` rules | run in front of every program, so defaults apply and numeric strings are coerced only where the target coerces them |
| validation signatures | signatures any surviving validation hypothesis claims | rejections with these say nothing about a computation |
| bounds, integer fields | confirmed `NumericRange` / `TypeConstraint` | probes stay inside what is accepted |
| tables | confirmed non-empty `Lookup` tables | dispatch values |
| programs | confirmed `formula`/`factor` rules | bases for `factor`, subjects for `threshold` |

**Two phases.** Each round the driver scores validation behaviors first. Computation is scored only when no validation experiment is worth running. The order is decided per round from the observations, not by a sticky flag, so a resumed run makes the same choices.

## Behaviors grow from observations

Validation behaviors come from the surface up front. Most computation behaviors can't: whether `result` depends on `op` is something to observe. `Discovery._grow` creates them deterministically from what is observed:

1. **output::k** for every non-numeric response key (from the surface).
2. For every numeric response key *k*: the **dispatch fields** of *k* are the string fields with a confirmed table where some accepted single-field change altered *k*. With no dispatch field there is one `formula::k`. With one, there is one `formula::k@f=v` per table value (`formula::result@op=add`). With two or more, `formula` is skipped.
3. **factor::k** once any formula behavior for *k* has ended unresolved (every hypothesis refuted), or when there are two or more dispatch fields.
4. **threshold::sig**, once no formula/factor behavior is open, for every rejection signature that neither validation nor a confirmed program claims.

A behavior key carries its context: `POST /calculate::formula::result@op=add`.

## Families

### output

`k = request field` (echo, after defaults) or `k = constant`, one hypothesis per string field and per value seen. Probes vary each string field over its accepted values, null and missing.

### formula

Library: each numeric field alone, and for each pair `x, y`: `x+y, x−y, y−x, x·y, x/y, y/x, x mod y, y mod x, min, max`. This is a generic library, not a per-target template. Each expression is crossed with:

- rounding: none, or one of 5 modes at the places observed. Places are known only if every observed value has the same number. Otherwise only unrounded programs are proposed.
- for `/` and `mod`, a zero-divisor policy: `Threshold(divisor = 0)` with either `result = null` or an error with each signature observed when a field was 0. Before any is observed, an unbound placeholder error is used.

About 100 hypotheses per behavior. Probes are listed in `docs/experiment_selection.md`. Two lessons from live runs:

- **Ties must avoid business rules.** Pricing seed 5 confirmed the wrong rounding mode for `subtotal`. Every probe that would have produced a rounding tie was small (`0.025 × 1`) and was rejected by the minimum order, which is neutral evidence. Ties are now also offered at ±1000.
- **Equality is over the wire.** Truncating −1/3 gives `Decimal('-0')`, sent as `-0`, which decodes to the integer 0. Comparing unencoded values refuted every division hypothesis on calculator seed 8. Predictions now go through a JSON round trip (`value_outcome`).

### factor

When no formula explains a key (pricing's `final_price` has quantity tiers and per-tier multipliers), the program is:

    k = round( max( base · Π_d f_d[d] · Π_y s_y(y),  base · κ ) )

Here `base` is another key's confirmed raw (pre-rounding) expression, `f_d` is a factor per dispatch value, `s_y` is a tiered (piecewise-constant) factor of a numeric field, and `κ` is an optional floor. The κ term only appears when it is observed. Its parameters are *measured* with fixed-score probes (`docs/experiment_selection.md`):

1. **Anchor.** A *flat* numeric field (the ratio `k / base` doesn't change when it alone varies) is raised to its largest accepted value. A large base makes the rounding error in every measured ratio negligible: each ratio is an interval `[(k − u)/base, (k + u)/base]`, where *u* is one unit in the last place.
2. **Dispatch.** The anchor is measured at each table value. The least-discounted value becomes the *star* for the sweeps.
3. **Sweeps.** Every other numeric field is swept over a 1-2-5 ladder, and wherever adjacent points' ratio intervals don't overlap, the gap is bisected down to the field's resolution. This assumes step functions. More than 8 breakpoints is reported as "not tiered".
4. **Separability grid.** Every dispatch value is measured at the first point of every band. It checks that factors multiply, and it exposes a floor: points whose measured ratio is above the product of their factors. Those ratios must agree, and their common value is κ.

Then programs are proposed. Each parameter is the decimal with the fewest places inside its measured interval. Programs are crossed with every rounding variant and with/without the floor. All observations verify them, and probes at awkward prices (19.99, 33.33, …) in every dispatch × band cell separate the rounding modes. On pricing seed 0 this recovers the exact program: tiers at 394 / 470 / 500 with 0.98 / 0.95 / 0.84, silver 0.84, ceil to 2 places. On seed 3 it also recovers the discount cap, the one seed where the cap binds on reachable inputs.

Only one dispatch field is modelled correctly. With two, each factor is measured with the other field at its baseline value, so a non-neutral baseline value would be counted twice. Neither target has this (coupons are out of reach). It is a known limitation.

### threshold

`Threshold(subject, lt|le, c) → error(sig)`. The subject is a confirmed program's value, raw or after rounding. `c` comes from a nice-number grid between the largest rejected and the smallest accepted subject value. Grid probes over request fields rarely land on a round value of a *computed* subject, so probes are also **solved from the hypotheses**: for each surviving `c`, the request whose subject is just below, at, or just above `c`, with the other numeric fields at baseline or at 1. On pricing this recovers `final_price (raw) < 25.00` from a first guess of `subtotal ≤ 20.00`.

## Evaluation

`evaluation/computation_accuracy.py` judges what a program *does*. It runs on a seeded sample of valid requests drawn from the target's hidden domain (ground truth is allowed in `evaluation/`), and the output is compared with the target's actual response. The sample includes rounding ties, zeros, quantity tier edges and prices near the minimum order. A rejection by a business rule is judged only for the behavior that owns it: the threshold, or the calculator's division by zero.

Expected gap: **coupon effects**. Pattern-shaped codes (`SAVE20`) are not in the generic vocabulary, so their effect is never observed, and computation evidence is restricted to requests whose other string fields keep their baseline values. `applied_coupon` is therefore learned as the constant `null`, which is right on every request without a coupon.

`evaluation/tests/test_computation_space.py` checks that, for every calculator seed and op, the proposed hypothesis space contains a program that agrees with the target. If the answer is never proposed, no experiment strategy can find it.

## Cost

Both targets confirm every computation behavior well inside the 500-experiment budget. Measured numbers are in `evaluation/results/phase4b_discovery/summary.md`. Two optimizations from profiling:

- Surviving hypotheses are cached per behavior and invalidated by `absorb`/`check`. Refuted hypotheses are kept so re-proposals stay no-ops, and a lookup behavior can accumulate 10,000 of them.
- `check` skips refuted hypotheses. A refutation can only be undone by an epoch change, which clears every verdict anyway.
