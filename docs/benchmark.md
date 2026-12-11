# Benchmark (Phase 7)

The full tables are in `evaluation/results/phase7_benchmark/summary.md`, generated with the per-run data in `results.json`. Every number below is copied from there: 160 runs, code fingerprint `474a96767f44`.

```bash
make benchmark ARGS="--seeds 0-9 --budgets 150,400 --workers 4"
```

## Design

- **Strategies** (`backend/mirror/strategies/`): `random`, `boundary`, `mirror_heuristic`, `mirror_ig`. They differ **only in selection** (architecture, decision P4). All four run in the same refinement loop with the same hypothesis families, checker, spec builder and replica.
- **Same final inference:** before the final spec is built, one inference pass runs over all observations with no selection (`Discovery.final_inference`). Without it, MIRROR was disadvantaged on small budgets. It defers computation until validation is settled, so when the budget ran out first, its computation behaviors were never inferred, even from observations it already had. The baselines, which never select a validation experiment, inferred computation from the start.
- **Matrix:** 2 targets × 10 seeds (0-9) × 2 budgets (150, 400 target requests) × 4 strategies. MIRROR's own validation set is off (`validation_size=0`), so the whole budget goes to selection. A budget is a cap: a strategy may stop early.
- **LLM strategy:** not run. `ANTHROPIC_API_KEY` wasn't set, so the token and cost columns are 0 for every run.
- **Wall-clock:** measured with 4 runs in parallel on one machine. Compare times between strategies only; they are not absolute.

## Results (held-out agreement, mean ± std over 10 seeds)

| target | budget | random | boundary | mirror_heuristic | mirror_ig |
|---|---|---|---|---|---|
| calculator | 150 | 22.1% ± 5.3% | 26.9% ± 7.6% | 23.8% ± 8.7% | **44.1% ± 8.8%** |
| calculator | 400 | 24.5% ± 6.5% | 26.9% ± 7.6% | 23.8% ± 8.7% | **100.0% ± 0.0%** |
| pricing | 150 | 9.3% ± 3.4% | 22.0% ± 5.1% | 22.6% ± 6.4% | 22.6% ± 4.2% |
| pricing | 400 | 9.7% ± 2.4% | 23.6% ± 3.5% | 24.3% ± 6.6% | **61.2% ± 6.1%** |

Rule discovery accuracy, correct ÷ (correct + wrong + missed), at budget 400: `mirror_ig` 100.0% on both targets. Boundary reaches 39.1% (calculator) and 59.2% (pricing), random 27.0% and 41.4%. At budget 150, `mirror_ig` reaches 47.1% and 71.7%, the highest of the four on both targets.

Paired by seed, `mirror_ig` beats every baseline on held-out agreement on **10 of 10 seeds** in 10 of the 12 comparisons. The two exceptions are on pricing at budget 150:

- vs boundary: 5 wins, 5 losses, mean +0.7%;
- vs mirror_heuristic: 6 wins, 4 losses, mean +0.0%.

## Analysis

**Where MIRROR doesn't win: pricing at budget 150.** At 150 requests, no strategy has learned how pricing computes `final_price`. `valid_typical` agreement is 0% for `mirror_ig`, 0% for boundary and 8% for `mirror_heuristic`. Most of the held-out set consists of valid orders, so all strategies are capped near 22%. Within that cap, MIRROR spent its budget on validation rules: 100% on both range families and on `type`, against boundary's 50%, 75% and 50%. It hadn't yet reached the `customer_tier` lookup (lookup accuracy 30% vs boundary's 70%). Boundary's round-robin over fields reaches the tier names from the generic vocabulary early, so it loses fewer held-out cases to lookup mismatches (0.7 per run, against 80.8 for MIRROR). The two effects cancel. The rule accuracy column shows MIRROR learned more at 150 (71.7% vs 51.7%). On pricing, the held-out set doesn't reward most of what it learned until the price computation is known.

**Budget 400.** `mirror_ig` stops on its own, at 251.8 (calculator) and 308.0 (pricing) requests on average, when nothing scores above ε. It confirms every behavior the evaluation scores, with no wrong rules. Boundary stops at 202.6 and 211.7 when its schedule is exhausted. It finds the validation edges: 100% edge coverage on calculator. But it never runs the experiments that pin down computation, so formula accuracy is 0% on calculator and `valid_typical` agreement is 1%. Random spends the whole budget and covers few edges: 15.0% and 28.1%.

**Pricing's 61.2% ceiling** is the coupon gap from Phase 5 and the `coupon` lookup. At 400, the remaining mismatches are almost all `output` (178.7 per run, the `applied_coupon` echo and coupon pricing) plus 12.0 `unexplained_rejection`. Rule accuracy is still 100% because coupon behaviors are scored as expected gaps, reported separately and outside the accuracy figure.

**The heuristic scorer is the weakest MIRROR variant and the slowest:** 150.5 s per calculator run at 400, versus 30.5 s for `mirror_ig`. It spends the whole budget re-probing behaviors whose hypotheses its ranking can't separate. With the same candidates and inference, it scores 23.8% (calculator) and 24.3% (pricing) at 400, versus `mirror_ig`'s 100.0% and 61.2%. That is the ablation result: the gain comes from scoring by information gain, not from MIRROR's candidate generators alone.

## Edge-case coverage

The fraction of ground-truth boundaries on a single request field with an observation within r on both sides (`evaluation/edge_coverage.py`). At 400: `mirror_ig` 100.0% (calculator) and 95.7% ± 13.6% (pricing), boundary 100.0% and 44.8%, random 15.0% and 28.1%, `mirror_heuristic` 0.0% on both. Pricing's tier breakpoints are where boundary falls behind. They change the price, not the status, and boundary only bisects on status changes. Pricing's minimum-order and discount-cap thresholds apply to computed prices and are not counted.

## Limitations of this benchmark

- Two synthetic targets that MIRROR's families were designed around (Phases 4a and 4b). This is not evidence about other APIs.
- The baselines are reasonable versions of their kind, not the strongest possible. Boundary bisects on status only. Random stays within nominal types, so it never sends null, booleans or arrays, and scores 0% on calculator `type`.
- 10 seeds per cell; the standard deviations above are across those seeds.
- No LLM runs (no key).
