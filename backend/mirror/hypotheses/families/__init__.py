from mirror.hypotheses.families.base import BehaviorSummary, Candidate, Family, Hyp
from mirror.hypotheses.families.relational import DefaultFamily, PrecedenceFamily
from mirror.hypotheses.families.validation import (
    LookupFamily,
    RangeFamily,
    RequiredFamily,
    TypeFamily,
)


def default_families() -> dict[str, Family]:
    families: list[Family] = [
        RequiredFamily(),
        TypeFamily(),
        RangeFamily("min"),
        RangeFamily("max"),
        LookupFamily(),
        DefaultFamily(),
        PrecedenceFamily(),
    ]
    return {f.name: f for f in families}


__all__ = ["BehaviorSummary", "Candidate", "Family", "Hyp", "default_families"]
