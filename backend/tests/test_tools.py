"""Operator tools: doctor, explain's shape hints, HAR import, CLI and MCP server."""

from __future__ import annotations

import asyncio
import itertools
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from mirror.client import BlackBoxClient, Redactor
from mirror.config import Settings
from mirror.surface import load_surface
from mirror.tools.cli import main
from mirror.tools.doctor import diagnose
from mirror.tools.explain import _segments
from mirror.tools.har import import_har, write_surface

REPO = Path(__file__).resolve().parents[2]
SURFACE = REPO / "surfaces" / "pricing.json"
SETTINGS = Settings(_env_file=None)  # type: ignore[call-arg]
REDACTOR = Redactor(SETTINGS.redact_headers, SETTINGS.redact_key_substrings)
URL = "http://127.0.0.1:9"


def _client(handler: Any) -> BlackBoxClient:
    return BlackBoxClient(URL, REDACTOR, transport=httpx.MockTransport(handler))


def _statuses(report: Any) -> dict[str, str]:
    return {c.name: c.status for c in report.checks}


def test_doctor_passes_a_deterministic_target() -> None:
    body = {"subtotal": 60, "final_price": 54, "customer_tier": "a", "applied_coupon": None}
    client = _client(lambda r: httpx.Response(200, json=body))
    report = diagnose(URL, SURFACE, SETTINGS, client=client, docker_check=lambda: False)
    s = _statuses(report)
    assert report.ok
    assert s["deterministic"] == "ok" and s["response fields"] == "ok"
    assert s["replica sandbox"] == "warn"


def test_doctor_fails_a_target_that_varies() -> None:
    counter = itertools.count()
    client = _client(lambda r: httpx.Response(200, json={"request_id": next(counter)}))
    report = diagnose(URL, SURFACE, SETTINGS, client=client, docker_check=lambda: True)
    s = _statuses(report)
    assert not report.ok and s["deterministic"] == "fail"
    assert s["response fields"] == "warn"  # request_id undeclared, the rest absent


def test_doctor_fails_a_rejected_seed_and_a_remote_url() -> None:
    client = _client(lambda r: httpx.Response(422, json={"error": "no"}))
    report = diagnose(URL, SURFACE, SETTINGS, client=client, docker_check=lambda: True)
    assert _statuses(report)["seed example accepted"] == "fail" and not report.ok
    remote = diagnose("https://api.example.com", SURFACE, SETTINGS)
    assert [c.status for c in remote.checks] == ["fail"]  # nothing is sent


def test_doctor_reports_an_unreachable_target() -> None:
    def refuse(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=r)

    report = diagnose(URL, SURFACE, SETTINGS, client=_client(refuse), docker_check=lambda: True)
    assert _statuses(report)["reachable"] == "fail"


def _pts(pairs: list[tuple[str, str]]) -> dict[Decimal, Decimal]:
    return {Decimal(x): Decimal(y) for x, y in pairs}


def test_shape_hints_name_linear_step_and_marginal_shapes() -> None:
    linear = _segments("salary", "tax", _pts([("0", "0"), ("100", "15"), ("2500", "375"),
                                               ("3333.33", "500.00")]))  # fmt: skip
    assert linear and "linear in salary" in linear and "0.15 * salary + 0" in linear

    step = _segments("age", "basic", _pts([("1", "0"), ("10", "0"), ("17", "0"), ("18", "600"),
                                            ("40", "600"), ("90", "600")]))  # fmt: skip
    assert step and "step function" in step

    # 2% to 6000, 6% to 12400, 12% above (OpenFisca's template scale)
    def ssc(x: int) -> Decimal:
        d = Decimal(x)
        lo, mid, hi = Decimal(6000), Decimal(12400), Decimal(0)
        band1 = min(d, lo) * Decimal("0.02")
        band2 = max(min(d, mid) - lo, hi) * Decimal("0.06")
        band3 = max(d - mid, hi) * Decimal("0.12")
        return band1 + band2 + band3

    xs = [0, 1000, 3000, 6000, 8000, 10000, 12400, 15000, 20000]
    marginal = _segments("salary", "ssc", {Decimal(x): ssc(x) for x in xs})
    assert marginal and "piecewise-linear" in marginal
    assert "slope 0.02" in marginal and "slope 0.06" in marginal and "slope 0.12" in marginal

    assert _segments("a", "b", _pts([("1", "1"), ("2", "2")])) is None  # too few points


def _har(entries: list[dict[str, Any]]) -> dict[str, Any]:
    return {"log": {"version": "1.2", "entries": entries}}


def _entry(method: str, url: str, body: Any, status: int, answer: Any) -> dict[str, Any]:
    return {
        "request": {
            "method": method,
            "url": url,
            "headers": [{"name": "Authorization", "value": "Bearer s3cret"}],
            "postData": {"mimeType": "application/json", "text": json.dumps(body)},
        },
        "response": {"status": status, "content": {"text": json.dumps(answer)}},
    }


def test_har_import_builds_a_surface_without_secrets(tmp_path: Path) -> None:
    url = "http://127.0.0.1:8102/quote"
    ok = {"subtotal": 60.00, "final_price": 54.0}
    har = _har([
        _entry("POST", url, {"base_price": 20.0, "quantity": 3, "api_token": "x1"}, 200, ok),
        _entry("POST", url, {"base_price": 20.0, "quantity": 3, "api_token": "x2"}, 200, ok),
        _entry("POST", url, {"base_price": 9.99, "quantity": 1, "coupon": "SAVE20"}, 200, ok),
        _entry("POST", url, {"base_price": -1, "quantity": 1}, 422, {"error": "range"}),
        _entry("GET", "http://127.0.0.1:8102/health", None, 200, {"ok": True}),
        _entry("POST", "https://shop.example.com/quote", {"q": 1}, 500, {}),
    ])  # fmt: skip
    path = tmp_path / "capture.har"
    path.write_text(json.dumps(har))
    result = import_har(path, "pricing", REDACTOR)

    (ep,) = result.surface.endpoints
    assert ep.endpoint_id == "POST /quote"
    assert [(f.name, f.nominal_type) for f in ep.request_fields] == [
        ("base_price", "number"), ("quantity", "number"), ("coupon", "string")
    ]  # fmt: skip
    assert len(ep.seed_examples) == 2  # duplicates collapse once the secret is dropped
    assert all("api_token" not in s for s in ep.seed_examples)
    assert result.dropped_secret_fields and result.non_local_hosts == ["shop.example.com"]
    assert any("GET" in reason for reason in result.skipped)
    assert any("other origin https://shop.example.com" in r for r in result.skipped)

    out = tmp_path / "surface.json"
    write_surface(result, out)
    text = out.read_text()
    assert "s3cret" not in text and "x1" not in text
    seed = load_surface(out).endpoints[0].seed_examples[1]
    assert seed["base_price"] == Decimal("9.99") and isinstance(seed["base_price"], Decimal)
    assert seed["coupon"] == "SAVE20"


def test_cli_doctor_exit_status(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["doctor", "--url", "https://api.example.com", "--surface", str(SURFACE)])
    assert code == 1 and "not a loopback address" in capsys.readouterr().out
    assert main(["run", "--budget", "5"]) == 2  # neither --target nor --url/--surface


def test_mcp_server_lists_its_tools(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from mirror.tools.mcp_server import build_server

    server = build_server(tmp_path / "mcp.db")
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {
        "doctor", "start_run", "run_status", "list_runs", "get_spec", "explain_run", "stop_run"
    }  # fmt: skip
    result = asyncio.run(
        server.call_tool("doctor", {"url": "https://api.example.com", "surface": str(SURFACE)})
    )
    assert '"ok": false' in str(result)


def test_doctor_warns_when_errors_come_back_as_200() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        body = json.loads(r.content)
        if body.get("base_price") == 20.0:
            return httpx.Response(200, json={"subtotal": 60, "final_price": 54})
        return httpx.Response(200, json={"allow": False, "reasons": ["bad"]})

    report = diagnose(URL, SURFACE, SETTINGS, client=_client(handler), docker_check=lambda: True)
    assert _statuses(report)["error style"] == "warn" and report.ok
