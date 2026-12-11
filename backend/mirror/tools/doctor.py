"""Pre-flight checks before MIRROR experiments on a target (``mirror doctor``).

Idea borrowed from REA's readiness checks: diagnose the setup before spending a budget.
Each check returns ok / warn / fail with a plain explanation. A run should not start
while any check fails.

The determinism check implements, as a pre-run test, the assumption the
information-gain math rests on (architecture P6): the same request must always get the
same response. It sends each seed example several times and compares status and JSON
body exactly. It is a sample, not a proof: a target that varies only under some inputs
(a timestamp on errors, say) can pass it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from mirror.api.targets import TargetConfig
from mirror.client import BlackBoxClient, Redactor
from mirror.client.models import Exchange, RequestSpec
from mirror.config import Settings
from mirror.errors import MirrorError
from mirror.jsonutil import canonical
from mirror.surface import EndpointSurface, load_surface

Status = Literal["ok", "warn", "fail"]
REPEATS = 3


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str

    def to_json(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class DoctorReport:
    target: str
    checks: tuple[Check, ...]

    @property
    def ok(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    def to_json(self) -> dict[str, object]:
        return {"target": self.target, "ok": self.ok, "checks": [c.to_json() for c in self.checks]}


def _outcome(ex: Exchange) -> str:
    if ex.response is None:
        return f"transport error: {ex.transport_error}"
    r = ex.response
    body = canonical(r.body) if r.body_is_json else repr(r.raw_text[:200])
    return f"{r.status} {body}"


def diagnose(
    base_url: str,
    surface_path: Path,
    settings: Settings,
    *,
    repeats: int = REPEATS,
    docker_check: Callable[[], bool] | None = None,
    client: BlackBoxClient | None = None,
) -> DoctorReport:
    checks: list[Check] = []

    try:
        TargetConfig(name="doctor", base_url=base_url, surface=surface_path)
        checks.append(Check("local target", "ok", f"{base_url} is on this machine"))
    except ValidationError:
        checks.append(
            Check(
                "local target",
                "fail",
                f"{base_url} is not a loopback address. MIRROR only experiments on local "
                "services you own.",
            )
        )
        return DoctorReport(base_url, tuple(checks))

    try:
        surface = load_surface(surface_path)
    except (OSError, ValueError, MirrorError) as exc:
        checks.append(Check("surface", "fail", f"cannot load {surface_path}: {exc}"))
        return DoctorReport(base_url, tuple(checks))
    names = ", ".join(e.endpoint_id for e in surface.endpoints)
    checks.append(Check("surface", "ok", f"{len(surface.endpoints)} endpoint(s): {names}"))
    if len(surface.endpoints) > 1:
        checks.append(
            Check(
                "endpoints",
                "warn",
                "runs investigate the first endpoint only; split the surface to cover the rest",
            )
        )

    own = client is None
    http = client or BlackBoxClient(
        base_url,
        Redactor(settings.redact_headers, settings.redact_key_substrings),
        timeout_s=settings.http_timeout_s,
    )
    try:
        for ep in surface.endpoints:
            checks.extend(_endpoint_checks(http, ep, repeats))
    finally:
        if own:
            http.close()

    available = (docker_check or _docker_available)()
    checks.append(
        Check(
            "replica sandbox",
            "ok" if available else "warn",
            "Docker answers: the replica will run sandboxed"
            if available
            else "Docker is not running: differential tests will use the unsandboxed "
            "local replica (a plain subprocess, clearly labelled)",
        )
    )
    return DoctorReport(base_url, tuple(checks))


def _docker_available() -> bool:
    from mirror.replica.sandbox import docker_available

    return docker_available()


def _endpoint_checks(http: BlackBoxClient, ep: EndpointSurface, repeats: int) -> list[Check]:
    out: list[Check] = []
    label = ep.endpoint_id
    for i, example in enumerate(ep.seed_examples):
        spec = RequestSpec.json(ep.method, ep.path, example)  # type: ignore[arg-type]
        exchanges = [http.send(spec) for _ in range(max(1, repeats))]
        first = exchanges[0]
        tag = f"{label} seed example {i + 1}"
        if first.response is None:
            out.append(
                Check(
                    "reachable",
                    "fail",
                    f"{tag}: {first.transport_error} ({first.error_detail}). Is the target "
                    "running?",
                )
            )
            return out
        status = first.response.status
        if 200 <= status < 300:
            out.append(Check("seed example accepted", "ok", f"{tag}: {status}"))
        else:
            out.append(
                Check(
                    "seed example accepted",
                    "fail",
                    f"{tag}: got {status}. Seed examples must be valid requests: every "
                    "experiment changes one or two fields of one, so a rejected baseline "
                    "makes every outcome ambiguous.",
                )
            )
        if not first.response.body_is_json:
            out.append(Check("json response", "fail", f"{tag}: the response body is not JSON"))
        outcomes = {_outcome(e) for e in exchanges}
        if len(outcomes) == 1:
            out.append(
                Check(
                    "deterministic",
                    "ok",
                    f"{tag}: {len(exchanges)} identical requests, identical responses",
                )
            )
        else:
            sample = " | ".join(sorted(o[:120] for o in outcomes)[:2])
            out.append(
                Check(
                    "deterministic",
                    "fail",
                    f"{tag}: {len(exchanges)} identical requests gave {len(outcomes)} "
                    f"different responses ({sample}). MIRROR's information gain and "
                    "confirmation assume a deterministic target; remove or normalize the "
                    "varying part (timestamps, ids) first.",
                )
            )
        if i == 0 and 200 <= status < 300:
            out.append(_error_style(http, ep, first))
        body = first.response.body
        if 200 <= status < 300 and isinstance(body, dict) and ep.response_fields:
            declared = {f.name for f in ep.response_fields}
            seen = set(body)
            missing, extra = sorted(declared - seen), sorted(seen - declared)
            if missing or extra:
                parts = []
                if missing:
                    parts.append(f"declared but absent: {', '.join(missing)}")
                if extra:
                    parts.append(f"present but undeclared: {', '.join(extra)}")
                out.append(Check("response fields", "warn", f"{tag}: {'; '.join(parts)}"))
            else:
                out.append(Check("response fields", "ok", f"{tag}: match the surface"))
    return out


def _error_style(http: BlackBoxClient, ep: EndpointSurface, seed: Exchange) -> Check:
    """Does the target reject bad input with an error status, or answer 2xx regardless?

    MIRROR reads a non-2xx status as a rejection. Some APIs (OPA policies, many RPC-style
    services) answer 200 with ``{"allow": false}`` or ``{"error": ...}`` instead; then
    every validation rule is invisible and outputs look inconsistent. Two deliberately
    bad requests show which style the target uses.
    """
    assert seed.response is not None
    probes = {
        "no fields": {},
        "every field an object": {f.name: {"not": "valid"} for f in ep.request_fields},
    }
    seed_keys = _keys(seed.response.body)
    statuses, shapes = [], []
    for label, body in probes.items():
        ex = http.send(RequestSpec.json(ep.method, ep.path, body))  # type: ignore[arg-type]
        if ex.response is None:
            continue
        statuses.append(f"{label}: {ex.response.status}")
        if 200 <= ex.response.status < 300 and _keys(ex.response.body) != seed_keys:
            shapes.append(f"{label} -> keys {sorted(_keys(ex.response.body))}")
    if shapes:
        return Check(
            "error style",
            "warn",
            "invalid-looking requests got 2xx with a different body shape ("
            + "; ".join(shapes)
            + f", seed -> keys {sorted(seed_keys)}). This API seems to report errors "
            "inside 2xx responses. MIRROR treats every 2xx as accepted, so validation "
            "rules will be invisible and outputs will look inconsistent. Put an adapter "
            "in front that maps the API's denial to an error status, or expect unresolved "
            "outputs.",
        )
    return Check("error style", "ok", "; ".join(statuses) or "no probe answered")


def _keys(body: object) -> set[str]:
    return set(body) if isinstance(body, dict) else set()
