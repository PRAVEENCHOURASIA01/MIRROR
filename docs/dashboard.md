# Dashboard (Phase 8)

A local, single-user dashboard over MIRROR's database: the four views from SPEC §7,
backed by the API from architecture §6.

## Running it

```bash
make targets          # the two reference targets on :8101 / :8102 (another terminal)
make dashboard        # builds frontend/ (npm ci + vite build), then serves API + UI on :8000
```

Open http://127.0.0.1:8000. For frontend development, `make dashboard-api` serves the API
alone and `cd frontend && npm run dev` runs Vite with `/api` proxied to it.

The database is `MIRROR_DB_PATH` (default `mirror.db`); targets come from
`config/targets.json` (`MIRROR_TARGETS_PATH`). Every target's `base_url` must be
loopback (`127.0.0.1`, `localhost`, `::1`): the loader refuses anything else, because
MIRROR is only ever pointed at services the user owns. This guards against mistakes; it
is not a security boundary.

## Interface

Dark "lab" theme, sidebar of run cards, and six tabs per run. The two 3D views are the
centrepiece: each one shows a process the rest of the UI can only list.

| Tab | What it shows |
|---|---|
| Overview | KPI cards (budget gauge, surviving/refuted hypotheses, spec rules, validation agreement, LLM tokens); learning curve; "spec at a glance" tiles by field; colour-coded decision log |
| **Hypothesis space (3D)** | every hypothesis the run ever held, as a point. Clouds = behaviors, stacked in pillars by the field they describe, sized by candidate count. **Replay**: scrub or play the run; candidates appear when proposed and flash red and drift out when an experiment refutes them; the cloud the current experiment targets gets a pulsing ring; confirmed rules glow at the end; LLM-proposed candidates carry a violet ring. Click a cloud to fly to it and open its hypotheses. |
| **Experiment space (3D)** | every request MIRROR sent, placed by its input values (choose X/Y/Z from the numeric fields, experiment number or score; log scale by default). Colour by response status, behavior family, surprise, or any categorical request field; size = expected information; non-numeric values sit as hollow rings in a lane outside the cube. Hover for details, click to pin request/response. Replay shows the probes accumulate, with a sparkline of information per experiment. |
| Timeline | the experiment table, filterable |
| Hypotheses | per-behavior list with evidence |
| Spec & compatibility | learning curve, rule cards grouped by field, compatibility ring and mismatch breakdown |

**Data for the replay.** `GET /api/runs/{id}/timeline` returns every hypothesis's
behavior, `born` (last experiment planned before it was stored), `died` (its first
contradicting experiment if refuted), final status and source, as parallel arrays.
Superseded hypotheses have no recorded time and are drawn as inert dust. "Confirmed"
glow is shown only at the end of the replay, because the database records final status,
not the moment of confirmation. Pricing run: 14,568 hypotheses, 216 KB, 0.09 s.

**Rendering.** three.js via `@react-three/fiber` (+ `@react-three/drei` for orbit
controls and the star field). Points are custom shaders: each carries its birth/death
experiment number, so replay is one uniform per frame and no CPU work per point.
Labels are plain DOM in an overlay, projected each frame (`src/three/labels.tsx`);
drei's `<Html>` was dropped because its per-label React roots threw `removeChild` errors
when a 3D view unmounted. three.js is a lazy chunk (~250 kB gzipped), loaded only when a
3D tab opens; the main bundle is ~82 kB gzipped. Without WebGL the 3D tabs say so;
with `prefers-reduced-motion` nothing auto-rotates and CSS animations are off.

SPEC §7 asked for "no heavy UI framework". There still is none (no component library);
three.js is a rendering library, added because the 3D views were explicitly requested.

## Pieces

| Piece | Where | Notes |
|---|---|---|
| API | `backend/mirror/api/app.py` | FastAPI, all JSON under `/api`; also serves `frontend/dist` when built |
| Run manager | `backend/mirror/api/runner.py` | one background thread per run (rule 9: no queue) |
| Targets config | `backend/mirror/api/targets.py`, `config/targets.json` | loopback only |
| Frontend | `frontend/` | React 19 + TypeScript + Vite, three.js / react-three-fiber for the 3D views, no UI component framework, hand-written CSS |

### Runs: start, stop, resume

`POST /api/runs {target, provider, strategy, budget, seed, token_budget?}` creates the run
and starts the refinement loop (`mirror.loop.refine.Refinement`) in a thread.
`POST /runs/{id}/stop` sets a cancel event; the driver checks it before each round and
the loop at each stop check, so the run stops between experiments and logs
`stopped by the user` (final inference still runs, and costs no target requests).
`POST /runs/{id}/resume` starts the loop again on the same run id, and it continues from
the database (`refinement_resumed`). When the API starts, runs still marked `running`
were interrupted by a crash or restart; they are marked `interrupted` and can be resumed.
Pending experiments from a crash are resent by `ExperimentExecutor.recover` (the targets
are idempotent).

`provider: "anthropic"` needs `ANTHROPIC_API_KEY` and `MIRROR_ANTHROPIC_MODEL`; without
them the API returns 400 and the form disables the option. It runs with `mirror_ig`
only, the strategy whose loop has the assistant step.

### Exact numbers

The API encodes responses with `mirror.jsonutil`, not FastAPI's encoder, so values the
target returned reach the browser as observed (`2.50` stays `2.50`). The frontend parses
with `JSON.parse` source-text access (`frontend/src/json.ts`) and keeps such numbers as
`ExactNumber` for display. Floats MIRROR computes itself (scores, costs) are sent as
their shortest decimal form. The frontend never computes rule values.

### Polling and payload size

The frontend polls every 2 s while the selected run is live, and stops when it isn't.
- **Experiments** are fetched incrementally with the `cursor` (seq) parameter.
- **Hypotheses** are split. `GET /runs/{id}/hypotheses` returns one summary per
  behavior, with counts by status and source computed in SQL. With `?behavior_key=` it
  also returns that behavior's hypotheses: at most `limit` surviving (default 50) and
  `refuted_limit` refuted ones, with each evidence list cut to 30 experiment numbers
  plus its total length, and a `hidden` count.

  On a pricing run at budget 400, the first version sent every hypothesis with every
  poll: **29.4 MB, 1.6 s**. Now the summary is **4.4 KB, 26 ms**, and the largest
  detail is **~250 KB** (`lookup::coupon`: 151 surviving lookup tables of ~4.7 KB each).

### Labels in the Hypotheses view

A behavior's label is its label in the latest spec: `confirmed`, `inferred` or
`unresolved`. `not in spec` means the spec builder didn't use it, for example per-tier
`formula` behaviors once a `factor` program covers the same value. `open` means no spec
has been built yet. Every hypothesis shows its source (deterministic or LLM); the
deterministic checker alone confirms or refutes either kind.

### Compatibility

The Spec view shows the diff results stored for each spec version. The refinement loop
stores only its **validation** results. MIRROR generates those inputs itself, so they
can't exercise behavior MIRROR never found (on pricing, valid coupon codes), and they
overestimate. On the pricing run below, validation reached 40/40 while held-out
agreement in Phases 5–7 was ~61%. The view says so. Held-out results come from
`make demo` and the benchmark, which live in `evaluation/` and so can't be produced from
inside `backend/mirror` (rule 6).

## Verified

- **API** (`evaluation/tests/test_api.py`, against a live calculator target):
  - a run started over HTTP, run to completion;
  - experiment paging;
  - surprising filter;
  - hypothesis summary/detail and caps;
  - decisions;
  - spec versions;
  - diff grouping;
  - stop → `stopped by the user` → resume → finished;
  - 400/404/409/422 cases;
  - exact-number encoding;
  - the loopback-only target check;
  - restart → `interrupted`.
- **Frontend unit tests:** `frontend/src/json.test.ts` (exact parsing and formatting), `frontend/src/three/layout.test.ts` (census, cluster layout, field profiling, axes).
- **In the browser** (the built UI served by `make dashboard-api`, real targets):
  - Pricing run, budget 400, started from the form. It finished after 348 target
    requests ("no experiment scores above epsilon"), 7 iterations, spec v8: 20
    confirmed, 1 inferred, 1 unresolved.
  - Experiments view: 348 rows, 43 surprising, family and surprising filters.
  - Hypotheses view: 24 behaviors.
  - Spec view: version picker. Compatibility by category, family and stratum, checked
    on v5 (25/40, with mismatch examples).
  - Calculator run: stopped from the UI at 236 experiments, resumed, and finished at
    253.
  - No console errors.

## Not done / open

- No live LLM run through the dashboard (no API key in this environment).
- No browser end-to-end test suite (Playwright etc.); the UI, including both 3D views,
  was checked by hand in the preview browser, and the API by pytest.
- 3D views need a visible window: a hidden or background tab doesn't render frames.
- On a fast target (calculator) a live run finishes in seconds, so the live replay is
  brief; slower targets show it better.
- The decision log is fetched whole on each poll (~100 rows per run so far); it would
  need paging for very long runs.
- Mismatch tables wrap long JSON in narrow columns.
