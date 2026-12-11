"""Write a surface from recorded traffic (``mirror import-har``).

Idea borrowed from REA, which builds agent environments from recorded network captures.
Here a HAR file (what a browser's network tab saves) replaces the hand-written surface:
endpoints, field names, nominal types and seed examples all come from requests the
application really made. Real example requests also carry values MIRROR's generic
vocabulary can't guess, such as a valid coupon code.

What is taken, and what is not:

- Only entries with a JSON object request body and a JSON object response are used.
- Seed examples are request bodies that got a 2xx response, deduplicated.
- **Secrets are never copied.** Headers, cookies and query strings are ignored. A body
  field whose name looks secret (``password``, ``token``, ...) is dropped from the
  surface entirely, and the report says so: a redacted placeholder would make a seed
  example invalid.
- Hosts that are not loopback are reported. The surface is still written, but MIRROR
  will only experiment on a local deployment of the service you own.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mirror.api.targets import LOOPBACK
from mirror.client import Redactor
from mirror.errors import ConfigError
from mirror.jsonutil import canonical, dumps, loads
from mirror.surface import EndpointSurface, FieldSurface, Surface

MAX_SEEDS = 3
METHODS = ("POST", "PUT", "PATCH")


@dataclass
class HarImport:
    surface: Surface
    base_urls: list[str]
    skipped: Counter[str] = field(default_factory=Counter)
    dropped_secret_fields: list[str] = field(default_factory=list)
    non_local_hosts: list[str] = field(default_factory=list)

    def summary(self) -> list[str]:
        lines = [
            f"{e.endpoint_id}: {len(e.request_fields)} request fields, "
            f"{len(e.response_fields)} response fields, {len(e.seed_examples)} seed example(s)"
            for e in self.surface.endpoints
        ]
        for reason, n in sorted(self.skipped.items()):
            lines.append(f"skipped {n} entr{'y' if n == 1 else 'ies'}: {reason}")
        if self.dropped_secret_fields:
            lines.append(
                "dropped secret-looking fields (never copied): "
                + ", ".join(sorted(set(self.dropped_secret_fields)))
            )
        if self.non_local_hosts:
            lines.append(
                "recorded against non-local hosts: "
                + ", ".join(sorted(set(self.non_local_hosts)))
                + ". MIRROR will only run against a local deployment you own."
            )
        return lines


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)) or type(value).__name__ == "Decimal":
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "null"


def _fields(kinds: dict[str, Counter[str]], order: list[str]) -> tuple[FieldSurface, ...]:
    out = []
    for name in order:
        counts = kinds[name]
        non_null = [(k, n) for k, n in counts.most_common() if k != "null"]
        nominal = non_null[0][0] if non_null else "string"
        out.append(FieldSurface(name=name, nominal_type=nominal))  # type: ignore[arg-type]
    return tuple(out)


def import_har(path: Path, target: str, redactor: Redactor, origin: str | None = None) -> HarImport:
    """One surface describes one service: entries from other origins are skipped."""
    try:
        har = json.loads(path.read_text())
        entries = har["log"]["entries"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ConfigError(f"not a readable HAR file {path}: {exc}") from exc

    skipped: Counter[str] = Counter()
    secrets: list[str] = []
    hosts: list[str] = []
    origins: Counter[str] = Counter()
    for entry in entries:
        u = urlsplit(str(entry.get("request", {}).get("url", "")))
        origins[f"{u.scheme}://{u.netloc}"] += 1
    if origin is None:
        local = [o for o, _ in origins.most_common() if urlsplit(o).hostname in LOOPBACK]
        origin = local[0] if local else (origins.most_common(1)[0][0] if origins else "")
    origin = origin.rstrip("/")
    groups: dict[tuple[str, str], list[tuple[int, dict[str, Any], Any]]] = defaultdict(list)
    bases: dict[tuple[str, str], str] = {}

    for entry in entries:
        req, resp = entry.get("request", {}), entry.get("response", {})
        method = str(req.get("method", "")).upper()
        if method not in METHODS:
            skipped[f"method {method or '?'} (only {', '.join(METHODS)} with JSON bodies)"] += 1
            continue
        text = (req.get("postData") or {}).get("text")
        try:
            body = loads(text) if text else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            skipped["request body is not a JSON object"] += 1
            continue
        content = resp.get("content") or {}
        try:
            answer = loads(content["text"]) if content.get("text") else None
        except ValueError:
            answer = None
        url = urlsplit(str(req.get("url", "")))
        if f"{url.scheme}://{url.netloc}" != origin:
            skipped[f"other origin {url.scheme}://{url.netloc}"] += 1
            if url.hostname not in LOOPBACK:
                hosts.append(url.hostname or "?")
            continue
        if url.hostname not in LOOPBACK:
            hosts.append(url.hostname or "?")
        key = (method, url.path or "/")
        bases.setdefault(key, f"{url.scheme}://{url.netloc}")
        groups[key].append((int(resp.get("status", 0)), body, answer))

    endpoints = []
    for (method, ep_path), rows in groups.items():
        req_kinds: dict[str, Counter[str]] = defaultdict(Counter)
        resp_kinds: dict[str, Counter[str]] = defaultdict(Counter)
        req_order: list[str] = []
        resp_order: list[str] = []
        seeds: list[dict[str, Any]] = []
        seen: set[str] = set()
        for status, body, answer in rows:
            clean = {}
            for k, v in body.items():
                if redactor.is_secret_key(k):
                    secrets.append(f"{ep_path}:{k}")
                    continue
                clean[k] = v
                if k not in req_kinds:
                    req_order.append(k)
                req_kinds[k][_kind(v)] += 1
            if 200 <= status < 300:
                if isinstance(answer, dict):
                    for k, v in answer.items():
                        if k not in resp_kinds:
                            resp_order.append(k)
                        resp_kinds[k][_kind(v)] += 1
                c = canonical(clean)
                if c not in seen and len(seeds) < MAX_SEEDS:
                    seen.add(c)
                    seeds.append(clean)
        if not seeds:
            skipped[f"{method} {ep_path}: no 2xx response to use as a seed example"] += len(rows)
            continue
        endpoints.append(
            EndpointSurface(
                method=method,
                path=ep_path,
                request_fields=_fields(req_kinds, req_order),
                response_fields=_fields(resp_kinds, resp_order),
                seed_examples=tuple(seeds),
            )
        )
    if not endpoints:
        raise ConfigError(f"no usable JSON endpoint in {path}: " + "; ".join(skipped))
    surface = Surface(target=target, endpoints=tuple(endpoints))
    used = [bases[(e.method, e.path)] for e in endpoints]
    return HarImport(surface, used, skipped, secrets, sorted(set(hosts)))


def write_surface(result: HarImport, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    # mirror.jsonutil keeps seed numbers exact (pydantic would write Decimals as strings).
    data = json.loads(result.surface.model_dump_json())
    for ep, src in zip(data["endpoints"], result.surface.endpoints, strict=True):
        ep["seed_examples"] = [loads(dumps(dict(s))) for s in src.seed_examples]
    out.write_text(_pretty(data) + "\n")


def _pretty(value: Any, indent: int = 0) -> str:
    """Indented JSON through mirror.jsonutil.dumps, so Decimals stay exact numbers."""
    pad, inner = "  " * indent, "  " * (indent + 1)
    if isinstance(value, dict) and value:
        items = [f"{inner}{json.dumps(k)}: {_pretty(v, indent + 1)}" for k, v in value.items()]
        return "{\n" + ",\n".join(items) + f"\n{pad}}}"
    if isinstance(value, list) and value and any(isinstance(v, dict) for v in value):
        items = [f"{inner}{_pretty(v, indent + 1)}" for v in value]
        return "[\n" + ",\n".join(items) + f"\n{pad}]"
    return dumps(value)
