# MIRROR on Prism (an OpenAPI mock server)

[Prism](https://github.com/stoplightio/prism) (`@stoplight/prism-cli` 5.16.0) serves an
API from its OpenAPI document. It rejects requests that break the schema, and answers
valid ones with the document's example. Teams use it to build against an API before it
exists.

It is the first target MIRROR talks to **directly**: no adapter. The schema
(`insurance.yaml`) is the answer key, and MIRROR never reads it. It has the same request
rules as the [OPA example](../opa/README.md), with two deliberate differences: `age` must
be an integer, and `term_years` adds an exclusive lower bound.

## Setup

```bash
cd examples/prism && npx -y @stoplight/prism-cli@5.16.0 mock -h 127.0.0.1 -p 4010 insurance.yaml
```

```bash
make mirror ARGS="--db demo_output/prism.db run --target prism_insurance --budget 500"
```

```bash
make mirror ARGS="--db demo_output/prism.db explain <run-id>"
```

The target is registered in `config/targets.json`, and its surface is
`surfaces/prism_insurance.json`.

## Answer key

From the schema, then checked by hand against the running server with curl:

| field | truth |
|---|---|
| age | required; integer: `35` and `35.0` pass, `35.5`, `"35"`, `null`, `true` fail; 18 ≤ age ≤ 75 |
| coverage | required; number (numeric strings fail); 10000 ≤ coverage ≤ 1000000 |
| plan | required; one of `basic`, `plus`, `premium` (case-sensitive) |
| smoker | optional; `yes` or `no`; `null` fails |
| term_years | optional; integer; 0 < term_years ≤ 40 |
| valid request | 200, always `{"quote_id": "Q-1001", "premium": 700, "currency": "EUR"}` |
| invalid request | 422 problem+json whose `validation` array lists **every** violation, in schema order whatever the order of the request's keys. A wrong type on an enum field gives two violations (type and enum). |
| extra fields | accepted |

## The run

```
doctor: http://127.0.0.1:4010
  [ok  ] local target, surface, seed example accepted
  [ok  ] deterministic: 3 identical requests, identical responses
  [ok  ] error style: no fields: 422; every field an object: 422
  [ok  ] response fields: match the surface
  [WARN] replica sandbox: Docker is not running
```

Run `8f1858f5…` stopped by itself after 424 experiments ("no experiment scores above
epsilon"). Spec v9: 20 confirmed, 1 inferred, 14 unresolved. **Validation agreement
12/40**, on MIRROR's own inputs. There is no independent held-out set for this target.

| behavior | MIRROR | vs answer key |
|---|---|---|
| age, coverage, plan required | confirmed | correct |
| smoker, term_years optional | confirmed | correct |
| age, term_years type | confirmed `integer`, `integral_decimal` | correct: JSON Schema's integer means "no fractional part" |
| coverage type | confirmed `integer`, `integral_decimal`, `fractional_decimal` | correct |
| plan, smoker type | confirmed `string`, `numeric_string` | correct: a numeric string is a string, and the enum then rejects it |
| age range | confirmed 18 ≤ age ≤ 75 | correct |
| coverage range | confirmed 10000 ≤ coverage ≤ 1000000 | correct |
| term_years range | confirmed 0 < term_years ≤ 40 | correct, including the exclusive bound |
| plan values | confirmed {basic, plus, premium} | correct |
| smoker values | confirmed {no, yes} | correct |
| quote_id, currency | confirmed constants `Q-1001`, `EUR` | correct |
| smoker default | unresolved | see "MIRROR gaps" (3) |
| premium | unresolved | see "MIRROR gaps" (1); fixed, see "Run 2" |
| precedence | inferred order age, coverage, plan, smoker, term_years | right order, wrong model: Prism reports every violation, not the first (fixed: see run 3) |
| 10 threshold behaviors | unresolved | each is a pair of type errors on two fields, identified by signature: accumulated validation errors, not thresholds |

**Every constraint in the schema was recovered exactly.** That includes the integer
semantics and the exclusive bound, which no earlier target tested. On OPA, with the same
rules, the type rules stayed unresolved. Prism gives every violation its own message;
whether that is the reason was not checked.

### Where the 28 validation mismatches come from

| validation case | count | result |
|---|---|---|
| rejected, one violation | 12 | all match |
| accepted | 6 | all mismatch, only because the replica leaves out `premium` |
| rejected, 2 to 5 violations | 22 | all mismatch: the replica reports only the first violation |

## MIRROR gaps this run exposed

1. **Constant numeric outputs (fixed after this run).** `premium` is 700 on every accepted request, and
   `explain` says so ("premium does not change when age alone changes", and the same for
   coverage and term_years). But no hypothesis was proposed for it. The `output` family
   proposes constants only for non-numeric values, and the `formula` library for numbers
   has fields and pairs of fields, but no constant. So the replica omits `premium` from
   every successful answer.
2. **Error bodies that list every violation (fixed after run 2).** MIRROR's error model is "the first failing
   check wins" (precedence). Prism, like OPA's `reasons`, reports all of them. The
   combinations also show up as unexplained error signatures, which MIRROR then treats
   as possible business thresholds.
3. **Fields with no effect.** The default family asks "does an absent field behave like
   value v, and only v?". Here smoker changes nothing, so an absent smoker behaves like
   both `yes` and `no`, and every candidate was rightly contradicted. MIRROR reports this
   as unresolved rather than confirming a default; it has no hypothesis for "no effect".
   On OPA, where smoker changes the premium, it confirmed the default `no`.

None of these made MIRROR confirm something false. They left behaviors unresolved, and
`explain` points at (1).

## Run 2: after fixing gap 1

The `formula` family now also proposes a constant for a numeric key, but only while every
accepted response agrees on one value; a key that varies refutes it at once. A
regression test covers it (`test_a_constant_numeric_output_is_proposed_and_survives`).

Run `40249a1d…`: 424 experiments, stopped by itself. Spec v9: 21 confirmed, 1 inferred,
11 unresolved. `premium` is now confirmed as the constant 700, and **validation agreement
is 18/40**: all 6 accepted cases and all 12 single-violation rejections match. The 22
remaining mismatches are all multi-violation rejections (gap 2).

The fix left the acceptance demo unchanged: calculator 500/500 and pricing 305/500
held-out, in the same 280 and 354 experiments as before.

## Run 3: after fixing gap 2

Three changes, each found by comparing this run's mismatches with Prism's answers:

- **The rule language:** `Precedence` gained `combine="concat"`. Every failing check of
  every field reports its error, and the list at `list_path` (here `validation`) is the
  concatenation, in field order or sorted (`sort_items`), optionally with missing-field
  errors first (`required_first`). A string that fails its type check is not also
  range-checked.
- **Hypotheses:** the precedence family proposes these models for each list path that
  every witness error carries. Experiments now also pair a missing required field with
  another field's invalid value, which is what separates "missing first" from field
  order. Every precedence model now claims whatever error comes back, so a combined error
  refutes "first wins" instead of being ignored.
- **Thresholds:** a signature is no longer treated as a possible business threshold when
  the confirmed validation rules already reject every request that produced it.

Run `9db0cd98…`: 422 experiments, stopped by itself. Spec v9: 22 confirmed, 1
unresolved (`default::smoker`, gap 3). Precedence is confirmed as concat on
`validation`, field order, missing fields first. The 10 threshold behaviors are gone.
**Validation agreement 40/40.**

### Independent held-out

`examples/heldout.py` sends 500 requests to Prism and to the spec's rules and compares
status and body exactly. The requests are generated from the answer key with a fixed
seed (each field valid, a boundary, invalid, or absent), not from anything MIRROR chose:

```bash
make mirror ARGS="--db demo_output/prism.db spec <run-id> --out /tmp/prism_spec.json"
```

```bash
PYTHONPATH=backend:. uv run python examples/heldout.py insurance --url http://127.0.0.1:4010 --spec /tmp/prism_spec.json
```

| spec | held-out agreement (seed 0) |
|---|---|
| run 2 (constants fixed, first-error model) | 271/500 |
| run 3 (every violation listed) | **500/500** |

That is complete agreement on this test set only. It is not a claim that the replica
matches Prism on every input.
