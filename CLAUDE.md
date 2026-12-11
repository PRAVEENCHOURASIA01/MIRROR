# MIRROR — standing rules

Full spec: `docs/SPEC.md`. Architecture: `docs/architecture.md`.

1. Never claim something works without running it. Report real test output, including failures.
2. Never fabricate benchmark numbers. If a benchmark hasn't run, say so.
3. No hardcoded LLM model names. Model IDs live only in `.env` / config.
4. No LLM dependency in the core. Everything except optional LLM providers runs with zero API keys.
5. Hypotheses are not facts. "Confirmed" only via deterministic checks against observations. LLM output is always stored as "proposed".
6. Target source and rules are invisible to MIRROR. Only `evaluation/` may read them. `backend/mirror` must never import `targets`.
7. One phase at a time. End of phase: list files, explain decisions, run tests, report real results, list open problems, stop for approval.
8. Read existing code before changing it. Fix root causes.
9. No microservices, Kubernetes, queues or complex infrastructure.
10. Current stable package versions; don't invent library APIs — check the installed package.

Never point MIRROR at third-party systems. All numeric rule evaluation uses `decimal.Decimal`, never float.
