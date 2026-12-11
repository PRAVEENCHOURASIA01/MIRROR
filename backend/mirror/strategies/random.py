"""Random baseline: random values within each field's nominal type.

Each step changes one field of the seed example (80%) or two (20%). A changed field is
left out 10% of the time. Otherwise:

- a number is a random sign (20% negative) times a magnitude log-uniform in
  [10⁻³, 10⁶], with 0 to 3 decimal places; 5% of draws are exactly 0;
- a string is a word from the generic vocabulary (50%) or random lowercase letters.

Wrong JSON types (null, booleans, arrays) are *not* sent: they're outside the nominal
types, which is what makes this the "random within nominal types" baseline of SPEC §6.
Changing one field at a time keeps the inference stage on the same footing as MIRROR's
(behaviors read one-field changes), so the comparison is about selection alone.
"""

from __future__ import annotations

import random
import string
from decimal import Decimal
from typing import Any

from mirror.experiment.vocabulary import VOCABULARY
from mirror.hypotheses.context import DiscoveryContext
from mirror.hypotheses.core import MISSING, Delta
from mirror.surface import EndpointSurface


class RandomSelector:
    name = "random"

    def __init__(self, endpoint: EndpointSurface, seed: int) -> None:
        self.fields = [(f.name, f.nominal_type) for f in endpoint.request_fields]
        self.rng = random.Random(f"mirror-random-strategy-{seed}")

    def _value(self, nominal: str) -> Any:
        rng = self.rng
        if rng.random() < 0.1:
            return MISSING
        if nominal == "number":
            if rng.random() < 0.05:
                return Decimal(0)
            magnitude = Decimal(10) ** Decimal(str(round(rng.uniform(-3, 6), 4)))
            places = rng.randint(0, 3)
            value = magnitude.quantize(Decimal(1).scaleb(-places))
            if value == 0:
                value = Decimal(1).scaleb(-places)
            return -value if rng.random() < 0.2 else value
        if rng.random() < 0.5:
            return rng.choice(VOCABULARY)
        return "".join(rng.choices(string.ascii_lowercase, k=rng.randint(1, 8)))

    def next(self, ctx: DiscoveryContext) -> tuple[Delta, str] | None:
        k = 2 if self.rng.random() < 0.2 and len(self.fields) > 1 else 1
        chosen = self.rng.sample(self.fields, k)
        changes = {name: self._value(nominal) for name, nominal in chosen}
        return Delta.of(**changes), "random within nominal types"
