# Reference targets

Two small FastAPI services whose hidden rules are generated from a seed
(`TARGET_SEED`, default 0). MIRROR may reach them **only over HTTP** and must never
import this package (enforced by import-linter and `backend/tests/test_isolation.py`).
Only `evaluation/` may call `ground_truth(seed)`.

This file documents rule *families*. Concrete seeded values are never written down.

```bash
TARGET_SEED=3 uv run uvicorn targets.calculator.app:app --port 8101
TARGET_SEED=3 uv run uvicorn targets.pricing.app:app --port 8102
```

## Calculator — `POST /calculate {a, b, op}`
- Result rounding: one of 5 modes, 0–4 decimal places.
- Operand range for `a` and `b`, with seeded inclusive/exclusive bounds.
- Accepted op set: a base set always, plus a seeded subset of extra ops.
- Missing `op`: either an error or a seeded default op.
- Numeric strings for operands: accepted or rejected.
- Division (and modulo) by zero: an error with a seeded status, or a `null` result.
- Validation status code and error-message verbosity.
- Error precedence when several fields are invalid.

## Pricing — `POST /quote {base_price, quantity, customer_tier?, coupon?}`
- Validation of `base_price` (positive, capped) and `quantity` (integer, capped).
- Quantity discount tiers (2–4 breakpoints).
- Customer-tier multipliers with a seeded default tier; unknown tiers are rejected.
- Coupon codes of two kinds (percentage, fixed amount) with seeded valid ranges,
  case sensitivity, and the pipeline stage where they apply; invalid coupons are either
  rejected or silently ignored.
- A cap on the total discount, and a minimum order value.
- Rounding of output amounts.
- Validation status codes and error precedence.

All arithmetic uses `decimal.Decimal`; JSON numbers are emitted exactly.
