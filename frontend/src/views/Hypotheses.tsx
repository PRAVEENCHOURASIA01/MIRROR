import { useState } from "react";
import { api, type BehaviorDetail, usePoll } from "../api";
import { Badge, behaviorParts, Empty, ErrorNote, JsonBlock, Panel, SourceBadge } from "../components";

export function Hypotheses({ runId, live }: { runId: string; live: boolean }) {
  const groups = usePoll(() => api.hypotheses(runId), [runId], live);
  const [selected, setSelected] = useState<string>();
  const data = groups.data ?? [];
  const current = data.find((g) => g.behavior_key === selected) ?? data[0];

  return (
    <div className="split">
      <Panel title={`Behaviors (${data.length})`}>
        <ErrorNote error={groups.error} />
        {groups.data && data.length === 0 ? <Empty>No hypotheses stored yet.</Empty> : null}
        <ul className="behavior-list">
          {data.map((g) => {
            const b = behaviorParts(g.behavior_key);
            const alive = (g.counts.confirmed ?? 0) + (g.counts.consistent ?? 0) + (g.counts.proposed ?? 0);
            const dead = (g.counts.refuted ?? 0) + (g.counts.superseded ?? 0);
            return (
              <li key={g.behavior_key}>
                <button
                  className={current?.behavior_key === g.behavior_key ? "behavior active" : "behavior"}
                  onClick={() => setSelected(g.behavior_key)}
                >
                  <span className="behavior-name">
                    <span className="family">{b.family}</span> <span className="mono small">{b.field}</span>
                  </span>
                  <span className="behavior-meta">
                    <Badge value={g.label} />
                    <span className="dim small">
                      {alive} alive · {dead} refuted
                    </span>
                    {Object.keys(g.sources).some((s) => s.startsWith("llm:")) ? <SourceBadge source="llm:" /> : null}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </Panel>
      {current ? (
        <BehaviorDetailPanel runId={runId} behaviorKey={current.behavior_key} live={live} />
      ) : (
        <Empty>Select a behavior.</Empty>
      )}
    </div>
  );
}

const REFUTED_SHOWN = 50;

export function BehaviorDetailPanel({ runId, behaviorKey, live }: { runId: string; behaviorKey: string; live: boolean }) {
  const [showRefuted, setShowRefuted] = useState(false);
  const detail = usePoll(
    () => api.behavior(runId, behaviorKey, showRefuted ? REFUTED_SHOWN : 0),
    [runId, behaviorKey, showRefuted],
    live,
  );
  const group: BehaviorDetail | undefined = detail.data;
  const dead = group ? (group.counts.refuted ?? 0) + (group.counts.superseded ?? 0) : 0;
  return (
    <Panel
      title={<span className="mono">{behaviorKey}</span>}
      actions={
        <label className="check">
          <input type="checkbox" checked={showRefuted} onChange={(e) => setShowRefuted(e.target.checked)} />
          show refuted ({dead})
        </label>
      }
    >
      <ErrorNote error={detail.error} />
      {group ? (
        <>
          <p className="hint">
            In the spec: <Badge value={group.label} />
            {group.note ? <span className="dim"> {group.note}</span> : null}. Hypotheses are proposed by the{" "}
            <SourceBadge source="deterministic" /> provider or the <SourceBadge source="llm:" /> assistant; either way
            only the deterministic checker confirms or refutes them. Evidence numbers are experiment numbers.
          </p>
          {group.hypotheses.length === 0 ? (
            <Empty>No surviving hypotheses{dead ? `; ${dead} refuted` : ""}.</Empty>
          ) : null}
          <div className="hyp-list">
            {group.hypotheses.map((h) => (
              <article key={h.id} className={`hyp hyp-${h.status}`}>
                <header>
                  <Badge value={h.status} />
                  <SourceBadge source={h.source} />
                  <span className="mono dim small">{h.id.slice(0, 10)}</span>
                </header>
                <JsonBlock value={h.rule} />
                <Evidence label="supported by" seqs={h.support} total={h.support_total} />
                <Evidence label="contradicted by" seqs={h.contradict} total={h.contradict_total} bad />
              </article>
            ))}
          </div>
          {group.hidden ? (
            <p className="dim small">
              {group.hidden} more hypotheses not shown ({showRefuted ? "50 surviving and 50 refuted at most" : "refuted ones hidden; 50 surviving at most"}).
            </p>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

function Evidence({ label, seqs, total, bad }: { label: string; seqs: number[]; total: number; bad?: boolean }) {
  if (seqs.length === 0) return null;
  const shown = seqs.slice(0, 24);
  return (
    <div className="evidence">
      <span className="dim small">{label}</span>
      {shown.map((s) => (
        <span key={s} className={bad ? "chip chip-bad" : "chip"}>
          #{s}
        </span>
      ))}
      {total > shown.length ? <span className="dim small">+{total - shown.length} more</span> : null}
    </div>
  );
}
