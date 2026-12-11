"""Spec builder and replica app (in-process; no target)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from mirror.jsonutil import dumps, loads
from mirror.replica.app import ERROR_HEADER, TRACE_HEADER, create_app
from mirror.rules import (
    BinOp,
    Conjunction,
    ErrorTemplate,
    FieldRef,
    Formula,
    Lookup,
    NoConstraint,
    NumericRange,
    RequiredField,
    Rounding,
    RoundingMode,
    TypeConstraint,
    parse_endpoint,
    rule_to_json,
)
from mirror.spec import build_spec
from mirror.surface import load_surface

REPO = Path(__file__).resolve().parents[2]
CALC = load_surface(REPO / "surfaces" / "calculator.json").endpoints[0]
EP = CALC.endpoint_id
ERR = ErrorTemplate(status=422, body={"error": "${field}"})


@dataclass(frozen=True)
class B:  # the fields of a driver BehaviorReport the builder reads
    key: str
    family: str
    field: str | None
    status: str
    rule: Any
    note: str = ""
    context: tuple[tuple[str, Any], ...] = ()


def _formula(op: str) -> Any:
    expr = BinOp(op=op, left=FieldRef(name="a"), right=FieldRef(name="b"))  # type: ignore[arg-type]
    return rule_to_json(
        Conjunction(
            rules=(
                Formula(output="result", expr=expr),
                Rounding(output="result", mode=RoundingMode.HALF_UP, places=2),
            )
        )
    )


def _report() -> list[B]:
    numbers = ["integer", "integral_decimal", "fractional_decimal"]
    out = [
        B(f"{EP}::required::a", "required", "a", "confirmed",
          rule_to_json(RequiredField(field="a", error=ERR))),
        B(f"{EP}::type::a", "type", "a", "confirmed",
          rule_to_json(TypeConstraint(field="a", accepted=numbers, error=ERR))),  # type: ignore[arg-type]
        B(f"{EP}::range_max::a", "range_max", "a", "inferred",
          rule_to_json(NumericRange(field="a", max=Decimal(100), error=ERR))),
        B(f"{EP}::required::b", "required", "b", "confirmed",
          rule_to_json(RequiredField(field="b", error=ERR))),
        B(f"{EP}::range_min::b", "range_min", "b", "confirmed",
          rule_to_json(NoConstraint(field="b", family="range_min"))),
        B(f"{EP}::lookup::op", "lookup", "op", "confirmed",
          rule_to_json(Lookup(field="op", table={"add": NoConstraint(field="-", family="x"),
                                                  "mul": NoConstraint(field="-", family="x")},
                              unknown=ERR))),
        B(f"{EP}::precedence::*", "precedence", None, "unresolved", None, "no witnesses"),
        B(f"{EP}::output::op", "output", "op", "confirmed",
          rule_to_json(Conjunction(rules=(Formula(output="op", expr=FieldRef(name="op")),)))),
        B(f"{EP}::formula::result@op=add", "formula", "result", "confirmed", _formula("add"),
          context=(("op", "add"),)),
        B(f"{EP}::formula::result@op=mul", "formula", "result", "unresolved", None,
          "every proposed hypothesis was refuted", context=(("op", "mul"),)),
    ]  # fmt: skip
    return out


def test_spec_assembles_one_executable_rule_set_with_provenance() -> None:
    spec = build_spec("calculator", "run1", CALC, _report())
    (ep,) = spec.endpoints
    executable = parse_endpoint(ep.executable)
    kinds = [r.kind for r in executable.rules]
    # validation in field order, no NoConstraint, then the per-op formulas as one Lookup
    assert kinds == ["required", "type", "range", "required", "lookup", "all", "lookup"]
    dispatch = executable.rules[-1]
    assert isinstance(dispatch, Lookup) and set(dispatch.table) == {"add"}
    assert executable.response.body == {"op": "${op}", "result": "${result}"}
    labels = {r.behavior_key.split("::", 1)[1]: r.label for r in ep.rules}
    assert labels["range_max::a"] == "inferred" and labels["required::a"] == "confirmed"
    assert labels["range_min::b"] == "confirmed"  # recorded, though not executable
    unresolved = {u.behavior_key.split("::", 1)[1] for u in spec.unresolved}
    assert unresolved == {"precedence::*", "formula::result@op=mul"}
    assert any("precedence unknown" in n for n in spec.notes)
    assert ep.outputs == {"op": "output", "result": "formula"}


def _client() -> TestClient:
    spec = build_spec("calculator", "run1", CALC, _report())
    return TestClient(create_app(loads(dumps(spec.model_dump(mode="python")))))


def _post(client: TestClient, body: Any) -> Any:
    return client.post("/calculate", content=dumps(body).encode())


def test_replica_serves_the_spec_with_a_trace() -> None:
    client = _client()
    ok = _post(client, {"a": Decimal("1.005"), "b": 2, "op": "add"})
    assert ok.status_code == 200 and loads(ok.content) == {"op": "add", "result": Decimal("3.01")}
    assert "formula:result" in loads(ok.headers[TRACE_HEADER])
    bad = _post(client, {"a": 101, "b": 2, "op": "add"})
    assert bad.status_code == 422 and loads(bad.content) == {"error": "a"}
    assert loads(bad.headers[TRACE_HEADER])[-1] == "validation:a:range"


def test_replica_says_so_when_the_spec_cannot_answer() -> None:
    client = _client()
    # op=mul was never resolved: no program sets "result" for it.
    unknown = _post(client, {"a": 1, "b": 2, "op": "mul"})
    assert unknown.status_code == 500 and unknown.headers[ERROR_HEADER] == "1"
    assert loads(unknown.content)["error"]["code"] == "replica_error"
    # A non-object body: discovery never learned that error either.
    assert _post(client, [1, 2]).status_code == 500
    assert client.get("/__mirror/health").status_code == 200
