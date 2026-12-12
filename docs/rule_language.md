# Rule language

Code: `backend/mirror/rules/` (`model.py` = syntax, `evaluator.py` = semantics, `kinds.py` = JSON kinds).
One `EndpointRules` describes one endpoint. It is used by hypotheses, the spec and the replica.

## Values
- All numbers are `Decimal` (or `int` for JSON integers); floats never appear.
- `Num` is a numeric literal; `Lit` is a *strict* string/bool/null literal (`Lit(1)` is rejected rather than coerced to `True`).
- Serialize with `rule_to_json` / `endpoint_to_json` + `mirror.jsonutil.dumps`, so numbers keep their exact text (`0.10` stays `0.10`).

## JSON kinds (a partition)
`null, bool, integer, integral_decimal (3.0), fractional_decimal (2.5), numeric_string ("12"), string, array, object`.
Every JSON value has exactly one kind, so "which types does a field accept?" is a finite hypothesis space.

## Evaluation phases
1. Non-object body → `non_object_error`. Invalid JSON (`evaluate_raw`) → `invalid_json_error`.
2. `Default` fills absent fields (and null ones if `applies_to_null`).
3. Validation. Per field, checks run in the order **required → type → range → lookup-unknown**, and the first failure is that field's error. `Precedence` orders fields; unlisted fields come after, in order of first appearance. With `combine="concat"` every failing check of every field reports, and the response is the first error's body with the list at `list_path` replaced by all their lists concatenated (in field order, or sorted with `sort_items`; missing-field errors first with `required_first`). A string that fails its type check is then not also range-checked. Errors that do not share a status and that list fall back to the first one.
4. Computation. Inputs become variables, with numbers as `Decimal`. A numeric string is coerced only if the field's `TypeConstraint` accepts `numeric_string` *and* a numeric kind. Then non-validation rules run **in list order**. A `Threshold` error branch halts with that error.
5. `response.body` is rendered. A string that is exactly `${name}` becomes the raw value, keeping its type; other occurrences are substituted as text.

## Rules
| rule | role |
|---|---|
| `RequiredField`, `TypeConstraint`, `NumericRange`, `Default`, `Precedence` | validation; top level only |
| `NoConstraint(field, family)` | the explicit "no rule" answer for one behavior (e.g. *optional*, *no lower bound*, *any string*); a no-op when evaluated. It lets "nothing here" compete as a hypothesis and be confirmed like any other |
| `Lookup(field, table, case_insensitive, unknown?)` | validates (if `unknown` is set) and dispatches to a rule per value |
| `Threshold(subject, op, value, then, otherwise)` | branches: `error` / `assign` / `pass` |
| `Tiered(subject, output, tiers, below?)` | piecewise constant; highest band reached wins |
| `Formula(output, expr)` | assigns an arithmetic expression |
| `Clamp(output, min?, max?)` | bounds a variable (bounds are expressions) |
| `Rounding(output, mode, places)` | `half_up`, `half_even`, `floor`, `ceil`, `truncate`; `null` passes through |
| `Conjunction(rules)` | sequence |

Expressions: `FieldRef`, `VarRef`, `Num`, `Lit`, `BinOp(add|sub|mul|div|mod)`, `Agg(min|max)`. `mod` follows the sign of the dividend.

## Errors
- `RuleValidationError`: structurally invalid rules, e.g. LLM output. These are rejected and never repaired.
- `EvaluationError`: a well-formed rule set that can't evaluate an input (unset variable, unguarded divide-by-zero, arithmetic on a string). This is a bug in the *rule set*. The replica will report it as a 500, and the difftest will categorize it as `replica_error`.

## Known limits (by design, for the MVP)
- Within a field, check order is fixed (required → type → range → lookup). An API that checks range before type can't be expressed.
- `Lookup` tables are finite. A pattern such as `SAVE<n>` is expressed by listing its values, so the target's regex quirks (`SAVE05`, non-ASCII digits) aren't covered. See `evaluation/translate.py::KNOWN_GAPS`.
- No string transforms (upper-casing, concatenation) beyond `${}` templating.
- Precedence is per field, not per check kind.

## Expressiveness evidence
`evaluation/tests/test_translate.py` translates each target's ground truth into this language. It then checks exact agreement with the real target on 400 held-out cases × 25 seeds × 2 targets. A mutation check (a wrong rounding mode) confirms the comparison can actually fail.
