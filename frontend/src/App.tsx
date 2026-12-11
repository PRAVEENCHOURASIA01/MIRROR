import { lazy, Suspense, useEffect, useState } from "react";
import { api, type Run, usePoll } from "./api";
import { BrandMark } from "./charts";
import { Badge, ErrorNote, Progress, shortId } from "./components";
import { Experiments } from "./views/Experiments";
import { Hypotheses } from "./views/Hypotheses";
import { NewRunDialog } from "./views/NewRun";
import { Overview } from "./views/Overview";
import { SpecView } from "./views/Spec";

// three.js is only downloaded when a 3D view is opened.
const HypothesisSpace = lazy(() => import("./three/HypothesisSpace"));
const ExperimentSpace = lazy(() => import("./three/ExperimentSpace"));

type Tab = "overview" | "space" | "probes" | "timeline" | "hypotheses" | "spec";
const TABS: { tab: Tab; label: string; is3d?: boolean }[] = [
  { tab: "overview", label: "Overview" },
  { tab: "space", label: "Hypothesis space", is3d: true },
  { tab: "probes", label: "Experiment space", is3d: true },
  { tab: "timeline", label: "Timeline" },
  { tab: "hypotheses", label: "Hypotheses" },
  { tab: "spec", label: "Spec & compatibility" },
];
const FULL_BLEED: Tab[] = ["space", "probes"];

/** Routes: #/runs, #/runs/<id>[/<tab>] */
function parse(hash: string): { runId?: string; tab: Tab } {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] !== "runs" || !parts[1]) return { tab: "overview" };
  const tab = TABS.find((t) => t.tab === parts[2])?.tab ?? "overview";
  return { runId: parts[1], tab };
}

export function navigate(path: string) {
  window.location.hash = path;
}

export function App() {
  const [route, setRoute] = useState(() => parse(window.location.hash));
  const [creating, setCreating] = useState(false);
  useEffect(() => {
    const onHash = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const runs = usePoll(() => api.runs(), []);

  return (
    <div className="app">
      <Sidebar runs={runs.data ?? []} error={runs.error} selected={route.runId} onNew={() => setCreating(true)} />
      <main className="main">
        {route.runId ? (
          <RunPage runId={route.runId} tab={route.tab} />
        ) : (
          <Welcome onNew={() => setCreating(true)} hasRuns={!!runs.data?.length} />
        )}
      </main>
      {creating ? (
        <NewRunDialog
          onClose={() => setCreating(false)}
          onStarted={(r) => {
            setCreating(false);
            void runs.reload();
            navigate(`/runs/${r.id}`);
          }}
        />
      ) : null}
    </div>
  );
}

function Sidebar({ runs, error, selected, onNew }: { runs: Run[]; error?: string; selected?: string; onNew: () => void }) {
  return (
    <aside className="sidebar">
      <a className="brand" href="#/runs">
        <BrandMark className="brand-mark" />
        <div>
          <div className="brand-name">MIRROR</div>
          <div className="brand-sub">black-box behavior discovery</div>
        </div>
      </a>
      <button className="new-run" onClick={onNew}>
        + New run
      </button>
      <div className="side-label">Runs</div>
      <ErrorNote error={error} />
      <ul className="run-list">
        {runs.map((r) => (
          <li key={r.id}>
            <button className={r.id === selected ? "run-card active" : "run-card"} onClick={() => navigate(`/runs/${r.id}`)}>
              <div className="run-card-top">
                <span className="run-card-target">{r.target}</span>
                <span className="mono dim small">{shortId(r.id)}</span>
                <span style={{ marginLeft: "auto" }}>
                  <Badge value={r.status} />
                </span>
              </div>
              <div className="run-card-meta">
                {r.strategy}
                {r.provider !== "deterministic" ? ` + ${r.provider}` : ""} · {r.experiments}/{r.budget.experiments ?? "?"}
              </div>
              <Progress value={r.experiments} max={r.budget.experiments ?? r.experiments} />
            </button>
          </li>
        ))}
      </ul>
      <div className="side-foot">Local targets only. Hypotheses become rules only when deterministic checks confirm them.</div>
    </aside>
  );
}

function Welcome({ onNew, hasRuns }: { onNew: () => void; hasRuns: boolean }) {
  return (
    <div className="content">
      <div className="welcome">
        <BrandMark className="hero-mark" />
        <h1>Reverse-engineer behavior, not source.</h1>
        <p>
          MIRROR treats a service as a black box. It sends experiments, proposes candidate rules, refutes them with
          evidence, and builds a replica you can test against the original.
        </p>
        <div className="steps">
          <div className="step">
            <i>01</i>
            <b>Probe</b>
            <span>Choose the request that best splits the surviving hypotheses.</span>
          </div>
          <div className="step">
            <i>02</i>
            <b>Hypothesize</b>
            <span>Propose candidate rules per behavior: ranges, types, lookups, formulas.</span>
          </div>
          <div className="step">
            <i>03</i>
            <b>Refute</b>
            <span>Keep only what every observation agrees with. LLM ideas are proposals, never facts.</span>
          </div>
          <div className="step">
            <i>04</i>
            <b>Replicate</b>
            <span>Compile the spec into a replica and diff it against the target.</span>
          </div>
        </div>
        <button className="primary" onClick={onNew} style={{ padding: "11px 22px" }}>
          Start a run
        </button>
        {hasRuns ? <p className="small">…or pick a previous run on the left.</p> : null}
      </div>
    </div>
  );
}

function RunPage({ runId, tab }: { runId: string; tab: Tab }) {
  const run = usePoll(() => api.run(runId), [runId]);
  const live = run.data?.status === "running";
  const [error, setError] = useState<string>();
  const r = run.data;

  async function act(fn: () => Promise<unknown>) {
    setError(undefined);
    try {
      await fn();
      await run.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <>
      <header className="runbar">
        <div className="runbar-title">
          <b>{r?.target ?? "…"}</b>
          <span className="mono dim small">{shortId(runId)}</span>
          {r ? <Badge value={r.status} /> : null}
        </div>
        <nav className="tabs">
          {TABS.map((t) => (
            <a key={t.tab} className={tab === t.tab ? "tab active" : "tab"} href={`#/runs/${runId}/${t.tab}`}>
              {t.label}
              {t.is3d ? <span className="tab-3d">3D</span> : null}
            </a>
          ))}
        </nav>
        <div className="runbar-actions">
          {live ? (
            <button className="danger" onClick={() => act(() => api.stop(runId))}>
              Stop
            </button>
          ) : null}
          {r && ["stopped", "interrupted", "failed"].includes(r.status) ? (
            <button onClick={() => act(() => api.resume(runId))}>Resume</button>
          ) : null}
        </div>
      </header>
      {error ? (
        <div style={{ padding: "0 22px" }}>
          <ErrorNote error={error} />
        </div>
      ) : null}
      <div className={FULL_BLEED.includes(tab) ? "content full" : "content"}>
        <Suspense fallback={<div className="loading">Loading 3D engine…</div>}>
          {tab === "overview" ? <Overview runId={runId} /> : null}
          {tab === "space" ? <HypothesisSpace runId={runId} live={live} /> : null}
          {tab === "probes" ? <ExperimentSpace runId={runId} live={live} /> : null}
          {tab === "timeline" ? <Experiments runId={runId} live={live} /> : null}
          {tab === "hypotheses" ? <Hypotheses runId={runId} live={live} /> : null}
          {tab === "spec" ? <SpecView runId={runId} live={live} /> : null}
        </Suspense>
      </div>
    </>
  );
}
