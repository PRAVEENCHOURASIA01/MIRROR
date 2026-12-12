"""The MIRROR rule language: typed, JSON-serializable, executable.

One rule set describes one endpoint (:class:`EndpointRules`). The same models are used
by hypotheses (a candidate rule), the behavioral spec (a set of accepted rules), and
the replica (which evaluates the spec). Semantics live in ``mirror.rules.evaluator`` and
are documented there and in ``docs/rule_language.md``.

Serialization: use :func:`rule_to_json` / :func:`endpoint_to_json` (``mode="python"``
plus ``mirror.jsonutil``), which keeps every number an exact ``Decimal``. Pydantic's
own JSON mode would turn ``Decimal`` into strings inside ``Any``-typed template bodies.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from itertools import pairwise
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    TypeAdapter,
    model_validator,
)

from mirror.errors import RuleValidationError
from mirror.rules.kinds import JsonKind
from mirror.rules.numeric import RoundingMode


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ------------------------------------------------------------------------ expressions


class FieldRef(_Model):
    """An input field's value (after defaults; numbers and coerced strings as Decimal)."""

    kind: Literal["field"] = "field"
    name: str


class VarRef(_Model):
    """A computed variable (inputs are pre-loaded as variables of the same name)."""

    kind: Literal["var"] = "var"
    name: str


class Num(_Model):
    kind: Literal["num"] = "num"
    value: Decimal


class Lit(_Model):
    """A non-numeric literal. Numbers must use :class:`Num` so they stay Decimal."""

    kind: Literal["lit"] = "lit"
    value: StrictStr | StrictBool | None  # strict: 1 must not silently become True


class BinOp(_Model):
    kind: Literal["binop"] = "binop"
    op: Literal["add", "sub", "mul", "div", "mod"]
    left: Expr
    right: Expr


class Agg(_Model):
    kind: Literal["agg"] = "agg"
    fn: Literal["min", "max"]
    args: tuple[Expr, ...] = Field(min_length=1)


Expr = Annotated[FieldRef | VarRef | Num | Lit | BinOp | Agg, Field(discriminator="kind")]


# --------------------------------------------------------------------- error outputs


class ErrorTemplate(_Model):
    """An error response. Strings in ``body`` may contain ``${field}`` and ``${value}``.

    A string that is *exactly* ``${name}`` is replaced by the raw value (keeping its JSON
    type, e.g. ``null``); otherwise placeholders are substituted as text.
    """

    status: int = Field(ge=100, le=599)
    body: Any


class ResponseTemplate(_Model):
    """The success response. Placeholders ``${var}`` refer to computed variables."""

    status: int = Field(default=200, ge=100, le=599)
    body: Any


# --------------------------------------------------------------------------- branches


class ErrorBranch(_Model):
    kind: Literal["error"] = "error"
    error: ErrorTemplate


class AssignBranch(_Model):
    kind: Literal["assign"] = "assign"
    var: str
    expr: Expr


class PassBranch(_Model):
    kind: Literal["pass"] = "pass"


Branch = Annotated[ErrorBranch | AssignBranch | PassBranch, Field(discriminator="kind")]


# ------------------------------------------------------------------ validation rules


class RequiredField(_Model):
    """Field absent (after defaults) -> ``error``. ``null_is_missing``: null counts too."""

    kind: Literal["required"] = "required"
    field: str
    null_is_missing: bool = False
    error: ErrorTemplate


class TypeConstraint(_Model):
    """Present field whose JSON kind is not in ``accepted`` -> ``error``.

    Accepting ``numeric_string`` together with any numeric kind means numeric strings are
    *coerced* to numbers for computation.
    """

    kind: Literal["type"] = "type"
    field: str
    accepted: tuple[JsonKind, ...] = Field(min_length=1)
    error: ErrorTemplate


class NumericRange(_Model):
    kind: Literal["range"] = "range"
    field: str
    min: Decimal | None = None
    max: Decimal | None = None
    min_inclusive: bool = True
    max_inclusive: bool = True
    error: ErrorTemplate

    @model_validator(mode="after")
    def _bounds(self) -> NumericRange:
        if self.min is None and self.max is None:
            raise ValueError("NumericRange needs min or max")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("NumericRange min > max")
        return self


class Default(_Model):
    """Absent field (or null, if ``applies_to_null``) takes ``value`` before validation."""

    kind: Literal["default"] = "default"
    field: str
    value: Any
    applies_to_null: bool = False


class Precedence(_Model):
    """What the endpoint reports when several fields fail validation.

    ``combine="first"``: the error of the first failing field in ``order`` wins.
    ``combine="concat"``: every failing check (of every field) reports its own error,
    and the response is the first one's body with the list at ``list_path`` replaced by the
    concatenation of each error's list at that path, in ``order`` (or sorted by canonical
    JSON when ``sort_items``). APIs that list every violation (OpenAPI validators, policy
    engines) behave this way. A range is checked only on a real number: a value that
    fails its type check as a string never also fails its range. Unlisted fields come
    after listed ones, in order of first appearance in the rule set.
    """

    kind: Literal["precedence"] = "precedence"
    order: tuple[str, ...] = Field(min_length=1)
    combine: Literal["first", "concat"] = "first"
    list_path: tuple[str, ...] = ()
    sort_items: bool = False
    required_first: bool = False  # concat: every missing-field error before the others

    @model_validator(mode="after")
    def _unique(self) -> Precedence:
        if len(set(self.order)) != len(self.order):
            raise ValueError("Precedence order has duplicates")
        if self.combine == "concat" and not self.list_path:
            raise ValueError("combine='concat' needs a list_path")
        return self


class NoConstraint(_Model):
    """Explicitly "no rule of this family applies" (e.g. a field is optional, a range has no
    lower bound, a string field accepts any value). Evaluates as a no-op anywhere; it lets
    hypotheses and the spec state a negative finding instead of omitting it."""

    kind: Literal["none"] = "none"
    field: str
    family: str


# ----------------------------------------------------------------- computation rules


class Lookup(_Model):
    """Dispatch on a string field. Validation: if ``unknown`` is set, a string value not in
    ``table`` is an error. Computation: the matching entry's rule is executed."""

    kind: Literal["lookup"] = "lookup"
    field: str
    table: Mapping[str, Rule]
    case_insensitive: bool = False
    unknown: ErrorTemplate | None = None

    @model_validator(mode="after")
    def _keys(self) -> Lookup:
        if self.case_insensitive:
            upper = [k.upper() for k in self.table]
            if len(set(upper)) != len(upper):
                raise ValueError("case-insensitive Lookup has keys equal up to case")
        return self


class Threshold(_Model):
    """``subject <op> value`` selects ``then`` or ``otherwise``."""

    kind: Literal["threshold"] = "threshold"
    subject: Expr
    op: Literal["lt", "le", "gt", "ge", "eq", "ne"]
    value: Decimal
    then: Branch
    otherwise: Branch = PassBranch()


class TierBand(_Model):
    lower: Decimal
    lower_inclusive: bool = True
    value: Decimal


class Tiered(_Model):
    """Piecewise constant: ``output`` = value of the highest band whose lower bound the
    subject reaches. ``below`` is used under the first band (None -> evaluation error)."""

    kind: Literal["tiered"] = "tiered"
    subject: Expr
    output: str
    tiers: tuple[TierBand, ...] = Field(min_length=1)
    below: Decimal | None = None

    @model_validator(mode="after")
    def _ascending(self) -> Tiered:
        lowers = [t.lower for t in self.tiers]
        if any(b <= a for a, b in pairwise(lowers)):
            raise ValueError("Tiered bands must have strictly ascending lower bounds")
        return self


class Formula(_Model):
    kind: Literal["formula"] = "formula"
    output: str
    expr: Expr


class Clamp(_Model):
    kind: Literal["clamp"] = "clamp"
    output: str
    min: Expr | None = None
    max: Expr | None = None

    @model_validator(mode="after")
    def _some_bound(self) -> Clamp:
        if self.min is None and self.max is None:
            raise ValueError("Clamp needs min or max")
        return self


class Rounding(_Model):
    kind: Literal["rounding"] = "rounding"
    output: str
    mode: RoundingMode
    places: int = Field(ge=0, le=12)


class Conjunction(_Model):
    """Execute rules in order."""

    kind: Literal["all"] = "all"
    rules: tuple[Rule, ...] = Field(min_length=1)


Rule = Annotated[
    RequiredField
    | TypeConstraint
    | NumericRange
    | Default
    | Precedence
    | NoConstraint
    | Lookup
    | Threshold
    | Tiered
    | Formula
    | Clamp
    | Rounding
    | Conjunction,
    Field(discriminator="kind"),
]

VALIDATION_KINDS = frozenset({"required", "type", "range", "default", "precedence"})


class EndpointRules(_Model):
    method: str
    path: str
    rules: tuple[Rule, ...]
    response: ResponseTemplate
    non_object_error: ErrorTemplate | None = None
    invalid_json_error: ErrorTemplate | None = None

    @model_validator(mode="after")
    def _structure(self) -> EndpointRules:
        if sum(1 for r in self.rules if r.kind == "precedence") > 1:
            raise ValueError("at most one Precedence rule per endpoint")
        for rule in self.rules:
            for nested in _nested_rules(rule):
                if nested.kind in VALIDATION_KINDS:
                    raise ValueError(f"{nested.kind} rules are only allowed at top level")
                if isinstance(nested, Lookup) and nested.unknown is not None:
                    raise ValueError("only a top-level Lookup may define an unknown-value error")
        return self


def _nested_rules(rule: Any) -> list[Any]:
    """All rules strictly inside ``rule`` (Lookup entries, Conjunction members)."""
    children: list[Any] = []
    if isinstance(rule, Lookup):
        children = list(rule.table.values())
    elif isinstance(rule, Conjunction):
        children = list(rule.rules)
    out: list[Any] = []
    for child in children:
        out.append(child)
        out.extend(_nested_rules(child))
    return out


for _model in (BinOp, Agg, AssignBranch, Threshold, Tiered, Formula, Clamp, Lookup, Conjunction):
    _model.model_rebuild()
EndpointRules.model_rebuild()

_RULE_ADAPTER: TypeAdapter[Any] = TypeAdapter(Rule)


def rule_json_schema() -> dict[str, Any]:
    """JSON Schema of one rule (the discriminated union), e.g. for an LLM prompt."""
    return _RULE_ADAPTER.json_schema()


def parse_rule(data: Any) -> Any:
    """Validate untrusted rule JSON (e.g. from an LLM). Never repairs: raises instead."""
    try:
        return _RULE_ADAPTER.validate_python(data)
    except ValueError as exc:  # pydantic.ValidationError subclasses ValueError
        raise RuleValidationError(str(exc)) from exc


def rule_to_json(rule: Any) -> Any:
    return _RULE_ADAPTER.dump_python(rule, mode="python", exclude_none=False)


def parse_endpoint(data: Any) -> EndpointRules:
    try:
        return EndpointRules.model_validate(data)
    except ValueError as exc:
        raise RuleValidationError(str(exc)) from exc


def endpoint_to_json(endpoint: EndpointRules) -> Any:
    return endpoint.model_dump(mode="python")
