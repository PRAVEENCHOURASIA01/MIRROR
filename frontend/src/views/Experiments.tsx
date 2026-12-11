import { useState } from "react";
import { behaviorParts, Empty, ErrorNote, JsonInline, Panel } from "../components";
import { useAllExperiments } from "../hooks";
import { num } from "../json";
import { familyColor } from "../three/layout";

/** Timeline of experiments, newest first. Polls incrementally with the API cursor. */
export function Experiments({ runId, live }: { runId: string; live: boolean }) {
  const { items, error } = useAllExperiments(runId, live);
  const [onlySurprising, setOnlySurprising] = useState(false);
  const [family, setFamily] = useState("");

  const families = [...new Set(items.map((e) => e.category ?? ""))].filter(Boolean).sort();
  const shown = items
    .filter((e) => !onlySurprising || e.surprising)
    .filter((e) => !family || e.category === family)
    .slice()
    .reverse();
  const surprising = items.filter((e) => e.surprising).length;

  return (
    <Panel
      title={`Experiments (${items.length})`}
      actions={
        <>
          <select value={family} onChange={(e) => setFamily(e.target.value)} aria-label="Filter by family">
            <option value="">all families</option>
            {families.map((f) => (
              <option key={f}>{f}</option>
            ))}
          </select>
          <label className="check">
            <input type="checkbox" checked={onlySurprising} onChange={(e) => setOnlySurprising(e.target.checked)} />
            surprising only ({surprising})
          </label>
        </>
      }
    >
      <ErrorNote error={error} />
      <p className="hint">
        Each experiment shows the behavior it was chosen for, why, and its score. <span className="surprise-key" />{" "}
        Surprising: no surviving hypothesis predicted the response.
      </p>
      {shown.length === 0 ? <Empty>No experiments{onlySurprising ? " were surprising" : " yet"}.</Empty> : null}
      {shown.length > 0 ? (
        <div className="table-wrap">
        <table className="table timeline">
          <thead>
            <tr>
              <th className="num">#</th>
              <th>behavior</th>
              <th>why this experiment</th>
              <th className="num">score</th>
              <th>request</th>
              <th>response</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((e) => {
              const b = behaviorParts(e.behavior_key);
              const score = num(e.score);
              return (
                <tr key={e.seq} className={e.surprising ? "row-surprising" : undefined}>
                  <td className="num mono">{e.seq}</td>
                  <td>
                    <div className="family" style={{ color: familyColor(b.family || e.category || "") }}>
                      {b.family || e.category}
                    </div>
                    <div className="dim mono small">{b.field}</div>
                  </td>
                  <td className="reason">
                    {e.reason}
                    {e.hypotheses ? <div className="dim small">{e.hypotheses} hypotheses in play</div> : null}
                  </td>
                  <td className="num mono">{Number.isNaN(score) ? "" : score.toFixed(3)}</td>
                  <td>
                    <JsonInline value={e.request} />
                  </td>
                  <td>
                    <span className={`status status-${String(e.response_status ?? "x")[0]}`}>
                      {e.response_status ?? "error"}
                    </span>{" "}
                    <JsonInline value={e.response} max={90} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        </div>
      ) : null}
    </Panel>
  );
}
