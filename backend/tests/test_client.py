from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from mirror.client import BlackBoxClient, Redactor, RequestSpec
from mirror.client.redaction import REDACTED
from mirror.errors import ClientError

REDACTOR = Redactor({"authorization", "x-api-key"}, {"password", "token"})


def make_client(handler: object) -> BlackBoxClient:
    return BlackBoxClient("http://target.local", REDACTOR, transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


def test_sends_exact_decimal_json_and_parses_response() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content
        seen["ctype"] = request.headers["content-type"]
        return httpx.Response(200, text='{"result": 9.000}', headers={"x-req": "1"})

    ex = make_client(handler).send(
        RequestSpec.json("POST", "/calc", {"a": Decimal("0.10"), "b": 3})
    )
    assert seen["body"] == b'{"a":0.10,"b":3}'
    assert seen["ctype"] == "application/json"
    assert ex.response is not None and ex.response.status == 200
    assert ex.response.body == {"result": Decimal("9.000")}
    assert str(ex.response.body["result"]) == "9.000"
    assert ex.duration_ms >= 0 and ex.transport_error is None


def test_missing_field_is_expressed_by_omission() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=request.content)

    ex = make_client(handler).send(RequestSpec.json("POST", "/x", {"a": 1}))
    assert ex.response is not None and ex.response.body == {"a": 1}


def test_raw_body_and_non_json_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.content == b"{not json"
        return httpx.Response(500, text="Internal Server Error")

    ex = make_client(handler).send(RequestSpec(method="POST", path="/x", raw_body=b"{not json"))
    assert ex.response is not None
    assert ex.response.body is None and not ex.response.body_is_json
    assert ex.response.raw_text == "Internal Server Error"
    assert ex.request["raw"] == "{not json"


def test_secrets_are_redacted_in_stored_request_but_sent_intact() -> None:
    sent: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent["auth"] = request.headers["authorization"]
        sent["body"] = request.content.decode()
        return httpx.Response(200, json={}, headers={"set-cookie": "s=1"})

    spec = RequestSpec.json(
        "POST",
        "/x",
        {"user": "u", "password": "hunter2", "nested": {"api_token": "t"}},
        headers={"Authorization": "Bearer abc"},
        query={"token": "q", "page": "1"},
    )
    ex = make_client(handler).send(spec)
    assert sent["auth"] == "Bearer abc" and "hunter2" in sent["body"]
    assert ex.request["headers"] == {"Authorization": REDACTED}
    assert ex.request["json"] == {
        "user": "u",
        "password": REDACTED,
        "nested": {"api_token": REDACTED},
    }
    assert ex.request["query"] == {"token": REDACTED, "page": "1"}
    assert "hunter2" not in str(ex.request)


def test_timeout_and_connection_errors_are_observations() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    ex = make_client(timeout).send(RequestSpec.json("POST", "/x", {}))
    assert ex.response is None and ex.transport_error == "timeout"
    ex = make_client(refused).send(RequestSpec.json("POST", "/x", {}))
    assert ex.response is None and ex.transport_error == "connection"


def test_no_redirect_following() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/elsewhere"})

    ex = make_client(handler).send(RequestSpec.json("POST", "/x", {}))
    assert ex.response is not None and ex.response.status == 302


def test_request_validation() -> None:
    with pytest.raises(ClientError):
        BlackBoxClient("ftp://x", REDACTOR)
    with pytest.raises(ValueError):
        RequestSpec(method="POST", path="x")
    with pytest.raises(ValueError):
        RequestSpec(method="POST", path="/x", json_body={}, has_json_body=True, raw_body=b"")


def test_request_record_roundtrip() -> None:
    spec = RequestSpec.json("POST", "/x", {"a": Decimal("1.50")}, query={"q": "1"})
    assert RequestSpec.from_record(spec.to_record()) == spec


def test_live_target_over_http(live_calculator: str) -> None:
    with BlackBoxClient(live_calculator, REDACTOR) as client:
        ex = client.send(RequestSpec.json("POST", "/calculate", {"a": 6, "b": 3, "op": "add"}))
    assert ex.response is not None and ex.response.status == 200
    assert Decimal(ex.response.body["result"]) == 9
