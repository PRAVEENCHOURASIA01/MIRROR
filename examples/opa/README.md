# MIRROR on Open Policy Agent (an insurance-quote policy)

[Open Policy Agent](https://www.openpolicyagent.org) (OPA) is an open-source policy engine
used for authorization and business rules. This example runs OPA 1.23.2 **locally**, with
an insurance-quote policy written in Rego (`policy.rego`). MIRROR sees only HTTP.

The policy was written before any MIRROR run, so it is the answer key below. MIRROR never
reads it.

## Setup

```bash
brew install opa                                                   # 1.23.2 was used
cd examples/opa && opa run --server --addr 127.0.0.1:8181 policy.rego          # terminal 1
cd ../.. && uv run uvicorn adapter:app --app-dir examples/opa --port 9100      # terminal 2
make mirror ARGS="doctor --url http://127.0.0.1:9100 --surface surfaces/opa_insurance.json"
make mirror ARGS="run --url http://127.0.0.1:9100 --surface surfaces/opa_insurance.json"
```

`adapter.py` only removes OPA's envelope: `POST /quote <body>` becomes
`POST /v1/data/insurance/quote {"input": <body>}`, and `{"result": q}` comes back as `q`.
The body is spliced in as text, so numbers are never re-encoded. With `DENY_STATUS=422`
it also answers a denied quote with status 422 (same body). Run 2 below uses that mode, on
port 9101.

## Answer key (`policy.rego`)

| rule | truth |
|---|---|
| age | a number, 18 ≤ age ≤ 75, required |
| coverage | a number, 10000 ≤ coverage ≤ 1000000, required |
| plan | one of basic / plus / premium (factors 1, 1.3, 1.75) |
| smoker | yes / no (factors 1.8, 1); optional, defaults to `no` |
| age factor | 1 below 30, 1.4 from 30 to 49, 2.1 from 50 |
| premium | round(coverage × 0.002 × plan × smoker × age factor) |
| accepted | `{"allow": true, "coverage", "plan", "premium"}` |
| denied | `{"allow": false, "reasons": [...]}`: **every** failed check, sorted alphabetically |

**A bug in the policy, found during this run:** a request without `plan` gets status 500
(`{"error":"undefined"}`) rather than a denial. In Rego, `not plan_factor[input.plan]`
does not fire when `input.plan` is undefined, so no reason is added, `allow` is true,
`premium` is undefined and so is the whole quote. It is a well-known Rego pitfall, and the
policy is kept as it was run. MIRROR recorded `required::plan` as *inferred* with no
supporting observation rather than confirming anything.

## Run 1: OPA as normally deployed (denials are 200)

Doctor (the new `error style` check did not exist yet at the time of this run):

```
[ok  ] local target, surface, seed example accepted, deterministic
[WARN] response fields: declared but absent: reasons
[WARN] replica sandbox: Docker is not running
```

Run `57db9be9…`: stopped by itself after 233 experiments ("no experiment scores above
epsilon"). Spec v5: 12 confirmed, 3 inferred, 13 unresolved. **Validation agreement 0/40.**

**Why it failed:** MIRROR reads any 2xx as "accepted". OPA answers 200 to an invalid
request too, with a body of a different shape. So:
- every type rule was "confirmed" as accepting every JSON kind;
- every range was confirmed as having no bound;
- the outputs (allow, premium, coverage, plan) were unresolved, because half the
  "accepted" responses do not have those keys.

The confirmations are true statements about HTTP status codes and useless about the
policy. That is the motivation for the doctor check added afterwards: it sends two
deliberately bad requests and warns when they get 2xx with a body of another shape:

```
[WARN] error style: invalid-looking requests got 2xx with a different body shape
       (no fields -> keys ['allow', 'reasons']; ... seed -> keys ['allow', 'coverage',
       'plan', 'premium']). This API seems to report errors inside 2xx responses. ...
       Put an adapter in front that maps the API's denial to an error status ...
```

## Run 2: denials mapped to 422 (`DENY_STATUS=422`)

Run `93c3c970…`: stopped by itself after 356 experiments. Spec v8: 13 confirmed, 2
inferred, 14 unresolved. **Validation agreement 11/40 (27.5%).** This number uses
MIRROR's own inputs, which overestimate; no independent held-out set exists for this
target.

| behavior | MIRROR | vs answer key |
|---|---|---|
| age range | confirmed 18 ≤ age ≤ 75 | correct |
| coverage range | confirmed 10000 ≤ coverage ≤ 1000000 | correct |
| age, coverage required | confirmed | correct |
| plan lookup | confirmed {basic, plus, premium} | correct |
| smoker lookup | confirmed {no, yes} | correct |
| smoker default | confirmed `"no"` when absent | correct |
| plan required | inferred, no support | the truth is a 500 (policy bug above) |
| type rules | unresolved | the truth is "JSON numbers only" (`is_number`); why every candidate was refuted was not investigated |
| output `allow` | confirmed `true` on accepted requests | correct |
| output `plan` | confirmed: echoes the plan field | correct |
| output `coverage` | confirmed `max(age, coverage)` | **equal on every valid input** (coverage ≥ 10000 > 75 ≥ age), but not the rule; the simplest candidate, `coverage`, was the right one |
| precedence | inferred order age, coverage, plan, smoker | **wrong model**: OPA reports all failed checks sorted by message, not the first one (fixed: see run 3) |
| output `reasons` | unresolved | a list of every failure is not in the hypothesis families |
| premium | unresolved | a product of four factors is outside the formula library (pairs of fields only) |
| thresholds | 6 unresolved signatures | not analysed |

### What `mirror explain` adds

`explain` does not confirm anything. It measures shapes from single-field experiments and
says which hypothesis family is missing:

```
premium vs age looks a step function (flat pieces with jumps): [18..19.99] slope 0;
  [19.99..35] slope 13.32445; [35..41] slope 0; [41..52] slope 31.818182; [52..75] slope 0
premium vs coverage looks piecewise-linear ...: [10000..10000.01] slope 0;
  [10000.01..1000000] slope 0.0028
```

- The step function is right: two jumps, one between 19.99 and 35 (the truth is 30) and
  one between 41 and 52 (the truth is 50). The experiments were not dense enough to place
  them exactly.
- The slope 0.0028 is right: at the seed (basic, non-smoker, age 35) the premium is
  coverage × 0.002 × 1 × 1 × 1.4.
- The flat first piece is rounding: two coverages 0.01 apart give the same rounded
  premium. That makes "piecewise-linear" a mislabel of a linear function with `round`.

## Summary

- On the validation side of a real policy engine, MIRROR recovered every range, lookup
  and default exactly, **once errors were visible as status codes**.
- It did not recover the premium formula, or the "all reasons" error model. Both are
  outside its hypothesis families, and it says so rather than guessing.
- The first run shows a silent failure mode: an API that answers 200 to everything gives
  confident and useless confirmations. `doctor` now detects it before a run.

## Run 3: after MIRROR learned "every violation in one list"

The precedence family now also proposes that the endpoint reports every failing check,
concatenating one list in the error body, in field order or sorted (see
`examples/prism/README.md`). Run `24de05d0…` (denials as 422, budget 500): 355
experiments, stopped by itself. Spec v8: 14 confirmed, 1 inferred, 12 unresolved.

- **Precedence is now confirmed as `reasons`, concatenated and sorted**: exactly what
  the policy's `sort(reasons)` does.
- Validation agreement 14/40 (was 11/40). The accepted cases still miss `premium`, and
  the type rules are still unresolved, so a request with `plan: {"a": 1}` is accepted by
  the replica and denied by OPA.
- 4 threshold signatures remain unresolved (was 6). Signatures are only set aside as
  combinations when the confirmed validation rules reject the request, and here the type
  rules are not confirmed.
