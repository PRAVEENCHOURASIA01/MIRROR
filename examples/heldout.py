"""Independent held-out check for the examples: random requests to the live server and
to a MIRROR spec's rules, compared exactly (status and JSON body).

The requests are generated here from a per-example field plan, with a fixed seed, not
from anything MIRROR chose. Each field is valid, a boundary value, invalid, or absent.

    uv run python examples/heldout.py prism --url http://127.0.0.1:4010 --spec spec.json
"""

from __future__ import annotations

import argparse
import random
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from mirror.jsonutil import canonical, dumps, loads
from mirror.rules import evaluate, parse_endpoint

ABSENT = object()

# field -> (valid values, boundary values, invalid values). Plans come from each
# example's answer key (examples/*/README.md).
PLANS: dict[str, dict[str, tuple[list[Any], list[Any], list[Any]]]] = {
    "insurance": {
        "age": ([18, 30, 35, 49, 50, 75, Decimal("40.0")], [17, 18, 75, 76],
                [Decimal("35.5"), "35", None, True, -1, 200, Decimal("17.5")]),
        "coverage": ([10000, 250000, Decimal("12345.67"), 1000000],
                     [Decimal("9999.99"), 10000, 1000000, Decimal("1000000.01")],
                     ["250000", None, 0, -5, 5000000]),
        "plan": (["basic", "plus", "premium"], ["Basic", ""], ["gold", None, 1, ["basic"]]),
        "smoker": (["yes", "no"], ["YES", ""], ["maybe", None, 0]),
        "term_years": ([1, 20, 40], [0, 1, 40, 41], [Decimal("0.5"), "20", None, -3, 99]),
    },
}  # fmt: skip


def requests(plan: str, n: int, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        body: dict[str, Any] = {}
        for field, (valid, edge, bad) in PLANS[plan].items():
            pool = rng.choices([valid, edge, bad, [ABSENT]], weights=[6, 2, 1, 1])[0]
            value = rng.choice(pool)
            if value is not ABSENT:
                body[field] = value
        out.append(body)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("plan", choices=sorted(PLANS))
    p.add_argument("--url", required=True)
    p.add_argument("--path", default="/quote")
    p.add_argument("--spec", type=Path, required=True)
    p.add_argument("-n", type=int, default=500)
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()
    if not a.url.startswith(("http://127.0.0.1", "http://localhost")):
        raise SystemExit("local targets only")
    rules = parse_endpoint(loads(a.spec.read_text())["endpoints"][0]["executable"])
    matched, misses = 0, Counter[str]()
    example = None
    with httpx.Client(base_url=a.url, timeout=10) as client:
        for body in requests(a.plan, a.n, a.seed):
            r = client.post(
                a.path, content=dumps(body), headers={"content-type": "application/json"}
            )
            target = (r.status_code, canonical(loads(r.text)))
            out = evaluate(rules, loads(dumps(body)))
            if target == (out.status, canonical(out.body)):
                matched += 1
            else:
                misses["accepted" if r.status_code < 400 else "rejected"] += 1
                example = example or (body, target, (out.status, canonical(out.body)))
    print(f"held-out agreement {matched}/{a.n} (seed {a.seed}); mismatches: {dict(misses)}")
    if example:
        print("first mismatch:", example)


if __name__ == "__main__":
    main()
