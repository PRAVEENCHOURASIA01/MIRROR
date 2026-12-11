"""Send every test case to the target and to the replica, and record both responses.

HTTP only: this is the one part of differential testing that talks to the network, so
in the Docker sandbox it runs inside the runner container (the only thing that can
reach the replica's internal network). Its input and output are plain JSON files::

    python -m mirror.difftest.collect --cases cases.json --target URL --replica URL \\
        --out pairs.json

A case is ``{"case_id", "stratum", "method", "path", "request"}``; where the cases come
from (e.g. the evaluation's held-out set) is not this module's business.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Any, Protocol

import httpx

from mirror.jsonutil import dumps, loads

TRACE_HEADER = "x-mirror-trace"  # duplicated from mirror.replica.app (no import: layering)
ERROR_HEADER = "x-mirror-replica-error"


class Requester(Protocol):
    """An HTTP client: ``httpx.Client``, or an in-process test client for an ASGI app."""

    def request(self, method: str, url: str, *, content: bytes, headers: dict[str, str]) -> Any: ...


def send_case(client: Requester, base: str, case: dict[str, Any]) -> dict[str, Any]:
    url = base.rstrip("/") + case["path"]
    try:
        resp = client.request(
            case["method"],
            url,
            content=dumps(case["request"]).encode(),
            headers={"content-type": "application/json"},
        )
    except httpx.HTTPError as exc:
        return {"status": None, "body": None, "is_json": False, "error": repr(exc)}
    try:
        body: Any = loads(resp.content)
        is_json = True
    except ValueError:
        body, is_json = resp.text, False
    trace_raw = resp.headers.get(TRACE_HEADER)
    return {
        "status": resp.status_code,
        "body": body,
        "is_json": is_json,
        "error": "replica_error" if resp.headers.get(ERROR_HEADER) else None,
        "trace": loads(trace_raw) if trace_raw else [],
    }


def collect(
    cases: list[dict[str, Any]], target_url: str, replica_url: str, timeout_s: float = 10.0
) -> list[dict[str, Any]]:
    out = []
    with httpx.Client(timeout=timeout_s) as client:
        for case in cases:
            out.append(
                {
                    **case,
                    "target": send_case(client, target_url, case),
                    "replica": send_case(client, replica_url, case),
                }
            )
    return out


def wait_for(url: str, seconds: float) -> None:
    """Poll ``url`` until it answers 200 (the replica's health route)."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except httpx.TransportError:
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"{url} did not answer within {seconds}s")
        time.sleep(0.2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--replica", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for replica")
    args = parser.parse_args()
    if args.wait:
        wait_for(args.replica.rstrip("/") + "/__mirror/health", args.wait)
    pairs = collect(loads(args.cases.read_text()), args.target, args.replica)
    args.out.write_text(dumps(pairs))


if __name__ == "__main__":
    main()
