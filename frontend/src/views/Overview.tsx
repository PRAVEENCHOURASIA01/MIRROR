import { useMemo, useState } from "react";
import { api, type BehaviorGroup, usePoll } from "../api";
import { navigate } from "../App";
import { Gauge, LearningCurve } from "../charts";
import { Badge, Empty, ErrorNote, Panel, pct } from "../components";
import { num } from "../json";
import { familyColor } from "../three/layout";

const KIND_COLOR: Record<string, string> = {
  refinement_started: "#38bdf8",
  refinement_resumed: "#38bdf8",
  iteration_started: "#60a5fa",
  iteration_finished: "#3b82f6",
  spec_rebuilt: "#a78bfa",
  replica_validated: "#34d399",
  assistant_proposals: "#f0abfc",
  final_inference: "#c4b5fd",
  stopped: "#fbbf24",
  failed: "#fb7185",
  experiment_abandoned: "#fb7185",
  experiment_resent: "#fbbf24",
};

export function Overview({ runId }: { runId: string }) {
  const run = usePoll(() => api.run(runId), [runId]);
  const live = run.data?.status === "running";
  const decisions = usePoll(() => api.decisions(runId), [runId], live);
  const specs = usePoll(() => api.specs(runId), [runId], live);
  const groups = usePoll(() => api.hypotheses(runId), [runId], live);
  const r = run.data;
  if (!r) return run.error ? <ErrorNote error={run.error} /> : <div className="loading">Loading run…</div>;

  const budget = r.budget.experiments ?? r.experiments;
  const versions = specs.data ?? [];
  const latest = versions[versions.length - 1];
  const measured = [...versions].reverse().find((v) => v.diff_total > 0);
  const counts = (groups.data ?? []).reduce(
    (acc, g) => {
      acc.alive += (g.counts.confirmed ?? 0) + (g.counts.consistent ?? 0) + (g.counts.proposed ?? 0);
      acc.refuted += (g.counts.refuted ?? 0) + (g.counts.superseded ?? 0);
      return acc;
    },
    { alive: 0, refuted: 0 },
  );

  return (
    <>
      <div className="kpis">
        <div className="kpi kpi-gauge">
          <Gauge value={r.experiments} max={budget} />
          <div>
            <div className="kpi-label">experiments</div>
            <div className="kpi-value">{r.experiments}</div>
            <div className="kpi-sub">of {budget} target requests</div>
          </div>
        </div>
        <div className="kpi" style={{ ["--glow" as string]: "rgba(251,113,133,.2)" }}>
          <div className="kpi-label">hypotheses</div>
          <div className="kpi-value">{counts.alive.toLocaleString()}</div>
          <div className="kpi-sub">surviving · {counts.refuted.toLocaleString()} refuted or superseded</div>
        </div>
        <div className="kpi" style={{ ["--glow" as string]: "rgba(52,211,153,.2)" }}>
          <div className="kpi-label">spec rules</div>
          <div className="kpi-value">{latest ? latest.confirmed + latest.inferred : "–"}</div>
          <div className="kpi-sub">
            {latest ? `${latest.confirmed} confirmed · ${latest.inferred} inferred · ${latest.unresolved} unresolved` : "no spec yet"}
          </div>
        </div>
        <div className="kpi" style={{ ["--glow" as string]: "rgba(167,139,250,.22)" }}>
          <div className="kpi-label">validation agreement</div>
          <div className="kpi-value">{measured ? pct(measured.diff_matched, measured.diff_total) : "–"}</div>
          <div className="kpi-sub">
            {measured ? `v${measured.version}, ${measured.diff_matched}/${measured.diff_total} · MIRROR's own inputs; overestimates` : "not measured yet"}
          </div>
        </div>
        <div className="kpi" style={{ ["--glow" as string]: "rgba(240,171,252,.18)" }}>
          <div className="kpi-label">LLM</div>
          {r.provider === "deterministic" ? (
            <>
              <div className="kpi-value">0</div>
              <div className="kpi-sub">tokens · deterministic provider</div>
            </>
          ) : (
            <>
              <div className="kpi-value">{r.tokens.toLocaleString()}</div>
              <div className="kpi-sub">
                tokens of {(r.budget.tokens ?? 0).toLocaleString()} · {r.llm_calls} calls · est. ${num(r.cost_usd).toFixed(4)}
              </div>
            </>
          )}
        </div>
      </div>

      <div className="grid-overview">
        <div>
          <Panel title="Learning curve" actions={<span className="dim small">{r.iterations} iterations</span>}>
            {versions.length ? (
              <LearningCurve versions={versions} />
            ) : (
              <Empty>The first spec appears after iteration 1.</Empty>
            )}
          </Panel>
          <Panel
            title="Spec at a glance"
            actions={
              <button onClick={() => navigate(`/runs/${runId}/space`)} title="Open the 3D hypothesis space">
                Explore in 3D →
              </button>
            }
          >
            <Tiles groups={groups.data ?? []} />
          </Panel>
        </div>
        <div>
          <Panel title="Run">
            <dl className="facts">
              <Fact k="status">
                <Badge value={r.status} />
                {r.stop_reason ? <span className="dim"> {r.stop_reason}</span> : null}
              </Fact>
              <Fact k="target">
                {r.target} <span className="dim mono small">{r.base_url}</span>
              </Fact>
              <Fact k="strategy">
                {r.strategy} · provider {r.provider} · seed {r.seed}
              </Fact>
              <Fact k="started">{when(r.created_at)}</Fact>
            </dl>
          </Panel>
          <Panel title="Decision log" actions={<span className="dim small">{decisions.data?.length ?? 0} entries</span>}>
            <ol className="decisions">
              {decisions.data
                ?.slice()
                .reverse()
                .map((d) => (
                  <li key={d.seq} style={{ ["--k" as string]: KIND_COLOR[d.kind] ?? "#64748b" }}>
                    <span className="kind">{d.kind}</span>
                    <span>{d.reason}</span>
                  </li>
                ))}
            </ol>
          </Panel>
        </div>
      </div>
    </>
  );
}

/** API timestamps are UTC; those without an offset are read as UTC too. */
function when(iso: string): string {
  const hasZone = /([zZ]|[+-]\d\d:?\d\d)$/.test(iso);
  const d = new Date(hasZone ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function Fact({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="fact">
      <dt>{k}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Tiles({ groups }: { groups: BehaviorGroup[] }) {
  const [hover, setHover] = useState<string>();
  const byField = useMemo(() => {
    const m = new Map<string, BehaviorGroup[]>();
    for (const g of groups) {
      const field = g.behavior_key.split("::").slice(2).join("::").split("@")[0] || "(request)";
      m.set(field, [...(m.get(field) ?? []), g]);
    }
    return [...m.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [groups]);
  if (!groups.length) return <Empty>No behaviors found yet.</Empty>;
  return (
    <div className="tiles">
      {byField.map(([field, gs]) => (
        <div key={field} className="tile-row">
          <div className="tile-field" title={field}>
            {field}
          </div>
          <div className="tile-set">
            {gs.map((g) => {
              const cls = ["confirmed", "inferred", "unresolved"].includes(g.label) ? g.label : "other";
              const ctx = g.behavior_key.includes("@") ? g.behavior_key.split("@")[1] : "";
              return (
                <span
                  key={g.behavior_key}
                  className={`tile tile-${cls}`}
                  title={`${g.behavior_key}\n${g.label}${g.note ? ` (${g.note})` : ""}`}
                  onMouseEnter={() => setHover(g.behavior_key)}
                  onMouseLeave={() => setHover(undefined)}
                  style={hover === g.behavior_key ? { boxShadow: `0 0 0 1px ${familyColor(g.family ?? "")}` } : undefined}
                >
                  {g.family}
                  {ctx ? <span className="dim"> @{ctx}</span> : null}
                </span>
              );
            })}
          </div>
        </div>
      ))}
      <div className="chart-legend">
        <span>
          <i style={{ background: "rgba(52,211,153,.7)" }} />
          confirmed
        </span>
        <span>
          <i style={{ background: "rgba(251,191,36,.7)" }} />
          inferred
        </span>
        <span>
          <i style={{ background: "rgba(251,113,133,.7)" }} />
          unresolved
        </span>
        <span>
          <i style={{ background: "rgba(125,139,166,.5)" }} />
          not in spec
        </span>
      </div>
    </div>
  );
}
