# MIRROR on OpenFisca (a real rules engine)

[OpenFisca](https://openfisca.org) is open-source software for modelling tax and benefit
law. This example runs it **locally**, using its demo rule set
(`openfisca-country-template` 8.2.4 on `openfisca-core` 46.1.1), and points MIRROR at it.
It is the first target MIRROR was not designed around.

## Setup

```bash
cd examples/openfisca
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python openfisca-country-template "openfisca-core[web-api]" fastapi uvicorn httpx
.venv/bin/openfisca serve --country-package openfisca_country_template --bind 127.0.0.1:5011   # terminal 1
.venv/bin/uvicorn adapter:app --host 127.0.0.1 --port 9000                                     # terminal 2
```

Then run `make dashboard` from the repo root and start a run on the `openfisca` target.
The target is registered in `config/targets.json`, and its surface is
`surfaces/openfisca.json`.

### The adapter (`adapter.py`)

OpenFisca's `/calculate` endpoint takes nested JSON (entities → variables → periods).
MIRROR works with flat fields, so the adapter exposes
`POST /person {salary, age, pension}` for January 2024 and returns
`{income_tax, social_security_contribution, basic_income}`.

Fields that are absent are not forwarded, so OpenFisca's own defaults apply. Values are
passed through unchanged.

One deliberate change: **OpenFisca computes in 32-bit floats**. For example,
3333.33 × 15% comes back as `499.99954` instead of `499.9995`. The adapter therefore
rounds money to cents, half-up. MIRROR compares numbers exactly, so without this every
correct formula would be refuted by float noise.

## The answer key

MIRROR never sees this. It comes from the template's published rules
(`variables/*.py`, `parameters/*.yaml`) and from probing the API by hand.

| output | rule (January 2024) |
|---|---|
| `income_tax` | 15% × (salary + pension), rounded to cents |
| `social_security_contribution` | marginal scale on salary: 2% up to 6,000, 6% from 6,000 to 12,400, 12% above |
| `basic_income` | 600 if age ≥ 18, else 0 |

Input behaviour:

- **Missing fields.** No field is required. A missing or `null` salary or pension
  defaults to 0. A missing age means born 1970-01-01, so age 54.
- **Pension default.** If pension is not given, OpenFisca computes it as
  `age ≥ retirement age`, a *boolean*. So everyone of retirement age gets a "pension" of 1
  and pays 0.15 income tax on it. This is a quirk of the demo rules that MIRROR's
  experiments surfaced.
- **Accepted values.** Numeric strings and booleans are accepted as numbers. Other
  strings and objects get a 400 that echoes the value.
- **Arrays** cause a 500 (an internal error in OpenFisca).
- **`age` is a 32-bit integer.** Values above 2,147,483,647 get a 400 "too large for
  type 'integer'". Fractional ages are accepted.
- **No business validation.** For example, a negative salary gives a negative tax.

## Result (run `d01d1ee4`, `mirror_ig`, deterministic provider, seed 0, budget 500)

MIRROR stopped on its own after **185 requests** ("no experiment scores above epsilon").

### Learned correctly

- No field is required: missing fields are accepted. Confirmed for all three fields.
- Salary and pension have no range limit. Confirmed.
- The type rules: numbers, numeric strings, booleans and `null` are accepted, and other
  strings are rejected with the 400 error template.
- An error precedence order: salary, then age, then pension.

### Learned wrongly: the age limit

MIRROR **confirmed** `age ≤ 99999999999.98` and `age > −10¹¹`. The real limits are the
32-bit integer range (±2.1 × 10⁹). Its own observations should have caught this: age
`"2000000000.01"` was accepted and `"20000000000.01"` was rejected, which bracket the
true limit.

The cause is the range family's band model (`docs/experiment_selection.md`, "neutral
outcomes"). The family deliberately models only the *outermost* rejection band, so it
treats rejections closer in as possibly coming from another rule. That design fixed the
pricing minimum-order case. Here, where there is one rule, it confirms the wrong bound.
**This is the first time a MIRROR "confirmed" rule has been shown wrong against ground
truth.**

### Not learned (reported as unresolved, not guessed)

- **`income_tax`.** The formula library has `x + y`, `x · y` and so on over fields, but
  no *field × constant*. And `factor` needs another output's formula as its base.
  "15% of salary + pension" is outside the hypothesis space.
- **`social_security_contribution`.** A marginal (piecewise-linear) scale is not a
  family. `factor` models piecewise-*constant* multipliers.
- **`basic_income`.** A step function of age that sets the output (600 or 0) is not a
  family. `threshold` only covers rejections.
- **91 `threshold` behaviors**, one per distinct rejection message. OpenFisca echoes the
  sent value and reformats it (`"140061823206.00"` comes back as `'140061823206.0'`), so
  masking the value doesn't produce one stable error signature.

Because no output program was found, the replica leaves out all three output fields.
Validation agreement was **0/40** for every spec version. The spec says so, and the
replica never invents a value.

### Bug found and fixed

The first run crashed after 47 requests with
`TypeError: not a JSON value: _Missing`. The range and type families classified the
value of every *accepted* observation, including the "field left out" marker. In both
sample targets, leaving out a field was always rejected, so that path never ran.
OpenFisca accepts missing fields. The fix is in
`backend/mirror/hypotheses/families/validation.py` (`_kind`). The regression test
`test_numeric_families_survive_an_accepted_missing_field` fails without the fix.

## What this says about MIRROR

On the target it wasn't designed around, MIRROR got the **validation surface mostly
right**, **learned none of the computation**, and **confirmed one wrong rule**. Each gap
has a specific cause above, and each points to a concrete extension:

- a `k · Σ fields` formula template;
- marginal-scale and step-output families;
- value-echo-aware error signatures;
- revisiting the outer-band assumption when all rejections share one signature.
