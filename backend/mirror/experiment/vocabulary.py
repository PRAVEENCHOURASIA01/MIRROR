"""Generic candidate strings for enum-like fields.

This is a *prior*, written without looking at any seeded value: common words APIs use
for operations, tiers/plans, statuses and sizes. It is deliberately generic; it does not
contain pattern-shaped codes (coupon formats etc.), which a deterministic engine cannot
guess and is an honest gap. Tokens seen in the target's own responses are tried first.
"""

from __future__ import annotations

VOCABULARY: tuple[str, ...] = (
    # arithmetic / operations
    "add",
    "sub",
    "subtract",
    "mul",
    "multiply",
    "div",
    "divide",
    "mod",
    "modulo",
    "pow",
    "power",
    "min",
    "max",
    "avg",
    "sum",
    "abs",
    "neg",
    "sqrt",
    "plus",
    "minus",
    "times",
    # plans / tiers / levels
    "free",
    "basic",
    "standard",
    "regular",
    "default",
    "silver",
    "gold",
    "platinum",
    "bronze",
    "premium",
    "pro",
    "plus",
    "business",
    "enterprise",
    "vip",
    "member",
    "guest",
    "student",
    "starter",
    # generic states / sizes / misc
    "none",
    "all",
    "true",
    "false",
    "yes",
    "no",
    "on",
    "off",
    "low",
    "medium",
    "high",
    "small",
    "large",
    "test",
    "example",
)
