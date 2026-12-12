"""Evaluator for :class:`EndpointRules`. Pure: no I/O, no randomness, no mutation of input.

Evaluation of one request, in fixed phases:

1. **Body shape.** A non-object body returns ``non_object_error``.
2. **Defaults.** ``Default`` rules fill absent (or null, if configured) fields.
3. **Validation.** For each field, checks run in the fixed order
   required -> type -> range -> lookup-unknown, stopping at the field's first failure.
   If several fields fail, ``Precedence`` picks the winner (unlisted fields follow, in
   order of first appearance), or with ``combine="concat"`` merges the error lists of
   every failing check, of every field, into one response.
4. **Computation.** Inputs are loaded as variables (numbers and coerced numeric strings
   as ``Decimal``). Non-validation rules then run *in list order*: Lookup dispatch,
   Threshold, Tiered, Formula, Clamp, Rounding, Conjunction. A Threshold error branch
   halts with that error.
5. **Response.** ``response.body`` is rendered with the variables.

Ill-formed situations (unknown variable, arithmetic on a non-number, unguarded division
by zero) raise :class:`EvaluationError`; they are bugs in a rule set, not API behavior.
"""

from __future__ import annotations

import decimal
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from mirror.errors import EvaluationError
from mirror.jsonutil import JSON, canonical, dumps, loads
from mirror.rules.kinds import NUMERIC_KINDS, JsonKind, classify, numeric_value
from mirror.rules.model import (
    Agg,
    AssignBranch,
    BinOp,
    Clamp,
    Conjunction,
    Default,
    EndpointRules,
    ErrorBranch,
    ErrorTemplate,
    Expr,
    FieldRef,
    Formula,
    Lit,
    Lookup,
    NoConstraint,
    Num,
    NumericRange,
    PassBranch,
    Precedence,
    RequiredField,
    Rounding,
    Threshold,
    Tiered,
    TypeConstraint,
    VarRef,
)
from mirror.rules.numeric import CONTEXT, round_decimal

_MISSING = object()
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_.]*)\}")
_CHECK_ORDER = {"required": 0, "type": 1, "range": 2, "lookup": 3}


@dataclass(frozen=True)
class Outcome:
    status: int
    body: JSON
    trace: tuple[str, ...] = ()

    def key(self) -> tuple[int, str]:
        """Identity used to compare predictions with observations (trace excluded)."""
        return self.status, canonical(self.body)

    def to_json(self) -> dict[str, JSON]:
        return {"status": self.status, "body": self.body}


class _Halt(Exception):
    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome


# ------------------------------------------------------------------------ public API


def evaluate(endpoint: EndpointRules, payload: JSON) -> Outcome:
    trace: list[str] = []
    if not isinstance(payload, dict):
        if endpoint.non_object_error is None:
            raise EvaluationError("body is not an object and no non_object_error is defined")
        return _render_error(endpoint.non_object_error, None, payload, ("body:non_object",))

    inputs = _apply_defaults(endpoint, payload, trace)
    failure = _validate(endpoint, inputs, trace)
    if failure is not None:
        return failure

    variables = _load_inputs(endpoint, inputs)
    fields = dict(variables)
    try:
        for rule in endpoint.rules:
            if rule.kind not in ("required", "type", "range", "default", "precedence"):
                _execute(rule, fields, variables, trace)
    except _Halt as halt:
        return halt.outcome
    body = _render(endpoint.response.body, variables)
    return Outcome(endpoint.response.status, body, tuple(trace))


def evaluate_raw(endpoint: EndpointRules, raw: bytes) -> Outcome:
    try:
        payload = loads(raw)
    except ValueError:
        if endpoint.invalid_json_error is None:
            raise EvaluationError("invalid JSON and no invalid_json_error is defined") from None
        return _render_error(endpoint.invalid_json_error, None, None, ("body:invalid_json",))
    return evaluate(endpoint, payload)


# ----------------------------------------------------------------- defaults/validation


def _apply_defaults(
    endpoint: EndpointRules, payload: dict[str, Any], trace: list[str]
) -> dict[str, Any]:
    inputs = dict(payload)  # shallow copy: never mutate the caller's request
    for rule in endpoint.rules:
        if isinstance(rule, Default):
            current = inputs.get(rule.field, _MISSING)
            if current is _MISSING or (current is None and rule.applies_to_null):
                inputs[rule.field] = rule.value
                trace.append(f"default:{rule.field}")
    return inputs


def _field_order(endpoint: EndpointRules) -> list[str]:
    seen: list[str] = []
    for rule in endpoint.rules:
        if (
            isinstance(rule, (RequiredField, TypeConstraint, NumericRange, Lookup))
            and rule.field not in seen
        ):
            seen.append(rule.field)
    precedence = next((r for r in endpoint.rules if isinstance(r, Precedence)), None)
    if precedence is None:
        return seen
    listed = [f for f in precedence.order if f in seen]
    return listed + [f for f in seen if f not in listed]


def _check(rule: Any, inputs: dict[str, Any]) -> bool:
    """True if ``rule`` passes for ``inputs``."""
    value = inputs.get(rule.field, _MISSING)
    if isinstance(rule, RequiredField):
        return not (value is _MISSING or (value is None and rule.null_is_missing))
    if value is _MISSING:
        return True  # optional fields are only checked when present
    if isinstance(rule, TypeConstraint):
        return classify(value) in rule.accepted
    if isinstance(rule, NumericRange):
        number = numeric_value(value)
        if number is None:
            return True  # not a number: a TypeConstraint's job, not ours
        if rule.min is not None and (
            number < rule.min or (number == rule.min and not rule.min_inclusive)
        ):
            return False
        return not (
            rule.max is not None
            and (number > rule.max or (number == rule.max and not rule.max_inclusive))
        )
    if isinstance(rule, Lookup):
        if rule.unknown is None or not isinstance(value, str):
            return True
        return _lookup_entry(rule, value) is not None
    raise AssertionError(f"not a validation rule: {rule.kind}")


def _validate(endpoint: EndpointRules, inputs: dict[str, Any], trace: list[str]) -> Outcome | None:
    checks = [
        r
        for r in endpoint.rules
        if isinstance(r, (RequiredField, TypeConstraint, NumericRange))
        or (isinstance(r, Lookup) and r.unknown is not None)
    ]
    precedence = next((r for r in endpoint.rules if isinstance(r, Precedence)), None)
    concat = precedence is not None and precedence.combine == "concat"
    failures: list[Outcome] = []
    for field in _field_order(endpoint):
        mine = sorted((r for r in checks if r.field == field), key=lambda r: _CHECK_ORDER[r.kind])
        type_failed = False
        for rule in mine:
            if (
                isinstance(rule, NumericRange)
                and type_failed
                and classify(inputs.get(field)) not in NUMERIC_KINDS
            ):
                continue  # concat only: a mistyped string is not range-checked as well
            if not _check(rule, inputs):
                type_failed = type_failed or isinstance(rule, TypeConstraint)
                error = rule.unknown if isinstance(rule, Lookup) else rule.error
                assert error is not None
                tag = f"validation:{field}:{rule.kind}"
                failures.append(_render_error(error, field, inputs.get(field), (*trace, tag)))
                if not concat:
                    break  # a field reports its first failing check only
        if failures and not concat:
            return failures[0]
    if not failures:
        return None
    assert precedence is not None
    if precedence.required_first:  # stable: field order is kept within each group
        failures.sort(key=lambda o: not any(t.endswith(":required") for t in o.trace))
    return _combine(failures, precedence)


def _combine(failures: list[Outcome], precedence: Precedence) -> Outcome:
    """Merge several fields' errors (``combine="concat"``). If the errors do not share a
    status and a list at ``list_path``, the first one is returned unchanged."""
    first = failures[0]
    if len(failures) == 1:
        return first
    items: list[Any] = []
    for out in failures:
        part = _at(out.body, precedence.list_path)
        if out.status != first.status or not isinstance(part, list):
            return first
        items.extend(part)
    if precedence.sort_items:
        items.sort(key=canonical)
    trace = tuple(t for t in first.trace if not t.startswith("validation:")) + tuple(
        t for out in failures for t in out.trace if t.startswith("validation:")
    )
    return Outcome(first.status, _replace(first.body, precedence.list_path, items), trace)


def _at(body: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(body, dict) or key not in body:
            return None
        body = body[key]
    return body


def _replace(body: Any, path: tuple[str, ...], value: Any) -> Any:
    if not path:
        return value
    assert isinstance(body, dict)
    return {**body, path[0]: _replace(body[path[0]], path[1:], value)}


def _coerces(endpoint: EndpointRules, field: str) -> bool:
    for rule in endpoint.rules:
        if isinstance(rule, TypeConstraint) and rule.field == field:
            accepted = set(rule.accepted)
            return JsonKind.NUMERIC_STRING in accepted and bool(accepted & NUMERIC_KINDS)
    return False


def _load_inputs(endpoint: EndpointRules, inputs: dict[str, Any]) -> dict[str, Any]:
    loaded: dict[str, Any] = {}
    for name, value in inputs.items():
        kind = classify(value)
        if kind in NUMERIC_KINDS or (kind is JsonKind.NUMERIC_STRING and _coerces(endpoint, name)):
            loaded[name] = numeric_value(value)
        else:
            loaded[name] = value
    return loaded


# ----------------------------------------------------------------------- computation


def _lookup_entry(rule: Lookup, value: str) -> Any:
    if not rule.case_insensitive:
        return rule.table.get(value)
    wanted = value.upper()
    return next((entry for key, entry in rule.table.items() if key.upper() == wanted), None)


def _number(value: Any, what: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    raise EvaluationError(f"{what} is not a number: {value!r}")


def _compare(op: str, a: Decimal, b: Decimal) -> bool:
    return {
        "lt": a < b,
        "le": a <= b,
        "gt": a > b,
        "ge": a >= b,
        "eq": a == b,
        "ne": a != b,
    }[op]


def eval_expr(expr: Expr, fields: dict[str, Any], variables: dict[str, Any]) -> Any:
    if isinstance(expr, Num):
        return expr.value
    if isinstance(expr, Lit):
        return expr.value
    if isinstance(expr, FieldRef):
        if expr.name not in fields:
            raise EvaluationError(f"field {expr.name!r} is absent")
        return fields[expr.name]
    if isinstance(expr, VarRef):
        if expr.name not in variables:
            raise EvaluationError(f"variable {expr.name!r} is not set")
        return variables[expr.name]
    if isinstance(expr, BinOp):
        a = _number(eval_expr(expr.left, fields, variables), "left operand")
        b = _number(eval_expr(expr.right, fields, variables), "right operand")
        try:
            if expr.op == "add":
                return CONTEXT.add(a, b)
            if expr.op == "sub":
                return CONTEXT.subtract(a, b)
            if expr.op == "mul":
                return CONTEXT.multiply(a, b)
            if expr.op == "div":
                return CONTEXT.divide(a, b)
            return CONTEXT.remainder(a, b)  # mod: sign follows the dividend
        except decimal.DecimalException as exc:
            raise EvaluationError(f"{expr.op}({a}, {b}) failed: {type(exc).__name__}") from exc
    if isinstance(expr, Agg):
        values = [_number(eval_expr(arg, fields, variables), expr.fn) for arg in expr.args]
        return min(values) if expr.fn == "min" else max(values)
    raise AssertionError(f"unknown expression {expr!r}")


def _run_branch(
    branch: Any, fields: dict[str, Any], variables: dict[str, Any], trace: list[str]
) -> None:
    if isinstance(branch, PassBranch):
        return
    if isinstance(branch, AssignBranch):
        variables[branch.var] = eval_expr(branch.expr, fields, variables)
        return
    if isinstance(branch, ErrorBranch):
        raise _Halt(_render_error(branch.error, None, None, tuple(trace)))
    raise AssertionError(f"unknown branch {branch!r}")


def _execute(
    rule: Any, fields: dict[str, Any], variables: dict[str, Any], trace: list[str]
) -> None:
    if isinstance(rule, Lookup):
        value = fields.get(rule.field)
        if isinstance(value, str):
            entry = _lookup_entry(rule, value)
            if entry is not None:
                trace.append(f"lookup:{rule.field}={value}")
                _execute(entry, fields, variables, trace)
    elif isinstance(rule, Threshold):
        subject = _number(eval_expr(rule.subject, fields, variables), "threshold subject")
        taken = _compare(rule.op, subject, rule.value)
        trace.append(f"threshold:{rule.op}:{rule.value}:{'then' if taken else 'otherwise'}")
        _run_branch(rule.then if taken else rule.otherwise, fields, variables, trace)
    elif isinstance(rule, Tiered):
        subject = _number(eval_expr(rule.subject, fields, variables), "tier subject")
        chosen = rule.below
        for band in rule.tiers:
            if subject > band.lower or (subject == band.lower and band.lower_inclusive):
                chosen = band.value
        if chosen is None:
            raise EvaluationError(f"{subject} is below every tier and no 'below' value is set")
        variables[rule.output] = chosen
        trace.append(f"tiered:{rule.output}")
    elif isinstance(rule, Formula):
        variables[rule.output] = eval_expr(rule.expr, fields, variables)
        trace.append(f"formula:{rule.output}")
    elif isinstance(rule, Clamp):
        current = variables.get(rule.output, _MISSING)
        if current is _MISSING:
            raise EvaluationError(f"clamp of unset variable {rule.output!r}")
        if current is not None:
            value = _number(current, f"clamp target {rule.output}")
            if rule.min is not None:
                value = max(value, _number(eval_expr(rule.min, fields, variables), "clamp min"))
            if rule.max is not None:
                value = min(value, _number(eval_expr(rule.max, fields, variables), "clamp max"))
            variables[rule.output] = value
        trace.append(f"clamp:{rule.output}")
    elif isinstance(rule, Rounding):
        current = variables.get(rule.output, _MISSING)
        if current is _MISSING:
            raise EvaluationError(f"rounding of unset variable {rule.output!r}")
        if current is not None:
            variables[rule.output] = round_decimal(
                _number(current, f"rounding target {rule.output}"), rule.places, rule.mode
            )
        trace.append(f"rounding:{rule.output}")
    elif isinstance(rule, Conjunction):
        for member in rule.rules:
            _execute(member, fields, variables, trace)
    elif isinstance(rule, NoConstraint):
        pass
    else:
        raise AssertionError(f"rule kind {rule.kind} is not executable")


# ------------------------------------------------------------------------- rendering


def _render(template: JSON, context: dict[str, Any]) -> JSON:
    if isinstance(template, dict):
        return {k: _render(v, context) for k, v in template.items()}
    if isinstance(template, list):
        return [_render(v, context) for v in template]
    if not isinstance(template, str):
        return template
    whole = _PLACEHOLDER.fullmatch(template)
    if whole:
        return _lookup_placeholder(whole.group(1), context)

    def _text(match: re.Match[str]) -> str:
        value = _lookup_placeholder(match.group(1), context)
        return value if isinstance(value, str) else dumps(value)

    return _PLACEHOLDER.sub(_text, template)


def _lookup_placeholder(name: str, context: dict[str, Any]) -> Any:
    if name not in context:
        raise EvaluationError(f"template placeholder ${{{name}}} is not set")
    return context[name]


def _render_error(
    error: ErrorTemplate, field: str | None, value: Any, trace: tuple[str, ...]
) -> Outcome:
    context = {"field": field, "value": None if value is _MISSING else value}
    return Outcome(error.status, _render(error.body, context), trace)
